"""验证删除、旧记录兼容和有效画像的边界，不依赖模型及用户存储。"""

import json
from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import ValidationError

from backend.memory import inference, storage, user_memory as service
from backend.memory.models import MemoryItem, ReaderProfile
from backend.users import private_data as db


def item(user, *, corrected=False):
    now = datetime.now(timezone.utc)
    return dict(
        id=str(uuid4()),
        user_id=str(user),
        created_at=now,
        updated_at=now,
        memory="喜欢李清照" if corrected else "喜欢姜夔",
        metadata=dict(
            source="user_correction" if corrected else "conversation",
            conversation_id=None if corrected else str(uuid4()),
            original_conversation_id=str(uuid4()) if corrected else None,
            trigger_message_ids=[str(uuid4()), str(uuid4())],
            poem_id="p",
        ),
    )


def profile(source):
    return ReaderProfile.model_validate(
        dict(
            classical_chinese=[],
            literary_background=[],
            reading_preferences=[],
            reading_interests=[dict(content="喜欢姜夔", basis="stated", source_memory_ids=[source])],
        )
    )


@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.setattr(service.config, "USER_MEMORY_ENABLED", True)
    monkeypatch.setattr(service, "_state", lambda _: {"memory_revision": 1})
    return uuid4()


def test_legacy_record_readable_without_special_ranking(enabled):
    record = MemoryItem.model_validate(item(enabled, corrected=True))
    assert "李清照" in record.note()
    assert "original_conversation_id" not in record.public_record()


def test_foreign_hit_is_rejected_but_valid_profile_survives_search_failure(enabled, monkeypatch):
    trusted = profile(uuid4())
    monkeypatch.setattr(service, "get_profile", lambda _: trusted)
    monkeypatch.setattr(
        service, "_memory", lambda: SimpleNamespace(search=lambda *a, **k: {"results": [item(uuid4())]})
    )
    assert service.safe_context(enabled, "喜欢谁") == (trusted, [])

    def offline(*args, **kwargs):
        raise TimeoutError("offline")

    monkeypatch.setattr(service, "_memory", lambda: SimpleNamespace(search=offline))
    assert service.safe_context(enabled, "喜欢谁") == (trusted, [])


def test_revocation_observed_by_waiting_worker_and_recall(enabled, monkeypatch):
    from threading import Event, Thread

    allowed = {"yes": True}
    started = Event()
    writes = []
    monkeypatch.setattr(
        db, "claim_memory_turn", lambda *_: writes.append(True) if allowed["yes"] else None
    )
    monkeypatch.setattr(service, "_state", lambda _: {} if allowed["yes"] else None)
    monkeypatch.setattr(service, "_memory", lambda: pytest.fail("SDK must stay unloaded"))

    def pending():
        started.set()
        service.remember_turn(enabled, uuid4(), 1)

    with service.memory_mutation_lock():
        thread = Thread(target=pending)
        thread.start()
        assert started.wait(2)
        allowed["yes"] = False
    thread.join(timeout=2)
    assert not thread.is_alive() and writes == []
    assert service.recall(enabled, "喜欢谁") == []


def test_invalid_schema_capacity_or_unowned_sources_never_publish(enabled, monkeypatch):
    raw = profile(uuid4()).model_dump()
    with pytest.raises(ValidationError):
        ReaderProfile.model_validate({k: v for k, v in raw.items() if k != "classical_chinese"})
    for changes in [{"basis": "guess"}, {"source_memory_ids": []}, {"content": "  "}, {"extra": "bad"}]:
        with pytest.raises(ValidationError):
            ReaderProfile.model_validate(
                {**raw, "reading_interests": [{**raw["reading_interests"][0], **changes}]}
            )
    with pytest.raises(ValidationError):
        ReaderProfile.model_validate({**raw, "reading_interests": raw["reading_interests"] * 6})
    record = item(enabled)
    identifier = MemoryItem.model_validate(record).id
    monkeypatch.setattr(service, "_state", lambda _: {"memory_revision": 10})
    monkeypatch.setattr(storage, "owned_ids", lambda _: {identifier})
    monkeypatch.setattr(
        service, "_memory", lambda: SimpleNamespace(get_all=lambda **kw: {"results": [record]})
    )
    monkeypatch.setattr(inference, "summarize", lambda _: profile(uuid4()))
    with pytest.raises(ValueError, match="Unknown profile source"):
        service.refresh_profile(enabled)
    monkeypatch.setattr(
        service, "_memory", lambda: SimpleNamespace(get_all=lambda **kw: {"results": []})
    )
    with pytest.raises(RuntimeError, match="Incomplete"):
        service.refresh_profile(enabled)
    monkeypatch.setattr(storage, "owned_ids", lambda _: {uuid4() for _ in range(201)})
    with pytest.raises(ValueError, match="limit"):
        service.refresh_profile(enabled)


def test_budget_stops_before_provider(enabled, monkeypatch):
    monkeypatch.setattr(inference, "complete", lambda *_: pytest.fail("over budget"))
    entries = [MemoryItem.model_validate({**item(enabled), "memory": "词" * 600}) for _ in range(60)]
    with pytest.raises(ValueError, match="budget"):
        inference.summarize(entries)


def test_reader_evidence_is_required_before_sdk_can_store(monkeypatch):
    model = inference.ReaderExtractor()
    prompt = [{"role": "system", "content": "test"}]
    token = inference.reader_text.set("我最喜欢谁？")
    try:
        for role, quote in [("assistant", "我最喜欢谁"), ("user", "姜夔")]:
            raw = json.dumps(
                {"memory": [{"text": "喜欢姜夔", "attributed_to": role, "evidence": quote}]}
            )
            monkeypatch.setattr(inference, "complete", lambda *_: raw)
            assert json.loads(model.generate_response(prompt)) == {"memory": []}
        monkeypatch.setattr(inference, "complete", lambda *_: "{}")
        with pytest.raises(ValueError):
            model.generate_response(prompt)
    finally:
        inference.reader_text.reset(token)


@pytest.mark.parametrize("question", ["我最喜欢的词人是谁", "我喜欢姜夔吗？", "你是不是记得我喜欢谁"])
def test_question_cannot_confirm_a_guess_even_if_model_cites_it(question, monkeypatch):
    raw = json.dumps({"memory": [{"text": "喜欢姜夔", "attributed_to": "user", "evidence": question}]})
    monkeypatch.setattr(inference, "complete", lambda *_: raw)
    token = inference.reader_text.set(question)
    try:
        result = inference.ReaderExtractor().generate_response([{"content": "test"}])
        assert not json.loads(result)["memory"]
    finally:
        inference.reader_text.reset(token)


def test_mixed_question_retains_evidence_and_discards_assistant_guess(monkeypatch):
    raw = json.dumps(
        {
            "memory": [
                {"text": "喜欢章法分析", "attributed_to": "user", "evidence": "我喜欢章法分析"},
                {"text": "喜欢姜夔", "attributed_to": "user", "evidence": "姜夔"},
            ]
        }
    )
    monkeypatch.setattr(inference, "complete", lambda *_: raw)
    token = inference.reader_text.set("我喜欢章法分析，你还记得我最喜欢谁吗？")
    try:
        result = inference.ReaderExtractor().generate_response([{"content": "test"}])
        assert json.loads(result)["memory"] == [{"text": "喜欢章法分析", "attributed_to": "user"}]
    finally:
        inference.reader_text.reset(token)
