"""Live stream (WebSocket) filter and message shapes."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from tracelens.schemas.events import EventLevel, EventOut, HttpMethod, StatusClass, _upper_if_str


class StreamFilter(BaseModel):
    """Same filters as ``GET /api/v1/events`` minus time range and pagination."""

    model_config = ConfigDict(extra="forbid")

    service: str | None = None
    environment: str | None = None
    level: EventLevel | None = None
    status_code: int | None = Field(None, ge=100, le=599)
    status_class: StatusClass | None = None
    route: str | None = None
    method: HttpMethod | None = None
    correlation_id: str | None = None
    trace_id: str | None = None

    @field_validator("method", "level", mode="before")
    @classmethod
    def _upper(cls, value: object) -> object:
        return _upper_if_str(value)

    @field_validator("trace_id", mode="before")
    @classmethod
    def _lower(cls, value: object) -> object:
        return value.lower() if isinstance(value, str) else value

    def matches(self, event: dict[str, Any]) -> bool:
        """``event`` is an ``EventOut`` dumped in JSON mode."""
        if self.service is not None and event["service"] != self.service:
            return False
        if self.environment is not None and event["environment"] != self.environment:
            return False
        if self.level is not None and event["level"] != self.level.value:
            return False
        if self.status_code is not None and event["status_code"] != self.status_code:
            return False
        if self.status_class is not None:
            low, high = self.status_class.bounds
            status = event["status_code"]
            if status is None or not low <= status <= high:
                return False
        if self.route is not None and event["route"] != self.route:
            return False
        if self.method is not None and event["method"] != self.method.value:
            return False
        if self.correlation_id is not None and event["correlation_id"] != self.correlation_id:
            return False
        return not (self.trace_id is not None and event["trace_id"] != self.trace_id)


class SubscribedMessage(BaseModel):
    type: Literal["subscribed"] = "subscribed"
    filters: dict[str, Any]


class EventMessage(BaseModel):
    type: Literal["event"] = "event"
    event: EventOut


class HeartbeatMessage(BaseModel):
    type: Literal["heartbeat"] = "heartbeat"
    dropped: int = Field(0, description="Events dropped for this client since the last message.")
