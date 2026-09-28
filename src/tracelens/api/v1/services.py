"""Service registration endpoints."""

from __future__ import annotations

from fastapi import APIRouter, status

from tracelens.api.deps import DbDep
from tracelens.schemas.common import ErrorResponse
from tracelens.schemas.services import ServiceCreate, ServiceList, ServiceOut
from tracelens.services.registry import ServiceRegistry

router = APIRouter(prefix="/services", tags=["services"])


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=ServiceOut,
    summary="Register a service",
    responses={
        409: {"model": ErrorResponse, "description": "A service with this name already exists"},
        422: {"model": ErrorResponse, "description": "Invalid payload"},
    },
)
def register_service(payload: ServiceCreate, db: DbDep) -> ServiceOut:
    service = ServiceRegistry(db).register(payload)
    return ServiceOut.model_validate(service)


@router.get("", response_model=ServiceList, summary="List registered services")
def list_services(db: DbDep) -> ServiceList:
    services, total = ServiceRegistry(db).list_all()
    return ServiceList(items=[ServiceOut.model_validate(s) for s in services], total=total)


@router.get(
    "/{name}",
    response_model=ServiceOut,
    summary="Get a service by name",
    responses={404: {"model": ErrorResponse}},
)
def get_service(name: str, db: DbDep) -> ServiceOut:
    return ServiceOut.model_validate(ServiceRegistry(db).get(name))
