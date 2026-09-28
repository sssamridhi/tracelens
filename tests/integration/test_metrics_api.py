"""Metrics endpoints against a seeded PostgreSQL. Percentiles follow ``percentile_cont``."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from fastapi.testclient import TestClient

T0 = datetime(2026, 9, 26, 8, 0, tzinfo=timezone.utc)


def iso(moment: datetime) -> str:
    return moment.isoformat().replace("+00:00", "Z")


def at(minutes: int) -> str:
    return iso(T0 + timedelta(minutes=minutes))


def event(minutes: int, **overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "timestamp": at(minutes),
        "service": "checkout-api",
        "environment": "production",
        "route": "/api/orders",
        "method": "POST",
        "status_code": 200,
        "level": "INFO",
        "message": "ok",
    }
    return {**base, **overrides}


@pytest.fixture()
def seeded(client: TestClient) -> TestClient:
    for name in ("checkout-api", "auth-api", "idle-svc"):
        assert client.post("/api/v1/services", json={"name": name}).status_code == 201

    events = [event(i, latency_ms=(i + 1) * 10) for i in range(10)]  # latencies 10..100
    events[3]["status_code"] = 500  # error by status
    events[7]["level"] = "ERROR"  # error by level, status still 200
    events.append(event(10))  # no latency: counts for error-rate, not for latency stats
    events += [event(m, environment="staging", status_code=503, latency_ms=200) for m in (1, 2)]
    events += [
        event(m, service="auth-api", route="/login", status_code=401, latency_ms=5)
        for m in (20, 21, 22)
    ]
    response = client.post("/api/v1/events", json={"events": events})
    assert response.status_code == 201, response.text
    return client


WINDOW = {"from": at(0), "to": at(30)}


def get(client: TestClient, path: str, **params: Any) -> dict[str, Any]:
    response = client.get(f"/api/v1/metrics/{path}", params={**WINDOW, **params})
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def test_error_rate_over_everything(seeded: TestClient) -> None:
    body = get(seeded, "error-rate")
    assert body["window"] == {"start": at(0), "end": at(30)}
    assert body["scope"] == {"service": None, "environment": None, "route": None}
    assert (body["total"], body["errors"], body["error_rate"]) == (16, 4, 0.25)


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        ({"service": "checkout-api", "environment": "production"}, (11, 2)),
        ({"environment": "staging"}, (2, 2)),
        ({"route": "/login"}, (3, 0)),
        ({"service": "auth-api", "route": "/api/orders"}, (0, 0)),
    ],
)
def test_error_rate_filters(
    seeded: TestClient, params: dict[str, str], expected: tuple[int, int]
) -> None:
    body = get(seeded, "error-rate", **params)
    assert (body["total"], body["errors"]) == expected
    assert body["scope"] == {"service": None, "environment": None, "route": None} | params


def test_error_rate_is_null_without_events(seeded: TestClient) -> None:
    body = get(seeded, "error-rate", **{"from": at(60), "to": at(120)})
    assert body == {**body, "total": 0, "errors": 0, "error_rate": None}


def test_unknown_service_is_404(seeded: TestClient) -> None:
    response = seeded.get("/api/v1/metrics/latency", params={"service": "ghost"})
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


def test_latency_percentiles(seeded: TestClient) -> None:
    body = get(seeded, "latency", service="checkout-api", environment="production")
    assert body["count"] == 10  # the latency-less event is excluded
    assert body["avg_ms"] == pytest.approx(55.0)
    assert (body["min_ms"], body["max_ms"]) == (10.0, 100.0)
    assert body["p50_ms"] == pytest.approx(55.0)
    assert body["p95_ms"] == pytest.approx(95.5)
    assert body["p99_ms"] == pytest.approx(99.1)


def test_latency_without_samples_is_all_null(seeded: TestClient) -> None:
    body = get(seeded, "latency", service="idle-svc")
    assert body["count"] == 0
    assert {body[k] for k in ("avg_ms", "min_ms", "max_ms", "p50_ms", "p95_ms", "p99_ms")} == {None}


def test_timeseries_is_gap_filled_and_aligned_to_window_start(seeded: TestClient) -> None:
    body = get(seeded, "timeseries", bucket="5m")
    assert body["bucket"] == "5m"
    points = body["points"]
    assert [p["bucket_start"] for p in points] == [at(m) for m in (0, 5, 10, 15, 20, 25)]
    assert [p["total"] for p in points] == [7, 5, 1, 0, 3, 0]
    assert [p["errors"] for p in points] == [3, 1, 0, 0, 0, 0]
    assert points[0]["error_rate"] == pytest.approx(3 / 7)
    assert points[3] == {**points[3], "error_rate": None, "avg_ms": None, "p95_ms": None}
    assert points[4]["p50_ms"] == 5.0


def test_timeseries_respects_filters(seeded: TestClient) -> None:
    body = get(seeded, "timeseries", bucket="15m", service="auth-api")
    assert [(p["bucket_start"], p["total"]) for p in body["points"]] == [(at(0), 0), (at(15), 3)]


def test_timeseries_with_too_many_points_is_rejected(seeded: TestClient) -> None:
    response = seeded.get(
        "/api/v1/metrics/timeseries", params={"from": at(0), "to": at(120), "bucket": "1m"}
    )
    assert response.status_code == 422  # 120 points > test max of 100
    assert response.json()["error"]["details"] == {
        "points": 120,
        "max_timeseries_points": 100,
        "bucket": "1m",
    }


def test_timeseries_rejects_unknown_bucket(seeded: TestClient) -> None:
    response = seeded.get("/api/v1/metrics/timeseries", params={**WINDOW, "bucket": "7m"})
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


def test_services_summary_lists_every_service_including_idle_ones(seeded: TestClient) -> None:
    items = get(seeded, "services")["items"]
    assert [i["service"] for i in items] == ["auth-api", "checkout-api", "idle-svc"]

    auth, checkout, idle = items
    assert (auth["total"], auth["errors"], auth["error_rate"]) == (3, 0, 0.0)
    assert auth["p95_ms"] == 5.0
    assert auth["last_event_at"] == at(22)
    assert (checkout["total"], checkout["errors"]) == (13, 4)
    assert checkout["p95_ms"] == pytest.approx(200.0)
    assert checkout["last_event_at"] == at(10)
    assert idle == {
        "service": "idle-svc", "total": 0, "errors": 0, "error_rate": None, "p95_ms": None,
        "last_event_at": None,
    }  # fmt: skip


def test_services_summary_applies_environment_filter(seeded: TestClient) -> None:
    items = get(seeded, "services", environment="production")["items"]
    assert [(i["service"], i["total"]) for i in items] == [
        ("auth-api", 3),
        ("checkout-api", 11),
        ("idle-svc", 0),
    ]


def test_default_window_is_the_recent_past(seeded: TestClient) -> None:
    response = seeded.get("/api/v1/metrics/error-rate")  # seeded data is days old
    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 0
    start = datetime.fromisoformat(body["window"]["start"].replace("Z", "+00:00"))
    end = datetime.fromisoformat(body["window"]["end"].replace("Z", "+00:00"))
    assert end - start == timedelta(minutes=60)
    assert abs(datetime.now(timezone.utc) - end) < timedelta(minutes=5)
