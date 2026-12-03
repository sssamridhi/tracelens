"""Request/response models for alert rules, alert instances, evaluation and notifications."""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any
from uuid import UUID

from pydantic import (
    AnyHttpUrl,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from tracelens.schemas.events import ENVIRONMENT_PATTERN
from tracelens.schemas.services import SERVICE_NAME_PATTERN


class AlertMetric(str, Enum):
    error_rate = "error_rate"  # errors / total over the window, 0..1
    p95_latency_ms = "p95_latency_ms"  # 95th percentile of latency_ms over the window
    # Highest anomaly score (error rate or p95 latency) of the latest completed anomaly
    # bucket; uses the TRACELENS_ANOMALY_* bucket/baseline settings, not window_minutes.
    anomaly_score = "anomaly_score"


class AlertState(str, Enum):
    pending = "pending"
    firing = "firing"
    resolved = "resolved"


class NotificationKind(str, Enum):
    firing = "firing"
    resolved = "resolved"


class NotificationStatus(str, Enum):
    pending = "pending"
    delivered = "delivered"
    failed = "failed"


def _webhook_to_str(value: object) -> object:
    return str(value) if isinstance(value, AnyHttpUrl) else value


class AlertRuleCreate(BaseModel):
    """``value > threshold`` for ``for_minutes`` → the rule fires."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=1, max_length=100, examples=["checkout 5xx spike"])
    description: str | None = Field(None, max_length=1000)
    enabled: bool = True
    metric: AlertMetric
    threshold: float = Field(
        ...,
        ge=0,
        description=(
            "error_rate: 0..1 ratio. p95_latency_ms: milliseconds. "
            "anomaly_score: standard deviations above the baseline (e.g. 3)."
        ),
    )
    service: str | None = Field(
        None, max_length=100, pattern=SERVICE_NAME_PATTERN, description="Omit for every service."
    )
    environment: str | None = Field(None, max_length=50, pattern=ENVIRONMENT_PATTERN)
    route: str | None = Field(None, max_length=255)
    window_minutes: int = Field(5, ge=1, le=1440, description="Sliding window ending now.")
    for_minutes: int = Field(
        0, ge=0, le=1440, description="How long the condition must hold before firing."
    )
    min_samples: int = Field(
        1, ge=1, description="Minimum events (or latency samples) in the window to evaluate."
    )
    webhook_url: AnyHttpUrl | None = Field(
        None, description="POSTed a JSON payload when the alert fires and when it resolves."
    )

    @model_validator(mode="after")
    def _threshold_matches_metric(self) -> AlertRuleCreate:
        if self.metric is AlertMetric.error_rate and self.threshold > 1:
            raise ValueError("error_rate threshold is a ratio and must be between 0 and 1")
        return self

    @property
    def webhook_url_str(self) -> str | None:
        return str(self.webhook_url) if self.webhook_url is not None else None


class AlertRuleUpdate(BaseModel):
    """Partial update; omitted fields are unchanged. Scope (service) is immutable."""

    model_config = ConfigDict(extra="forbid")

    description: str | None = Field(None, max_length=1000)
    enabled: bool | None = None
    threshold: float | None = Field(None, ge=0)
    environment: str | None = Field(None, max_length=50, pattern=ENVIRONMENT_PATTERN)
    route: str | None = Field(None, max_length=255)
    window_minutes: int | None = Field(None, ge=1, le=1440)
    for_minutes: int | None = Field(None, ge=0, le=1440)
    min_samples: int | None = Field(None, ge=1)
    webhook_url: AnyHttpUrl | None = None

    def changes(self) -> dict[str, Any]:
        """Only the fields the client actually sent (``null`` counts as a change)."""
        data = self.model_dump(exclude_unset=True)
        if "webhook_url" in data and data["webhook_url"] is not None:
            data["webhook_url"] = str(self.webhook_url)
        return data

    @model_validator(mode="after")
    def _not_empty(self) -> AlertRuleUpdate:
        if not self.model_fields_set:
            raise ValueError("at least one field must be provided")
        return self


class AlertRuleOut(BaseModel):
    id: UUID
    name: str
    description: str | None
    enabled: bool
    metric: AlertMetric
    threshold: float
    service: str | None
    environment: str | None
    route: str | None
    window_minutes: int
    for_minutes: int
    min_samples: int
    webhook_url: str | None
    created_at: datetime
    updated_at: datetime


class AlertRuleList(BaseModel):
    items: list[AlertRuleOut]
    total: int


class AlertOut(BaseModel):
    id: UUID
    rule_id: UUID
    rule_name: str
    metric: AlertMetric
    service: str | None
    state: AlertState
    started_at: datetime
    fired_at: datetime | None
    resolved_at: datetime | None
    last_evaluated_at: datetime
    last_value: float | None
    threshold: float
    samples: int


class NotificationOut(BaseModel):
    id: UUID
    kind: NotificationKind
    url: str
    status: NotificationStatus
    attempts: int
    next_attempt_at: datetime
    response_status: int | None
    last_error: str | None
    created_at: datetime
    delivered_at: datetime | None


class AlertDetail(AlertOut):
    notifications: list[NotificationOut]


class AlertList(BaseModel):
    items: list[AlertOut]


class AlertQueryParams(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    rule_id: UUID | None = None
    state: AlertState | None = None
    service: str | None = None
    from_ts: AwareDatetime | None = Field(None, alias="from", description="started_at >= from")
    to_ts: AwareDatetime | None = Field(None, alias="to", description="started_at < to")
    limit: int | None = Field(None, ge=1, description="Defaults to TRACELENS_DEFAULT_PAGE_SIZE.")

    @field_validator("state", mode="before")
    @classmethod
    def _lower(cls, value: object) -> object:
        return value.lower() if isinstance(value, str) else value

    @model_validator(mode="after")
    def _check_range(self) -> AlertQueryParams:
        if self.from_ts is not None and self.to_ts is not None and self.from_ts > self.to_ts:
            raise ValueError("'from' must be earlier than or equal to 'to'")
        return self


class TransitionOut(BaseModel):
    rule_id: UUID
    rule_name: str
    alert_id: UUID
    from_state: AlertState | None = Field(None, description="Null when a new instance opened.")
    to_state: AlertState
    value: float | None
    threshold: float
    samples: int


class DeliverySummary(BaseModel):
    delivered: int
    retrying: int
    failed: int


class EvaluationResponse(BaseModel):
    evaluated_at: datetime
    rules_evaluated: int
    transitions: list[TransitionOut]
    notifications: DeliverySummary
