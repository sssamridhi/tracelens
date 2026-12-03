"""End-to-end tracing against a real database: HTTP server span + SQL child spans."""

from __future__ import annotations

from collections.abc import Callable, Iterator

import pytest
from fastapi.testclient import TestClient
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import SpanKind

from tracelens.app import create_app
from tracelens.core.config import Settings


@pytest.fixture()
def traced(
    migrated_database_url: str, traced_settings: Callable[..., Settings]
) -> Iterator[tuple[TestClient, InMemorySpanExporter]]:
    exporter = InMemorySpanExporter()
    app = create_app(traced_settings(database_url=migrated_database_url), span_exporter=exporter)
    with TestClient(app) as client:
        yield client, exporter
    app.state.engine.dispose()


def test_ingest_request_yields_server_span_with_sql_children(
    traced: tuple[TestClient, InMemorySpanExporter],
) -> None:
    client, exporter = traced
    assert client.post("/api/v1/services", json={"name": "traced-svc"}).status_code == 201
    exporter.clear()

    response = client.post(
        "/api/v1/events",
        json={
            "events": [
                {
                    "timestamp": "2026-12-03T10:00:00Z",
                    "service": "traced-svc",
                    "environment": "test",
                    "message": "hello",
                }
            ]
        },
    )
    assert response.status_code == 201, response.text

    spans = exporter.get_finished_spans()
    servers = [s for s in spans if s.kind is SpanKind.SERVER]
    clients = [s for s in spans if s.kind is SpanKind.CLIENT]
    assert len(servers) == 1
    server = servers[0]
    assert server.name == "POST /api/v1/events"
    assert server.attributes is not None
    assert server.attributes["http.status_code"] == 201

    # The INSERT and the registry lookup both ran inside the request's trace.
    assert clients, "expected SQLAlchemy CLIENT spans"
    statements = {
        str(s.attributes["db.statement"]).split()[0].upper() for s in clients if s.attributes
    }
    assert {"SELECT", "INSERT"} <= statements
    for span in clients:
        assert span.context.trace_id == server.context.trace_id
        assert span.attributes is not None
        assert span.attributes["db.system"] == "postgresql"
