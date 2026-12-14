"""可信身份进入此处。自动读写受部署和同意双重限制，用户仍可管理已存数据。"""

import logging
import os
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from functools import lru_cache
from backend.memory.mem0_adapter import MODEL
from uuid import UUID

from psycopg.types.json import Jsonb

from backend import config
from backend.memory import inference, storage
from backend.memory.models import MemoryItem, MemoryMetadata, ProfileSnapshot, ReaderProfile
from backend.users import private_data

logger = logging.getLogger(__name__)
_MUTATION_LOCK = threading.RLock()
SCHEMA_VERSION = 1
PROFILE_LIMIT = 200


class _SdkLogFilter(logging.Filter):
    """部分 SDK 错误只写日志。保留严重程度和位置，丢弃正文及异常参数。"""

    def filter(self, record: logging.LogRecord) -> bool:
        if record.levelno < logging.WARNING:
            return False
        record.msg = "Mem0 operation warning at %s:%s"
        record.args = (record.funcName, record.lineno)
        record.exc_info = None
        record.exc_text = None
        return True


@lru_cache(maxsize=1)
def _memory():
    # SDK 在导入时初始化遥测，且更新日志可能直接包含正文。
    os.environ["MEM0_TELEMETRY"] = "false"
    from mem0 import Memory
    from mem0.utils.factory import EmbedderFactory

    history = storage.history_path()
    history.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    history.touch(mode=0o600, exist_ok=True)
    history.chmod(0o600)

    EmbedderFactory.provider_to_class["huggingface"] = "backend.memory.mem0_adapter.RemoteEmbedding"
    logging.getLogger("mem0.memory.main").addFilter(_SdkLogFilter())
    memory = Memory.from_config(
        {
            "vector_store": {
                "provider": "pgvector",
                "config": {
                    "collection_name": storage.COLLECTION,
                    "embedding_model_dims": 1024,
                    "connection_string": os.environ["POETICUS_DATABASE_URL"],
                    "hnsw": False,
                },
            },
            "embedder": {
                "provider": "huggingface",
                "config": {
                    "model": MODEL,
                    "embedding_dims": 1024,
                },
            },
            "llm": {
                "provider": "deepseek",
                "config": {
                    "model": os.getenv("POETICUS_USER_MEMORY_LLM_MODEL", config.LLM_MODEL),
                    "api_key": os.environ["LLM_API_KEY"],
                    "deepseek_base_url": config.LLM_BASE_URL,
                },
            },
            "history_db_path": str(history),
            "custom_instructions": inference.EXTRACTION,
            "version": "v1.1",
        }
    )
    memory.llm = inference.ReaderExtractor()
    return memory


@contextmanager
def memory_mutation_lock():
    """Serialize in-process writes and erasure of private memory."""
    with _MUTATION_LOCK:
        yield


def _permitted(user_id: UUID) -> bool:
    return _state(user_id) is not None


def remember_turn(user_id: UUID, conversation_id: UUID, turn_number: int) -> list[UUID]:
    """领取完整交流，交给 Mem0 提取。只按实际写入的触发消息批次推进版本。"""
    if not config.USER_MEMORY_ENABLED:
        return []
    with _MUTATION_LOCK:
        turn = private_data.claim_memory_turn(user_id, conversation_id, turn_number)
        if turn is None:
            return []
        try:
            ids = _extract(user_id, conversation_id, turn)
            with private_data._db() as conn:
                changed = conn.execute(
                    """UPDATE app_messages SET memory_status='done', memory_due=NULL
                       WHERE id=%s AND memory_status='running' AND memory_attempts=%s""",
                    (turn["answer_id"], turn["memory_attempts"]),
                )
                if changed.rowcount != 1:
                    raise RuntimeError("Stale memory job")
                if ids:
                    published = conn.execute(
                        """UPDATE poeticus_private_user_memory SET payload=payload-'unpublished'
                           WHERE payload->>'user_id'=%s AND id=ANY(%s) AND payload ? 'unpublished'""",
                        (str(user_id), ids),
                    )
                    if published.rowcount != len(ids):
                        raise RuntimeError("Incomplete memory publication")
                    conn.execute(
                        """UPDATE app_users SET memory_revision=memory_revision+1,profile_due=now()
                           WHERE id=%s""", (user_id,),
                    )
            return ids
        except Exception:
            with private_data._db() as conn:
                conn.execute(
                    """UPDATE app_messages SET memory_status='pending',
                         memory_due=clock_timestamp()+make_interval(secs=>least(900,5*(1<<least(8,memory_attempts))))
                       WHERE id=%s AND memory_status='running' AND memory_attempts=%s""",
                    (turn["answer_id"], turn["memory_attempts"]),
                )
            raise


