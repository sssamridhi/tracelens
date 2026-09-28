"""Request/response models for event ingestion and querying."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator

from tracelens.schemas.services import SERVICE_NAME_PATTERN

ENVIRONMENT_PATTERN = r"^[a-z0-9][a-z0-9._-]{0,49}$"


class EventLevel(str, Enum):
    DEBUG = "DEBUG"
    INFO = "INFO"
    WARNING = "WARNING"
    ERROR = "ERROR"
    CRITICAL = "CRITICAL"


class HttpMethod(str, Enum):
    GET = "GET"
    POST = "POST"
    PUT = "PUT"
    PATCH = "PATCH"
    DELETE = "DELETE"
    HEAD = "HEAD"
    OPTIONS = "OPTIONS"


class StatusClass(str, Enum):
    informational = "1xx"
    success = "2xx"
    redirection = "3xx"
    client_error = "4xx"
    server_error = "5xx"

    @property
    def bounds(self) -> tuple[int, int]:
        hundreds = int(self.value[0])
        return hundreds * 100, hundreds * 100 + 99


def _upper_if_str(value: object) -> object:
    return value.upper() if isinstance(value, str) else value


class EventIn(BaseModel):
    """One event as sent by a producer. Unknown fields are rejected so typos surface early."""

    model_config = ConfigDict(extra="forbid")

    timestamp: AwareDatetime = Field(
        ..., description="When the event happened. RFC 3339 with a UTC offset; stored in UTC."
    )
    service: str = Field(
        ..., max_length=100, pattern=SERVICE_NAME_PATTERN, examples=["checkout-api"]
    )
    environment: str = Field(
        ..., max_length=50, pattern=ENVIRONMENT_PATTERN, examples=["production"]
    )
    route: str | None = Field(None, max_length=255, examples=["/api/orders/{id}"])
    method: HttpMethod | None = None
    status_code: int | None = Field(None, ge=100, le=599)
    latency_ms: float | None = Field(None, ge=0)
    level: EventLevel = EventLevel.INFO
    message: str = Field(..., min_length=1, max_length=10_000)
    correlation_id: str | None = Field(None, max_length=128)

    @field_validator("method", "level", mode="before")
    @classmethod
    def _upper(cls, value: object) -> object:
        return _upper_if_str(value)

    @field_validator("timestamp")
    @classmethod
    def _to_utc(cls, value: datetime) -> datetime:
        return value.astimezone(timezone.utc)


class EventBatchIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    events: list[EventIn] = Field(
        ..., min_length=1, description="Between 1 and TRACELENS_MAX_BATCH_SIZE events."
    )


class EventOut(BaseModel):
    id: UUID
    timestamp: datetime
    received_at: datetime
    service: str
    environment: str
    route: str | None
    method: str | None
    status_code: int | None
    latency_ms: float | None
    level: EventLevel
    message: str
    correlation_id: str | None


class EventBatchAccepted(BaseModel):
    accepted: int
    ids: list[UUID]


class EventPage(BaseModel):
    items: list[EventOut]
    next_cursor: str | None = Field(
        None, description="Pass back as ?cursor= to fetch the next page. Null when exhausted."
    )


class EventQueryParams(BaseModel):
    """Query-string filters for ``GET /api/v1/events``.

    ``from`` is inclusive and ``to`` is exclusive (a half-open interval), so
    consecutive windows never overlap or leave gaps.
    """

    model_config = ConfigDict(populate_by_name=True)

    service: str | None = None
    environment: str | None = None
    level: EventLevel | None = None
    status_code: int | None = Field(None, ge=100, le=599)
    status_class: StatusClass | None = None
    route: str | None = None
    method: HttpMethod | None = None
    correlation_id: str | None = None
    from_ts: AwareDatetime | None = Field(None, alias="from")
    to_ts: AwareDatetime | None = Field(None, alias="to")
    limit: int | None = Field(None, ge=1, description="Defaults to TRACELENS_DEFAULT_PAGE_SIZE.")
    cursor: str | None = None

    @field_validator("method", "level", mode="before")
    @classmethod
    def _upper(cls, value: object) -> object:
        return _upper_if_str(value)

    @model_validator(mode="after")
    def _check_range(self) -> EventQueryParams:
        if self.from_ts is not None and self.to_ts is not None and self.from_ts > self.to_ts:
            raise ValueError("'from' must be earlier than or equal to 'to'")
        return self
