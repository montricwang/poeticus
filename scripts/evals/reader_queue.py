"""隔离环境运行。子进程模拟离线积压、崩溃、恢复与跨账号读取。"""

import os
import subprocess
import sys
import time
from uuid import UUID, uuid4

from fastapi.testclient import TestClient

from backend import config
from backend.app import app
from backend.memory import jobs, user_memory as memory
from backend.users import private_data as db
from backend.users.repository import get_or_create_user


def main():
    if not (
        os.environ.get("POETICUS_USER_MEMORY_STORAGE_DIR")
        and config.USER_MEMORY_ENABLED
        and config.TEXT_RETRIEVAL_BASE_URL.startswith("http://127.0.0.1:")
        and __debug__
    ):
        raise RuntimeError("Require isolated live test settings")
    with db._db() as conn:
        if conn.info.dbname != "reader_queue_eval" or not conn.info.host.startswith(
            "/"
        ):
            raise RuntimeError("Require local reader_queue_eval")
        if (
            len(sys.argv) == 1
            and conn.execute(
                "SELECT FROM app_messages WHERE memory_due IS NOT NULL"
            ).fetchone()
            is not None
        ):
            raise RuntimeError("Queue must be empty")
    if len(sys.argv) > 1:
        config.TEXT_RETRIEVAL_BASE_URL = "http://127.0.0.1:1"
        owner, other = map(UUID, sys.argv[1:])
        for i, user in enumerate((owner, other, owner)):
            cid = uuid4()
            db.begin_turn(
                user,
                cid,
                "p",
                1,
                "我最爱读苏轼。"
                if user == other
                else ("我最爱读姜夔。" if i == 0 else "我现在最爱读辛弃疾。"),
            )
            db.finish_turn(user, cid, 1, "好的。")
        for _ in range(2):
            try:
                jobs.process_one()
            except Exception:
                pass
        with db._db() as conn:
            rows = conn.execute(
                """UPDATE app_messages a SET memory_due=now() FROM app_conversations c
                WHERE c.id=a.conversation_id AND c.user_id IN (%s,%s) AND a.memory_status='pending'
                RETURNING a.memory_attempts""",
                (owner, other),
            ).fetchall()
            assert sorted(r["memory_attempts"] for r in rows) == [0, 1, 1]
            first = conn.execute(
                """SELECT c.id FROM app_conversations c JOIN app_messages q
                ON c.id=q.conversation_id WHERE c.user_id=%s AND q.role='user' ORDER BY q.created_at""",
                (owner,),
            ).fetchone()
        assert first and db.claim_memory_turn(owner, first["id"], 1)
        os._exit(17)

    a, b = (get_or_create_user("user_queue_" + uuid4().hex) for _ in range(2))
    for user in (a, b):
        db.set_memory_opt_in(user, True)
    child = subprocess.run(
        [sys.executable, "-m", "scripts.evals.reader_queue", str(a), str(b)]
    )
    assert child.returncode == 17
    with db._db() as conn:
        states = conn.execute(
            """SELECT a.memory_status FROM app_messages a JOIN app_conversations c
           ON a.conversation_id=c.id WHERE c.user_id IN (%s,%s) AND a.role='assistant'""",
            (a, b),
        ).fetchall()
        assert sorted(r["memory_status"] for r in states) == [
            "pending",
            "pending",
            "running",
        ]
        conn.execute(
            """UPDATE app_messages a SET memory_due=now() FROM app_conversations c
           WHERE a.conversation_id=c.id AND c.user_id IN (%s,%s) AND a.memory_status='running'""",
            (a, b),
        )
    with TestClient(app):
        deadline = time.monotonic() + 150
        while time.monotonic() < deadline:
            if memory.get_profile(a) and memory.get_profile(b):
                break
            time.sleep(1)
        else:
            raise TimeoutError("No profiles")
    mine, theirs = (memory.list_private_memories(user) for user in (a, b))
    assert (
        len(mine) == 2 and "辛弃疾" in mine[0]["memory"] and "姜夔" in mine[1]["memory"]
    )
    assert len(theirs) == 1 and "苏轼" in theirs[0]["memory"]
    assert "torch" not in sys.modules
    print(
        "PASS: offline queue, process exit, lease recovery, two users, remote-only Web"
    )


if __name__ == "__main__":
    main()