def _extract(user_id: UUID, conversation_id: UUID, turn: dict) -> list[UUID]:
    # 上次进程可能在 Mem0 提交后、标记成功前退出。仅重建该用户这一轮。
    question_id = turn["question_id"]
    if turn["memory_attempts"] > 1:
        for key in storage.owned_ids(user_id, turn=question_id):
            storage.erase(user_id, memory_id=key, retry=True)
        storage.clear_history(user_id, [], conversation_id)
    metadata = MemoryMetadata(
        source="conversation", conversation_id=conversation_id, poem_id=turn["poem_id"],
        trigger_message_ids=[question_id, turn["answer_id"]],
    ).model_dump(mode="json")
    metadata["unpublished"] = True
    metadata["created_at"] = turn["created_at"].isoformat()
    sdk = _memory()
    expected: set[str] = set()
    token = inference.reader_text.set(turn["question"])
    batch = inference.expected_texts.set(expected)
    try:
        result = sdk.add(
            [{"role":"user","content":turn["question"]},{"role":"assistant","content":turn["answer"]}],
            user_id=str(user_id), run_id=str(conversation_id), metadata=metadata, infer=True,
        )
    finally:
        inference.reader_text.reset(token)
        inference.expected_texts.reset(batch)
    ids = [UUID(row["id"]) for row in result["results"]]
    if set(ids) != storage.owned_ids(user_id, turn=question_id):
        raise RuntimeError("Incomplete memory write")
    # SDK 可能吞掉部分向量错误，也可能对同一会话的同文去重。
    if expected:
        expected.difference_update(i.memory for i in storage.records(user_id, conversation_id=conversation_id))
        if expected:
            raise RuntimeError("Missing extracted memories")
    return ids


def _adapt(user_id: UUID, response: dict) -> list[MemoryItem]:
    items = [MemoryItem.model_validate(row) for row in response["results"]]
    if any(item.user_id != user_id for item in items):
        raise ValueError("Unexpected memory owner")
    return [item for item,row in zip(items,response["results"],strict=True)
            if not (row.get("metadata") or {}).get("unpublished")]


def recall(user_id: UUID, query: str, *, top_k: int = 4) -> list[MemoryItem]:
    """仅按当前用户跨会话检索。"""
    with _MUTATION_LOCK:
        if not _permitted(user_id):
            return []
        sdk = _memory()
        filters = {"user_id": str(user_id)}
        normal = _adapt(user_id, sdk.search(query, filters=filters, top_k=top_k, threshold=0.1))
        return normal


def _state(user_id: UUID) -> dict | None:
    if not config.USER_MEMORY_ENABLED:
        return None
    with private_data._db() as conn:
        return conn.execute(
            "SELECT memory_revision, reader_profile FROM app_users WHERE id=%s AND memory_opt_in AND memory_pending IS NULL",
            (user_id,),
        ).fetchone()


