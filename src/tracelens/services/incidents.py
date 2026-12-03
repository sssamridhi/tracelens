"""Incident timeline use-case."""

from __future__ import annotations

from datetime import timedelta
from uuid import UUID

from sqlalchemy.orm import Session

from tracelens.core.config import Settings
from tracelens.core.exceptions import NotFoundError, UnprocessableError
from tracelens.repositories.alerts import AlertInstanceRepository
from tracelens.repositories.anomalies import AnomalyRepository
from tracelens.repositories.events import EventRepository, EventSearch
from tracelens.repositories.services import ServiceRepository
from tracelens.schemas.incidents import (
    TimelineItem,
    TimelineItemType,
    TimelineQueryParams,
    TimelineResponse,
    TimelineSummary,
)
from tracelens.services.alerting import to_alert_out, utcnow
from tracelens.services.anomalies import to_anomaly_out
from tracelens.services.metrics import resolve_window
from tracelens.services.queries import to_event_out


class IncidentService:
    def __init__(self, session: Session, settings: Settings) -> None:
        self._settings = settings
        self._services = ServiceRepository(session)
        self._alerts = AlertInstanceRepository(session)
        self._anomalies = AnomalyRepository(session)
        self._events = EventRepository(session)

    def timeline(self, params: TimelineQueryParams) -> TimelineResponse:
        limit = params.limit if params.limit is not None else self._settings.max_timeline_items
        max_items = self._settings.max_timeline_items
        if limit > max_items:
            raise UnprocessableError(
                f"limit must be at most {max_items}", details={"max_timeline_items": max_items}
            )
        window = resolve_window(
            params,
            now=utcnow(),
            default_span=timedelta(minutes=self._settings.default_metrics_window_minutes),
        )
        service_id: UUID | None = None
        if params.service is not None:
            service = self._services.get_by_name(params.service)
            if service is None:
                raise NotFoundError(f"Service '{params.service}' not found")
            service_id = service.id

        items: list[TimelineItem] = []
        fired = resolved = 0
        for instance in self._alerts.fired_or_resolved_between(
            window.start, window.end, service_id=service_id
        ):
            alert = to_alert_out(instance)
            if instance.fired_at is not None and window.start <= instance.fired_at < window.end:
                items.append(
                    TimelineItem(
                        at=instance.fired_at, type=TimelineItemType.alert_fired, alert=alert
                    )
                )
                fired += 1
            if (
                instance.fired_at is not None
                and instance.resolved_at is not None
                and window.start <= instance.resolved_at < window.end
            ):
                items.append(
                    TimelineItem(
                        at=instance.resolved_at, type=TimelineItemType.alert_resolved, alert=alert
                    )
                )
                resolved += 1

        anomalies = self._anomalies.between(window.start, window.end, service_id=service_id)
        for anomaly in anomalies:
            items.append(
                TimelineItem(
                    at=anomaly.bucket_start,
                    type=TimelineItemType.anomaly,
                    anomaly=to_anomaly_out(anomaly),
                )
            )

        # Error events, newest first; fetch one extra to detect truncation.
        events = self._events.search(
            EventSearch(
                service=params.service,
                environment=params.environment,
                from_ts=window.start,
                to_ts=window.end,
                limit=limit,
                errors_only=True,
            )
        )
        truncated = len(events) > limit
        events = events[:limit]
        for event in events:
            items.append(
                TimelineItem(
                    at=event.timestamp, type=TimelineItemType.event, event=to_event_out(event)
                )
            )

        items.sort(key=lambda item: item.at, reverse=True)
        if len(items) > limit:
            truncated = True
            items = items[:limit]
        return TimelineResponse(
            window=window,
            service=params.service,
            environment=params.environment,
            items=items,
            summary=TimelineSummary(
                alerts_fired=fired,
                alerts_resolved=resolved,
                error_events=len(events),
                anomalies=len(anomalies),
            ),
            truncated=truncated,
        )
