from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from fastapi.testclient import TestClient

T0 = datetime(2026, 9, 26, 8, 0, tzinfo=timezone.utc)


def iso(moment: datetime) -> str:
    return moment.isoformat().replace("+00:00", "Z")


def register(client: TestClient, *names: str) -> None:
    for name in names:
        assert client.post("/api/v1/services", json={"name": name}).status_code == 201


def ingest(client: TestClient, events: list[dict[str, Any]]) -> list[str]:
    response = client.post("/api/v1/events", json={"events": events})
    assert response.status_code == 201, response.text
    ids: list[str] = response.json()["ids"]
    return ids


def search(client: TestClient, **params: Any) -> dict[str, Any]:
    response = client.get("/api/v1/events", params=params)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def make(offset_minutes: int, **overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "timestamp": iso(T0 + timedelta(minutes=offset_minutes)),
        "service": "checkout-api",
        "environment": "production",
        "route": "/api/orders",
        "method": "POST",
        "status_code": 201,
        "latency_ms": 10,
        "level": "INFO",
        "message": f"event at +{offset_minutes}m",
    }
    return {**base, **overrides}


@pytest.fixture()
def seeded(client: TestClient) -> TestClient:
    register(client, "checkout-api", "auth-api")
    ingest(
        client,
        [
            make(0),
            make(1, level="ERROR", status_code=500, message="db timeout", correlation_id="c-1"),
            make(2, environment="staging", status_code=404, method="GET", route="/api/orders/9"),
            make(3, service="auth-api", route="/login", status_code=401, level="WARNING"),
            make(
                4,
                service="auth-api",
                route="/login",
                status_code=200,
                correlation_id="c-1",
                traceparent="00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01",
            ),
        ],
    )
    return client


def messages(page: dict[str, Any]) -> list[str]:
    return [item["message"] for item in page["items"]]


def test_results_are_newest_first(seeded: TestClient) -> None:
    page = search(seeded)
    assert messages(page) == ["event at +4m", "event at +3m", "event at +2m", "db timeout",
                              "event at +0m"]  # fmt: skip
    assert page["next_cursor"] is None


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        ({"service": "auth-api"}, ["event at +4m", "event at +3m"]),
        ({"environment": "staging"}, ["event at +2m"]),
        ({"level": "error"}, ["db timeout"]),
        ({"status_code": 404}, ["event at +2m"]),
        ({"status_class": "4xx"}, ["event at +3m", "event at +2m"]),
        ({"status_class": "5xx"}, ["db timeout"]),
        ({"route": "/login"}, ["event at +4m", "event at +3m"]),
        ({"method": "get"}, ["event at +2m"]),
        ({"correlation_id": "c-1"}, ["event at +4m", "db timeout"]),
        ({"trace_id": "4BF92F3577B34DA6A3CE929D0E0E4736"}, ["event at +4m"]),
        ({"trace_id": "0" * 32}, []),
        ({"service": "auth-api", "status_class": "2xx"}, ["event at +4m"]),
        ({"service": "ghost"}, []),
    ],
)
def test_filters(seeded: TestClient, params: dict[str, Any], expected: list[str]) -> None:
    assert messages(search(seeded, **params)) == expected


def test_time_range_is_half_open(seeded: TestClient) -> None:
    window = search(
        seeded, **{"from": iso(T0 + timedelta(minutes=1)), "to": iso(T0 + timedelta(minutes=3))}
    )
    assert messages(window) == ["event at +2m", "db timeout"]


def test_cursor_pagination_walks_every_event_exactly_once(client: TestClient) -> None:
    register(client, "checkout-api")
    ids = set(ingest(client, [make(i) for i in range(25)]))

    seen: list[str] = []
    cursor: str | None = None
    pages = 0
    while True:
        page = search(client, limit=10, **({"cursor": cursor} if cursor else {}))
        pages += 1
        seen.extend(item["id"] for item in page["items"])
        cursor = page["next_cursor"]
        if cursor is None:
            break

    assert pages == 3
    assert len(seen) == 25
    assert set(seen) == ids
    assert len(set(seen)) == 25


def test_cursor_pagination_is_stable_with_identical_timestamps(client: TestClient) -> None:
    register(client, "checkout-api")
    ids = set(ingest(client, [make(0, message=f"same {i}") for i in range(12)]))

    first = search(client, limit=5)
    second = search(client, limit=5, cursor=first["next_cursor"])
    third = search(client, limit=5, cursor=second["next_cursor"])

    collected = [item["id"] for page in (first, second, third) for item in page["items"]]
    assert len(collected) == 12
    assert set(collected) == ids
    assert third["next_cursor"] is None


def test_default_page_size_comes_from_settings(client: TestClient) -> None:
    register(client, "checkout-api")
    ingest(client, [make(i) for i in range(11)])
    page = search(client)  # test settings: default_page_size = 10
    assert len(page["items"]) == 10
    assert page["next_cursor"] is not None


def test_limit_above_maximum_is_rejected(client: TestClient) -> None:
    response = client.get("/api/v1/events", params={"limit": 101})  # max_page_size = 100
    assert response.status_code == 422
    assert response.json()["error"]["details"] == {"max_page_size": 100}


def test_malformed_cursor_is_bad_request(client: TestClient) -> None:
    response = client.get("/api/v1/events", params={"cursor": "definitely-not-a-cursor"})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "bad_request"
