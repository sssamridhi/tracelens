"""Event ingestion and query endpoints."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, WebSocket, status
from pydantic import ValidationError

from tracelens.api.deps import BroadcasterDep, DbDep, MetricsDep, SettingsDep
from tracelens.api.stream import stream_events
from tracelens.schemas.common import ErrorResponse
from tracelens.schemas.events import (
    EventBatchAccepted,
    EventBatchIn,
    EventOut,
    EventPage,
    EventQueryParams,
)
from tracelens.schemas.streaming import StreamFilter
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
    batch: EventBatchIn,
    db: DbDep,
    settings: SettingsDep,
    metrics: MetricsDep,
    broadcaster: BroadcasterDep,
) -> EventBatchAccepted:
    """Store 1..N events atomically. Every ``service`` must already be registered.

    Accepted events are also pushed to live ``/api/v1/events/stream`` subscribers.
    """
    ids = IngestionService(db, settings, metrics, broadcaster).ingest(batch)
    return EventBatchAccepted(accepted=len(ids), ids=ids)


@router.websocket("/stream")
async def stream(websocket: WebSocket) -> None:
    """Live feed of newly ingested events matching the query-string filters.

    Filters mirror ``GET /api/v1/events`` (``service``, ``environment``, ``level``,
    ``status_code``, ``status_class``, ``route``, ``method``, ``correlation_id``,
    ``trace_id``). Messages: ``subscribed`` once, then ``event`` and periodic
    ``heartbeat`` (carrying how many events were dropped for a slow client).
    Invalid filters close the socket with code 1008.
    """
    try:
        filters = StreamFilter(**dict(websocket.query_params))
    except ValidationError as exc:
        await websocket.close(code=1008, reason=exc.errors()[0]["msg"][:120])
        return
    await stream_events(websocket, filters)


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
