"""单进程队列。事件只缩短轮询等待，PostgreSQL 持有任务和租约。"""

import logging
import threading
from contextlib import asynccontextmanager

from backend import config
from backend.memory import user_memory
from backend.users import private_data

logger = logging.getLogger(__name__)
_signal = threading.Event()


def wake(*_):
    _signal.set()


def process_one() -> bool:
    if not config.USER_MEMORY_ENABLED:
        return False
    # 同一用户最早未完成的回答阻挡后续回答，退避不阻挡其他用户。
    with private_data._db() as conn:
        row = conn.execute(
            """WITH first_job AS (
                SELECT DISTINCT ON (u.id) u.id, a.conversation_id, a.turn_number,
                       a.memory_due, q.created_at
                FROM app_messages a JOIN app_conversations c ON c.id=a.conversation_id
                JOIN app_messages q ON q.conversation_id=c.id AND q.turn_number=a.turn_number AND q.role='user'
                JOIN app_users u ON u.id=c.user_id
                WHERE a.memory_due IS NOT NULL AND u.memory_opt_in AND u.memory_pending IS NULL
                ORDER BY u.id,q.created_at,a.id)
            SELECT * FROM first_job WHERE memory_due<=clock_timestamp()
            UNION ALL
            SELECT u.id,NULL,NULL,u.profile_due,u.profile_due FROM app_users u
            WHERE u.profile_due<=clock_timestamp() AND u.memory_opt_in AND u.memory_pending IS NULL
              AND NOT EXISTS (SELECT FROM first_job f WHERE f.id=u.id)
            ORDER BY created_at LIMIT 1"""
        ).fetchone()
    if not row:
        return False
    if row["conversation_id"]:
        user_memory.remember_turn(row["id"], row["conversation_id"], row["turn_number"])
    else:
        with private_data._db() as conn:
            conn.execute(
                "UPDATE app_users SET profile_due=now()+interval '2 minutes' WHERE id=%s AND profile_due<=now()",
                (row["id"],),
            )
        user_memory.refresh_profile(row["id"])
    return True


def run(stop: threading.Event):
    while not stop.is_set():
        _signal.clear()
        try:
            if not process_one():
                _signal.wait(10)
                continue
        except Exception as exc:
            logger.warning("Memory queue failed: %s", type(exc).__name__)
        stop.wait(2)


@asynccontextmanager
async def lifespan(app):
    if not config.USER_MEMORY_ENABLED:
        yield
        return
    stop = threading.Event()
    thread = threading.Thread(
        target=run, args=(stop,), name="reader-memory", daemon=True
    )
    thread.start()
    try:
        yield
    finally:
        stop.set()
        _signal.set()
        thread.join(timeout=3)
