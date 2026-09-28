"""Reliability-metrics use-cases: window resolution, validation and response shaping."""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

from tracelens.core.config import Settings
from tracelens.core.exceptions import NotFoundError, UnprocessableError
from tracelens.repositories.metrics import MetricsCriteria, MetricsRepository
from tracelens.repositories.services import ServiceRepository
from tracelens.schemas.metrics import (
    ErrorRateResponse,
    LatencyResponse,
    MetricsQueryParams,
    MetricsScope,
    ServicesSummaryQueryParams,
    ServicesSummaryResponse,
    ServiceSummary,
    TimeseriesPoint,
    TimeseriesQueryParams,
    TimeseriesResponse,
    Window,
    WindowQueryParams,
)


def resolve_window(params: WindowQueryParams, *, now: datetime, default_span: timedelta) -> Window:
    """Fill in missing bounds: ``to`` defaults to now, ``from`` to ``to - default_span``."""
    end = params.to_ts if params.to_ts is not None else now
    start = params.from_ts if params.from_ts is not None else end - default_span
    if start > end:
        raise UnprocessableError(
            "'from' is later than the end of the window",
            details={"start": start.isoformat(), "end": end.isoformat()},
        )
    return Window(start=start, end=end)


def error_rate_of(errors: int, total: int) -> float | None:
    return None if total == 0 else errors / total


def _empty_point(bucket_start: datetime) -> TimeseriesPoint:
    return TimeseriesPoint(
        bucket_start=bucket_start,
        total=0,
        errors=0,
        error_rate=None,
        avg_ms=None,
        p50_ms=None,
        p95_ms=None,
        p99_ms=None,
    )


class MetricsService:
    def __init__(self, session: Session, settings: Settings) -> None:
        self._settings = settings
        self._repo = MetricsRepository(session)
        self._services = ServiceRepository(session)

    def _prepare(
        self, params: ServicesSummaryQueryParams, service: str | None
    ) -> tuple[MetricsCriteria, Window, MetricsScope]:
        if service is not None and self._services.get_by_name(service) is None:
            raise NotFoundError(f"Service '{service}' not found")
        window = resolve_window(
            params,
            now=datetime.now(timezone.utc),
            default_span=timedelta(minutes=self._settings.default_metrics_window_minutes),
        )
        criteria = MetricsCriteria(
            start=window.start,
            end=window.end,
            service=service,
            environment=params.environment,
            route=params.route,
        )
        scope = MetricsScope(service=service, environment=params.environment, route=params.route)
        return criteria, window, scope

    def error_rate(self, params: MetricsQueryParams) -> ErrorRateResponse:
        criteria, window, scope = self._prepare(params, params.service)
        row = self._repo.aggregate(criteria)
        return ErrorRateResponse(
            window=window,
            scope=scope,
            total=row.total,
            errors=row.errors,
            error_rate=error_rate_of(row.errors, row.total),
        )

    def latency(self, params: MetricsQueryParams) -> LatencyResponse:
        criteria, window, scope = self._prepare(params, params.service)
        row = self._repo.aggregate(criteria)
        return LatencyResponse(
            window=window,
            scope=scope,
            count=row.latency_count,
            avg_ms=row.avg_ms,
            min_ms=row.min_ms,
            max_ms=row.max_ms,
            p50_ms=row.p50_ms,
            p95_ms=row.p95_ms,
            p99_ms=row.p99_ms,
        )

    def timeseries(self, params: TimeseriesQueryParams) -> TimeseriesResponse:
        criteria, window, scope = self._prepare(params, params.service)
        step = params.bucket.step
        n_points = math.ceil((window.end - window.start) / step)
        max_points = self._settings.max_timeseries_points
        if n_points > max_points:
            raise UnprocessableError(
                f"Window needs {n_points} buckets of {params.bucket.value}; the maximum is "
                f"{max_points}. Narrow the window or choose a larger bucket.",
                details={
                    "points": n_points,
                    "max_timeseries_points": max_points,
                    "bucket": params.bucket.value,
                },
            )

        by_start = {row.bucket_start: row for row in self._repo.timeseries(criteria, step)}
        points: list[TimeseriesPoint] = []
        for index in range(n_points):
            start = window.start + index * step
            row = by_start.get(start)
            if row is None:
                points.append(_empty_point(start))
            else:
                points.append(
                    TimeseriesPoint(
                        bucket_start=start,
                        total=row.total,
                        errors=row.errors,
                        error_rate=error_rate_of(row.errors, row.total),
                        avg_ms=row.avg_ms,
                        p50_ms=row.p50_ms,
                        p95_ms=row.p95_ms,
                        p99_ms=row.p99_ms,
                    )
                )
        return TimeseriesResponse(window=window, scope=scope, bucket=params.bucket, points=points)

    def services_summary(self, params: ServicesSummaryQueryParams) -> ServicesSummaryResponse:
        criteria, window, scope = self._prepare(params, None)
        items = [
            ServiceSummary(
                service=row.service,
                total=row.total,
                errors=row.errors,
                error_rate=error_rate_of(row.errors, row.total),
                p95_ms=row.p95_ms,
                last_event_at=row.last_event_at,
            )
            for row in self._repo.per_service(criteria)
        ]
        return ServicesSummaryResponse(window=window, scope=scope, items=items)
