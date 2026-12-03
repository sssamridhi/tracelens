"""Retention policy CRUD and purge endpoints."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Query, Response, status

from tracelens.api.deps import DbDep, MetricsDep, SettingsDep
from tracelens.schemas.common import ErrorResponse
from tracelens.schemas.retention import (
    PurgeResponse,
    RetentionPolicyCreate,
    RetentionPolicyList,
    RetentionPolicyOut,
    RetentionPolicyUpdate,
)
from tracelens.services.retention import RetentionPolicyService, RetentionPurger, to_policy_out

router = APIRouter(tags=["retention"])


@router.post(
    "/retention-policies",
    status_code=status.HTTP_201_CREATED,
    response_model=RetentionPolicyOut,
    summary="Create a retention policy for a scope",
    responses={409: {"model": ErrorResponse}, 422: {"model": ErrorResponse}},
)
def create_policy(
    payload: RetentionPolicyCreate, db: DbDep, settings: SettingsDep
) -> RetentionPolicyOut:
    """Omit ``service`` and ``environment`` for a global policy. The most specific
    matching policy governs an event."""
    return to_policy_out(RetentionPolicyService(db, settings).create(payload))


@router.get("/retention-policies", response_model=RetentionPolicyList, summary="List policies")
def list_policies(db: DbDep, settings: SettingsDep) -> RetentionPolicyList:
    return RetentionPolicyService(db, settings).list_all()


@router.get(
    "/retention-policies/{policy_id}",
    response_model=RetentionPolicyOut,
    responses={404: {"model": ErrorResponse}},
    summary="Get a policy",
)
def get_policy(policy_id: UUID, db: DbDep, settings: SettingsDep) -> RetentionPolicyOut:
    return to_policy_out(RetentionPolicyService(db, settings).get(policy_id))


@router.patch(
    "/retention-policies/{policy_id}",
    response_model=RetentionPolicyOut,
    responses={404: {"model": ErrorResponse}},
    summary="Change a policy's retention period",
)
def update_policy(
    policy_id: UUID, payload: RetentionPolicyUpdate, db: DbDep, settings: SettingsDep
) -> RetentionPolicyOut:
    return to_policy_out(RetentionPolicyService(db, settings).update(policy_id, payload))


@router.delete(
    "/retention-policies/{policy_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={404: {"model": ErrorResponse}},
    summary="Delete a policy",
)
def delete_policy(policy_id: UUID, db: DbDep, settings: SettingsDep) -> Response:
    RetentionPolicyService(db, settings).delete(policy_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/retention/purge",
    response_model=PurgeResponse,
    summary="Purge events older than their retention period now",
)
def purge(
    db: DbDep,
    settings: SettingsDep,
    metrics: MetricsDep,
    dry_run: bool = Query(False, description="Count what would be deleted without deleting."),
) -> PurgeResponse:
    """The scheduler runs this every ``TRACELENS_RETENTION_PURGE_INTERVAL_MINUTES``."""
    return RetentionPurger(db, settings, metrics).run(dry_run=dry_run)
