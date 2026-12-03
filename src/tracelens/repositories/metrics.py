"""Aggregate queries over ``events`` for reliability metrics. All maths happens in PostgreSQL."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import ColumnElement, DateTime, Interval, and_, bindparam, func, or_, select
from sqlalchemy.orm import Session

from tracelens.db.models import Event, Service

# The single definition of "error" used by every metric.
IS_ERROR: ColumnElement[bool] = or_(
    Event.status_code >= 500, Event.level.in_(("ERROR", "CRITICAL"))
)


@dataclass(frozen=True)
class MetricsCriteria:
    start: datetime  # inclusive
    end: datetime  # exclusive
    service: str | None = None
    environment: str | None = None
    route: str | None = None


@dataclass(frozen=True)
class AggregateRow:
    total: int
    errors: int
    latency_count: int
    avg_ms: float | None
    min_ms: float | None
    max_ms: float | None
    p50_ms: float | None
    p95_ms: float | None
    p99_ms: float | None


@dataclass(frozen=True)
class BucketRow:
    bucket_start: datetime
    total: int
    errors: int
    latency_count: int
    avg_ms: float | None
    p50_ms: float | None
    p95_ms: float | None
    p99_ms: float | None


@dataclass(frozen=True)
class ServiceRow:
    service: str
    total: int
    errors: int
    p95_ms: float | None
    last_event_at: datetime | None


def _percentile(fraction: float) -> ColumnElement[float]:
    return func.percentile_cont(fraction).within_group(Event.latency_ms)


def _event_conditions(criteria: MetricsCriteria) -> list[ColumnElement[bool]]:
    conditions: list[ColumnElement[bool]] = [
        Event.timestamp >= criteria.start,
        Event.timestamp < criteria.end,
    ]
    if criteria.environment is not None:
        conditions.append(Event.environment == criteria.environment)
    if criteria.route is not None:
        conditions.append(Event.route == criteria.route)
    return conditions


class MetricsRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def aggregate(self, criteria: MetricsCriteria) -> AggregateRow:
        stmt = select(
            func.count(),
            func.count().filter(IS_ERROR),
            func.count(Event.latency_ms),
            func.avg(Event.latency_ms),
            func.min(Event.latency_ms),
            func.max(Event.latency_ms),
            _percentile(0.5),
            _percentile(0.95),
            _percentile(0.99),
        ).select_from(Event)
        if criteria.service is not None:
            stmt = stmt.join(Service, Event.service_id == Service.id).where(
                Service.name == criteria.service
            )
        stmt = stmt.where(*_event_conditions(criteria))
        row = self._session.execute(stmt).one()
        return AggregateRow(*row)

    def timeseries(self, criteria: MetricsCriteria, step: timedelta) -> list[BucketRow]:
        """Per-bucket aggregates; buckets are aligned to ``criteria.start`` via ``date_bin``."""
        bucket = func.date_bin(
            bindparam("step", step, type_=Interval),
            Event.timestamp,
            bindparam("origin", criteria.start, type_=DateTime(timezone=True)),
        )
        stmt = select(
            bucket,
            func.count(),
            func.count().filter(IS_ERROR),
            func.count(Event.latency_ms),
            func.avg(Event.latency_ms),
            _percentile(0.5),
            _percentile(0.95),
            _percentile(0.99),
        ).select_from(Event)
        if criteria.service is not None:
            stmt = stmt.join(Service, Event.service_id == Service.id).where(
                Service.name == criteria.service
            )
        stmt = stmt.where(*_event_conditions(criteria)).group_by(bucket).order_by(bucket)
        return [BucketRow(*row) for row in self._session.execute(stmt)]

    def per_service(self, criteria: MetricsCriteria) -> list[ServiceRow]:
        """One row per registered service (zero counts when it has no events in the window)."""
        stmt = (
            select(
                Service.name,
                func.count(Event.id),
                func.count(Event.id).filter(IS_ERROR),
                _percentile(0.95),
                func.max(Event.timestamp),
            )
            .select_from(Service)
            .outerjoin(Event, and_(Event.service_id == Service.id, *_event_conditions(criteria)))
            .group_by(Service.id, Service.name)
            .order_by(Service.name)
        )
        return [ServiceRow(*row) for row in self._session.execute(stmt)]
