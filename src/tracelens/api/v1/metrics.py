"""Reliability metrics computed from stored events."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Query

from tracelens.api.deps import DbDep, SettingsDep
from tracelens.schemas.common import ErrorResponse
from tracelens.schemas.metrics import (
    ErrorRateResponse,
    LatencyResponse,
    MetricsQueryParams,
    ServicesSummaryQueryParams,
    ServicesSummaryResponse,
    TimeseriesQueryParams,
    TimeseriesResponse,
)
from tracelens.services.metrics import MetricsService

router = APIRouter(prefix="/metrics", tags=["metrics"])

_SCOPED_RESPONSES: dict[int | str, dict[str, Any]] = {
    404: {"model": ErrorResponse, "description": "Unknown service"},
    422: {"model": ErrorResponse, "description": "Invalid filter or window"},
}


@router.get(
    "/error-rate",
    response_model=ErrorRateResponse,
    summary="Error rate for a window",
    responses=_SCOPED_RESPONSES,
)
def error_rate(
    params: Annotated[MetricsQueryParams, Query()], db: DbDep, settings: SettingsDep
) -> ErrorRateResponse:
    """Errors are events with status_code >= 500 or level ERROR/CRITICAL."""
    return MetricsService(db, settings).error_rate(params)


@router.get(
    "/latency",
    response_model=LatencyResponse,
    summary="Latency statistics for a window",
    responses=_SCOPED_RESPONSES,
)
def latency(
    params: Annotated[MetricsQueryParams, Query()], db: DbDep, settings: SettingsDep
) -> LatencyResponse:
    """avg/min/max and p50/p95/p99 (``percentile_cont``) over events that carry latency_ms."""
    return MetricsService(db, settings).latency(params)


@router.get(
    "/timeseries",
    response_model=TimeseriesResponse,
    summary="Error rate and latency per time bucket",
    responses=_SCOPED_RESPONSES,
)
def timeseries(
    params: Annotated[TimeseriesQueryParams, Query()], db: DbDep, settings: SettingsDep
) -> TimeseriesResponse:
    """Buckets are aligned to the window start; empty buckets are returned with zero counts."""
    return MetricsService(db, settings).timeseries(params)


@router.get(
    "/services",
    response_model=ServicesSummaryResponse,
    summary="Per-service summary for a window",
    responses={422: _SCOPED_RESPONSES[422]},
)
def services_summary(
    params: Annotated[ServicesSummaryQueryParams, Query()], db: DbDep, settings: SettingsDep
) -> ServicesSummaryResponse:
    """Every registered service with its totals, error rate, p95 and last event time."""
    return MetricsService(db, settings).services_summary(params)
