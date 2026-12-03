"""Prometheus instrumentation.

A ``Metrics`` object owns a private ``CollectorRegistry`` so several app
instances (for example in tests) can coexist in one process. ``create_app``
builds one, stores it on ``app.state.metrics`` and ``GET /metrics`` renders it.

Families (all prefixed ``tracelens_``):

* ``info{version}``                                            build information
* ``http_requests_total{method,route,status}``                 requests handled by this API
* ``http_request_duration_seconds{method,route}``              request latency histogram
* ``http_requests_in_progress``                                gauge, includes the scrape itself
* ``ingest_batches_total{outcome}``                            accepted / rejected batches
* ``events_ingested_total{service,environment,status_class,error}``
* ``event_latency_seconds{service,environment}``               histogram of ingested latency_ms
* ``db_pool_connections{state}``                               live SQLAlchemy pool state

``route`` is always a route template such as ``/api/v1/events/{event_id}``,
never the raw path, so label cardinality stays bounded. The ``error`` label
uses the same definition as ``repositories.metrics.IS_ERROR``.
"""

from __future__ import annotations

from collections.abc import Iterator
from enum import Enum

from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    Info,
    generate_latest,
)
from prometheus_client.core import GaugeMetricFamily
from prometheus_client.registry import Collector
from sqlalchemy import Engine
from sqlalchemy.pool import QueuePool

HTTP_DURATION_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0)
EVENT_LATENCY_BUCKETS = (
    0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0,
)  # fmt: skip
ERROR_LEVELS = frozenset({"ERROR", "CRITICAL"})
EXPOSITION_CONTENT_TYPE = CONTENT_TYPE_LATEST


class IngestOutcome(str, Enum):
    accepted = "accepted"
    rejected_unknown_service = "rejected_unknown_service"
    rejected_too_large = "rejected_too_large"
    rejected_unauthenticated = "rejected_unauthenticated"
    rejected_forbidden = "rejected_forbidden"  # key belongs to another service
    rejected_rate_limited = "rejected_rate_limited"


def is_error(status_code: int | None, level: str) -> bool:
    """Python twin of ``repositories.metrics.IS_ERROR``; an integration test keeps them in sync."""
    return (status_code is not None and status_code >= 500) or level in ERROR_LEVELS


def status_class(status_code: int | None) -> str:
    return "none" if status_code is None else f"{status_code // 100}xx"


