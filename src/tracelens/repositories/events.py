"""Data access for the ``events`` table."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import bindparam, select, tuple_
from sqlalchemy.orm import Session, contains_eager

from tracelens.db.models import Event, Service
from tracelens.repositories.metrics import IS_ERROR
from tracelens.schemas.pagination import Cursor


@dataclass(frozen=True)
class EventSearch:
    """Filter criteria for a timeline query. ``from_ts`` is inclusive, ``to_ts`` exclusive."""

    service: str | None = None
    environment: str | None = None
    level: str | None = None
    status_code: int | None = None
    status_range: tuple[int, int] | None = None
    route: str | None = None
    method: str | None = None
    correlation_id: str | None = None
    trace_id: str | None = None
    from_ts: datetime | None = None
    to_ts: datetime | None = None
    cursor: Cursor | None = None
    limit: int = 100
    errors_only: bool = False  # status >= 500 or level ERROR/CRITICAL (see IS_ERROR)


class EventRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def add_all(self, events: Sequence[Event]) -> None:
        self._session.add_all(events)
        self._session.flush()

    def get(self, event_id: UUID) -> Event | None:
        return self._session.get(Event, event_id)

    def search(self, criteria: EventSearch) -> list[Event]:
        """Return newest-first events matching ``criteria``.

        Fetches ``limit + 1`` rows so the caller can tell whether another page
        exists without a separate COUNT query.
        """
        stmt = select(Event).join(Event.service).options(contains_eager(Event.service))

        if criteria.service is not None:
            stmt = stmt.where(Service.name == criteria.service)
        if criteria.environment is not None:
            stmt = stmt.where(Event.environment == criteria.environment)
        if criteria.level is not None:
            stmt = stmt.where(Event.level == criteria.level)
        if criteria.status_code is not None:
            stmt = stmt.where(Event.status_code == criteria.status_code)
        if criteria.status_range is not None:
            low, high = criteria.status_range
            stmt = stmt.where(Event.status_code >= low, Event.status_code <= high)
        if criteria.route is not None:
            stmt = stmt.where(Event.route == criteria.route)
        if criteria.method is not None:
            stmt = stmt.where(Event.method == criteria.method)
        if criteria.correlation_id is not None:
            stmt = stmt.where(Event.correlation_id == criteria.correlation_id)
        if criteria.trace_id is not None:
            stmt = stmt.where(Event.trace_id == criteria.trace_id)
        if criteria.from_ts is not None:
            stmt = stmt.where(Event.timestamp >= criteria.from_ts)
        if criteria.to_ts is not None:
            stmt = stmt.where(Event.timestamp < criteria.to_ts)
        if criteria.errors_only:
            stmt = stmt.where(IS_ERROR)
        if criteria.cursor is not None:
            # Row-value comparison matches the ORDER BY below, so PostgreSQL can
            # continue the scan from the cursor position using the index.
            position = tuple_(
                bindparam("cursor_ts", criteria.cursor.timestamp, type_=Event.timestamp.type),
                bindparam("cursor_id", criteria.cursor.id, type_=Event.id.type),
            )
            stmt = stmt.where(tuple_(Event.timestamp, Event.id) < position)

        stmt = stmt.order_by(Event.timestamp.desc(), Event.id.desc()).limit(criteria.limit + 1)
        return list(self._session.scalars(stmt).all())
