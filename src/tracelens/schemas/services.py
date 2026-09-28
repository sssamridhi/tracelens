"""Request/response models for service registration."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

# Lower-case, starts alphanumeric, then alphanumerics / dot / dash / underscore.
SERVICE_NAME_PATTERN = r"^[a-z0-9][a-z0-9._-]{0,99}$"


class ServiceCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(
        ...,
        min_length=1,
        max_length=100,
        pattern=SERVICE_NAME_PATTERN,
        examples=["checkout-api"],
        description="Unique service name. Lower-case letters, digits, '.', '-' and '_'.",
    )
    description: str | None = Field(None, max_length=1000)


class ServiceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    description: str | None
    created_at: datetime
    updated_at: datetime


class ServiceList(BaseModel):
    items: list[ServiceOut]
    total: int
