"""Anomaly detection against a real database: detection, API, alert source, timeline."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from tracelens.services.alerting import AlertEvaluator
from tracelens.services.anomalies import AnomalyDetector

# Bucket boundary (12:00); the bucket under test is 11:55-12:00, baseline 11:25-11:55.
T0 = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)  # fixed, far from the wall clock
STEP = timedelta(minutes=5)


def register(client: TestClient, *names: str) -> None:
    for name in names:
        assert client.post("/api/v1/services", json={"name": name}).status_code == 201


def events(
    bucket_offset: int, *, service: str = "checkout-api", n: int = 10, errors: int = 0,
    latency: float = 100.0, environment: str = "production",
) -> list[dict[str, Any]]:  # fmt: skip
    """``n`` events inside the bucket that ends ``bucket_offset`` buckets before T0."""
    at = T0 - STEP * bucket_offset - timedelta(minutes=2)
    out = []
    for i in range(n):
        is_error = i < errors
        out.append(
            {
                "timestamp": at.isoformat(),
                "service": service,
                "environment": environment,
                "route": "/api/orders",
                "status_code": 500 if is_error else 200,
                "latency_ms": latency,
                "level": "ERROR" if is_error else "INFO",
                "message": "boom" if is_error else "ok",
            }
        )
    return out


def ingest(client: TestClient, batch: list[dict[str, Any]]) -> None:
    response = client.post("/api/v1/events", json={"events": batch})
    assert response.status_code == 201, response.text


def seed_spike(client: TestClient, service: str = "checkout-api") -> None:
    """Six quiet baseline buckets (1/10 errors, 100 ms) then a bad current bucket."""
    for offset in range(1, 7):
        ingest(client, events(offset, service=service, errors=1))
    ingest(client, events(0, service=service, errors=6, latency=900.0))


@pytest.fixture()
def detector(app: FastAPI, db_session: Session) -> AnomalyDetector:
    return AnomalyDetector(db_session, app.state.settings, app.state.metrics)


def test_detects_error_rate_and_latency_spikes_once(
    client: TestClient, detector: AnomalyDetector
) -> None:
    register(client, "checkout-api", "quiet-api")
    seed_spike(client)
    for offset in range(0, 7):
        ingest(client, events(offset, service="quiet-api", errors=1))

    result = detector.detect(T0 + timedelta(minutes=1))
    assert result.services_scanned == 2
    assert result.bucket_start == T0 - STEP and result.bucket_end == T0
    found = {(a.service, a.metric.value): a for a in result.anomalies}
    assert set(found) == {("checkout-api", "error_rate"), ("checkout-api", "p95_latency_ms")}
    rate = found[("checkout-api", "error_rate")]
    assert rate.value == 0.6 and rate.samples == 10 and rate.baseline_mean == pytest.approx(0.1)
    assert rate.baseline_buckets == 6 and rate.score >= 3

    # Idempotent: a second pass in the same bucket records nothing new.
    again = detector.detect(T0 + timedelta(minutes=3))
    assert again.anomalies == []
    listed = client.get("/api/v1/anomalies").json()["items"]
    assert len(listed) == 2
    assert [a["service"] for a in listed] == ["checkout-api", "checkout-api"]


def test_quiet_services_and_thin_data_produce_no_anomalies(
    client: TestClient, detector: AnomalyDetector
) -> None:
    register(client, "checkout-api", "new-api")
    for offset in range(0, 7):
        ingest(client, events(offset, errors=1))
    ingest(client, events(0, service="new-api", errors=10))  # no history at all
    ingest(client, events(1, service="new-api", errors=0))
    result = detector.detect(T0)
    assert result.anomalies == []
    assert client.get("/api/v1/anomalies").json()["items"] == []


def test_baseline_endpoint_explains_the_score(client: TestClient) -> None:
    register(client, "checkout-api")
    seed_spike(client)
    # Current time is "now", so the bucket under test depends on the clock: use the
    # detector's view through the API with an explicit service.
    response = client.get("/api/v1/anomalies/baseline", params={"service": "checkout-api"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["metric"] == "error_rate"
    assert body["threshold"] == 3.0
    assert body["scorable"] is False and body["reason"] == "no_value"  # bucket is in the past
    assert client.get("/api/v1/anomalies/baseline", params={"service": "ghost"}).status_code == 404
    assert client.get("/api/v1/anomalies/baseline", params={"metric": "p50"}).status_code == 422


def test_detect_endpoint_lists_and_filters(client: TestClient, detector: AnomalyDetector) -> None:
    register(client, "checkout-api", "auth-api")
    seed_spike(client)
    seed_spike(client, service="auth-api")
    detector.detect(T0)

    body = client.post("/api/v1/anomalies/detect").json()  # real clock: nothing new now
    assert body["services_scanned"] == 2 and body["anomalies"] == []

    items = client.get("/api/v1/anomalies", params={"service": "auth-api"}).json()["items"]
    assert {a["metric"] for a in items} == {"error_rate", "p95_latency_ms"}
    items = client.get("/api/v1/anomalies", params={"metric": "p95_latency_ms"}).json()["items"]
    assert len(items) == 2 and all(a["metric"] == "p95_latency_ms" for a in items)
    assert client.get("/api/v1/anomalies", params={"min_score": 1e9}).json()["items"] == []
    window = {"from": (T0 - STEP).isoformat(), "to": T0.isoformat()}
    assert len(client.get("/api/v1/anomalies", params=window).json()["items"]) == 4
    outside = {"from": T0.isoformat()}
    assert client.get("/api/v1/anomalies", params=outside).json()["items"] == []

    one = items[0]
    assert client.get(f"/api/v1/anomalies/{one['id']}").json() == one
    assert client.get("/api/v1/anomalies", params={"limit": 1000}).status_code == 422

    metrics = client.get("/metrics").text
    assert 'tracelens_anomalies_detected_total{metric="error_rate"}' in metrics
    assert 'tracelens_anomaly_detections_total{outcome="ok"}' in metrics


def test_anomaly_score_is_an_alert_source(
    app: FastAPI, client: TestClient, db_session: Session
) -> None:
    register(client, "checkout-api")
    rule = {
        "name": "checkout anomaly",
        "metric": "anomaly_score",
        "threshold": 3,
        "service": "checkout-api",
        "min_samples": 5,
    }
    assert client.post("/api/v1/alert-rules", json=rule).status_code == 201
    evaluator = AlertEvaluator(db_session, app.state.settings, app.state.metrics)

    for offset in range(1, 7):
        ingest(client, events(offset, errors=1))
    assert evaluator.evaluate(T0).transitions == []  # current bucket empty: unscorable

    ingest(client, events(0, errors=6, latency=900.0))
    (t,) = evaluator.evaluate(T0 + timedelta(minutes=1)).transitions
    assert t.to_state.value == "firing" and t.value is not None and t.value >= 3
    assert t.samples == 10

    # Next bucket is quiet again: the alert resolves.
    ingest(
        client,
        [dict(e, timestamp=(T0 + timedelta(minutes=2)).isoformat()) for e in events(0, errors=1)],
    )
    (t,) = evaluator.evaluate(T0 + STEP + timedelta(minutes=1)).transitions
    assert t.to_state.value == "resolved"


def test_timeline_shows_anomalies(client: TestClient, detector: AnomalyDetector) -> None:
    register(client, "checkout-api", "auth-api")
    seed_spike(client)
    seed_spike(client, service="auth-api")
    detector.detect(T0)

    window = {"from": (T0 - timedelta(hours=1)).isoformat(), "to": T0.isoformat()}
    body = client.get(
        "/api/v1/incidents/timeline", params={"service": "checkout-api", **window}
    ).json()
    anomalies = [i for i in body["items"] if i["type"] == "anomaly"]
    assert len(anomalies) == 2
    assert {a["anomaly"]["metric"] for a in anomalies} == {"error_rate", "p95_latency_ms"}
    assert all(a["at"].startswith("2026-06-01T11:55:00") for a in anomalies)
    assert body["summary"]["anomalies"] == 2
    everything = client.get("/api/v1/incidents/timeline", params=window).json()
    assert everything["summary"]["anomalies"] == 4
