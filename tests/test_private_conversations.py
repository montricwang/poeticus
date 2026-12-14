"""Verify private Conversation/Message ownership against PostgreSQL transactions.

Tests use synthetic users within a transaction that is rolled back after each
test, so they never persist real users or need external Clerk credentials.
"""

import os
from contextlib import contextmanager
from uuid import uuid4

import psycopg
import pytest
from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from psycopg.rows import DictRow, dict_row

from backend.api import auth as auth_api
from backend.api import chat as chat_api
from backend.api import conversations as conversations_api
from backend.auth.clerk import require_clerk_user
from backend.users import private_data

load_dotenv()

PAYLOAD = {
    "poem": "明月几时有",
    "question": "喜欢苏轼的豪放词",
    "context": {"id": "poem-001", "title": "水调歌头"},
    "turn_number": 1,
}


@pytest.fixture
def private_sql(monkeypatch, tmp_path):
    monkeypatch.setattr(auth_api.config, "USER_MEMORY_ENABLED", True)
    monkeypatch.setenv("POETICUS_USER_MEMORY_STORAGE_DIR", str(tmp_path))
    dsn = os.getenv("POETICUS_DATABASE_URL")
    if not dsn:
        pytest.skip("Local private PostgreSQL is not configured")
    conn = psycopg.Connection[DictRow].connect(dsn, row_factory=dict_row, connect_timeout=3)
    a, b = uuid4(), uuid4()
    try:
        for user_id, clerk_id in [(a, "user_integration_alice"), (b, "user_integration_bob")]:
            conn.execute(
                "INSERT INTO app_users (id, clerk_user_id) VALUES (%s, %s)",
                (user_id, clerk_id),
            )

        @contextmanager
        def test_connection():
            yield conn

        monkeypatch.setattr(private_data, "_db", test_connection)
        monkeypatch.setattr(
            chat_api, "get_or_create_user",
            lambda clerk_id: a if clerk_id == "user_integration_alice" else b,
        )
        monkeypatch.setattr(
            conversations_api, "get_or_create_user",
            lambda clerk_id: a if clerk_id == "user_integration_alice" else b,
        )
        monkeypatch.setattr(
            auth_api, "get_or_create_user",
            lambda clerk_id: a if clerk_id == "user_integration_alice" else b,
        )
        app = FastAPI()
        app.include_router(chat_api.router)
        app.include_router(conversations_api.router)
        app.include_router(auth_api.router)

        def fake_trusted_token(request: Request):
            return "user_integration_alice" if request.headers["Authorization"] == "Bearer A" else "user_integration_bob"

        app.dependency_overrides[require_clerk_user] = fake_trusted_token
        monkeypatch.setattr(chat_api, "require_clerk_user", fake_trusted_token)
        yield TestClient(app), a, b, conn
    finally:
        conn.rollback()
        conn.close()


def _chat(client, conversation_id, token="A"):
    return client.post(
        "/api/chat",
        headers={"Authorization": "Bearer " + token},
        json={**PAYLOAD, "conversation_id": str(conversation_id)},
    )


def test_stream_saves_turn_and_other_user_cannot_access(private_sql, monkeypatch):
    client, a, b, conn = private_sql
    monkeypatch.setattr(
        chat_api.graph,
        "stream",
        lambda *args, **kwargs: iter([("updates", {"agent": {"reply": "苏轼词既豪迈又细腻"}})]),
    )
    cid = uuid4()
    response = client.post(
        "/api/chat/stream",
        headers={"Authorization": "Bearer A"},
        json={**PAYLOAD, "conversation_id": str(cid)},
    )
    assert response.status_code == 200
    assert "event: done" in response.text
    own = client.get("/api/conversations/" + str(cid), headers={"Authorization": "Bearer A"})
    assert own.status_code == 200
    assert own.headers["cache-control"] == "no-store"
    assert [msg["role"] for msg in own.json()["messages"]] == ["user", "assistant"]
    assert own.json()["messages"][1]["content"] == "苏轼词既豪迈又细腻"
    assert client.get("/api/conversations/" + str(cid), headers={"Authorization": "Bearer B"}).status_code == 404
    assert client.delete("/api/conversations/" + str(cid), headers={"Authorization": "Bearer B"}).status_code == 404
    assert _chat(client, cid, "B").status_code == 404
    assert client.get("/api/conversations", headers={"Authorization": "Bearer B"}).json()["conversations"] == []
    assert conn.execute("SELECT count(*) FROM app_messages WHERE conversation_id=%s", (cid,)).fetchone()["count"] == 2
    assert client.delete("/api/conversations/" + str(cid), headers={"Authorization": "Bearer A"}).status_code == 204
    assert client.get("/api/conversations/" + str(cid), headers={"Authorization": "Bearer A"}).status_code == 404


