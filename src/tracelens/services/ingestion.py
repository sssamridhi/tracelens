"""Event ingestion use-case: validate a batch against the registry and persist it."""

from __future__ import annotations

import logging
from uuid import UUID, uuid4

from sqlalchemy.orm import Session

from tracelens.core.config import Settings
from tracelens.core.exceptions import UnprocessableError
from tracelens.db.models import Event
from tracelens.observability.metrics import IngestOutcome, Metrics
from tracelens.repositories.events import EventRepository
from tracelens.repositories.services import ServiceRepository
from tracelens.schemas.events import EventBatchIn
from tracelens.services.queries import to_event_out
from tracelens.streaming.broadcaster import Broadcaster

log = logging.getLogger(__name__)


class IngestionService:
    def __init__(
        self,
        session: Session,
        settings: Settings,
        metrics: Metrics,
        broadcaster: Broadcaster | None = None,
    ) -> None:
        self._session = session
        self._settings = settings
        self._metrics = metrics
        self._broadcaster = broadcaster
        self._services = ServiceRepository(session)
        self._events = EventRepository(session)

    def ingest(self, batch: EventBatchIn) -> list[UUID]:
        """Persist a batch atomically. Either every event is stored or none is."""
        received = len(batch.events)
        max_size = self._settings.max_batch_size
        if received > max_size:
            self._metrics.record_batch(IngestOutcome.rejected_too_large)
            raise UnprocessableError(
                f"Batch of {received} events exceeds the maximum of {max_size}",
                details={"max_batch_size": max_size, "received": received},
            )

        names = {event.service for event in batch.events}
        known = self._services.get_by_names(names)
        unknown = sorted(names - known.keys())
        if unknown:
            self._metrics.record_batch(IngestOutcome.rejected_unknown_service)
            raise UnprocessableError(
                "Batch references unregistered service(s); register them first "
                "via POST /api/v1/services",
                details={"unknown_services": unknown},
            )

        rows = [
            Event(
                id=uuid4(),
                timestamp=event.timestamp,
                service_id=known[event.service].id,
                environment=event.environment,
                route=event.route,
                method=event.method.value if event.method is not None else None,
                status_code=event.status_code,
                latency_ms=event.latency_ms,
                level=event.level.value,
                message=event.message,
                correlation_id=event.correlation_id,
                trace_id=event.trace_id,
                span_id=event.span_id,
            )
            for event in batch.events
        ]
        self._events.add_all(rows)
        self._session.commit()

        if self._broadcaster is not None:
            # Rows carry their joined service; dump once, in the shape the stream sends.
            self._broadcaster.publish([to_event_out(row).model_dump(mode="json") for row in rows])
            self._metrics.record_stream_published(len(rows))

        self._metrics.record_batch(IngestOutcome.accepted)
        for event in batch.events:
            self._metrics.record_event(
                service=event.service,
                environment=event.environment,
                status_code=event.status_code,
                level=event.level.value,
                latency_ms=event.latency_ms,
            )
        log.info("events ingested", extra={"count": len(rows), "services": sorted(names)})
        return [row.id for row in rows]
