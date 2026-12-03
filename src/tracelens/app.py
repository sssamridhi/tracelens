"""Application factory."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx2
from fastapi import FastAPI
from opentelemetry.sdk.trace.export import SpanExporter

from tracelens import __version__
from tracelens.api import health, prometheus
from tracelens.api.errors import register_error_handlers
from tracelens.api.limits import BodySizeLimitMiddleware
from tracelens.api.middleware import RequestContextMiddleware
from tracelens.api.v1.router import router as v1_router
from tracelens.core.config import Settings, get_settings
from tracelens.core.logging import configure_logging
from tracelens.core.ratelimit import TokenBucketLimiter
from tracelens.db.session import build_engine, build_session_factory
from tracelens.observability.metrics import Metrics
from tracelens.observability.routes import RouteTemplates
from tracelens.observability.tracing import configure_tracing
from tracelens.services.scheduler import BackgroundScheduler
from tracelens.streaming.broadcaster import Broadcaster, InProcessBroadcaster, RedisBroadcaster

log = logging.getLogger(__name__)

DESCRIPTION = """
TraceLens ingests application events/logs, stores them in PostgreSQL and exposes
them through a searchable API.

* **services** - register the applications that emit events
* **events** - ingest batches and query the timeline with filters and cursor pagination
* **metrics** - error rate, latency percentiles, time series and per-service summaries
* **alerts** - threshold rules on those metrics, evaluated in the background, with webhook
  notifications and an incident timeline
* **anomalies** - statistical spikes in error rate / latency per service
* **stream** - live WebSocket feed of ingested events (`/api/v1/events/stream`)
* **retention** - per-scope retention policies and a scheduled purge
* **api-keys** - per-service ingest keys (`X-API-Key`); the management API takes a
  bearer admin token
* **health** - liveness (`/health`) and readiness (`/ready`) probes
* **observability** - Prometheus exposition at `/metrics`; OpenTelemetry traces (opt-in)
"""


def build_broadcaster(settings: Settings, metrics: Metrics) -> Broadcaster:
    if settings.redis_url:
        return RedisBroadcaster(
            settings.redis_url,
            queue_size=settings.stream_queue_size,
            on_dropped=metrics.record_stream_dropped,
        )
    return InProcessBroadcaster(
        queue_size=settings.stream_queue_size, on_dropped=metrics.record_stream_dropped
    )


def create_app(
    settings: Settings | None = None,
    *,
    span_exporter: SpanExporter | None = None,
    webhook_transport: httpx2.BaseTransport | None = None,
    broadcaster: Broadcaster | None = None,
) -> FastAPI:
    """Build the application.

    ``span_exporter`` overrides the exporter chosen from settings,
    ``webhook_transport`` replaces the HTTP transport used for alert webhooks and
    ``broadcaster`` replaces the live-stream fan-out; they exist so tests can
    capture output in memory.
    """
    settings = settings or get_settings()
    configure_logging(settings)

    engine = build_engine(settings)
    session_factory = build_session_factory(engine)
    metrics = Metrics(version=__version__)
    metrics.attach_engine(engine)
    broadcaster = broadcaster or build_broadcaster(settings, metrics)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        log.info(
            "application starting",
            extra={"version": __version__, "env": settings.env.value},
        )
        await broadcaster.start()
        app.state.scheduler.start()
        yield
        await app.state.scheduler.stop()
        await broadcaster.stop()
        if app.state.tracing is not None:
            app.state.tracing.shutdown()
        engine.dispose()
        log.info("application stopped")

    app = FastAPI(
        title="TraceLens",
        version=__version__,
        description=DESCRIPTION,
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.engine = engine
    app.state.session_factory = session_factory
    app.state.metrics = metrics
    app.state.webhook_transport = webhook_transport
    app.state.broadcaster = broadcaster
    app.state.rate_limiter = TokenBucketLimiter(settings.ingest_rate_limit_per_minute)
    app.state.scheduler = BackgroundScheduler(
        session_factory, settings, metrics, transport=webhook_transport
    )

    register_error_handlers(app)
    app.include_router(health.router)
    app.include_router(prometheus.router)
    app.include_router(v1_router, prefix="/api/v1")

    # Innermost: rejects oversized bodies inside the request context (so 413s are
    # logged and counted like any other response).
    app.add_middleware(
        BodySizeLimitMiddleware, max_bytes=settings.max_request_body_bytes, metrics=metrics
    )
    # After the routes are registered so the route-template table is complete.
    app.add_middleware(
        RequestContextMiddleware, metrics=metrics, route_templates=RouteTemplates.from_app(app)
    )
    # Last, so the OpenTelemetry middleware wraps everything above.
    app.state.tracing = configure_tracing(
        app, engine, settings, version=__version__, exporter=span_exporter
    )
    return app
