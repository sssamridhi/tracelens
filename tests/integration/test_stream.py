"""Ingested events reach live subscribers."""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient


def register(client: TestClient, *names: str) -> None:
    for name in names:
        assert client.post("/api/v1/services", json={"name": name}).status_code == 201


def event(service: str, status: int, message: str) -> dict[str, Any]:
    return {
        "timestamp": "2026-12-03T12:00:00Z",
        "service": service,
        "environment": "production",
        "status_code": status,
        "message": message,
    }


def test_ingest_pushes_stored_events_to_matching_subscribers(client: TestClient) -> None:
    register(client, "checkout-api", "auth-api")
    with (
        client.websocket_connect("/api/v1/events/stream") as everything,
        client.websocket_connect("/api/v1/events/stream?service=auth-api") as auth_only,
    ):
        assert everything.receive_json()["type"] == "subscribed"
        assert auth_only.receive_json()["type"] == "subscribed"

        response = client.post(
            "/api/v1/events",
            json={
                "events": [
                    event("checkout-api", 200, "one"),
                    event("auth-api", 500, "two"),
                    event("checkout-api", 201, "three"),
                ]
            },
        )
        assert response.status_code == 201, response.text
        ids = response.json()["ids"]

        got = [everything.receive_json() for _ in range(3)]
        assert [m["event"]["message"] for m in got] == ["one", "two", "three"]
        assert [m["event"]["id"] for m in got] == ids  # the stored rows, ids included
        assert got[0]["event"]["received_at"] is not None

        only = auth_only.receive_json()
        assert only["event"]["service"] == "auth-api" and only["event"]["message"] == "two"

    metrics = client.get("/metrics").text
    assert "tracelens_stream_subscribers 0.0" in metrics


def test_rejected_batches_publish_nothing(client: TestClient) -> None:
    register(client, "checkout-api")
    with client.websocket_connect("/api/v1/events/stream") as ws:
        ws.receive_json()
        bad = client.post("/api/v1/events", json={"events": [event("ghost", 200, "x")]})
        assert bad.status_code == 422
        ok = client.post("/api/v1/events", json={"events": [event("checkout-api", 200, "y")]})
        assert ok.status_code == 201
        assert ws.receive_json()["event"]["message"] == "y"  # nothing from the rejected batch
