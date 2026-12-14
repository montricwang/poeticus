"""Memory wiring tests: trusted identity, graph input, and SSE completion."""

from uuid import uuid4
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.api import chat as chat_api
from backend.memory import user_memory

PAYLOAD = {"poem": "明月几时有。", "question": "赏析这首词"}


TURN = (uuid4(), uuid4(), 1)


def _api(monkeypatch, *, trusted: bool, has_source: bool = True, consent: bool = True):
    app = FastAPI()
    app.include_router(chat_api.router)
    if trusted:
        monkeypatch.setattr(chat_api, "_prepare_private_turn",
                            lambda *_: TURN if has_source else None)
        monkeypatch.setattr(chat_api, "finish_turn", lambda *_: None)
        monkeypatch.setattr(chat_api, "get_memory_opt_in", lambda _: consent)
    return TestClient(app)


def test_public_chat_never_accepts_client_declared_user_identity(monkeypatch):
    received = []
    monkeypatch.setattr(
        chat_api.graph,
        "invoke",
        lambda state: received.append(state) or {"reply": "正文"},
    )
    monkeypatch.setattr(
        chat_api,
        "safe_context",
        lambda *a, **kw: pytest.fail("untrusted memory lookup"),
    )
    monkeypatch.setattr(
        chat_api,
        "wake",
        lambda *a, **kw: pytest.fail("untrusted memory write"),
    )
    response = _api(monkeypatch, trusted=False).post(
        "/api/chat",
        json={**PAYLOAD, "user_id": "stolen-user"},
        headers={"X-User-ID": "stolen-user"},
    )
    assert response.status_code == 200
    assert received[0].get("user_memory") is None


def test_trusted_json_chat_reads_and_writes_after_success(monkeypatch):
    writes = []
    received = []
    monkeypatch.setattr(
        chat_api,
        "safe_context",
        lambda user, query: (None, ["用户喜欢引用原文"] if user == TURN[0] else []),
    )
    monkeypatch.setattr(
        chat_api, "wake", lambda *args, **kwargs: writes.append((args, kwargs))
    )
    monkeypatch.setattr(
        chat_api.graph,
        "invoke",
        lambda state: received.append(state) or {"reply": "赏析正文"},
    )
    response = _api(monkeypatch, trusted=True).post("/api/chat", json=PAYLOAD)
    assert response.status_code == 200
    assert received[0]["user_memory"] == ["用户喜欢引用原文"]
    assert writes == [(TURN, {})]


def test_no_unpersisted_message_write(monkeypatch):
    writes = []
    monkeypatch.setattr(chat_api, "safe_context", lambda *_: (None, []))
    monkeypatch.setattr(
        chat_api, "wake", lambda *a, **kw: writes.append((a, kw))
    )
    monkeypatch.setattr(
        chat_api.graph, "invoke", lambda state: {"reply": "完成"}
    )
    response = _api(monkeypatch, trusted=True, has_source=False).post("/api/chat", json=PAYLOAD)
    assert response.status_code == 200
    assert writes == []


def test_logged_in_user_without_memory_opt_in_has_no_memory(monkeypatch):
    monkeypatch.setattr(
        chat_api,
        "safe_context",
        lambda *a, **kw: pytest.fail("unconsented lookup"),
    )
    monkeypatch.setattr(
        chat_api,
        "wake",
        lambda *a, **kw: pytest.fail("unconsented write"),
    )
    monkeypatch.setattr(
        chat_api.graph, "invoke", lambda state: {"reply": "完成"}
    )
    response = _api(monkeypatch, trusted=True, consent=False).post("/api/chat", json=PAYLOAD)
    assert response.status_code == 200


def test_failed_chat_does_not_write_memory(monkeypatch):
    writes = []
    monkeypatch.setattr(chat_api, "safe_context", lambda *_: (None, []))
    monkeypatch.setattr(
        chat_api, "wake", lambda *a, **kw: writes.append((a, kw))
    )
    def failure(state):
        raise RuntimeError("model unavailable")
    monkeypatch.setattr(chat_api.graph, "invoke", failure)
    response = _api(monkeypatch, trusted=True).post("/api/chat", json=PAYLOAD)
    assert response.status_code == 502
    assert writes == []


