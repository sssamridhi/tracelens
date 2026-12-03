"""Tracing wiring that needs no database."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import SpanKind

from tracelens.app import create_app
from tracelens.core.config import Settings
from tracelens.core.logging import JsonFormatter
from tracelens.observability.tracing import current_trace_ids

SettingsFactory = Callable[..., Settings]


def test_tracing_is_off_by_default(unit_app: FastAPI) -> None:
    assert unit_app.state.tracing is None
    assert unit_app.state.settings.otel_enabled is False


def test_enabling_tracing_requires_an_exporter(unit_settings: Settings) -> None:
    with pytest.raises(ValueError, match="otel_enabled requires"):
        Settings(_env_file=None, database_url=unit_settings.database_url, otel_enabled=True)


def test_sample_ratio_is_bounded(traced_settings: SettingsFactory) -> None:
    with pytest.raises(ValueError):
        traced_settings(otel_sample_ratio=1.5)


def test_requests_produce_a_server_span_named_by_route_template(
    traced_settings: SettingsFactory,
) -> None:
    exporter = InMemorySpanExporter()
    app = create_app(traced_settings(), span_exporter=exporter)
    assert app.state.tracing is not None

    with TestClient(app) as client:
        response = client.get("/api/v1/events/not-a-uuid", headers={"X-Request-ID": "req-42"})
        assert response.status_code == 422

    spans = exporter.get_finished_spans()
    server = [span for span in spans if span.kind is SpanKind.SERVER]
    assert len(server) == 1
    (span,) = server
    assert span.name == "GET /api/v1/events/{event_id}"
    assert span.attributes is not None
    assert span.attributes["http.route"] == "/api/v1/events/{event_id}"
    assert span.attributes["tracelens.request_id"] == "req-42"
    assert span.resource.attributes["service.name"] == "tracelens"
    assert span.resource.attributes["deployment.environment"] == "test"


def test_probe_and_scrape_endpoints_are_not_traced(traced_settings: SettingsFactory) -> None:
    exporter = InMemorySpanExporter()
    app = create_app(traced_settings(), span_exporter=exporter)
    with TestClient(app) as client:
        assert client.get("/health").status_code == 200
        assert client.get("/metrics").status_code == 200
        # /ready touches the (unreachable) database and reports 503; still untraced.
        assert client.get("/ready").status_code == 503
    assert exporter.get_finished_spans() == ()


def test_shutdown_flushes_and_stops_the_provider(traced_settings: SettingsFactory) -> None:
    exporter = InMemorySpanExporter()
    app = create_app(traced_settings(), span_exporter=exporter)
    with TestClient(app) as client:
        client.get("/api/v1/services")
    # After the lifespan ends the provider is shut down: new spans are dropped.
    exporter.clear()
    with app.state.tracing.tracer.start_as_current_span("late"):
        pass
    assert exporter.get_finished_spans() == ()


def test_log_lines_carry_trace_ids_inside_a_span(traced_settings: SettingsFactory) -> None:
    exporter = InMemorySpanExporter()
    app = create_app(traced_settings(), span_exporter=exporter)
    record = logging.LogRecord("t", logging.INFO, __file__, 1, "inside", None, None)

    assert current_trace_ids() is None
    assert "trace_id" not in json.loads(JsonFormatter().format(record))

    with app.state.tracing.tracer.start_as_current_span("work") as span:
        ids = current_trace_ids()
        payload = json.loads(JsonFormatter().format(record))
    assert ids is not None
    assert payload["trace_id"] == ids[0] == format(span.get_span_context().trace_id, "032x")
    assert payload["span_id"] == ids[1] == format(span.get_span_context().span_id, "016x")
    app.state.tracing.shutdown()
