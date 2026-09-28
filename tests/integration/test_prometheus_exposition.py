"""Ingested events must show up in /metrics with the same error definition as the metrics API."""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient
from prometheus_client.parser import text_string_to_metric_families


def sample(client: TestClient, name: str, **labels: str) -> float:
    text = client.get("/metrics").text
    for family in text_string_to_metric_families(text):
        for s in family.samples:
            if s.name == name and all(s.labels.get(k) == v for k, v in labels.items()):
                return float(s.value)
    return 0.0


def event(**overrides: Any) -> dict[str, Any]:
    base = {
        "timestamp": "2026-09-26T08:00:00Z",
        "service": "checkout-api",
        "environment": "production",
        "message": "x",
        "level": "INFO",
    }
    return {**base, **overrides}


def ingested(client: TestClient, environment: str, status_class: str, error: str) -> float:
    return sample(
        client,
        "tracelens_events_ingested_total",
        service="checkout-api",
        environment=environment,
        status_class=status_class,
        error=error,
    )


def test_ingest_updates_event_counters_and_latency_histogram(client: TestClient) -> None:
    assert client.post("/api/v1/services", json={"name": "checkout-api"}).status_code == 201
    accepted_before = sample(client, "tracelens_ingest_batches_total", outcome="accepted")
    errors_5xx_before = ingested(client, "production", "5xx", "true")
    latency_before = sample(
        client, "tracelens_event_latency_seconds_count", service="checkout-api",
        environment="production",
    )  # fmt: skip

    batch = [
        event(status_code=503, latency_ms=120),
        event(status_code=200, latency_ms=30),
        event(status_code=200, level="ERROR"),
        event(status_code=404, latency_ms=8, environment="staging"),
    ]
    assert client.post("/api/v1/events", json={"events": batch}).status_code == 201

    accepted_after = sample(client, "tracelens_ingest_batches_total", outcome="accepted")
    assert accepted_after == accepted_before + 1
    assert ingested(client, "production", "5xx", "true") == errors_5xx_before + 1
    assert ingested(client, "production", "2xx", "true") >= 1
    assert ingested(client, "staging", "4xx", "false") >= 1
    latency_after = sample(
        client, "tracelens_event_latency_seconds_count", service="checkout-api",
        environment="production",
    )  # fmt: skip
    assert latency_after == latency_before + 2


def test_rejected_batches_are_counted_by_outcome(client: TestClient) -> None:
    unknown_before = sample(
        client, "tracelens_ingest_batches_total", outcome="rejected_unknown_service"
    )
    too_large_before = sample(
        client, "tracelens_ingest_batches_total", outcome="rejected_too_large"
    )

    assert (
        client.post("/api/v1/events", json={"events": [event(service="ghost")]}).status_code == 422
    )
    assert client.post("/api/v1/services", json={"name": "checkout-api"}).status_code == 201
    assert client.post("/api/v1/events", json={"events": [event()] * 51}).status_code == 422

    assert (
        sample(client, "tracelens_ingest_batches_total", outcome="rejected_unknown_service")
        == unknown_before + 1
    )
    assert (
        sample(client, "tracelens_ingest_batches_total", outcome="rejected_too_large")
        == too_large_before + 1
    )


def test_prometheus_error_label_agrees_with_sql_error_definition(client: TestClient) -> None:
    """The Python and SQL definitions of "error" must count the same events."""
    assert client.post("/api/v1/services", json={"name": "svc"}).status_code == 201
    errors_before = sum(
        s.value
        for family in text_string_to_metric_families(client.get("/metrics").text)
        for s in family.samples
        if s.name == "tracelens_events_ingested_total"
        and s.labels.get("service") == "svc"
        and s.labels.get("error") == "true"
    )
    batch = [
        event(service="svc", status_code=500),
        event(service="svc", status_code=200, level="CRITICAL"),
        event(service="svc", status_code=200, level="WARNING"),
        event(service="svc", status_code=499),
        event(service="svc", level="ERROR"),
    ]
    assert client.post("/api/v1/events", json={"events": batch}).status_code == 201

    api = client.get(
        "/api/v1/metrics/error-rate",
        params={"service": "svc", "from": "2026-09-26T00:00:00Z", "to": "2026-09-27T00:00:00Z"},
    ).json()
    errors_after = sum(
        s.value
        for family in text_string_to_metric_families(client.get("/metrics").text)
        for s in family.samples
        if s.name == "tracelens_events_ingested_total"
        and s.labels.get("service") == "svc"
        and s.labels.get("error") == "true"
    )
    assert api["errors"] == 3
    assert errors_after - errors_before == api["errors"]
