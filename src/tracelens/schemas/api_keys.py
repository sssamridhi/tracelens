"""Request/response models for per-service ingest API keys."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class ApiKeyCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(
        ..., min_length=1, max_length=100, examples=["checkout-api prod agents"],
        description="Label for operators; keys are told apart by name and prefix.",
    )  # fmt: skip


class ApiKeyOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    service: str
    name: str
    key_prefix: str = Field(description="First characters of the key, for identification only.")
    created_at: datetime
    last_used_at: datetime | None
    revoked_at: datetime | None


class ApiKeyCreated(ApiKeyOut):
    key: str = Field(description="The full key. Shown once; TraceLens stores only its hash.")


class ApiKeyList(BaseModel):
    items: list[ApiKeyOut]
    total: int
