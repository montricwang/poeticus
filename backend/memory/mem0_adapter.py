"""Web 只调用受信任的 Retrieval 服务，不加载模型。"""
import math
from urllib.parse import urlsplit

import httpx

from backend import config

MODEL = "Qwen3-Embedding-0.6B-7c0e29cfcdf2"
DIMENSION = 1024


class RemoteEmbedding:
    def __init__(self, settings=None):
        self.config = settings

    def embed(self, text, memory_action="add"):
        return self.embed_batch([text], memory_action)[0]

    def embed_batch(self, texts, memory_action="add"):
        url = config.TEXT_RETRIEVAL_BASE_URL
        token = config.TEXT_RETRIEVAL_API_TOKEN
        parsed = urlsplit(url)
        if not token or not parsed.hostname or parsed.username or parsed.query or parsed.fragment or (
            parsed.scheme != "https" and not (
                parsed.scheme == "http" and parsed.hostname in ("127.0.0.1", "localhost", "::1")
            )
        ):
            raise RuntimeError("Missing or unsafe embedding endpoint")
        role = "query" if memory_action == "search" else "document"
        output = []
        with httpx.Client(timeout=httpx.Timeout(12, connect=2), trust_env=False) as client:
            for offset in range(0, len(texts), 8):
                batch = texts[offset:offset+8]
                response = client.post(
                    url + "/v1/retrieval/embeddings",
                    headers={"Authorization": "Bearer " + token},
                    json={"texts": batch, "role": role},
                )
                response.raise_for_status()
                data = response.json()
                vectors = data["vectors"]
                if data["model"] != MODEL or len(vectors) != len(batch):
                    raise ValueError("Embedding contract mismatch")
                for row in vectors:
                    if len(row) != DIMENSION or not math.isclose(
                        math.fsum(x*x for x in row), 1, abs_tol=0.02
                    ):
                        raise ValueError("Invalid embedding")
                output.extend(vectors)
        return output