class DbPoolCollector(Collector):
    """Reads the engine's pool on every scrape instead of sampling on a timer."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def collect(self) -> Iterator[GaugeMetricFamily]:
        family = GaugeMetricFamily(
            "tracelens_db_pool_connections",
            "SQLAlchemy connection pool state. overflow is connections beyond pool_size "
            "(negative while the pool has not yet filled).",
            labels=["state"],
        )
        pool = self._engine.pool
        if isinstance(pool, QueuePool):
            family.add_metric(["size"], pool.size())
            family.add_metric(["checked_in"], pool.checkedin())
            family.add_metric(["checked_out"], pool.checkedout())
            family.add_metric(["overflow"], pool.overflow())
        yield family


class Metrics:
    def __init__(self, *, version: str, registry: CollectorRegistry | None = None) -> None:
        self.registry = registry if registry is not None else CollectorRegistry()
        reg = self.registry

        self.info = Info("tracelens", "TraceLens build information", registry=reg)
        self.info.info({"version": version})

        self.http_requests = Counter(
            "tracelens_http_requests",
            "HTTP requests handled by the TraceLens API",
            ["method", "route", "status"],
            registry=reg,
        )
        self.http_duration = Histogram(
            "tracelens_http_request_duration_seconds",
            "HTTP request duration in seconds",
            ["method", "route"],
            buckets=HTTP_DURATION_BUCKETS,
            registry=reg,
        )
        self.http_in_progress = Gauge(
            "tracelens_http_requests_in_progress",
            "HTTP requests currently being handled (the scrape counts itself)",
            registry=reg,
        )

        self.ingest_batches = Counter(
            "tracelens_ingest_batches", "Ingest batches by outcome", ["outcome"], registry=reg
        )
        for outcome in IngestOutcome:  # expose every outcome from zero so rate() works
            self.ingest_batches.labels(outcome=outcome.value)

        self.events_ingested = Counter(
            "tracelens_events_ingested",
            "Events accepted by the ingest API. error follows the same definition as the "
            "metrics API: status_code >= 500 or level ERROR/CRITICAL.",
            ["service", "environment", "status_class", "error"],
            registry=reg,
        )
        self.event_latency = Histogram(
            "tracelens_event_latency_seconds",
            "Reported latency_ms of ingested events, in seconds",
            ["service", "environment"],
            buckets=EVENT_LATENCY_BUCKETS,
            registry=reg,
        )

        self.alert_evaluations = Counter(
            "tracelens_alert_evaluations",
            "Alert evaluation passes by outcome",
            ["outcome"],
            registry=reg,
        )
        for evaluation_outcome in ("ok", "error"):
            self.alert_evaluations.labels(outcome=evaluation_outcome)
        self.alert_transitions = Counter(
            "tracelens_alert_transitions",
            "Alert instance state transitions by destination state",
            ["to_state"],
            registry=reg,
        )
        for state in ("pending", "firing", "resolved"):
            self.alert_transitions.labels(to_state=state)
        self.alerts_firing = Gauge(
            "tracelens_alerts_firing",
            "Alert instances currently in the firing state (updated after each evaluation)",
            registry=reg,
        )
        self.alert_notifications = Counter(
            "tracelens_alert_notifications",
            "Webhook delivery attempts by outcome",
            ["outcome"],
            registry=reg,
        )
        for delivery_outcome in ("delivered", "retry", "failed"):
            self.alert_notifications.labels(outcome=delivery_outcome)

        self.anomaly_detections = Counter(
            "tracelens_anomaly_detections",
            "Anomaly detection passes by outcome",
            ["outcome"],
            registry=reg,
        )
        for detection_outcome in ("ok", "error"):
            self.anomaly_detections.labels(outcome=detection_outcome)
        self.anomalies_detected = Counter(
            "tracelens_anomalies_detected",
            "Anomalies recorded, by metric",
            ["metric"],
            registry=reg,
        )
        for anomaly_metric in ("error_rate", "p95_latency_ms"):
            self.anomalies_detected.labels(metric=anomaly_metric)

        self.stream_subscribers = Gauge(
            "tracelens_stream_subscribers",
            "Open WebSocket subscriptions to the live event stream",
            registry=reg,
        )
        self.stream_published = Counter(
            "tracelens_stream_events_published",
            "Events handed to the live stream after ingestion",
            registry=reg,
        )
        self.stream_dropped = Counter(
            "tracelens_stream_events_dropped",
            "Events dropped because a subscriber's queue was full",
            registry=reg,
        )
        self.retention_purges = Counter(
            "tracelens_retention_purges",
            "Retention purge runs by outcome",
            ["outcome"],
            registry=reg,
        )
        for purge_outcome in ("ok", "error"):
            self.retention_purges.labels(outcome=purge_outcome)
        self.retention_deleted = Counter(
            "tracelens_retention_events_deleted",
            "Events deleted by retention purges",
            registry=reg,
        )
        self.requests_too_large = Counter(
            "tracelens_requests_too_large",
            "Requests rejected with 413 by the body size limit",
            registry=reg,
        )
        self.scheduler_ticks = Counter(
            "tracelens_scheduler_ticks",
            "Background scheduler ticks by outcome (skipped = another replica holds the lock)",
            ["outcome"],
            registry=reg,
        )
        for tick_outcome in ("ok", "skipped", "error"):
            self.scheduler_ticks.labels(outcome=tick_outcome)

    def attach_engine(self, engine: Engine) -> None:
        self.registry.register(DbPoolCollector(engine))

    def observe_http(self, *, method: str, route: str, status: int, seconds: float) -> None:
        self.http_requests.labels(method=method, route=route, status=str(status)).inc()
        self.http_duration.labels(method=method, route=route).observe(seconds)

    def record_batch(self, outcome: IngestOutcome) -> None:
        self.ingest_batches.labels(outcome=outcome.value).inc()

    def record_event(
        self,
        *,
        service: str,
        environment: str,
        status_code: int | None,
        level: str,
        latency_ms: float | None,
    ) -> None:
        self.events_ingested.labels(
            service=service,
            environment=environment,
            status_class=status_class(status_code),
            error="true" if is_error(status_code, level) else "false",
        ).inc()
        if latency_ms is not None:
            self.event_latency.labels(service=service, environment=environment).observe(
                latency_ms / 1000.0
            )

    def record_alert_evaluation(self, outcome: str) -> None:
        self.alert_evaluations.labels(outcome=outcome).inc()

    def record_alert_transition(self, to_state: str) -> None:
        self.alert_transitions.labels(to_state=to_state).inc()

    def set_alerts_firing(self, count: int) -> None:
        self.alerts_firing.set(count)

    def record_notification(self, outcome: str) -> None:
        self.alert_notifications.labels(outcome=outcome).inc()

    def record_anomaly_detection(self, outcome: str) -> None:
        self.anomaly_detections.labels(outcome=outcome).inc()

    def record_anomaly(self, metric: str) -> None:
        self.anomalies_detected.labels(metric=metric).inc()

    def record_stream_published(self, count: int) -> None:
        self.stream_published.inc(count)

    def record_stream_dropped(self, count: int) -> None:
        self.stream_dropped.inc(count)

    def record_purge(self, outcome: str, *, deleted: int = 0) -> None:
        self.retention_purges.labels(outcome=outcome).inc()
        if deleted:
            self.retention_deleted.inc(deleted)

    def record_body_rejected(self) -> None:
        self.requests_too_large.inc()

    def record_scheduler_tick(self, outcome: str) -> None:
        self.scheduler_ticks.labels(outcome=outcome).inc()

    def render(self) -> bytes:
        return generate_latest(self.registry)

    def family_names(self) -> set[str]:
        """Base names of every family in the registry (used to validate dashboards)."""
        return {family.name for family in self.registry.collect()}
