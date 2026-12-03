"""Read-side use-cases for the events timeline."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy.orm import Session

from tracelens.core.config import Settings
from tracelens.core.exceptions import NotFoundError, UnprocessableError
from tracelens.db.models import Event
from tracelens.repositories.events import EventRepository, EventSearch
from tracelens.schemas.events import EventLevel, EventOut, EventPage, EventQueryParams
from tracelens.schemas.pagination import Cursor


def to_event_out(event: Event) -> EventOut:
    return EventOut(
        id=event.id,
        timestamp=event.timestamp,
        received_at=event.received_at,
        service=event.service.name,
        environment=event.environment,
        route=event.route,
        method=event.method,
        status_code=event.status_code,
        latency_ms=event.latency_ms,
        level=EventLevel(event.level),
        message=event.message,
        correlation_id=event.correlation_id,
        trace_id=event.trace_id,
        span_id=event.span_id,
    )


class EventQueryService:
    def __init__(self, session: Session, settings: Settings) -> None:
        self._settings = settings
        self._repo = EventRepository(session)

    def get(self, event_id: UUID) -> EventOut:
        event = self._repo.get(event_id)
        if event is None:
            raise NotFoundError(f"Event '{event_id}' not found")
        return to_event_out(event)

    def search(self, params: EventQueryParams) -> EventPage:
        limit = params.limit if params.limit is not None else self._settings.default_page_size
        max_limit = self._settings.max_page_size
        if limit > max_limit:
            raise UnprocessableError(
                f"limit must be at most {max_limit}", details={"max_page_size": max_limit}
            )

        criteria = EventSearch(
            service=params.service,
            environment=params.environment,
            level=params.level.value if params.level is not None else None,
            status_code=params.status_code,
            status_range=params.status_class.bounds if params.status_class is not None else None,
            route=params.route,
            method=params.method.value if params.method is not None else None,
            correlation_id=params.correlation_id,
            trace_id=params.trace_id,
            from_ts=params.from_ts,
            to_ts=params.to_ts,
            cursor=Cursor.decode(params.cursor) if params.cursor else None,
            limit=limit,
        )
        rows = self._repo.search(criteria)

        has_more = len(rows) > limit
        rows = rows[:limit]
        next_cursor = None
        if has_more:
            last = rows[-1]
            next_cursor = Cursor(timestamp=last.timestamp, id=last.id).encode()

        return EventPage(items=[to_event_out(row) for row in rows], next_cursor=next_cursor)
