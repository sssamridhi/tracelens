"""Application factory."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from tracelens import __version__
from tracelens.api import health, prometheus
from tracelens.api.errors import register_error_handlers
from tracelens.api.middleware import RequestContextMiddleware
from tracelens.api.v1.router import router as v1_router
from tracelens.core.config import Settings, get_settings
from tracelens.core.logging import configure_logging
from tracelens.db.session import build_engine, build_session_factory
from tracelens.observability.metrics import Metrics
from tracelens.observability.routes import RouteTemplates

log = logging.getLogger(__name__)

DESCRIPTION = """
TraceLens ingests application events/logs, stores them in PostgreSQL and exposes
them through a searchable API.

* **services** - register the applications that emit events
* **events** - ingest batches and query the timeline with filters and cursor pagination
* **metrics** - error rate, latency percentiles, time series and per-service summaries
* **health** - liveness (`/health`) and readiness (`/ready`) probes
* **observability** - Prometheus exposition at `/metrics`
"""


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings)

    engine = build_engine(settings)
    session_factory = build_session_factory(engine)
    metrics = Metrics(version=__version__)
    metrics.attach_engine(engine)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        log.info(
            "application starting",
            extra={"version": __version__, "env": settings.env.value},
        )
        yield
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

    register_error_handlers(app)
    app.include_router(health.router)
    app.include_router(prometheus.router)
    app.include_router(v1_router, prefix="/api/v1")

    # After the routes are registered so the route-template table is complete.
    app.add_middleware(
        RequestContextMiddleware, metrics=metrics, route_templates=RouteTemplates.from_app(app)
    )
    return app
