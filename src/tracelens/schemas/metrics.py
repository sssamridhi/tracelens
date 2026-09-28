"""Request/response models for reliability metrics.

Windows are half-open: ``from`` inclusive, ``to`` exclusive. When ``to`` is
omitted it defaults to now; when ``from`` is omitted it defaults to
``to - TRACELENS_DEFAULT_METRICS_WINDOW_MINUTES``.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from enum import Enum

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator


class Bucket(str, Enum):
    m1 = "1m"
    m5 = "5m"
    m15 = "15m"
    h1 = "1h"
    d1 = "1d"

    @property
    def step(self) -> timedelta:
        return _STEPS[self]


_STEPS = {
    Bucket.m1: timedelta(minutes=1),
    Bucket.m5: timedelta(minutes=5),
    Bucket.m15: timedelta(minutes=15),
    Bucket.h1: timedelta(hours=1),
    Bucket.d1: timedelta(days=1),
}


class WindowQueryParams(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    from_ts: AwareDatetime | None = Field(None, alias="from")
    to_ts: AwareDatetime | None = Field(None, alias="to")

    @model_validator(mode="after")
    def _check_range(self) -> WindowQueryParams:
        if self.from_ts is not None and self.to_ts is not None and self.from_ts > self.to_ts:
            raise ValueError("'from' must be earlier than or equal to 'to'")
        return self


class ServicesSummaryQueryParams(WindowQueryParams):
    environment: str | None = None
    route: str | None = None


class MetricsQueryParams(ServicesSummaryQueryParams):
    service: str | None = None


class TimeseriesQueryParams(MetricsQueryParams):
    bucket: Bucket = Bucket.m5


class Window(BaseModel):
    start: datetime
    end: datetime


class MetricsScope(BaseModel):
    service: str | None = None
    environment: str | None = None
    route: str | None = None


ERROR_RATE_DESCRIPTION = "errors / total. Null when total is 0."
ERROR_DEFINITION = "An event is an error when status_code >= 500 or level is ERROR/CRITICAL."


class ErrorRateResponse(BaseModel):
    window: Window
    scope: MetricsScope
    total: int
    errors: int = Field(description=ERROR_DEFINITION)
    error_rate: float | None = Field(description=ERROR_RATE_DESCRIPTION)


class LatencyResponse(BaseModel):
    """Statistics over events that carry ``latency_ms``; all null when ``count`` is 0."""

    window: Window
    scope: MetricsScope
    count: int
    avg_ms: float | None
    min_ms: float | None
    max_ms: float | None
    p50_ms: float | None
    p95_ms: float | None
    p99_ms: float | None


class TimeseriesPoint(BaseModel):
    bucket_start: datetime
    total: int
    errors: int
    error_rate: float | None
    avg_ms: float | None
    p50_ms: float | None
    p95_ms: float | None
    p99_ms: float | None


class TimeseriesResponse(BaseModel):
    window: Window
    scope: MetricsScope
    bucket: Bucket
    points: list[TimeseriesPoint] = Field(
        description="One point per bucket from window.start, empty buckets included."
    )


class ServiceSummary(BaseModel):
    service: str
    total: int
    errors: int
    error_rate: float | None
    p95_ms: float | None
    last_event_at: datetime | None


class ServicesSummaryResponse(BaseModel):
    window: Window
    scope: MetricsScope
    items: list[ServiceSummary] = Field(description="Every registered service, sorted by name.")
