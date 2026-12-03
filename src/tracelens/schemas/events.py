"""Request/response models for event ingestion and querying."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from enum import Enum
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator

from tracelens.schemas.services import SERVICE_NAME_PATTERN

ENVIRONMENT_PATTERN = r"^[a-z0-9][a-z0-9._-]{0,49}$"
TRACE_ID_PATTERN = r"^[0-9a-f]{32}$"
SPAN_ID_PATTERN = r"^[0-9a-f]{16}$"
# W3C Trace Context ``traceparent``: version-trace_id-parent_id-flags.
_TRACEPARENT = re.compile(r"^([0-9a-f]{2})-([0-9a-f]{32})-([0-9a-f]{16})-([0-9a-f]{2})$")
_ALL_ZERO_TRACE = "0" * 32
_ALL_ZERO_SPAN = "0" * 16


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
    trace_id: str | None = Field(
        None, pattern=TRACE_ID_PATTERN, description="OpenTelemetry trace id (32 lowercase hex)."
    )
    span_id: str | None = Field(
        None, pattern=SPAN_ID_PATTERN, description="OpenTelemetry span id (16 lowercase hex)."
    )
    traceparent: str | None = Field(
        None,
        exclude=True,
        description=(
            "W3C traceparent header (00-<trace_id>-<span_id>-<flags>). Convenience "
            "alternative to trace_id/span_id; it is parsed and not stored verbatim."
        ),
        examples=["00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"],
    )

    @field_validator("method", "level", mode="before")
    @classmethod
    def _upper(cls, value: object) -> object:
        return _upper_if_str(value)

    @field_validator("trace_id", "span_id", "traceparent", mode="before")
    @classmethod
    def _lower(cls, value: object) -> object:
        return value.lower() if isinstance(value, str) else value

    @field_validator("timestamp")
    @classmethod
    def _to_utc(cls, value: datetime) -> datetime:
        return value.astimezone(timezone.utc)

    @model_validator(mode="after")
    def _apply_traceparent(self) -> EventIn:
        if self.traceparent is None:
            return self
        match = _TRACEPARENT.match(self.traceparent)
        if match is None:
            raise ValueError("traceparent must look like 00-<32 hex>-<16 hex>-<2 hex>")
        _version, trace_id, span_id, _flags = match.groups()
        if trace_id == _ALL_ZERO_TRACE or span_id == _ALL_ZERO_SPAN:
            raise ValueError("traceparent trace_id and span_id must not be all zeros")
        if self.trace_id is not None and self.trace_id != trace_id:
            raise ValueError("trace_id conflicts with traceparent")
        if self.span_id is not None and self.span_id != span_id:
            raise ValueError("span_id conflicts with traceparent")
        self.trace_id, self.span_id = trace_id, span_id
        return self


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
    trace_id: str | None
    span_id: str | None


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
    trace_id: str | None = Field(None, pattern=TRACE_ID_PATTERN)
    from_ts: AwareDatetime | None = Field(None, alias="from")
    to_ts: AwareDatetime | None = Field(None, alias="to")
    limit: int | None = Field(None, ge=1, description="Defaults to TRACELENS_DEFAULT_PAGE_SIZE.")
    cursor: str | None = None

    @field_validator("method", "level", mode="before")
    @classmethod
    def _upper(cls, value: object) -> object:
        return _upper_if_str(value)

    @field_validator("trace_id", mode="before")
    @classmethod
    def _lower(cls, value: object) -> object:
        return value.lower() if isinstance(value, str) else value

    @model_validator(mode="after")
    def _check_range(self) -> EventQueryParams:
        if self.from_ts is not None and self.to_ts is not None and self.from_ts > self.to_ts:
            raise ValueError("'from' must be earlier than or equal to 'to'")
        return self
