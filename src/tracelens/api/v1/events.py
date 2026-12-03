"""Event ingestion and query endpoints."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, WebSocket, status
from pydantic import ValidationError

from tracelens.api.auth import AdminDep, IngestPrincipalDep, admin_token_matches
from tracelens.api.deps import BroadcasterDep, DbDep, MetricsDep, RateLimiterDep, SettingsDep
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
from tracelens.services.ingestion import IngestionService, check_rate_limit
from tracelens.services.queries import EventQueryService

router = APIRouter(prefix="/events", tags=["events"])


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=EventBatchAccepted,
    summary="Ingest a batch of events",
    responses={
        401: {"model": ErrorResponse, "description": "API key missing (when required) or invalid"},
        403: {"model": ErrorResponse, "description": "The key belongs to another service"},
        413: {"model": ErrorResponse, "description": "Request body too large"},
        422: {
            "model": ErrorResponse,
            "description": "Invalid payload, unregistered service, or batch too large",
        },
        429: {"model": ErrorResponse, "description": "Rate limit exceeded (see Retry-After)"},
    },
)
def ingest_events(
    batch: EventBatchIn,
    principal: IngestPrincipalDep,
    limiter: RateLimiterDep,
    db: DbDep,
    settings: SettingsDep,
    metrics: MetricsDep,
    broadcaster: BroadcasterDep,
) -> EventBatchAccepted:
    """Store 1..N events atomically. Every ``service`` must already be registered.

    Authenticate with ``X-API-Key`` (a key issued for the service the events
    belong to). Without a key the batch is accepted only when
    ``TRACELENS_INGEST_AUTH_REQUIRED`` is off (the default outside production).
    Accepted events are also pushed to live ``/api/v1/events/stream`` subscribers.
    """
    check_rate_limit(limiter, metrics, principal.rate_key, len(batch.events))
    service = IngestionService(db, settings, metrics, broadcaster)
    ids = service.ingest(batch, allowed_service=principal.service_name)
    return EventBatchAccepted(accepted=len(ids), ids=ids)


@router.websocket("/stream")
async def stream(websocket: WebSocket) -> None:
    """Live feed of newly ingested events matching the query-string filters.

    Filters mirror ``GET /api/v1/events`` (``service``, ``environment``, ``level``,
    ``status_code``, ``status_class``, ``route``, ``method``, ``correlation_id``,
    ``trace_id``). Messages: ``subscribed`` once, then ``event`` and periodic
    ``heartbeat`` (carrying how many events were dropped for a slow client).
    Invalid filters close the socket with code 1008. When an admin token is
    configured it must be sent as ``Authorization: Bearer ...`` on the handshake.
    """
    authorization = websocket.headers.get("authorization")
    if not admin_token_matches(websocket.app.state.settings, authorization):
        await websocket.close(code=1008, reason="admin token required")
        return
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
    params: Annotated[EventQueryParams, Query()],
    db: DbDep,
    settings: SettingsDep,
    _admin: Annotated[None, AdminDep],
) -> EventPage:
    return EventQueryService(db, settings).search(params)


@router.get(
    "/{event_id}",
    response_model=EventOut,
    summary="Get one event",
    responses={404: {"model": ErrorResponse}},
)
def get_event(
    event_id: UUID, db: DbDep, settings: SettingsDep, _admin: Annotated[None, AdminDep]
) -> EventOut:
    return EventQueryService(db, settings).get(event_id)
