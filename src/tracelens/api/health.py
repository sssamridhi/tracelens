"""Liveness and readiness probes (mounted at the root, outside the versioned API)."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from sqlalchemy import Engine, text
from sqlalchemy.exc import SQLAlchemyError

from tracelens import __version__
from tracelens.schemas.health import HealthResponse, ReadinessResponse

log = logging.getLogger(__name__)

router = APIRouter(tags=["health"])


@router.get("/health", response_model=HealthResponse, summary="Liveness probe")
def health() -> HealthResponse:
    """Always 200 while the process is up. Does not touch any dependency."""
    return HealthResponse(status="ok", version=__version__)


@router.get(
    "/ready",
    response_model=ReadinessResponse,
    summary="Readiness probe",
    responses={503: {"model": ReadinessResponse, "description": "A dependency is unavailable"}},
)
def ready(request: Request) -> JSONResponse:
    """200 only when the database answers a trivial query; otherwise 503."""
    engine: Engine = request.app.state.engine
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
    except SQLAlchemyError as exc:
        log.warning(
            "readiness check failed", extra={"check": "database", "error": type(exc).__name__}
        )
        body = ReadinessResponse(status="not_ready", checks={"database": "unavailable"})
        return JSONResponse(status_code=503, content=body.model_dump())
    body = ReadinessResponse(status="ready", checks={"database": "ok"})
    return JSONResponse(status_code=200, content=body.model_dump())
