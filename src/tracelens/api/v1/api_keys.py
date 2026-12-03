"""Per-service ingest API keys (management API; admin token required when configured)."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, status

from tracelens.api.deps import DbDep
from tracelens.schemas.api_keys import ApiKeyCreate, ApiKeyCreated, ApiKeyList, ApiKeyOut
from tracelens.schemas.common import ErrorResponse
from tracelens.services.api_keys import ApiKeyService

router = APIRouter(prefix="/services/{name}/api-keys", tags=["api-keys"])


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=ApiKeyCreated,
    summary="Issue an ingest API key for a service",
    responses={404: {"model": ErrorResponse}, 422: {"model": ErrorResponse}},
)
def create_api_key(name: str, payload: ApiKeyCreate, db: DbDep) -> ApiKeyCreated:
    """The response is the only time the full key is visible: only its hash is stored."""
    return ApiKeyService(db).create(name, payload)


@router.get(
    "",
    response_model=ApiKeyList,
    summary="List a service's API keys (prefixes only)",
    responses={404: {"model": ErrorResponse}},
)
def list_api_keys(name: str, db: DbDep) -> ApiKeyList:
    return ApiKeyService(db).list_for(name)


@router.delete(
    "/{key_id}",
    response_model=ApiKeyOut,
    summary="Revoke an API key",
    responses={404: {"model": ErrorResponse}},
)
def revoke_api_key(name: str, key_id: UUID, db: DbDep) -> ApiKeyOut:
    """Revocation takes effect on the next request; the row is kept for audit."""
    return ApiKeyService(db).revoke(name, key_id)
