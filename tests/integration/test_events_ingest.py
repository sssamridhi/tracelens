from __future__ import annotations

from typing import Any
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from tracelens.db.models import Event


def register(client: TestClient, *names: str) -> None:
    for name in names:
        assert client.post("/api/v1/services", json={"name": name}).status_code == 201


def event(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "timestamp": "2026-09-26T10:00:00+02:00",
        "service": "checkout-api",
        "environment": "production",
        "route": "/api/orders",
        "method": "POST",
        "status_code": 201,
        "latency_ms": 42.5,
        "level": "INFO",
        "message": "order placed",
        "correlation_id": "req-1",
    }
    return {**base, **overrides}


def test_ingest_batch_persists_every_event(client: TestClient, db_session: Session) -> None:
    register(client, "checkout-api")
    batch = [event(message=f"event {i}") for i in range(3)]

    response = client.post("/api/v1/events", json={"events": batch})

    assert response.status_code == 201
    body = response.json()
    assert body["accepted"] == 3
    assert len(set(body["ids"])) == 3
    assert db_session.scalar(select(func.count()).select_from(Event)) == 3


def test_ingested_event_round_trips_with_utc_timestamp(client: TestClient) -> None:
    register(client, "checkout-api")
    created = client.post("/api/v1/events", json={"events": [event()]})
    event_id = created.json()["ids"][0]

    fetched = client.get(f"/api/v1/events/{event_id}")

    assert fetched.status_code == 200
    body = fetched.json()
    assert body["id"] == event_id
    assert body["service"] == "checkout-api"
    assert body["timestamp"] == "2026-09-26T08:00:00Z"  # +02:00 normalised to UTC
    assert body["received_at"].endswith("Z")
    assert body["route"] == "/api/orders"
    assert body["method"] == "POST"
    assert body["status_code"] == 201
    assert body["latency_ms"] == 42.5
    assert body["level"] == "INFO"
    assert body["message"] == "order placed"
    assert body["correlation_id"] == "req-1"


def test_trace_context_round_trips(client: TestClient) -> None:
    register(client, "checkout-api")
    trace, span = "4bf92f3577b34da6a3ce929d0e0e4736", "00f067aa0ba902b7"
    ids = client.post(
        "/api/v1/events",
        json={
            "events": [
                event(traceparent=f"00-{trace}-{span}-01"),
                event(trace_id=trace, span_id="00f067aa0ba902b8"),
                event(),
            ]
        },
    ).json()["ids"]

    rows = [client.get(f"/api/v1/events/{event_id}").json() for event_id in ids]
    assert [(row["trace_id"], row["span_id"]) for row in rows] == [
        (trace, span),
        (trace, "00f067aa0ba902b8"),
        (None, None),
    ]
    assert "traceparent" not in rows[0]


def test_optional_fields_may_be_omitted(client: TestClient) -> None:
    register(client, "worker")
    minimal = {
        "timestamp": "2026-09-26T08:00:00Z",
        "service": "worker",
        "environment": "staging",
        "message": "tick",
    }
    created = client.post("/api/v1/events", json={"events": [minimal]})
    assert created.status_code == 201
    body = client.get(f"/api/v1/events/{created.json()['ids'][0]}").json()
    assert body["route"] is None
    assert body["status_code"] is None
    assert body["latency_ms"] is None
    assert body["level"] == "INFO"


def test_unregistered_service_rejects_the_whole_batch(
    client: TestClient, db_session: Session
) -> None:
    register(client, "checkout-api")
    batch = [event(), event(service="ghost"), event(service="phantom")]

    response = client.post("/api/v1/events", json={"events": batch})

    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "unprocessable"
    assert error["details"] == {"unknown_services": ["ghost", "phantom"]}
    assert db_session.scalar(select(func.count()).select_from(Event)) == 0  # atomic


def test_batch_above_configured_maximum_is_rejected(client: TestClient) -> None:
    register(client, "checkout-api")
    too_many = [event() for _ in range(51)]  # test settings: max_batch_size = 50

    response = client.post("/api/v1/events", json={"events": too_many})

    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "unprocessable"
    assert error["details"] == {"max_batch_size": 50, "received": 51}


def test_empty_batch_is_a_validation_error(client: TestClient) -> None:
    response = client.post("/api/v1/events", json={"events": []})
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


def test_unknown_event_id_is_404(client: TestClient) -> None:
    response = client.get(f"/api/v1/events/{uuid4()}")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"
