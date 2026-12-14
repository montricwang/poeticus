"""记忆来源与画像的业务契约。SDK 的内部字段不进入 Agent。"""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator


Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class MemoryMetadata(BaseModel):
    source: Literal["conversation", "user_correction"]
    conversation_id: UUID | None = None
    trigger_message_ids: list[UUID] = Field(min_length=2, max_length=2)
    poem_id: str

    @model_validator(mode="after")
    def check_origin(self):
        # 兼容旧版独立记录，不对外传递旧来源字段。
        if (self.source == "conversation") != (self.conversation_id is not None):
            raise ValueError("Invalid memory origin")
        if len(set(self.trigger_message_ids)) != 2:
            raise ValueError("Expected two different messages")
        return self


class MemoryItem(BaseModel):
    id: UUID
    user_id: UUID
    memory: Text
    created_at: datetime
    updated_at: datetime
    metadata: MemoryMetadata
    score: float | None = Field(default=None, allow_inf_nan=False)

    def public_record(self) -> dict:
        """保留管理界面原有的提问定位字段，同时提供完整触发消息对。"""
        meta = self.metadata.model_dump(mode="json", exclude={"source"})
        return {"id": str(self.id), "memory": self.memory, **meta,
                "source_message_id": meta["trigger_message_ids"][0] if self.metadata.conversation_id else None}

    def note(self) -> str:
        return f"{self.updated_at.isoformat()} {self.memory}"


class ProfileEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    content: Text = Field(max_length=300)
    basis: Literal["stated", "joint", "inferred"]
    source_memory_ids: list[UUID] = Field(min_length=1, max_length=200)


Dimension = Annotated[list[ProfileEntry], Field(max_length=5)]


class ReaderProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    classical_chinese: Dimension
    literary_background: Dimension
    reading_interests: Dimension
    reading_preferences: Dimension

    def check_sources(self, allowed: set[UUID]) -> None:
        for name in type(self).model_fields:
            for entry in getattr(self, name):
                if not set(entry.source_memory_ids) <= allowed:
                    raise ValueError("Unknown profile source")


class ProfileSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid")
    user_id: UUID
    profile: ReaderProfile
    schema_version: int
    memory_revision: int = Field(ge=0)
    updated_at: datetime
