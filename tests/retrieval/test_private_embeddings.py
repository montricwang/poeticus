from unittest.mock import Mock
from types import SimpleNamespace

from fastapi.testclient import TestClient

from backend.memory.mem0_adapter import MODEL
from backend.retrieval.poem.server import create_app


def test_private_embedding_boundary():
    calls = []

    def encode(texts, role):
        calls.append((texts, role))
        return [[1.0] + [0.0] * 1023 for _ in texts]

    encoder = SimpleNamespace(encode_private=encode, model_name=MODEL, dimension=1024)
    client = TestClient(
        create_app(Mock(encoder=encoder, startup_profile={}), api_token="secret")
    )
    url = "/v1/retrieval/embeddings"
    payload = {"texts": ["私人正文", "秋思"], "role": "query"}
    headers = {"Authorization": "Bearer secret"}
    assert client.get("/health").json()["embedding"] == MODEL
    assert client.post(url, json=payload).status_code == 401
    for invalid in (
        {"role": "add"},
        {"texts": ["a"] * 9},
        {"texts": [" "]},
        {"extra": 1},
    ):
        response = client.post(url, json=payload | invalid, headers=headers)
        assert response.status_code == 422 and "私人正文" not in response.text
    assert client.post(url, content=b"x" * 65537, headers=headers).status_code == 413
    assert not calls
    for role in ("query", "document"):
        response = client.post(url, json=payload | {"role": role}, headers=headers)
        assert response.headers["cache-control"] == "no-store"
        assert len(response.json()["vectors"]) == 2 and calls[-1] == (
            payload["texts"],
            role,
        )


def test_client_rejects_unsafe_target_and_bad_vectors(monkeypatch):
    import pytest
    from backend.memory import mem0_adapter as adapter

    client = adapter.RemoteEmbedding()
    monkeypatch.setattr(adapter.config, "TEXT_RETRIEVAL_API_TOKEN", "synthetic")
    monkeypatch.setattr(
        adapter.config, "TEXT_RETRIEVAL_BASE_URL", "http://example.invalid"
    )
    with pytest.raises(RuntimeError):
        client.embed("秋思")
    monkeypatch.setattr(
        adapter.config, "TEXT_RETRIEVAL_BASE_URL", "https://example.invalid"
    )
    post = Mock()
    monkeypatch.setattr(adapter.httpx.Client, "post", post)
    for vectors in ([], [[1]], [[0.0] * 1024], [[float("nan")] * 1024]):
        post.return_value.json.return_value = {"model": MODEL, "vectors": vectors}
        with pytest.raises(ValueError):
            client.embed("秋思", "search")
    assert post.call_args.kwargs["json"]["role"] == "query"


def test_real_embedding_roles_and_private_cache():
    import os
    from pathlib import Path
    import pytest

    if not os.getenv("POETICUS_TEST_ENCODER"):
        pytest.skip("Requires local Qwen weights")
    import numpy as np
    from backend.retrieval.poem.serving_channels import QwenQueryEncoder

    encoder = QwenQueryEncoder(
        model_path=Path(os.environ["POETICUS_TEST_ENCODER"]),
        dimension=1024,
        device="cpu",
    )
    client = TestClient(
        create_app(Mock(encoder=encoder, startup_profile={}), api_token="test")
    )
    texts = ["秋思", "我想读稼轩词。"]
    for role in ("query", "document"):
        response = client.post(
            "/v1/retrieval/embeddings",
            json={"texts": texts, "role": role},
            headers={"Authorization": "Bearer test"},
        )
        result = np.asarray(response.json()["vectors"])
        expected = encoder._model.encode(
            texts, prompt_name=role, normalize_embeddings=True
        )
        assert result.shape == (2, 1024)
        np.testing.assert_allclose(result, expected, atol=1e-6)
        np.testing.assert_allclose(np.linalg.norm(result, axis=1), 1, atol=0.01)
    assert not encoder._cache
