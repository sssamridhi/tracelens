"""Incident timeline endpoint."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query

from tracelens.api.deps import DbDep, SettingsDep
from tracelens.schemas.common import ErrorResponse
from tracelens.schemas.incidents import TimelineQueryParams, TimelineResponse
from tracelens.services.incidents import IncidentService

router = APIRouter(prefix="/incidents", tags=["incidents"])


@router.get(
    "/timeline",
    response_model=TimelineResponse,
    summary="Alerts fired/resolved and error events in one window, newest first",
    responses={404: {"model": ErrorResponse}, 422: {"model": ErrorResponse}},
)
def timeline(
    params: Annotated[TimelineQueryParams, Query()], db: DbDep, settings: SettingsDep
) -> TimelineResponse:
    """What happened to a service (or everything) in a window.

    Alerts from global rules (no service) are included when filtering by
    service, since they apply to it too.
    """
    return IncidentService(db, settings).timeline(params)
