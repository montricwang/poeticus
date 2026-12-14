"""仅在一次性评测库运行。模拟 Clerk 会话，真实调用模型、Mem0、pgvector 和 SQLite。"""

import os
from uuid import uuid4

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from backend import config
from backend.api import chat, conversations
from backend.auth.clerk import require_clerk_user
from backend.memory import user_memory as memory
from backend.users import private_data


pytestmark = pytest.mark.skipif(
    os.getenv("POETICUS_MEMORY_LIVE") != "1", reason="Requires isolated storage and live LLM"
)


@pytest.fixture
def private_readers(monkeypatch):
    assert config.USER_MEMORY_ENABLED and os.environ.get("POETICUS_USER_MEMORY_STORAGE_DIR")
    with private_data._db() as conn:
        assert conn.info.dbname == "reader_memory_eval" and conn.info.host.startswith("/")

    app = FastAPI()
    app.include_router(chat.router)
    app.include_router(conversations.router)

    def identity(request: Request):
        return "user_eval_" + request.headers["Authorization"]

    app.dependency_overrides[require_clerk_user] = identity
    monkeypatch.setattr(chat, "require_clerk_user", identity)
    client = TestClient(app)
    alice, bob = str(uuid4()), str(uuid4())
    a, b = [chat.get_or_create_user("user_eval_" + token) for token in (alice, bob)]
    for user in (a, b):
        private_data.set_memory_opt_in(user, True)

    def request(token, method, path, expected=200, payload=None):
        response = client.request(method, path, headers={"Authorization": token}, json=payload)
        assert response.status_code == expected
        return response

    def ask(token, question, *, stream=False, history=None):
        body = {
            "conversation_id": str(uuid4()),
            "turn_number": 1,
            "context": {"id": "example", "title": "秋思"},
            "poem": "枯藤老树昏鸦。",
            "question": question,
            "history": history or [],
        }
        url = "/api/chat/stream" if stream else "/api/chat"
        response = request(token, "POST", url, payload=body)
        if stream:
            assert "event: done" in response.text
        user = a if token == alice else b
        memory.remember_turn(user, body["conversation_id"], 1)
        memory.refresh_profile(user)
        return response.text

    return alice, bob, a, b, request, ask


def test_private_roundtrip(private_readers):
    alice, bob, a, b, request, ask = private_readers
    ask(alice, "我最喜欢的宋代词人是姜夔。请只回复好的。")
    ask(bob, "我最喜欢的宋代词人是苏轼。请只回复好的。", stream=True)
    (record,) = request(alice, "GET", "/api/memories").json()["memories"]
    assert "姜夔" in record["memory"]
    origin = "/api/conversations/" + record["conversation_id"]
    messages = request(alice, "GET", origin).json()["messages"]
    assert [msg["id"] for msg in messages] == record["trigger_message_ids"]
    assert memory.get_profile(a) and memory.get_profile(b)
    path = "/api/memories/" + record["id"]
    request(bob, "PATCH", path, 405, {"text": "未授权更正"})
    request(bob, "DELETE", path, 404)
    question = "我最喜欢的宋代词人是谁？"
    assert "姜夔" in ask(alice, question)
    sdk = memory._memory()

    # 无 spaCy 时 SDK 不一定生成实体，显式构造真实 PGVector 关联来检查清除路径。
    sdk.entity_store.insert(
        vectors=[sdk.embedding_model.embed("李清照", "add")],
        ids=[str(uuid4())],
        payloads=[
            dict(
                user_id=str(a),
                run_id=record["conversation_id"],
                linked_memory_ids=[record["id"]],
                data="李清照",
                entity_type="PROPER",
            )
        ],
    )
    request(alice, "DELETE", path, 204)
    assert request(alice, "GET", origin).json()["messages"] == messages
    assert not sdk.history(record["id"])
    assert sdk.entity_store.list(filters={"user_id": str(a)}, top_k=10) == [[]]
    assert not memory.recall(a, question)
    unknown = ask(alice, question)
    assert "李清照" not in unknown and "姜夔" not in unknown
    request(alice, "DELETE", "/api/memories")
    assert memory.get_profile(a) is None and memory.get_profile(b)
    assert sdk.db is not None and sdk.db.connection is not None
    for user, count in [(a, 0), (b, 2)]:
        assert sdk.db.connection.execute(
            "SELECT count(*) FROM messages WHERE session_scope LIKE ?", ("%" + str(user),)
        ).fetchone() == (count,)
    assert "苏轼" in memory.list_private_memories(b)[0]["memory"]


def test_natural_change(private_readers):
    alice, _, user, _, request, ask = private_readers
    ask(alice, "我最喜欢的宋代词人是李清照。请只回复好的。")
    question = "我现在最喜欢的宋代词人是谁？请只回答姓名。"
    assert "李清照" in ask(alice, question)
    ask(alice, "这几个月我读了不少稼轩词，口味变了。我现在最喜欢的宋代词人是辛弃疾。")
    hits = memory.recall(user, question)
    earlier = next(m for m in hits if "李清照" in m.memory and "辛弃疾" not in m.memory)
    newer = next(m for m in hits if "辛弃疾" in m.memory)
    assert newer.metadata.source == "conversation" and newer.updated_at > earlier.updated_at
    answer = ask(alice, question)
    assert "辛弃疾" in answer and "李清照" not in answer and "姜夔" not in answer


def test_partial_commit_recovery(private_readers, monkeypatch):
    """在真实 SDK 写入后抛错，模拟尚未发布时服务中断。"""
    _, _, user, _, _, _ = private_readers
    cid = uuid4()
    private_data.begin_turn(user, cid, "p", 1, "我最喜欢的宋代词人是柳永。")
    private_data.finish_turn(user, cid, 1, "好的。")
    sdk = memory._memory()
    original = sdk.add

    def crash(*args, **kwargs):
        original(*args, **kwargs)
        raise TimeoutError("after write")

    monkeypatch.setattr(sdk, "add", crash)
    with pytest.raises(TimeoutError):
        memory.remember_turn(user, cid, 1)
    assert not memory.list_private_memories(user)
    assert not memory.recall(user, "我最喜欢谁")
    monkeypatch.setattr(sdk, "add", original)
    with private_data._db() as conn:
        conn.execute("UPDATE app_messages SET memory_due=now() WHERE conversation_id=%s AND role='assistant'", (cid,))
        row = conn.execute("SELECT created_at FROM app_messages WHERE conversation_id=%s AND role='user'", (cid,)).fetchone()
        assert row
        created = row["created_at"]
    assert len(memory.remember_turn(user, cid, 1)) == 1
    assert not memory.remember_turn(user, cid, 1)
    (item,) = memory.storage.records(user)
    assert item.updated_at == created