def test_json_chat_does_not_enable_memory_without_opt_in(private_sql, monkeypatch):
    client, a, b, conn = private_sql
    seen = []
    monkeypatch.setattr(chat_api.graph, "invoke", lambda state: seen.append(state) or {"reply": "答复"})
    monkeypatch.setattr(chat_api, "safe_context", lambda *args: pytest.fail("No consent to recall"))
    monkeypatch.setattr(chat_api, "wake", lambda *args, **kwargs: pytest.fail("No consent to save"))
    cid = uuid4()
    assert _chat(client, cid).status_code == 200
    assert seen[0].get("user_memory") is None
    listing = client.get("/api/conversations", headers={"Authorization": "Bearer A"})
    assert listing.status_code == 200
    assert listing.headers["cache-control"] == "no-store"


def test_opted_in_user_is_scoped_to_own_memory(private_sql, monkeypatch):
    client, a, b, conn = private_sql
    private_data.set_memory_opt_in(a, True)
    saved = []
    monkeypatch.setattr(chat_api, "safe_context", lambda user, question: (None, ["喜欢引用原文"] if user == a else []))
    monkeypatch.setattr(chat_api, "wake", lambda *args, **kwargs: saved.append((args, kwargs)))
    seen = []
    monkeypatch.setattr(chat_api.graph, "invoke", lambda state: seen.append(state) or {"reply": "答复"})
    cid = uuid4()
    first = _chat(client, cid, "A")
    assert first.status_code == 200
    assert seen[-1].get("user_memory") == ["喜欢引用原文"]
    assert saved == [((a, cid, 1), {})]
    second = _chat(client, uuid4(), "B")
    assert second.status_code == 200
    assert seen[-1].get("user_memory") is None
    assert len(saved) == 1


def test_unsigned_client_id_does_not_create_private_records(private_sql, monkeypatch):
    client, a, b, conn = private_sql
    monkeypatch.setattr(chat_api.graph, "invoke", lambda state: {"reply": "公共回答"})
    cid = uuid4()
    response = client.post("/api/chat", json={
        **PAYLOAD, "conversation_id": str(cid), "user_id": str(a)
    }, headers={"X-User-ID": str(a)})
    assert response.status_code == 200
    assert conn.execute(
        "SELECT count(*) FROM app_conversations WHERE id=%s", (cid,)
    ).fetchone()["count"] == 0


def test_turn_change_requires_new_discussion(private_sql, monkeypatch):
    client, a, b, conn = private_sql
    monkeypatch.setattr(chat_api.graph, "invoke", lambda state: {"reply": "答复"})
    cid = uuid4()
    assert _chat(client, cid).status_code == 200
    assert _chat(client, cid).status_code == 200
    changed = client.post(
        "/api/chat",
        headers={"Authorization": "Bearer A"},
        json={**PAYLOAD, "question": "改写的问题", "conversation_id": str(cid)},
    )
    assert changed.status_code == 409

