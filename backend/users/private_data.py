"""Private SQL operations: caller supplies an internal UUID from verified Clerk auth.

Every user-owned operation carries the internal user_id in SQL predicates;
a client-generated conversation UUID is a locator, never an authorization token.
"""

import logging
import os
from collections.abc import Iterator
from contextlib import contextmanager
from uuid import UUID, uuid4

import psycopg
from fastapi import HTTPException
from psycopg.rows import DictRow, dict_row

from backend import config

logger = logging.getLogger(__name__)


@contextmanager
def _db() -> Iterator[psycopg.Connection[DictRow]]:
    dsn = os.getenv("POETICUS_DATABASE_URL", "").strip()
    if not dsn:
        raise HTTPException(status_code=503, detail="私人数据库尚未配置")
    try:
        with psycopg.Connection[DictRow].connect(dsn, connect_timeout=5, row_factory=dict_row) as conn:
            yield conn
    except psycopg.Error as exc:
        logger.warning("Private database failure: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="私人数据库暂时不可用") from exc


def _check_owner(conn: psycopg.Connection[DictRow], user_id: UUID, conversation_id: UUID) -> dict:
    row = conn.execute(
        "SELECT id, poem_id FROM app_conversations WHERE id=%s AND user_id=%s",
        (conversation_id, user_id),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="对话不存在")
    return row


def get_memory_opt_in(user_id: UUID) -> bool:
    with _db() as conn:
        row = conn.execute("SELECT memory_opt_in FROM app_users WHERE id=%s", (user_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=401, detail="账户不存在")
    return row["memory_opt_in"] is True


def cancel_jobs(conn, user_id, conversation_id=None, answer_id=None):
    conn.execute(
        """UPDATE app_messages a SET memory_status='cancelled', memory_due=NULL
           FROM app_conversations c WHERE a.conversation_id=c.id AND c.user_id=%s
           AND a.memory_due IS NOT NULL AND (%s::uuid IS NULL OR c.id=%s)
           AND (%s::uuid IS NULL OR a.id=%s)""",
        (user_id, conversation_id, conversation_id, answer_id, answer_id),
    )


def set_memory_opt_in(user_id: UUID, enabled: bool, *, reset: bool = False) -> bool:
    """A preference transition invalidates any older pending memory extraction."""
    with _db() as conn:
        row = conn.execute(
            """
            UPDATE app_users
            SET memory_opt_in=%(enabled)s,
                profile_due=CASE WHEN NOT %(enabled)s THEN NULL
                               WHEN NOT memory_opt_in THEN now() ELSE profile_due END,
                memory_revision=memory_revision + (memory_opt_in IS DISTINCT FROM %(enabled)s OR %(reset)s)::int,
                reader_profile=CASE WHEN memory_opt_in IS DISTINCT FROM %(enabled)s OR %(reset)s
                                    THEN NULL ELSE reader_profile END,
                memory_reset_at=CASE
                  WHEN memory_opt_in IS DISTINCT FROM %(enabled)s OR %(reset)s
                  THEN clock_timestamp()
                  ELSE memory_reset_at
                END
            WHERE id=%(user)s RETURNING memory_opt_in
            """,
            {"enabled": enabled, "reset": reset, "user": user_id},
        ).fetchone()
        if not enabled or reset:
            cancel_jobs(conn, user_id)
    if row is None:
        raise HTTPException(status_code=401, detail="账户不存在")
    return row["memory_opt_in"] is True


def advance_memory(user_id: UUID, *, pending: str | None = None) -> None:
    """维护前先提交失效状态。若中途失败，仅同一操作重试或清空可以解除阻塞。"""
    with _db() as conn:
        row = conn.execute(
            """UPDATE app_users SET memory_revision=memory_revision+1,
                   memory_pending=%(pending)s,
                   memory_reset_at=CASE WHEN %(pending)s::text LIKE 'delete:%%'
                                        THEN clock_timestamp() ELSE memory_reset_at END,
                   reader_profile=CASE WHEN %(pending)s::text IS NULL THEN reader_profile END,
                   profile_due=now()
               WHERE id=%(user)s AND (memory_pending IS NULL OR memory_pending=%(pending)s
                                      OR %(pending)s='clear') RETURNING id""",
            {"pending": pending, "user": user_id},
        ).fetchone()
        if row and pending and (pending == "clear" or pending.startswith("delete:")):
            cancel_jobs(conn, user_id)
        if row and pending and pending.startswith("conversation:"):
            cancel_jobs(conn, user_id, UUID(pending.split(":")[1]))
    if row is None:
        raise RuntimeError("Unfinished reader maintenance")


def finish_maintenance(conn: psycopg.Connection[DictRow], user_id: UUID) -> None:
    conn.execute("UPDATE app_users SET memory_pending=NULL WHERE id=%s", (user_id,))


def claim_memory_turn(user_id: UUID, conversation_id: UUID, turn_number: int) -> dict | None:
    """从同一会话取得双方原文。原提问早于撤回，或回答尚未完成时不领取。"""
    with _db() as conn:
        return conn.execute(
            """UPDATE app_messages a SET memory_status='running',memory_attempts=a.memory_attempts+1,
                      memory_due=clock_timestamp()+interval '3 minutes'
               FROM app_users u JOIN app_conversations c ON c.user_id=u.id
               JOIN app_messages q ON q.conversation_id=c.id
               WHERE u.id=%s AND u.memory_opt_in AND u.memory_pending IS NULL AND c.id=%s AND q.turn_number=%s
                 AND q.role='user' AND a.role='assistant' AND a.memory_due<=clock_timestamp()
                 AND a.conversation_id=c.id AND a.turn_number=q.turn_number
                 AND (u.memory_reset_at IS NULL OR q.created_at > u.memory_reset_at)
               RETURNING q.created_at, a.memory_attempts, c.poem_id, q.id AS question_id, a.id AS answer_id,
                         q.content AS question, a.content AS answer""",
            (user_id, conversation_id, turn_number),
        ).fetchone()


def begin_turn(
    user_id: UUID,
    conversation_id: UUID,
    poem_id: str,
    turn_number: int,
    question: str,
) -> UUID:
    """Create a conversation once, or require ownership; persist source before inference."""
    with _db() as conn:
        conn.execute(
            """INSERT INTO app_conversations (id, user_id, poem_id)
               VALUES (%s, %s, %s) ON CONFLICT (id) DO NOTHING""",
            (conversation_id, user_id, poem_id),
        )
        own = _check_owner(conn, user_id, conversation_id)
        if own["poem_id"] != poem_id:
            raise HTTPException(status_code=409, detail="对话归属作品不一致")

        # A retried identical question is idempotent. Editing an old question
        # requires an explicit conversation revision workflow, not silent overwrite.
        previous = conn.execute(
            """SELECT id, content FROM app_messages
               WHERE conversation_id=%s AND turn_number=%s AND role='user'""",
            (conversation_id, turn_number),
        ).fetchone()
        if previous:
            if previous["content"] != question:
                raise HTTPException(status_code=409, detail="历史提问已存在，请新建讨论")
            return previous["id"]
        message_id = uuid4()
        conn.execute(
            """INSERT INTO app_messages
               (id, conversation_id, turn_number, role, content, created_at)
               VALUES (%s, %s, %s, 'user', %s, clock_timestamp())""",
            (message_id, conversation_id, turn_number, question),
        )
        conn.execute(
            "UPDATE app_conversations SET updated_at=now() WHERE id=%s AND user_id=%s",
            (conversation_id, user_id),
        )
        return message_id


def finish_turn(user_id: UUID, conversation_id: UUID, turn_number: int, answer: str) -> None:
    """Persist a completed assistant reply before reporting SSE done."""
    with _db() as conn:
        _check_owner(conn, user_id, conversation_id)
        # 与同意变更串行。旧回复重放不能补登记任务。
        eligible = conn.execute(
            """SELECT u.memory_opt_in AND (u.memory_reset_at IS NULL OR q.created_at>u.memory_reset_at) AS ok
               FROM app_users u JOIN app_messages q ON q.conversation_id=%s
               WHERE u.id=%s AND q.turn_number=%s AND q.role='user' FOR UPDATE OF u""",
            (conversation_id, user_id, turn_number),
        ).fetchone()
        if not eligible:
            raise HTTPException(409, "缺少原始问题")
        enqueue = config.USER_MEMORY_ENABLED and eligible["ok"]
        saved = conn.execute(
            """INSERT INTO app_messages (id, conversation_id, turn_number, role, content,
                       memory_status,memory_due)
               VALUES (%s, %s, %s, 'assistant', %s, %s, CASE WHEN %s THEN clock_timestamp() END)
               ON CONFLICT (conversation_id, turn_number, role)
               DO UPDATE SET content=EXCLUDED.content
               WHERE (app_messages.memory_status IS NULL AND NOT app_messages.memory_attempted) OR app_messages.content=EXCLUDED.content
               RETURNING id""",
            (uuid4(), conversation_id, turn_number, answer, "pending" if enqueue else None, enqueue),
        ).fetchone()
        if saved is None:
            raise HTTPException(status_code=409, detail="已提取的回答不能改写，请新建讨论")
        conn.execute(
            "UPDATE app_conversations SET updated_at=now() WHERE id=%s AND user_id=%s",
            (conversation_id, user_id),
        )


def list_conversations(user_id: UUID, limit: int = 30) -> list[dict]:
    with _db() as conn:
        return conn.execute(
            """SELECT id, poem_id, created_at, updated_at
               FROM app_conversations WHERE user_id=%s
               ORDER BY updated_at DESC, id DESC LIMIT %s""",
            (user_id, limit),
        ).fetchall()


def read_conversation(user_id: UUID, conversation_id: UUID) -> dict:
    with _db() as conn:
        own = _check_owner(conn, user_id, conversation_id)
        messages = conn.execute(
            """SELECT id, turn_number, role, content, created_at
               FROM app_messages WHERE conversation_id=%s
               ORDER BY turn_number, CASE role WHEN 'user' THEN 0 ELSE 1 END""",
            (conversation_id,),
        ).fetchall()
    return {**own, "messages": messages}


def ensure_owns_conversation(user_id: UUID, conversation_id: UUID) -> None:
    """Authorize the locator before touching memory or other external services."""
    with _db() as conn:
        _check_owner(conn, user_id, conversation_id)


def delete_conversation(user_id: UUID, conversation_id: UUID) -> None:
    with _db() as conn:
        _check_owner(conn, user_id, conversation_id)
        conn.execute(
            "DELETE FROM app_conversations WHERE id=%s AND user_id=%s",
            (conversation_id, user_id),
        )
