"""OpenTelemetry tracing.

Tracing is opt-in (``TRACELENS_OTEL_ENABLED=true``). When enabled, every HTTP
request handled by the API becomes a SERVER span and every SQL statement issued
inside it becomes a CLIENT child span. Spans are exported over OTLP/HTTP (Grafana
Tempo in the Compose stack) and/or printed to stdout for local debugging.

Design notes:

* The tracer provider is **not** installed globally. It lives on
  ``app.state.tracing`` so several application instances (as the test-suite
  creates) can coexist with independent exporters.
* Liveness/readiness probes and the Prometheus scrape endpoint are excluded
  from tracing: they are high-frequency and carry no diagnostic value.
* SQLAlchemy is instrumented per engine with ``EngineTracer`` rather than the
  process-wide ``SQLAlchemyInstrumentor`` singleton, again so that independent
  app instances do not interfere with each other.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from fastapi import FastAPI
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.instrumentation.sqlalchemy.engine import EngineTracer
from opentelemetry.metrics import NoOpMeter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import (
    BatchSpanProcessor,
    ConsoleSpanExporter,
    SimpleSpanProcessor,
    SpanExporter,
)
from opentelemetry.sdk.trace.sampling import ParentBased, TraceIdRatioBased
from sqlalchemy import Engine

from tracelens.core.config import Settings

log = logging.getLogger(__name__)

# Full-URL regex (the instrumentation matches against the complete request URL).
EXCLUDED_URLS = r"^https?://[^/]+/(health|ready|metrics)$"


@dataclass(frozen=True)
class Tracing:
    """Handle to a configured tracer provider; ``shutdown`` flushes exporters."""

    provider: TracerProvider
    app: FastAPI

    @property
    def tracer(self) -> trace.Tracer:
        return self.provider.get_tracer("tracelens")

    def shutdown(self) -> None:
        FastAPIInstrumentor.uninstrument_app(self.app)
        # The engine's SQL listeners die with the engine (disposed in the app's
        # lifespan); only the provider needs an explicit flush.
        self.provider.shutdown()


def build_provider(
    settings: Settings, *, version: str, exporter: SpanExporter | None = None
) -> TracerProvider:
    resource = Resource.create(
        {
            "service.name": settings.otel_resolved_service_name,
            "service.version": version,
            "deployment.environment": settings.env.value,
        }
    )
    sampler = ParentBased(TraceIdRatioBased(settings.otel_sample_ratio))
    provider = TracerProvider(resource=resource, sampler=sampler)

    if exporter is not None:
        # Injected exporter (tests): synchronous so spans are visible immediately.
        provider.add_span_processor(SimpleSpanProcessor(exporter))
    else:
        if settings.otel_exporter_otlp_endpoint:
            provider.add_span_processor(
                BatchSpanProcessor(OTLPSpanExporter(endpoint=settings.otel_exporter_otlp_endpoint))
            )
        if settings.otel_console_export:
            provider.add_span_processor(SimpleSpanProcessor(ConsoleSpanExporter()))
    return provider


def configure_tracing(
    app: FastAPI,
    engine: Engine,
    settings: Settings,
    *,
    version: str,
    exporter: SpanExporter | None = None,
) -> Tracing | None:
    """Instrument ``app`` and ``engine``; returns ``None`` when tracing is disabled.

    Must be called after all middleware has been added so the OpenTelemetry
    middleware is outermost and the request-context middleware runs inside the
    server span (it enriches the span with the request id and route template).
    """
    if not settings.otel_enabled:
        return None

    provider = build_provider(settings, version=version, exporter=exporter)
    FastAPIInstrumentor.instrument_app(
        app,
        tracer_provider=provider,
        excluded_urls=EXCLUDED_URLS,
        exclude_spans=["receive", "send"],
    )
    # Per-engine instrumentation; the connection-usage counter is a no-op
    # because pool metrics are already exported via Prometheus.
    connections_usage = NoOpMeter("tracelens").create_up_down_counter("db.client.connections.usage")
    EngineTracer(  # type: ignore[no-untyped-call]
        provider.get_tracer("tracelens.sqlalchemy"), engine, connections_usage
    )

    log.info(
        "tracing enabled",
        extra={
            "otlp_endpoint": settings.otel_exporter_otlp_endpoint,
            "console_export": settings.otel_console_export,
            "sample_ratio": settings.otel_sample_ratio,
        },
    )
    return Tracing(provider=provider, app=app)


def current_trace_ids() -> tuple[str, str] | None:
    """``(trace_id, span_id)`` as lowercase hex for the active span, if any."""
    context = trace.get_current_span().get_span_context()
    if not context.is_valid:
        return None
    return format(context.trace_id, "032x"), format(context.span_id, "016x")
