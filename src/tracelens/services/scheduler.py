"""Background loop running inside the API process.

One asyncio task ticks every ``alert_evaluation_interval_seconds``; each tick
runs, in a worker thread with its own session: anomaly detection, alert
evaluation, webhook delivery and (every ``retention_purge_interval_minutes``)
the retention purge. Each job is switched by its own setting. Failures are
logged and counted; the loop keeps going. A separate worker process is a later
step; this is deliberately the simplest thing that is correct for a single API
instance.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time

import httpx2
from sqlalchemy.orm import Session, sessionmaker

from tracelens.core.config import Settings
from tracelens.observability.metrics import Metrics
from tracelens.services.alerting import AlertEvaluator
from tracelens.services.anomalies import AnomalyDetector
from tracelens.services.notifications import WebhookNotifier
from tracelens.services.retention import RetentionPurger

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


def run_retention_tick(session: Session, settings: Settings, metrics: Metrics) -> None:
    RetentionPurger(session, settings, metrics).run()


class BackgroundScheduler:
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
        self._last_purge: float | None = None
        self.ticks = 0
        self.errors = 0
        self.purges = 0

    @property
    def enabled(self) -> bool:
        return self._settings.alerting_enabled or self._settings.retention_enabled

    def start(self) -> None:
        if self._task is None and self.enabled:
            self._task = asyncio.create_task(self._run(), name="tracelens-scheduler")
            log.info(
                "scheduler started",
                extra={
                    "interval_seconds": self._settings.alert_evaluation_interval_seconds,
                    "alerting": self._settings.alerting_enabled,
                    "retention": self._settings.retention_enabled,
                },
            )

    async def stop(self) -> None:
        if self._task is None:
            return
        self._task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self._task
        self._task = None
        log.info("scheduler stopped", extra={"ticks": self.ticks, "errors": self.errors})

    async def _run(self) -> None:
        while True:
            await asyncio.to_thread(self._tick)
            await asyncio.sleep(self._settings.alert_evaluation_interval_seconds)

    def _purge_due(self) -> bool:
        if not self._settings.retention_enabled:
            return False
        interval = self._settings.retention_purge_interval_minutes * 60
        return self._last_purge is None or time.monotonic() - self._last_purge >= interval

    def _tick(self) -> None:
        session = self._session_factory()
        try:
            if self._settings.alerting_enabled:
                run_alerting_tick(session, self._settings, self._metrics, transport=self._transport)
            if self._purge_due():
                self._last_purge = time.monotonic()
                run_retention_tick(session, self._settings, self._metrics)
                self.purges += 1
        except Exception:
            self.errors += 1
            log.exception("scheduler tick failed")
        finally:
            session.close()
            self.ticks += 1
