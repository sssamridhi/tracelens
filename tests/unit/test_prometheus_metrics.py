"""Prometheus instrumentation without a database."""

from __future__ import annotations

from fastapi.testclient import TestClient
from prometheus_client import CollectorRegistry
from prometheus_client.parser import text_string_to_metric_families

from tracelens import __version__
from tracelens.app import create_app
from tracelens.core.config import Settings
from tracelens.observability.metrics import IngestOutcome, Metrics, is_error, status_class
from tracelens.observability.routes import UNMATCHED, RouteTemplates


def samples(text: str) -> dict[tuple[str, tuple[tuple[str, str], ...]], float]:
    out = {}
    for family in text_string_to_metric_families(text):
        for sample in family.samples:
            out[(sample.name, tuple(sorted(sample.labels.items())))] = sample.value
    return out


def value(text: str, name: str, **labels: str) -> float:
    key = (name, tuple(sorted(labels.items())))
    return samples(text)[key]


def scrape(client: TestClient) -> str:
    response = client.get("/metrics")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    return response.text


def test_http_metrics_use_route_templates(unit_settings: Settings) -> None:
    app = create_app(unit_settings)
    with TestClient(app) as client:
        client.get("/health")
        client.get("/health")
        client.get("/api/v1/events/not-a-uuid")  # 422 before any DB access
        client.get("/nope")
        text = scrape(client)

    assert (
        value(text, "tracelens_http_requests_total", method="GET", route="/health", status="200")
        == 2
    )
    assert (
        value(
            text,
            "tracelens_http_requests_total",
            method="GET",
            route="/api/v1/events/{event_id}",
            status="422",
        )
        == 1
    )
    assert (
        value(text, "tracelens_http_requests_total", method="GET", route=UNMATCHED, status="404")
        == 1
    )
    assert (
        value(text, "tracelens_http_request_duration_seconds_count", method="GET", route="/health")
        == 2
    )
    assert value(text, "tracelens_http_requests_in_progress") == 1  # the scrape itself
    assert value(text, "tracelens_info", version=__version__) == 1


def test_scrape_exposes_pool_and_ingest_families_from_zero(unit_client: TestClient) -> None:
    text = scrape(unit_client)
    for outcome in IngestOutcome:
        assert value(text, "tracelens_ingest_batches_total", outcome=outcome.value) >= 0
    assert value(text, "tracelens_db_pool_connections", state="checked_out") == 0
    assert value(text, "tracelens_db_pool_connections", state="size") == 5


def test_route_templates_match_full_prefixed_paths(unit_settings: Settings) -> None:
    templates = RouteTemplates.from_app(create_app(unit_settings))
    assert "/api/v1/events/{event_id}" in templates.templates
    assert "/docs" in templates.templates
    assert templates.match("/api/v1/services/checkout-api") == "/api/v1/services/{name}"
    assert templates.match("/api/v1/metrics/error-rate") == "/api/v1/metrics/error-rate"
    assert templates.match("/api/v1/services/") == UNMATCHED
    assert templates.match("/whatever") == UNMATCHED


def test_record_event_labels_and_latency_histogram() -> None:
    metrics = Metrics(version="test", registry=CollectorRegistry())
    metrics.record_event(
        service="api", environment="prod", status_code=503, level="INFO", latency_ms=250
    )
    metrics.record_event(
        service="api", environment="prod", status_code=200, level="ERROR", latency_ms=None
    )
    metrics.record_event(
        service="api", environment="prod", status_code=None, level="INFO", latency_ms=5
    )
    metrics.record_batch(IngestOutcome.accepted)
    text = metrics.render().decode()

    assert (
        value(
            text,
            "tracelens_events_ingested_total",
            service="api",
            environment="prod",
            status_class="5xx",
            error="true",
        )
        == 1
    )
    assert (
        value(
            text,
            "tracelens_events_ingested_total",
            service="api",
            environment="prod",
            status_class="2xx",
            error="true",
        )
        == 1
    )
    assert (
        value(
            text,
            "tracelens_events_ingested_total",
            service="api",
            environment="prod",
            status_class="none",
            error="false",
        )
        == 1
    )
    assert (
        value(text, "tracelens_event_latency_seconds_count", service="api", environment="prod") == 2
    )
    assert (
        value(text, "tracelens_event_latency_seconds_sum", service="api", environment="prod")
        == 0.255
    )
    assert value(text, "tracelens_ingest_batches_total", outcome="accepted") == 1


def test_error_and_status_class_helpers() -> None:
    assert is_error(500, "INFO") and is_error(200, "CRITICAL") and is_error(None, "ERROR")
    assert not is_error(404, "WARNING") and not is_error(None, "INFO")
    assert status_class(None) == "none"
    assert status_class(204) == "2xx"
    assert status_class(599) == "5xx"


def test_registries_are_isolated_between_apps(unit_settings: Settings) -> None:
    first = create_app(unit_settings)
    second = create_app(unit_settings)  # would raise on duplicate registration otherwise
    assert first.state.metrics.registry is not second.state.metrics.registry
