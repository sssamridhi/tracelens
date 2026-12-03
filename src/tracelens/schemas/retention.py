"""Request/response models for retention policies and purges."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from tracelens.schemas.events import ENVIRONMENT_PATTERN
from tracelens.schemas.services import SERVICE_NAME_PATTERN


class RetentionPolicyCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    service: str | None = Field(None, max_length=100, pattern=SERVICE_NAME_PATTERN)
    environment: str | None = Field(None, max_length=50, pattern=ENVIRONMENT_PATTERN)
    days: int = Field(..., ge=1, le=3650, description="Events older than this are purged.")


class RetentionPolicyUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    days: int = Field(..., ge=1, le=3650)


class RetentionPolicyOut(BaseModel):
    id: UUID
    service: str | None
    environment: str | None
    days: int
    created_at: datetime
    updated_at: datetime


class RetentionPolicyList(BaseModel):
    items: list[RetentionPolicyOut]
    default_days: int = Field(
        ..., description="TRACELENS_DEFAULT_RETENTION_DAYS; 0 means keep forever."
    )


class PurgeScope(BaseModel):
    policy_id: UUID | None = Field(None, description="Null for the configured default.")
    service: str | None
    environment: str | None
    days: int
    cutoff: datetime
    events: int = Field(..., description="Deleted (purge) or deletable (preview).")


class PurgeResponse(BaseModel):
    ran_at: datetime
    dry_run: bool
    scopes: list[PurgeScope]
    total_events: int
    batches: int = Field(..., description="DELETE statements issued (0 for a preview).")
