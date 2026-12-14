"""为常驻 Retrieval Serving Runtime 提供 FastAPI 接口。"""
from __future__ import annotations

import hmac
import asyncio
from fastapi import Request
from starlette.concurrency import run_in_threadpool
from backend.memory.mem0_adapter import MODEL, DIMENSION
from collections.abc import Mapping
from typing import Annotated, Literal, Protocol

from fastapi.responses import JSONResponse
from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from backend.retrieval.poem.serving import ServingSearchResult


class EmbeddingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Literal["query", "document"]
    texts: list[str] = Field(min_length=1, max_length=8)


class CurrentPoemRequest(BaseModel):
    """服务端用于排除自身命中的当前作品内容和元数据。"""

    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=12_000)
    title: str | None = Field(default=None, max_length=500)
    author: str | None = Field(default=None, max_length=200)
    dynasty: str | None = Field(default=None, max_length=100)


class RetrievalSearchRequest(BaseModel):
    """外部检索请求的文本、Top-K 与当前作品信息。"""

    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=120)
    top_k: int = Field(default=8, ge=1, le=20)
    current: CurrentPoemRequest


class RetrievalCandidateResponse(BaseModel):
    """返回给 Agent 的一条有序作品候选。"""

    rank: int
    work_id: str
    text: str
    title: str | None
    author: str | None
    dynasty: str | None
    source_record_id: str | None
    chronology_status: str
    support_count: int


class RetrievalSearchResponse(BaseModel):
    """检索结果的 HTTP 响应结构，不含内部诊断详情。"""

    status: Literal["ok", "no_hit"]
    query: str
    candidates: list[RetrievalCandidateResponse]


class SearchRuntime(Protocol):
    """仅描述 HTTP 边界实际需要的 Runtime 能力。"""

    @property
    def startup_profile(self) -> Mapping[str, float | str]: ...

    def search(
        self,
        text: str,
        *,
        current_text: str,
        current_author: str | None,
        target_dynasty: str | None,
        final_top_k: int,
    ) -> ServingSearchResult: ...


def create_app(
    runtime: SearchRuntime,
    *,
    api_token: str,
) -> FastAPI:
    """为检索 Runtime 创建必须使用 Bearer Token 的 HTTP 服务。"""

    # 此 HTTP 服务可能经 Tunnel 对公网开放，不能将缺失配置解释为无需认证。
    if not api_token.strip():
        raise ValueError("Retrieval API Token 不能为空")
    api_token = api_token.strip()

    app = FastAPI(
        title="Poeticus Text Retrieval Service",
        version="0.1.0",
    )

    def require_token(
        authorization: Annotated[str | None, Header()] = None,
    ) -> None:
        expected = f"Bearer {api_token}"
        if authorization is None or not hmac.compare_digest(
            authorization.encode(),
            expected.encode(),
        ):
            raise HTTPException(status_code=401, detail="Unauthorized")

    encoder = getattr(runtime, "encoder", None)
    ready = bool(encoder and encoder.model_name == MODEL and encoder.dimension == DIMENSION)
    busy = asyncio.Lock()

    @app.post("/v1/retrieval/embeddings")
    async def embeddings(request: Request, _: None = Depends(require_token)):
        if encoder is None or not ready:
            raise HTTPException(503, "Embedding unavailable")
        if busy.locked():
            raise HTTPException(429, "Embedding busy")
        async with busy:
            raw = bytearray()
            try:
                async with asyncio.timeout(5):
                    async for chunk in request.stream():
                        if len(raw) + len(chunk) > 65536:
                            raise HTTPException(413, "Input too large")
                        raw.extend(chunk)
            except TimeoutError:
                raise HTTPException(408, "Request timeout") from None
            try:
                body = EmbeddingRequest.model_validate_json(raw)
                if sum(map(len, body.texts)) > 18000 or any(not x.strip() for x in body.texts):
                    raise ValueError
            except ValueError:
                raise HTTPException(422, "Invalid embedding input") from None
            try:
                vectors = await run_in_threadpool(encoder.encode_private, body.texts, body.role)
                return JSONResponse({"model": MODEL, "vectors": vectors}, headers={"Cache-Control":"no-store"})
            except Exception:
                raise HTTPException(503, "Embedding unavailable") from None

    @app.get("/health")
    def health() -> dict[str, str | object]:
        return {
            "status": "ok",
            "embedding": MODEL if ready else None,
            "device": runtime.startup_profile.get("device"),
        }

    @app.get("/v1/retrieval/profile")
    def startup_profile(
        _: None = Depends(require_token),
    ) -> dict[str, float | str]:
        """供本地运维查看启动状态；Agent 客户端不使用此接口。"""
        return dict(runtime.startup_profile)

    @app.post(
        "/v1/retrieval/search",
        response_model=RetrievalSearchResponse,
    )
    def search(
        request: RetrievalSearchRequest,
        _: None = Depends(require_token),
    ) -> RetrievalSearchResponse:
        try:
            result = runtime.search(
                request.text,
                current_text=request.current.text,
                current_author=request.current.author,
                target_dynasty=request.current.dynasty,
                final_top_k=request.top_k,
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=422,
                detail=str(exc),
            ) from exc

        return RetrievalSearchResponse(
            status=result.status,
            query=result.query,
            candidates=[
                RetrievalCandidateResponse(
                    rank=item.rank,
                    work_id=item.work_id,
                    text=item.text,
                    title=item.title,
                    author=item.author,
                    dynasty=item.dynasty,
                    source_record_id=item.source_record_id,
                    chronology_status=item.chronology_status,
                    support_count=item.support_count,
                )
                for item in result.candidates
            ],
        )

    return app