def get_profile(user_id: UUID) -> ReaderProfile | None:
    state = _state(user_id)
    if not state or state["reader_profile"] is None:
        return None
    raw = state["reader_profile"]
    if raw.get("schema_version") != SCHEMA_VERSION:
        return None
    snapshot = ProfileSnapshot.model_validate(raw)
    if snapshot.user_id != user_id or snapshot.memory_revision > state["memory_revision"]:
        raise ValueError("Invalid profile snapshot")
    snapshot.profile.check_sources(storage.owned_ids(user_id))
    return snapshot.profile


def refresh_profile(user_id: UUID) -> ReaderProfile:
    """模型调用期间不占用写锁。发布前再次核对权限、来源和读取时的版本。"""
    with _MUTATION_LOCK:
        state = _state(user_id)
        if not state:
            raise PermissionError("Reader profile disabled")
        revision = state["memory_revision"]
        ids = storage.owned_ids(user_id)
        if len(ids) > PROFILE_LIMIT:
            raise ValueError("Profile memory limit exceeded")
        items = (
            _adapt(
                user_id,
                _memory().get_all(
                    filters={"user_id": str(user_id)},
                    top_k=PROFILE_LIMIT + 1,
                ),
            )
            if ids
            else []
        )
        if len(items) != len(ids) or {i.id for i in items} != ids:
            raise RuntimeError("Incomplete profile input")

    profile = inference.summarize(sorted(items, key=lambda i: i.updated_at))
    profile.check_sources(ids)
    snapshot = ProfileSnapshot(
        user_id=user_id,
        profile=profile,
        schema_version=SCHEMA_VERSION,
        memory_revision=revision,
        updated_at=datetime.now(timezone.utc),
    )
    with _MUTATION_LOCK:
        if not _permitted(user_id) or storage.owned_ids(user_id) != ids:
            raise RuntimeError("Stale profile sources")
        with private_data._db() as conn:
            saved = conn.execute(
                """UPDATE app_users SET reader_profile=%s, profile_due=NULL
                   WHERE id=%s AND memory_opt_in AND memory_pending IS NULL AND memory_revision=%s""",
                (Jsonb(snapshot.model_dump(mode="json")), user_id, revision),
            )
            if saved.rowcount != 1:
                raise RuntimeError("Stale profile revision")
    return profile


def safe_context(user_id: UUID, query: str) -> tuple[ReaderProfile | None, list[str]]:
    """单独降级，检索不可用时仍可使用有效快照。"""
    profile = None
    notes = []
    try:
        profile = get_profile(user_id)
    except Exception as exc:
        logger.warning("Reader profile lookup failed: %s", type(exc).__name__)
    if _MUTATION_LOCK.acquire(blocking=False):
        try:
            notes = [item.note() for item in recall(user_id, query)]
        except Exception as exc:
            logger.warning("Reader memory lookup failed: %s", type(exc).__name__)
        finally:
            _MUTATION_LOCK.release()
    return profile, notes


def list_private_memories(user_id: UUID) -> list[dict]:
    with _MUTATION_LOCK:
        storage.history_path()
        return [item.public_record() for item in storage.records(user_id, published_only=True)]


def delete_memory(user_id: UUID, memory_id: UUID) -> bool:
    with _MUTATION_LOCK:
        if not storage.records(user_id, memory_id=memory_id, published_only=True):
            return False
        private_data.advance_memory(user_id, pending=f"delete:{memory_id}")
        storage.discard_unpublished(user_id)
        return storage.erase(user_id, memory_id=memory_id) == 1


def remove_conversation_memories(user_id: UUID, conversation_id: UUID) -> int:
    with _MUTATION_LOCK:
        private_data.ensure_owns_conversation(user_id, conversation_id)
        private_data.advance_memory(user_id, pending=f"conversation:{conversation_id}")
        return storage.erase(user_id, conversation_id=conversation_id)


def delete_all_private_memories(user_id: UUID) -> int:
    with _MUTATION_LOCK:
        private_data.set_memory_opt_in(user_id, False, reset=True)
        private_data.advance_memory(user_id, pending="clear")
        return storage.erase(user_id)
