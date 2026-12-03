"""Alert instance endpoints and the on-demand evaluation trigger."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, Request

from tracelens.api.deps import DbDep, MetricsDep, SettingsDep
from tracelens.schemas.alerts import AlertDetail, AlertList, AlertQueryParams, EvaluationResponse
from tracelens.schemas.common import ErrorResponse
from tracelens.services.alerting import AlertEvaluator, AlertQueryService
from tracelens.services.notifications import WebhookNotifier

router = APIRouter(prefix="/alerts", tags=["alerts"])


@router.get("", response_model=AlertList, summary="List alert instances (newest first)")
def list_alerts(
    params: Annotated[AlertQueryParams, Query()], db: DbDep, settings: SettingsDep
) -> AlertList:
    return AlertQueryService(db, settings).search(params)


@router.post(
    "/evaluate",
    response_model=EvaluationResponse,
    summary="Evaluate every enabled rule now and deliver due notifications",
)
def evaluate_now(
    request: Request, db: DbDep, settings: SettingsDep, metrics: MetricsDep
) -> EvaluationResponse:
    """Runs the same pass as the background scheduler, synchronously.

    Useful right after creating a rule, in CI, or when the scheduler is disabled
    (``TRACELENS_ALERTING_ENABLED=false``).
    """
    evaluation = AlertEvaluator(db, settings, metrics).evaluate()
    delivery = WebhookNotifier(
        db, settings, metrics, transport=request.app.state.webhook_transport
    ).deliver_due(evaluation.evaluated_at)
    return EvaluationResponse(
        evaluated_at=evaluation.evaluated_at,
        rules_evaluated=evaluation.rules_evaluated,
        transitions=evaluation.transitions,
        notifications=delivery,
    )


@router.get(
    "/{alert_id}",
    response_model=AlertDetail,
    summary="Get one alert with its notification log",
    responses={404: {"model": ErrorResponse}},
)
def get_alert(alert_id: UUID, db: DbDep, settings: SettingsDep) -> AlertDetail:
    return AlertQueryService(db, settings).get(alert_id)
