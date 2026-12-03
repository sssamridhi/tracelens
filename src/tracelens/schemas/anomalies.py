"""Request/response models for anomaly detection."""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from uuid import UUID

from pydantic import BaseModel, Field, model_validator

from tracelens.schemas.metrics import WindowQueryParams


class AnomalyMetric(str, Enum):
    error_rate = "error_rate"
    p95_latency_ms = "p95_latency_ms"


class BaselineQueryParams(BaseModel):
    service: str | None = Field(None, description="Omit to score all services together.")
    environment: str | None = None
    route: str | None = None
    metric: AnomalyMetric = AnomalyMetric.error_rate


class BaselineOut(BaseModel):
    """How the most recently completed bucket compares with the buckets before it."""

    metric: AnomalyMetric
    bucket_start: datetime
    bucket_end: datetime
    value: float | None = Field(None, description="Current bucket's metric value.")
    samples: int
    baseline_buckets: int = Field(..., description="Non-empty buckets the baseline was built from.")
    mean: float | None
    stddev: float | None
    score: float | None = Field(
        None, description="Standard deviations above the mean (0 when at/below it)."
    )
    scorable: bool
    reason: str | None = Field(None, description="Why the bucket could not be scored.")
    threshold: float
    is_anomaly: bool


class AnomalyOut(BaseModel):
    id: UUID
    service: str
    metric: AnomalyMetric
    bucket_start: datetime
    bucket_end: datetime
    value: float
    samples: int
    baseline_mean: float
    baseline_stddev: float
    baseline_buckets: int
    score: float
    detected_at: datetime


class AnomalyList(BaseModel):
    items: list[AnomalyOut]


class AnomalyQueryParams(WindowQueryParams):
    """``from``/``to`` apply to ``bucket_start``."""

    service: str | None = None
    metric: AnomalyMetric | None = None
    min_score: float | None = Field(None, ge=0)
    limit: int | None = Field(None, ge=1, description="Defaults to TRACELENS_DEFAULT_PAGE_SIZE.")


class DetectionResponse(BaseModel):
    detected_at: datetime
    bucket_start: datetime
    bucket_end: datetime
    services_scanned: int
    anomalies: list[AnomalyOut] = Field(..., description="Newly recorded anomalies only.")

    @model_validator(mode="after")
    def _ordered(self) -> DetectionResponse:
        self.anomalies.sort(key=lambda a: (a.service, a.metric.value))
        return self
