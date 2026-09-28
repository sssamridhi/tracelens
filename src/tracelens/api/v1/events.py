"""Event ingestion and query endpoints."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, status

from tracelens.api.deps import DbDep, MetricsDep, SettingsDep
from tracelens.schemas.common import ErrorResponse
from tracelens.schemas.events import (
    EventBatchAccepted,
    EventBatchIn,
    EventOut,
    EventPage,
    EventQueryParams,
)
from tracelens.services.ingestion import IngestionService
from tracelens.services.queries import EventQueryService

router = APIRouter(prefix="/events", tags=["events"])


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=EventBatchAccepted,
    summary="Ingest a batch of events",
    responses={
        422: {
            "model": ErrorResponse,
            "description": "Invalid payload, unregistered service, or batch too large",
        },
    },
)
def ingest_events(
    batch: EventBatchIn, db: DbDep, settings: SettingsDep, metrics: MetricsDep
) -> EventBatchAccepted:
    """Store 1..N events atomically. Every ``service`` must already be registered."""
    ids = IngestionService(db, settings, metrics).ingest(batch)
    return EventBatchAccepted(accepted=len(ids), ids=ids)


@router.get(
    "",
    response_model=EventPage,
    summary="Search events (newest first)",
    responses={
        400: {"model": ErrorResponse, "description": "Malformed cursor"},
        422: {"model": ErrorResponse, "description": "Invalid filter or limit too large"},
    },
)
def search_events(
    params: Annotated[EventQueryParams, Query()], db: DbDep, settings: SettingsDep
) -> EventPage:
    return EventQueryService(db, settings).search(params)


@router.get(
    "/{event_id}",
    response_model=EventOut,
    summary="Get one event",
    responses={404: {"model": ErrorResponse}},
)
def get_event(event_id: UUID, db: DbDep, settings: SettingsDep) -> EventOut:
    return EventQueryService(db, settings).get(event_id)
