"""Alert rule CRUD endpoints."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Response, status

from tracelens.api.deps import DbDep
from tracelens.schemas.alerts import AlertRuleCreate, AlertRuleList, AlertRuleOut, AlertRuleUpdate
from tracelens.schemas.common import ErrorResponse
from tracelens.services.alerting import AlertRuleService, to_rule_out

router = APIRouter(prefix="/alert-rules", tags=["alerts"])


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=AlertRuleOut,
    summary="Create an alert rule",
    responses={
        409: {"model": ErrorResponse, "description": "A rule with this name already exists"},
        422: {"model": ErrorResponse, "description": "Invalid payload or unregistered service"},
    },
)
def create_rule(payload: AlertRuleCreate, db: DbDep) -> AlertRuleOut:
    """The rule fires when the metric exceeds ``threshold`` for ``for_minutes``.

    Rules are evaluated every ``TRACELENS_ALERT_EVALUATION_INTERVAL_SECONDS``
    and on demand via ``POST /api/v1/alerts/evaluate``.
    """
    return to_rule_out(AlertRuleService(db).create(payload))


@router.get("", response_model=AlertRuleList, summary="List alert rules")
def list_rules(db: DbDep) -> AlertRuleList:
    rules = AlertRuleService(db).list_all()
    return AlertRuleList(items=[to_rule_out(r) for r in rules], total=len(rules))


@router.get(
    "/{rule_id}",
    response_model=AlertRuleOut,
    summary="Get an alert rule",
    responses={404: {"model": ErrorResponse}},
)
def get_rule(rule_id: UUID, db: DbDep) -> AlertRuleOut:
    return to_rule_out(AlertRuleService(db).get(rule_id))


@router.patch(
    "/{rule_id}",
    response_model=AlertRuleOut,
    summary="Update an alert rule",
    responses={404: {"model": ErrorResponse}, 422: {"model": ErrorResponse}},
)
def update_rule(rule_id: UUID, payload: AlertRuleUpdate, db: DbDep) -> AlertRuleOut:
    return to_rule_out(AlertRuleService(db).update(rule_id, payload))


@router.delete(
    "/{rule_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete an alert rule and its alert history",
    responses={404: {"model": ErrorResponse}},
)
def delete_rule(rule_id: UUID, db: DbDep) -> Response:
    AlertRuleService(db).delete(rule_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