def test_memory_consent_isolated_in_database(private_sql):
    client, alice, bob, conn = private_sql
    assert client.put(
        "/api/auth/memory-preference",
        headers={"Authorization": "Bearer A"},
        json={"enabled": "yes"},
    ).status_code == 422
    assert not private_data.get_memory_opt_in(alice)
    a = client.put(
        "/api/auth/memory-preference",
        headers={"Authorization": "Bearer A"},
        json={"enabled": True, "user_id": str(bob)},
    )
    assert a.status_code == 200
    assert a.json()["memory_opt_in"] is True
    assert private_data.get_memory_opt_in(alice) is True
    assert private_data.get_memory_opt_in(bob) is False
    invalid = client.put(
        "/api/auth/memory-preference",
        headers={"Authorization": "Bearer B"},
        json={"enabled": "not a bool"},
    )
    assert invalid.status_code == 422

def test_foreign_delete_does_not_even_scan_memory(private_sql, monkeypatch):
    client, alice, bob, conn = private_sql
    monkeypatch.setattr(chat_api.graph, "invoke", lambda state: {"reply": "答复"})
    cid = uuid4()
    assert _chat(client, cid, "A").status_code == 200
    from backend.memory import user_memory
    monkeypatch.setattr(
        user_memory, "remove_conversation_memories",
        lambda *args: pytest.fail("Memory scanned before ownership verification"),
    )
    assert client.delete(
        "/api/conversations/" + str(cid), headers={"Authorization": "Bearer B"},
    ).status_code == 404


def test_memory_cutoff_blocks_queued_old_messages(private_sql, monkeypatch):
    """Database consent + source record + cutoff are checked at extraction time."""
    _, alice, bob, _ = private_sql
    cid = uuid4()
    def begin(n):
        private_data.begin_turn(alice, cid, "poem-001", n, "我喜欢苏轼")
        private_data.finish_turn(alice, cid, n, "明白了")

    begin(1)
    private_data.set_memory_opt_in(alice, True)
    assert not private_data.claim_memory_turn(alice, cid, 1)
    begin(2)
    assert not private_data.claim_memory_turn(bob, cid, 2)
    assert private_data.claim_memory_turn(alice, cid, 2)
    assert not private_data.claim_memory_turn(alice, cid, 2)
    begin(3)
    private_data.advance_memory(alice, pending="clear")
    with private_data._db() as conn:
        private_data.finish_maintenance(conn, alice)
    assert not private_data.claim_memory_turn(alice, cid, 3)
    begin(4)
    private_data.set_memory_opt_in(alice, False)
    assert not private_data.claim_memory_turn(alice, cid, 4)


def test_clear_memories_revokes_consent_and_prevents_future_old_writes(private_sql):
    client, alice, _, _ = private_sql
    private_data.set_memory_opt_in(alice, True)
    cid = uuid4()
    private_data.begin_turn(alice, cid, "poem-001", 1, "我喜欢苏轼")
    private_data.finish_turn(alice, cid, 1, "好的")
    response = client.delete("/api/memories", headers={"Authorization": "Bearer A"})
    assert response.status_code == 200
    assert response.json() == {"deleted": 0, "memory_opt_in": False}
    assert private_data.get_memory_opt_in(alice) is False
    private_data.set_memory_opt_in(alice, True)
    assert not private_data.claim_memory_turn(alice, cid, 1)


