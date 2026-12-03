"""Incident timeline: alert transitions and error events merged newest-first."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from tracelens.services.alerting import AlertEvaluator

T0 = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)  # fixed, far from the wall clock


def iso(moment: datetime) -> str:
    return moment.isoformat()


def register(client: TestClient, *names: str) -> None:
    for name in names:
        assert client.post("/api/v1/services", json={"name": name}).status_code == 201


def event(at: datetime, **overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "timestamp": iso(at),
        "service": "checkout-api",
        "environment": "production",
        "status_code": 200,
        "level": "INFO",
        "message": f"event at {at.strftime('%H:%M')}",
    }
    return {**base, **overrides}


def timeline(client: TestClient, **params: Any) -> dict[str, Any]:
    response = client.get("/api/v1/incidents/timeline", params=params)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


@pytest.fixture()
def seeded(app: FastAPI, client: TestClient, db_session: Session) -> TestClient:
    register(client, "checkout-api", "auth-api")
    # Rule scoped to checkout + a global rule; both fire at T0, resolve at T0+10m.
    for body in (
        {"name": "checkout 5xx", "service": "checkout-api"},
        {"name": "global 5xx", "service": None},
    ):
        payload = {
            "metric": "error_rate",
            "threshold": 0.5,
            "window_minutes": 5,
            "min_samples": 1,
            **body,
        }
        assert client.post("/api/v1/alert-rules", json=payload).status_code == 201

    events = [
        event(T0 - timedelta(minutes=3), status_code=500, level="ERROR", message="db timeout"),
        event(T0 - timedelta(minutes=2), level="CRITICAL", message="oom"),
        event(T0 - timedelta(minutes=1), message="fine"),  # not notable
        event(T0 - timedelta(minutes=1), service="auth-api", status_code=502, message="bad gw"),
        event(T0 - timedelta(minutes=4), environment="staging", status_code=500, message="stg"),
    ]
    assert client.post("/api/v1/events", json={"events": events}).status_code == 201

    evaluator = AlertEvaluator(db_session, app.state.settings, app.state.metrics)
    evaluator.evaluate(T0)
    evaluator.evaluate(T0 + timedelta(minutes=10))
    return client


def kinds(body: dict[str, Any]) -> list[tuple[str, str]]:
    return [
        (
            item["type"],
            item["alert"]["rule_name"] if item["alert"] else item["event"]["message"],
        )
        for item in body["items"]
    ]


def test_timeline_merges_alerts_and_error_events_newest_first(seeded: TestClient) -> None:
    body = timeline(
        seeded, **{"from": iso(T0 - timedelta(minutes=10)), "to": iso(T0 + timedelta(minutes=11))}
    )
    assert kinds(body) == [
        ("alert_resolved", "checkout 5xx"),
        ("alert_resolved", "global 5xx"),
        ("alert_fired", "checkout 5xx"),
        ("alert_fired", "global 5xx"),
        ("event", "bad gw"),
        ("event", "oom"),
        ("event", "db timeout"),
        ("event", "stg"),
    ]
    assert body["summary"] == {
        "alerts_fired": 2, "alerts_resolved": 2, "error_events": 4, "anomalies": 0
    }  # fmt: skip
    assert body["truncated"] is False
    assert body["window"]["start"].startswith("2026-06-01T11:50:00")
    times = [item["at"] for item in body["items"]]
    assert times == sorted(times, reverse=True)


def test_service_filter_keeps_global_rules_and_drops_other_services(seeded: TestClient) -> None:
    body = timeline(
        seeded,
        service="checkout-api",
        **{"from": iso(T0 - timedelta(minutes=10)), "to": iso(T0 + timedelta(minutes=11))},
    )
    names = kinds(body)
    assert ("event", "bad gw") not in names
    assert ("alert_fired", "global 5xx") in names and ("alert_fired", "checkout 5xx") in names
    assert body["summary"]["error_events"] == 3
    assert body["service"] == "checkout-api"


def test_environment_filter_and_window_edges(seeded: TestClient) -> None:
    body = timeline(
        seeded,
        environment="staging",
        **{"from": iso(T0 - timedelta(minutes=10)), "to": iso(T0)},
    )
    assert [k for k in kinds(body) if k[0] == "event"] == [("event", "stg")]
    # `to` is exclusive: the T0 firings are outside this window.
    assert body["summary"]["alerts_fired"] == 0

    only_resolutions = timeline(
        seeded, **{"from": iso(T0 + timedelta(minutes=1)), "to": iso(T0 + timedelta(minutes=20))}
    )
    assert {k[0] for k in kinds(only_resolutions)} == {"alert_resolved"}


def test_limit_truncates_and_is_bounded(seeded: TestClient) -> None:
    body = timeline(
        seeded,
        limit=3,
        **{"from": iso(T0 - timedelta(minutes=10)), "to": iso(T0 + timedelta(minutes=11))},
    )
    assert len(body["items"]) == 3 and body["truncated"] is True
    assert body["items"][0]["type"] == "alert_resolved"
    too_big = seeded.get("/api/v1/incidents/timeline", params={"limit": 51})
    assert too_big.status_code == 422  # max_timeline_items is 50 in tests


def test_unknown_service_is_404_and_default_window_is_the_last_hour(client: TestClient) -> None:
    assert client.get("/api/v1/incidents/timeline", params={"service": "ghost"}).status_code == 404
    body = timeline(client)
    start = datetime.fromisoformat(body["window"]["start"].replace("Z", "+00:00"))
    end = datetime.fromisoformat(body["window"]["end"].replace("Z", "+00:00"))
    assert end - start == timedelta(hours=1)
    assert body["items"] == [] and body["truncated"] is False
