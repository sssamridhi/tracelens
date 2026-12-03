"""Incident timeline: alert transitions and notable events on one time axis."""

from __future__ import annotations

from enum import Enum

from pydantic import AwareDatetime, BaseModel, Field

from tracelens.schemas.alerts import AlertOut
from tracelens.schemas.anomalies import AnomalyOut
from tracelens.schemas.events import EventOut
from tracelens.schemas.metrics import Window, WindowQueryParams


class TimelineItemType(str, Enum):
    alert_fired = "alert_fired"
    alert_resolved = "alert_resolved"
    event = "event"  # an error event: status >= 500 or level ERROR/CRITICAL
    anomaly = "anomaly"  # a metric bucket that spiked against its baseline (at = bucket_start)


class TimelineQueryParams(WindowQueryParams):
    service: str | None = None
    environment: str | None = None
    limit: int | None = Field(None, ge=1, description="Defaults to TRACELENS_MAX_TIMELINE_ITEMS.")


class TimelineItem(BaseModel):
    at: AwareDatetime
    type: TimelineItemType
    alert: AlertOut | None = None
    event: EventOut | None = None
    anomaly: AnomalyOut | None = None


class TimelineSummary(BaseModel):
    alerts_fired: int
    alerts_resolved: int
    error_events: int
    anomalies: int


class TimelineResponse(BaseModel):
    window: Window
    service: str | None
    environment: str | None
    items: list[TimelineItem] = Field(..., description="Newest first.")
    summary: TimelineSummary
    truncated: bool = Field(
        ..., description="True when more items existed in the window than `limit` allowed."
    )