@pytest.fixture
def stores(private_sql, monkeypatch):
    """用临时表隔离 SDK 的载荷，真实执行 PostgreSQL JSONB 与 SQLite 清除语句。"""
    import sqlite3
    from datetime import datetime, timezone
    from types import SimpleNamespace

    from psycopg.types.json import Jsonb
    from backend.memory import storage, user_memory as memory

    client, a, b, conn = private_sql
    monkeypatch.setattr(memory.config, "USER_MEMORY_ENABLED", True)
    conn.execute("CREATE TEMP TABLE poeticus_private_user_memory (id uuid PRIMARY KEY, payload jsonb)")
    conn.execute("CREATE TEMP TABLE poeticus_private_user_memory_entities (id uuid PRIMARY KEY, payload jsonb)")
    sqlite = sqlite3.connect(storage.history_path())
    sqlite.execute("CREATE TABLE history(memory_id TEXT)")
    sqlite.execute("CREATE TABLE messages(session_scope TEXT)")
    first, second = uuid4(), uuid4()
    ids = [uuid4() for _ in range(4)]
    for owner in (a, b):
        private_data.set_memory_opt_in(owner, True)
    for i, (owner, cid) in enumerate(((a, first), (a, first), (a, second), (b, uuid4()))):
        q = private_data.begin_turn(owner, cid, "poem", i+1, "我喜欢姜夔")
        private_data.finish_turn(owner, cid, i+1, "明白")
        ans = private_data.read_conversation(owner, cid)["messages"][-1]["id"]
        now = datetime.now(timezone.utc).isoformat()
        data = dict(user_id=str(owner), run_id=str(cid), source="conversation",
                    conversation_id=str(cid), trigger_message_ids=[str(q), str(ans)], poem_id="poem",
                    data="我喜欢姜夔", created_at=now, updated_at=now)
        conn.execute("INSERT INTO poeticus_private_user_memory VALUES (%s,%s)", (ids[i], Jsonb(data)))
        sqlite.execute("INSERT INTO history VALUES (?)", (str(ids[i]),))
        sqlite.execute("INSERT INTO messages VALUES (?)", (f"run_id={cid}&user_id={owner}",))
    for owner, linked in [(a, ids[:2]), (a, ids[1:2]), (b, ids[3:])]:
        conn.execute("INSERT INTO poeticus_private_user_memory_entities VALUES (%s,%s)",
                     (uuid4(), Jsonb(dict(user_id=str(owner), linked_memory_ids=list(map(str, linked))))))
    sqlite.commit()

    def update(key, text, metadata):
        conn.execute("UPDATE poeticus_private_user_memory SET payload=payload || %s WHERE id=%s",
                     (Jsonb({**metadata, "data": text}), key))

    def get_all(filters, top_k):
        return {"results": [i.model_dump() for i in storage.records(filters["user_id"])][:top_k]}

    fake = SimpleNamespace(update=update, entity_store=True, get_all=get_all)
    monkeypatch.setattr(memory, "_memory", lambda: fake)
    try:
        yield client, a, b, conn, sqlite, ids, first
    finally:
        sqlite.close()


def test_management_and_source_deletion_are_owner_scoped(stores):
    from backend.memory import storage
    client, a, b, conn, sqlite, ids, first = stores
    path = f"/api/memories/{ids[0]}"
    mine, other = {"Authorization": "Bearer A"}, {"Authorization": "Bearer B"}
    assert client.patch(path, headers=mine).status_code == 405
    assert client.delete(path, headers=other).status_code == 404
    assert storage.records(a)[-1].memory == "我喜欢姜夔"
    assert conn.execute("SELECT memory_revision FROM app_users WHERE id=%s", (b,)).fetchone()["memory_revision"] == 1
    assert client.delete(path, headers=mine).status_code == 204
    assert client.get(f"/api/conversations/{first}", headers=mine).status_code == 200
    assert client.delete(f"/api/conversations/{first}", headers=mine).status_code == 204
    assert storage.owned_ids(a) == {ids[2]}
    assert sqlite.execute("SELECT count(*) FROM messages").fetchone() == (2,)
    assert {r[0] for r in sqlite.execute("SELECT memory_id FROM history")} == set(map(str, ids[2:]))
    links = conn.execute("SELECT payload FROM poeticus_private_user_memory_entities WHERE payload->>'user_id'=%s",
                         (str(a),)).fetchall()
    assert [r["payload"]["linked_memory_ids"] for r in links] == []
    assert client.delete(path, headers=mine).status_code == 404
    assert storage.owned_ids(a) == {ids[2]}
    assert client.delete("/api/memories", headers=mine).json()["deleted"] == 1
    assert not storage.owned_ids(a) and storage.owned_ids(b) == {ids[3]}
    assert sqlite.execute("SELECT memory_id FROM history").fetchall() == [(str(ids[3]),)]
    assert sqlite.execute("SELECT session_scope FROM messages").fetchone()[0].endswith(str(b))
    assert len(client.get("/api/memories", headers=other).json()["memories"]) == 1


