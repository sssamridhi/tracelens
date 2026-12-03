"""Anomaly detection: score the latest completed bucket against the buckets before it.

For a scope (service, optional environment/route) and a metric, the window
``[end - (N+1)*bucket, end)`` is split into N+1 buckets, where ``end`` is the
most recent bucket boundary at or before ``now``. The last bucket is the one
being scored; the N before it form the baseline. Empty buckets are ignored
(gaps are not zeros: a service that was idle did not have a 0% error rate).

    score = (value - mean(baseline)) / max(stddev(baseline), floor)

The floor keeps a perfectly flat baseline from turning tiny wobbles into huge
scores. Scores are one-sided: a value at or below the mean scores 0. A bucket
is *scorable* only when it has at least ``anomaly_min_samples`` events and the
baseline has at least ``anomaly_min_baseline_buckets`` non-empty buckets. A
scorable bucket with ``score >= anomaly_score_threshold`` is recorded as an
``anomalies`` row, idempotently per (service, metric, bucket).

The same scoring backs the ``anomaly_score`` alert-rule metric, so anomalies
can page through the ordinary alert/webhook path.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from sqlalchemy.orm import Session

from tracelens.core.config import Settings
from tracelens.core.exceptions import NotFoundError, UnprocessableError
from tracelens.db.models import Anomaly
from tracelens.observability.metrics import Metrics
from tracelens.repositories.anomalies import AnomalyRepository, AnomalySearch
from tracelens.repositories.metrics import BucketRow, MetricsCriteria, MetricsRepository
from tracelens.repositories.services import ServiceRepository
from tracelens.schemas.anomalies import (
    AnomalyList,
    AnomalyMetric,
    AnomalyOut,
    AnomalyQueryParams,
    BaselineOut,
    BaselineQueryParams,
    DetectionResponse,
)
from tracelens.services.metrics import error_rate_of

log = logging.getLogger(__name__)

# Minimum standard deviation used in the denominator, per metric.
STDDEV_FLOOR = {AnomalyMetric.error_rate: 0.01, AnomalyMetric.p95_latency_ms: 5.0}


def utcnow() -> datetime:
    return datetime.now(tz=timezone.utc)


def align_down(moment: datetime, step: timedelta) -> datetime:
    """Latest multiple of ``step`` (counted from the Unix epoch) at or before ``moment``."""
    epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
    elapsed = moment - epoch
    return epoch + timedelta(seconds=(elapsed // step) * step.total_seconds())


def bucket_value(row: BucketRow, metric: AnomalyMetric) -> tuple[float | None, int]:
    if metric is AnomalyMetric.error_rate:
        return error_rate_of(row.errors, row.total), row.total
    return row.p95_ms, row.latency_count


@dataclass(frozen=True)
class Baseline:
    metric: AnomalyMetric
    bucket_start: datetime
    bucket_end: datetime
    value: float | None
    samples: int
    baseline_buckets: int
    mean: float | None
    stddev: float | None
    score: float | None
    reason: str | None  # set when not scorable

    @property
    def scorable(self) -> bool:
        return self.score is not None

    def is_anomaly(self, threshold: float) -> bool:
        return self.score is not None and self.score >= threshold

    def to_out(self, threshold: float) -> BaselineOut:
        return BaselineOut(
            metric=self.metric,
            bucket_start=self.bucket_start,
            bucket_end=self.bucket_end,
            value=self.value,
            samples=self.samples,
            baseline_buckets=self.baseline_buckets,
            mean=self.mean,
            stddev=self.stddev,
            score=self.score,
            scorable=self.scorable,
            reason=self.reason,
            threshold=threshold,
            is_anomaly=self.is_anomaly(threshold),
        )


def compute_baseline(
    rows: list[BucketRow],
    *,
    metric: AnomalyMetric,
    bucket_start: datetime,
    bucket_end: datetime,
    min_samples: int,
    min_baseline_buckets: int,
) -> Baseline:
    """Pure scoring step; ``rows`` are the non-empty buckets of the whole window."""
    current = next((r for r in rows if r.bucket_start == bucket_start), None)
    value, samples = bucket_value(current, metric) if current is not None else (None, 0)

    history = [bucket_value(r, metric)[0] for r in rows if r.bucket_start < bucket_start]
    baseline = [v for v in history if v is not None]
    n = len(baseline)
    mean = stddev = None
    if n:
        mean = sum(baseline) / n
        stddev = math.sqrt(sum((v - mean) ** 2 for v in baseline) / n)

    reason: str | None = None
    score: float | None = None
    if value is None:
        reason = "no_value"
    elif samples < min_samples:
        reason = "insufficient_samples"
    elif n < min_baseline_buckets or mean is None or stddev is None:
        reason = "insufficient_baseline"
    else:
        spread = max(stddev, STDDEV_FLOOR[metric])
        score = max(0.0, (value - mean) / spread)

    return Baseline(
        metric=metric,
        bucket_start=bucket_start,
        bucket_end=bucket_end,
        value=value,
        samples=samples,
        baseline_buckets=n,
        mean=mean,
        stddev=stddev,
        score=score,
        reason=reason,
    )


def to_anomaly_out(anomaly: Anomaly) -> AnomalyOut:
    return AnomalyOut(
        id=anomaly.id,
        service=anomaly.service.name,
        metric=AnomalyMetric(anomaly.metric),
        bucket_start=anomaly.bucket_start,
        bucket_end=anomaly.bucket_end,
        value=anomaly.value,
        samples=anomaly.samples,
        baseline_mean=anomaly.baseline_mean,
        baseline_stddev=anomaly.baseline_stddev,
        baseline_buckets=anomaly.baseline_buckets,
        score=anomaly.score,
        detected_at=anomaly.detected_at,
    )


class AnomalyDetector:
    def __init__(self, session: Session, settings: Settings, metrics: Metrics) -> None:
        self._session = session
        self._settings = settings
        self._metrics = metrics
        self._services = ServiceRepository(session)
        self._anomalies = AnomalyRepository(session)
        self._aggregates = MetricsRepository(session)

    @property
    def step(self) -> timedelta:
        return timedelta(minutes=self._settings.anomaly_bucket_minutes)

    def window(self, now: datetime) -> tuple[datetime, datetime, datetime]:
        """``(window_start, bucket_start, bucket_end)`` for the latest completed bucket."""
        bucket_end = align_down(now, self.step)
        bucket_start = bucket_end - self.step
        window_start = bucket_start - self.step * self._settings.anomaly_baseline_buckets
        return window_start, bucket_start, bucket_end

    def baseline(
        self,
        *,
        metric: AnomalyMetric,
        now: datetime,
        service: str | None = None,
        environment: str | None = None,
        route: str | None = None,
    ) -> Baseline:
        window_start, bucket_start, bucket_end = self.window(now)
        rows = self._aggregates.timeseries(
            MetricsCriteria(
                start=window_start,
                end=bucket_end,
                service=service,
                environment=environment,
                route=route,
            ),
            self.step,
        )
        return compute_baseline(
            rows,
            metric=metric,
            bucket_start=bucket_start,
            bucket_end=bucket_end,
            min_samples=self._settings.anomaly_min_samples,
            min_baseline_buckets=self._settings.anomaly_min_baseline_buckets,
        )

    def baseline_for(self, params: BaselineQueryParams, now: datetime | None = None) -> BaselineOut:
        if params.service is not None and self._services.get_by_name(params.service) is None:
            raise NotFoundError(f"Service '{params.service}' not found")
        result = self.baseline(
            metric=params.metric,
            now=now or utcnow(),
            service=params.service,
            environment=params.environment,
            route=params.route,
        )
        return result.to_out(self._settings.anomaly_score_threshold)

    def detect(self, now: datetime | None = None) -> DetectionResponse:
        """Score every registered service for both metrics; record new anomalies."""
        now = now or utcnow()
        _window_start, bucket_start, bucket_end = self.window(now)
        threshold = self._settings.anomaly_score_threshold
        new: list[AnomalyOut] = []
        services = self._services.list_all()
        try:
            for service in services:
                for metric in AnomalyMetric:
                    result = self.baseline(metric=metric, now=now, service=service.name)
                    if not result.is_anomaly(threshold):
                        continue
                    anomaly = self._record(service.id, result)
                    if anomaly is not None:
                        anomaly.service = service
                        new.append(to_anomaly_out(anomaly))
                        self._metrics.record_anomaly(metric.value)
            self._session.commit()
        except Exception:
            self._session.rollback()
            self._metrics.record_anomaly_detection("error")
            raise
        self._metrics.record_anomaly_detection("ok")
        if new:
            log.info(
                "anomalies detected",
                extra={
                    "bucket_start": bucket_start.isoformat(),
                    "anomalies": [
                        f"{a.service}/{a.metric.value}: score {a.score:.1f}" for a in new
                    ],
                },
            )
        return DetectionResponse(
            detected_at=now,
            bucket_start=bucket_start,
            bucket_end=bucket_end,
            services_scanned=len(services),
            anomalies=new,
        )

    def _record(self, service_id: UUID, result: Baseline) -> Anomaly | None:
        assert result.value is not None and result.mean is not None  # scorable
        assert result.stddev is not None and result.score is not None
        anomaly = Anomaly(
            id=uuid4(),
            service_id=service_id,
            metric=result.metric.value,
            bucket_start=result.bucket_start,
            bucket_end=result.bucket_end,
            value=result.value,
            samples=result.samples,
            baseline_mean=result.mean,
            baseline_stddev=result.stddev,
            baseline_buckets=result.baseline_buckets,
            score=result.score,
        )
        if not self._anomalies.insert_if_new(anomaly):
            return None
        return self._anomalies.get(anomaly.id)


class AnomalyQueryService:
    def __init__(self, session: Session, settings: Settings) -> None:
        self._settings = settings
        self._repo = AnomalyRepository(session)

    def get(self, anomaly_id: UUID) -> AnomalyOut:
        anomaly = self._repo.get(anomaly_id)
        if anomaly is None:
            raise NotFoundError(f"Anomaly '{anomaly_id}' not found")
        return to_anomaly_out(anomaly)

    def search(self, params: AnomalyQueryParams) -> AnomalyList:
        limit = params.limit if params.limit is not None else self._settings.default_page_size
        max_limit = self._settings.max_page_size
        if limit > max_limit:
            raise UnprocessableError(
                f"limit must be at most {max_limit}", details={"max_page_size": max_limit}
            )
        rows = self._repo.search(
            AnomalySearch(
                service=params.service,
                metric=params.metric.value if params.metric is not None else None,
                min_score=params.min_score,
                from_ts=params.from_ts,
                to_ts=params.to_ts,
                limit=limit,
            )
        )
        return AnomalyList(items=[to_anomaly_out(r) for r in rows])
