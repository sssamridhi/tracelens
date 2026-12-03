"""Webhook delivery for alert notifications (outbox pattern).

``AlertEvaluator`` writes ``notifications`` rows; this service POSTs the due
ones. A failed attempt schedules a retry with exponential backoff
(``base * 2**(attempts-1)``) until ``alert_webhook_max_attempts`` is reached,
after which the row is marked ``failed``. Because the schedule lives in the
database, a crash between attempts loses nothing, and retries happen on the
next evaluation tick (or an explicit ``POST /api/v1/alerts/evaluate``).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import httpx2
from sqlalchemy.orm import Session

from tracelens import __version__
from tracelens.core.config import Settings
from tracelens.db.models import Notification
from tracelens.observability.metrics import Metrics
from tracelens.repositories.alerts import NotificationRepository
from tracelens.schemas.alerts import DeliverySummary
from tracelens.services.alerting import to_alert_out, to_rule_out, utcnow

log = logging.getLogger(__name__)

EVENT_HEADER = "X-TraceLens-Event"


def build_payload(notification: Notification, *, sent_at: datetime) -> dict[str, Any]:
    instance = notification.instance
    return {
        "type": f"alert.{notification.kind}",
        "notification_id": str(notification.id),
        "sent_at": sent_at.isoformat(),
        "alert": to_alert_out(instance).model_dump(mode="json"),
        "rule": to_rule_out(instance.rule).model_dump(mode="json"),
    }


@dataclass
class WebhookNotifier:
    session: Session
    settings: Settings
    metrics: Metrics
    transport: httpx2.BaseTransport | None = None  # injected in tests

    def deliver_due(self, now: datetime | None = None) -> DeliverySummary:
        now = now or utcnow()
        repo = NotificationRepository(self.session)
        due = repo.due(now)
        summary = DeliverySummary(delivered=0, retrying=0, failed=0)
        if not due:
            return summary

        headers = {"User-Agent": f"tracelens/{__version__}", "Content-Type": "application/json"}
        with httpx2.Client(
            transport=self.transport,
            timeout=self.settings.alert_webhook_timeout_seconds,
            headers=headers,
        ) as client:
            for notification in due:
                self._attempt(client, notification, now, summary)
        self.session.commit()
        return summary

    def _attempt(
        self,
        client: httpx2.Client,
        notification: Notification,
        now: datetime,
        summary: DeliverySummary,
    ) -> None:
        notification.attempts += 1
        payload = build_payload(notification, sent_at=now)
        error: str | None = None
        status: int | None = None
        try:
            response = client.post(
                notification.url, json=payload, headers={EVENT_HEADER: notification.kind}
            )
            status = response.status_code
            if not 200 <= status < 300:
                error = f"webhook returned HTTP {status}"
        except httpx2.HTTPError as exc:
            error = f"{type(exc).__name__}: {exc}"[:1000]

        notification.response_status = status
        notification.last_error = error
        extra = {
            "notification_id": str(notification.id),
            "kind": notification.kind,
            "attempt": notification.attempts,
            "status": status,
        }
        if error is None:
            notification.status = "delivered"
            notification.delivered_at = now
            summary.delivered += 1
            self.metrics.record_notification("delivered")
            log.info("webhook delivered", extra=extra)
        elif notification.attempts >= self.settings.alert_webhook_max_attempts:
            notification.status = "failed"
            summary.failed += 1
            self.metrics.record_notification("failed")
            log.error("webhook failed permanently", extra={**extra, "error": error})
        else:
            delay = self.settings.alert_webhook_backoff_seconds * 2 ** (notification.attempts - 1)
            notification.next_attempt_at = now + timedelta(seconds=delay)
            summary.retrying += 1
            self.metrics.record_notification("retry")
            log.warning(
                "webhook attempt failed, will retry",
                extra={**extra, "error": error, "retry_in_seconds": delay},
            )