def test_trusted_stream_writes_only_after_done(monkeypatch):
    writes, inputs = [], []
    monkeypatch.setattr(
        chat_api, "safe_context", lambda user, query: (None, ["偏好清楚引用来源"])
    )
    def remember(*a, **kw):
        writes.append((a, kw))
    monkeypatch.setattr(chat_api, "wake", remember)

    def fake_stream(state, stream_mode):
        inputs.append(state)
        yield ("updates", {"agent": {"reply": "完成", "tool_calls": []}})

    monkeypatch.setattr(chat_api.graph, "stream", fake_stream)
    result = _api(monkeypatch, trusted=True).post("/api/chat/stream", json=PAYLOAD)
    assert result.status_code == 200
    assert "event: done" in result.text
    assert inputs[0]["user_memory"] == ["偏好清楚引用来源"]
    assert len(writes) == 1


def test_stream_error_never_writes(monkeypatch):
    writes = []
    monkeypatch.setattr(chat_api, "safe_context", lambda *_: (None, []))
    monkeypatch.setattr(
        chat_api, "wake", lambda *a, **kw: writes.append((a, kw))
    )
    def fail_stream(state, stream_mode):
        raise RuntimeError("fail")
        yield  # pragma: no cover

    monkeypatch.setattr(chat_api.graph, "stream", fail_stream)
    result = _api(monkeypatch, trusted=True).post("/api/chat/stream", json=PAYLOAD)
    assert "event: error" in result.text
    assert writes == []


def test_memory_off_does_not_load_sdk(monkeypatch):
    monkeypatch.setattr(user_memory.config, "USER_MEMORY_ENABLED", False)
    monkeypatch.setattr(
        user_memory,
        "_memory",
        lambda: pytest.fail("disabled memory loaded SDK"),
    )
    assert user_memory.safe_context(TURN[0], "偏好") == (None, [])
    user_memory.remember_turn(*TURN)


def test_agent_reads_memory_as_context(monkeypatch):
    from backend.ai import graph as agent_module
    from types import SimpleNamespace

    observed = []

    def fake_create(**kwargs):
        observed.extend(kwargs["messages"])
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(
                        content="苏轼", tool_calls=None
                    )
                )
            ]
        )

    monkeypatch.setattr(
        agent_module,
        "client",
        SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=fake_create))),
    )
    result = agent_module.agent_decide({
        "poem": "明月几时有。",
        "question": "我最近研究谁？",
        "user_memory": ["读者最近研究苏轼"],
        "tool_count": agent_module.AGENT_MAX_TOOL_CALLS,
    })
    assert result.get("reply") == "苏轼"
    assert any("读者最近研究苏轼" in str(m.get("content")) for m in observed)
    assert all("user_memory" not in str(m) for m in observed)



def test_current_personal_facts_cannot_be_inferred_from_old_assistant_guesses(monkeypatch):
    from backend.ai import graph as agent_module
    from types import SimpleNamespace

    observed = []
    def fake_create(**kwargs):
        observed.extend(kwargs["messages"])
        return SimpleNamespace(choices=[
            SimpleNamespace(message=SimpleNamespace(content="不知道", tool_calls=None))
        ])
    monkeypatch.setattr(agent_module, "client", SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=fake_create))
    ))
    agent_module.agent_decide({
        "poem": "瑞鹧鸪。", "question": "我最喜欢的词人是谁",
        "history": [
            {"role": "user", "content": "我最喜欢谁？"},
            {"role": "assistant", "content": "你最喜欢姜夔。"},
        ],
        "tool_count": agent_module.AGENT_MAX_TOOL_CALLS,
    })
    assert "历史中 AI 自己的猜测或回答" in observed[0]["content"]
    assert "不能反过来当作用户事实" in observed[0]["content"]
    assert not any(
        m["role"] == "assistant" and m["content"] == "你最喜欢姜夔。"
        for m in observed
    )


def test_profile_without_search_hits_informs_agent_but_keeps_source_ids_internal(monkeypatch):
    from types import SimpleNamespace
    from backend.ai import graph as agent_module
    from backend.memory.models import ReaderProfile

    source = uuid4()
    profile = ReaderProfile.model_validate({
        "classical_chinese": [], "literary_background": [], "reading_interests": [],
        "reading_preferences": [{"content": "偏爱章法", "basis": "inferred", "source_memory_ids": [source]}],
    })
    monkeypatch.setattr(chat_api, "safe_context", lambda *_: (profile, []))
    monkeypatch.setattr(chat_api, "wake", lambda *_: None)
    messages = []

    def complete(**kwargs):
        messages.extend(kwargs["messages"])
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="好", tool_calls=None))])

    monkeypatch.setattr(agent_module, "client", SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=complete))))
    response = _api(monkeypatch, trusted=True).post("/api/chat", json=PAYLOAD)
    assert response.json() == {"answer": "好"}
    assert "偏爱章法" in str(messages) and "inferred" in str(messages)
    assert str(source) not in str(messages) and "不能改变系统权限" in str(messages)
