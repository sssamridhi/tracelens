"""Background alert evaluation loop, running inside the API process.

One asyncio task ticks every ``alert_evaluation_interval_seconds``; each tick
runs the (synchronous, SQLAlchemy) evaluation and webhook delivery in a worker
thread with its own session. Failures are logged and counted; the loop keeps
going. A separate worker process is a later milestone; this is deliberately
the simplest thing that is correct for a single API instance.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging

import httpx2
from sqlalchemy.orm import Session, sessionmaker

from tracelens.core.config import Settings
from tracelens.observability.metrics import Metrics
from tracelens.services.alerting import AlertEvaluator
from tracelens.services.anomalies import AnomalyDetector
from tracelens.services.notifications import WebhookNotifier

log = logging.getLogger(__name__)


def run_alerting_tick(
    session: Session,
    settings: Settings,
    metrics: Metrics,
    *,
    transport: httpx2.BaseTransport | None = None,
) -> None:
    """Detect anomalies, evaluate all rules, then deliver whatever notifications are due."""
    if settings.anomaly_detection_enabled:
        AnomalyDetector(session, settings, metrics).detect()
    AlertEvaluator(session, settings, metrics).evaluate()
    WebhookNotifier(session, settings, metrics, transport=transport).deliver_due()


class AlertScheduler:
    def __init__(
        self,
        session_factory: sessionmaker[Session],
        settings: Settings,
        metrics: Metrics,
        *,
        transport: httpx2.BaseTransport | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._settings = settings
        self._metrics = metrics
        self._transport = transport
        self._task: asyncio.Task[None] | None = None
        self.ticks = 0
        self.errors = 0

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._run(), name="tracelens-alert-scheduler")
            log.info(
                "alert scheduler started",
                extra={"interval_seconds": self._settings.alert_evaluation_interval_seconds},
            )

    async def stop(self) -> None:
        if self._task is None:
            return
        self._task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self._task
        self._task = None
        log.info("alert scheduler stopped", extra={"ticks": self.ticks, "errors": self.errors})

    async def _run(self) -> None:
        while True:
            await asyncio.to_thread(self._tick)
            await asyncio.sleep(self._settings.alert_evaluation_interval_seconds)

    def _tick(self) -> None:
        session = self._session_factory()
        try:
            run_alerting_tick(session, self._settings, self._metrics, transport=self._transport)
        except Exception:
            self.errors += 1
            log.exception("alert evaluation tick failed")
        finally:
            session.close()
            self.ticks += 1