def test_profile_version_change_schema_failure_and_delayed_publish(stores, monkeypatch):
    from backend.memory import inference, user_memory as memory
    from backend.memory.models import ReaderProfile
    _, a, b, conn, _, ids, _ = stores
    old = ReaderProfile.model_validate(dict(
        classical_chinese=[], literary_background=[], reading_preferences=[],
        reading_interests=[dict(content="喜欢姜夔", basis="stated", source_memory_ids=[ids[0]])]))
    monkeypatch.setattr(inference, "summarize", lambda _: old)
    assert memory.refresh_profile(a) == memory.get_profile(a) == old
    assert memory.get_profile(b) is None
    private_data.advance_memory(a)
    assert memory.get_profile(a) == old
    monkeypatch.setattr(memory, "SCHEMA_VERSION", 2)
    assert memory.get_profile(a) is None
    assert memory.refresh_profile(a) == old

    def stale(_):
        private_data.advance_memory(a, pending="clear")
        private_data.finish_maintenance(conn, a)
        return old

    monkeypatch.setattr(inference, "summarize", stale)
    with pytest.raises(RuntimeError, match="Stale profile revision"):
        memory.refresh_profile(a)
    assert memory.get_profile(a) is None

    def revoked(_):
        private_data.set_memory_opt_in(a, False)
        private_data.set_memory_opt_in(a, True)
        return old

    monkeypatch.setattr(inference, "summarize", revoked)
    with pytest.raises(RuntimeError, match="Stale profile revision"):
        memory.refresh_profile(a)
    assert conn.execute("SELECT reader_profile FROM app_users WHERE id=%s", (a,)).fetchone()["reader_profile"] is None


def test_sqlite_cleanup_failure_keeps_source_and_blocks_republication(stores, monkeypatch):
    from backend.memory import storage, user_memory as memory
    client, a, _, _, _, ids, first = stores
    original = storage.clear_history

    def fail(*args):
        raise OSError("Unavailable")

    monkeypatch.setattr(storage, "clear_history", fail)
    url = f"/api/conversations/{first}"
    mine = {"Authorization": "Bearer A"}
    assert client.delete(url, headers=mine).status_code == 503
    assert client.get(url, headers=mine).status_code == 200
    assert ids[0] in storage.owned_ids(a)
    with pytest.raises(PermissionError):
        memory.refresh_profile(a)
    assert memory.safe_context(a, "喜欢谁") == (None, [])
    monkeypatch.setattr(storage, "clear_history", original)
    assert client.delete(url, headers=mine).status_code == 204
    assert client.get(url, headers=mine).status_code == 404
    assert storage.owned_ids(a) == {ids[2]}


@pytest.mark.parametrize("stream", [True, False])
def test_only_saved_complete_exchange_can_trigger_memory(private_sql, stream, monkeypatch):
    client, alice, _, _ = private_sql
    private_data.set_memory_opt_in(alice, True)
    cid = uuid4()
    monkeypatch.setattr(chat_api, "safe_context", lambda *_: (None, []))
    monkeypatch.setattr(chat_api.graph, "invoke", lambda *_: {"reply": "已保存"})
    monkeypatch.setattr(chat_api.graph, "stream", lambda *a, **k: iter([("updates", {"agent": {"reply": "已保存"}})]))
    saved = []
    monkeypatch.setattr(chat_api, "wake", lambda *args: saved.append(private_data.claim_memory_turn(*args)))
    url = "/api/chat/stream" if stream else "/api/chat"

    def send(number):
        return client.post(url, headers={"Authorization": "Bearer A"},
                           json={**PAYLOAD, "conversation_id": str(cid), "turn_number": number})

    assert send(1).status_code == 200
    assert saved[0]["question"] == PAYLOAD["question"] and saved[0]["answer"] == "已保存"

    def broken(*args):
        raise RuntimeError("failed write")

    monkeypatch.setattr(chat_api, "finish_turn", broken)
    response = send(2)
    assert ("event: error" in response.text and "event: done" not in response.text) if stream else response.status_code == 502
    assert len(saved) == 1
    assert not private_data.claim_memory_turn(alice, cid, 2)


