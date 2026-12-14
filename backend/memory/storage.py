"""Mem0 2.2.1 的存储边界。清除时只接受数据库确认过归属的 UUID。"""

import os
import sqlite3
from pathlib import Path
from uuid import UUID

from backend.users import private_data
from backend.memory.models import MemoryItem

COLLECTION = "poeticus_private_user_memory"
DATA_ROOT = Path(__file__).resolve().parents[3] / "poeticus-data"


def history_path() -> Path:
    root = Path(
        os.getenv("POETICUS_USER_MEMORY_STORAGE_DIR", str(DATA_ROOT / "user-memory-local"))
    ).expanduser()
    # 不得把旧 Qdrant 当作空库，或复用旧版不分会话的 SQLite。
    if (root / "qdrant").exists():
        raise RuntimeError("Legacy Qdrant storage requires separate migration")
    return root.resolve() / "reader-history.sqlite3"


def _exists(conn, name: str) -> bool:
    return conn.execute("SELECT to_regclass(%s) IS NOT NULL AS present", (name,)).fetchone()["present"]


def owned_ids(user_id: UUID, *, turn: UUID | None = None) -> set[UUID]:
    """独立核对 get_all 是否完整，并在 SDK 部分写入后查回实际结果。"""
    with private_data._db() as conn:
        if not _exists(conn, COLLECTION):
            return set()
        rows = conn.execute(
            """SELECT id FROM poeticus_private_user_memory WHERE payload->>'user_id'=%s
               AND ((%s::text IS NULL AND NOT payload ? 'unpublished') OR payload->'trigger_message_ids'->>0=%s)""",
            (str(user_id), str(turn) if turn else None, str(turn)),
        )
        return {row["id"] for row in rows}


def records(
    user_id: UUID, *, memory_id: UUID | None = None, conversation_id: UUID | None = None, published_only: bool = False
) -> list[MemoryItem]:
    """按用户过滤后再读正文。管理和清除不依赖推理服务可用。"""
    with private_data._db() as conn:
        if not _exists(conn, COLLECTION):
            return []
        rows = conn.execute(
            """SELECT id, payload FROM poeticus_private_user_memory
               WHERE payload->>'user_id'=%s AND (%s::uuid IS NULL OR id=%s)
                 AND (%s::text IS NULL OR payload->>'run_id'=%s)
               ORDER BY payload->>'updated_at' DESC""",
            (
                str(user_id),
                memory_id,
                memory_id,
                str(conversation_id) if conversation_id else None,
                str(conversation_id),
            ),
        )
        items = []
        for row in rows:
            data = row["payload"]
            if published_only and data.get("unpublished"):
                continue
            items.append(
                MemoryItem.model_validate(
                    {
                        **data,
                        "id": row["id"],
                        "memory": data["data"],
                        "metadata": data,
                    }
                )
            )
        return items


def clear_history(user_id: UUID, ids: list[UUID], conversation_id: UUID | None) -> None:
    """history 没有用户列，必须先查所有权。近期消息按 SDK 的精确作用域清除。"""
    path = history_path()
    if not path.exists():
        if ids:
            raise RuntimeError("Reader history storage unavailable")
        return
    db = sqlite3.connect(f"{path.as_uri()}?mode=rw", uri=True)
    try:
        with db:
            db.executemany("DELETE FROM history WHERE memory_id=?", [(str(i),) for i in ids])
            if conversation_id:
                db.execute(
                    "DELETE FROM messages WHERE session_scope=?",
                    (f"run_id={conversation_id}&user_id={user_id}",),
                )
            else:
                db.execute(
                    "DELETE FROM messages WHERE session_scope LIKE ?", (f"run_id=%&user_id={user_id}",)
                )
    finally:
        db.close()


def discard_unpublished(user_id: UUID) -> None:
    """撤回期间取消的轮次不得参与下次授权的去重或推理。"""
    with private_data._db() as conn:
        if not _exists(conn, COLLECTION):
            return
        rows = conn.execute(
            """SELECT id FROM poeticus_private_user_memory
               WHERE payload->>'user_id'=%s AND payload ? 'unpublished'""", (str(user_id),)
        ).fetchall()
    for row in rows:
        erase(user_id, memory_id=row["id"], retry=True)


def erase(user_id: UUID, *, memory_id: UUID | None = None, conversation_id: UUID | None = None, retry: bool = False) -> int:
    """先清历史，最后提交向量和实体。失败时 PG 中还保留所有权，可重试。

    SDK delete 会另写一条含旧正文的历史，且实体清理失败不会抛错。
    此处直接在一个 PG 事务中移除关联，只删失去最后一个引用的实体。
    """
    items = records(user_id, memory_id=memory_id, conversation_id=conversation_id)
    if memory_id and not items:
        return 0
    scope = conversation_id
    if memory_id:
        meta = items[0].metadata
        scope = meta.conversation_id
    clear_history(user_id, [i.id for i in items], scope)
    ids = [i.id for i in items if not conversation_id or i.metadata.source == "conversation"]
    with private_data._db() as conn:
        for item in ([] if retry else items):
            private_data.cancel_jobs(conn, user_id, answer_id=item.metadata.trigger_message_ids[1])
        if not ids:
            private_data.finish_maintenance(conn, user_id)
            return 0
        if _exists(conn, COLLECTION + "_entities"):
            links = [str(i) for i in ids]
            conn.execute(
                """UPDATE poeticus_private_user_memory_entities
                   SET payload=jsonb_set(payload,'{linked_memory_ids}',
                       (payload->'linked_memory_ids') - %s::text[])
                   WHERE payload->>'user_id'=%s AND payload->'linked_memory_ids' ?| %s::text[]""",
                (links, str(user_id), links),
            )
            conn.execute(
                """DELETE FROM poeticus_private_user_memory_entities
                   WHERE payload->>'user_id'=%s AND payload->'linked_memory_ids'='[]'::jsonb""",
                (str(user_id),),
            )
        deleted = conn.execute(
            "DELETE FROM poeticus_private_user_memory WHERE payload->>'user_id'=%s AND id=ANY(%s)",
            (str(user_id), ids),
        ).rowcount
        if deleted != len(ids):
            raise RuntimeError("Incomplete reader memory deletion")
        if not retry:
            private_data.finish_maintenance(conn, user_id)
    return deleted
