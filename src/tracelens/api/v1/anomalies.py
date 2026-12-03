"""Anomaly detection endpoints."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query

from tracelens.api.deps import DbDep, MetricsDep, SettingsDep
from tracelens.schemas.anomalies import (
    AnomalyList,
    AnomalyOut,
    AnomalyQueryParams,
    BaselineOut,
    BaselineQueryParams,
    DetectionResponse,
)
from tracelens.schemas.common import ErrorResponse
from tracelens.services.anomalies import AnomalyDetector, AnomalyQueryService

router = APIRouter(prefix="/anomalies", tags=["anomalies"])


@router.get("", response_model=AnomalyList, summary="List detected anomalies (newest first)")
def list_anomalies(
    params: Annotated[AnomalyQueryParams, Query()], db: DbDep, settings: SettingsDep
) -> AnomalyList:
    return AnomalyQueryService(db, settings).search(params)


@router.get(
    "/baseline",
    response_model=BaselineOut,
    summary="Score the latest completed bucket against its baseline, without recording",
    responses={404: {"model": ErrorResponse}},
)
def baseline(
    params: Annotated[BaselineQueryParams, Query()],
    db: DbDep,
    settings: SettingsDep,
    metrics: MetricsDep,
) -> BaselineOut:
    """Explains what the detector sees right now: value, mean, stddev, score and
    why a bucket is or is not scorable. Handy for tuning the thresholds."""
    return AnomalyDetector(db, settings, metrics).baseline_for(params)


@router.post(
    "/detect",
    response_model=DetectionResponse,
    summary="Run anomaly detection for every service now",
)
def detect_now(db: DbDep, settings: SettingsDep, metrics: MetricsDep) -> DetectionResponse:
    """Same pass as the background tick; idempotent per bucket."""
    return AnomalyDetector(db, settings, metrics).detect()


@router.get(
    "/{anomaly_id}",
    response_model=AnomalyOut,
    summary="Get one anomaly",
    responses={404: {"model": ErrorResponse}},
)
def get_anomaly(anomaly_id: UUID, db: DbDep, settings: SettingsDep) -> AnomalyOut:
    return AnomalyQueryService(db, settings).get(anomaly_id)