def test_queue_recovery_order_isolation_and_cancellation(private_sql, monkeypatch):
    from backend.memory import jobs, user_memory as memory
    client, a, b, conn = private_sql
    monkeypatch.setattr(chat_api.graph, "invoke", lambda _: {"reply": "共读完成"})
    monkeypatch.setattr(memory, "safe_context", lambda _: (None, []))
    monkeypatch.setattr(chat_api, "safe_context", lambda *_: (None, []))
    for user in (a, b):
        private_data.set_memory_opt_in(user, True)
    first, second, other = uuid4(), uuid4(), uuid4()
    for cid in [first, second, first]:
        assert _chat(client, cid).status_code == 200
    assert _chat(client, other, "B").status_code == 200

    def state(cid):
        return conn.execute("SELECT memory_status,memory_attempts FROM app_messages WHERE conversation_id=%s AND role='assistant'",(cid,)).fetchone()

    def due(cid):
        conn.execute("UPDATE app_messages SET memory_due=now() WHERE conversation_id=%s AND role='assistant'", (cid,))

    calls = []
    def offline(user, cid, turn):
        calls.append(cid)
        raise TimeoutError("offline")

    monkeypatch.setattr(memory, "_extract", offline)
    with pytest.raises(TimeoutError):
        jobs.process_one()
    assert state(first) == {"memory_status":"pending","memory_attempts":1}
    assert state(second)["memory_attempts"] == 0
    # A 退避期间 B 仍可执行。模拟在 B 领取后崩溃，租约到期后接管。
    assert private_data.claim_memory_turn(b, other, 1)
    assert state(other)["memory_status"] == "running"
    assert not jobs.process_one()
    def online(user, cid, turn):
        calls.append(cid)
        return []
    monkeypatch.setattr(memory, "_extract", online)
    due(other)
    assert jobs.process_one()
    assert calls == [first,other]
    assert state(other)["memory_status"] == "done"
    refreshed = []
    monkeypatch.setattr(memory, "refresh_profile", refreshed.append)
    assert jobs.process_one()
    due(first)
    for _ in range(3):
        assert jobs.process_one()
    assert calls == [first, other, first, second]
    assert refreshed == [b,a]
    assert not jobs.process_one()
    assert _chat(client,first).status_code == 200
    assert state(first)["memory_status"] == "done"
    for action in ("source","revoke","clear"):
        cid=uuid4()
        assert _chat(client,cid).status_code == 200
        if action == "source":
            assert client.delete("/api/conversations/"+str(cid),headers={"Authorization":"Bearer A"}).status_code==204
            assert state(cid) is None
        else:
            if action=="clear":
                memory.delete_all_private_memories(a)
            else:
                private_data.set_memory_opt_in(a,False)
            assert state(cid)["memory_status"]=="cancelled"
            private_data.set_memory_opt_in(a,True)
            assert not private_data.claim_memory_turn(a,cid,1)


def test_delete_barrier_cancels_old_pending_and_inflight_only_for_owner(stores):
    client, a, b, conn, _, ids, first = stores
    from backend.memory import storage
    conn.execute("""UPDATE poeticus_private_user_memory
        SET payload=payload || '{"unpublished":true}'::jsonb WHERE id=%s""", (ids[2],))
    late = uuid4()
    private_data.begin_turn(a, late, "p", 1, "旧提问")
    assert client.delete(f"/api/memories/{ids[0]}", headers={"Authorization":"Bearer A"}).status_code == 204
    assert storage.owned_ids(a) == {ids[1]}
    assert not storage.records(a, memory_id=ids[2])
    assert not private_data.claim_memory_turn(a, first, 2)
    private_data.finish_turn(a, late, 1, "晚到的回答")
    assert not private_data.claim_memory_turn(a, late, 1)
    private_data.begin_turn(a, late, "p", 2, "新提问")
    private_data.finish_turn(a, late, 2, "新回答")
    assert private_data.claim_memory_turn(a, late, 2)
    other = storage.records(b)[0].metadata.conversation_id
    assert other and private_data.claim_memory_turn(b, other, 4)
