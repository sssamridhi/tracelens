from __future__ import annotations

from typing import Any
from uuid import uuid4

from fastapi.testclient import TestClient


def rule(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "name": "checkout 5xx",
        "metric": "error_rate",
        "threshold": 0.05,
        "service": "checkout-api",
        "window_minutes": 5,
        "for_minutes": 2,
        "min_samples": 10,
        "webhook_url": "https://hooks.example.com/tracelens",
    }
    return {**base, **overrides}


def register(client: TestClient, *names: str) -> None:
    for name in names:
        assert client.post("/api/v1/services", json={"name": name}).status_code == 201


def test_create_get_list_update_delete(client: TestClient) -> None:
    register(client, "checkout-api")
    created = client.post("/api/v1/alert-rules", json=rule())
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["service"] == "checkout-api"
    assert body["enabled"] is True
    assert body["webhook_url"] == "https://hooks.example.com/tracelens"
    rule_id = body["id"]

    assert client.get(f"/api/v1/alert-rules/{rule_id}").json() == body
    listed = client.get("/api/v1/alert-rules").json()
    assert listed["total"] == 1 and listed["items"][0]["id"] == rule_id

    updated = client.patch(
        f"/api/v1/alert-rules/{rule_id}", json={"enabled": False, "threshold": 0.2}
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["enabled"] is False
    assert updated.json()["threshold"] == 0.2
    assert updated.json()["for_minutes"] == 2  # untouched

    cleared = client.patch(f"/api/v1/alert-rules/{rule_id}", json={"webhook_url": None})
    assert cleared.json()["webhook_url"] is None

    assert client.delete(f"/api/v1/alert-rules/{rule_id}").status_code == 204
    assert client.get(f"/api/v1/alert-rules/{rule_id}").status_code == 404
    assert client.get("/api/v1/alert-rules").json()["total"] == 0


def test_global_rule_has_no_service(client: TestClient) -> None:
    created = client.post("/api/v1/alert-rules", json=rule(service=None, name="any 5xx"))
    assert created.status_code == 201, created.text
    assert created.json()["service"] is None


def test_duplicate_name_is_a_conflict(client: TestClient) -> None:
    register(client, "checkout-api")
    assert client.post("/api/v1/alert-rules", json=rule()).status_code == 201
    dup = client.post("/api/v1/alert-rules", json=rule())
    assert dup.status_code == 409
    assert dup.json()["error"]["code"] == "conflict"


def test_unregistered_service_is_unprocessable(client: TestClient) -> None:
    response = client.post("/api/v1/alert-rules", json=rule(service="ghost"))
    assert response.status_code == 422
    assert response.json()["error"]["details"] == {"unknown_services": ["ghost"]}


def test_invalid_payloads(client: TestClient) -> None:
    assert client.post("/api/v1/alert-rules", json=rule(threshold=2)).status_code == 422
    assert client.post("/api/v1/alert-rules", json=rule(window_minutes=0)).status_code == 422
    assert client.post("/api/v1/alert-rules", json=rule(webhook_url="x")).status_code == 422


def test_update_cannot_push_error_rate_threshold_above_one(client: TestClient) -> None:
    created = client.post("/api/v1/alert-rules", json=rule(service=None)).json()
    bad = client.patch(f"/api/v1/alert-rules/{created['id']}", json={"threshold": 1.5})
    assert bad.status_code == 422
    assert client.get(f"/api/v1/alert-rules/{created['id']}").json()["threshold"] == 0.05


def test_empty_update_and_unknown_rule(client: TestClient) -> None:
    created = client.post("/api/v1/alert-rules", json=rule(service=None)).json()
    assert client.patch(f"/api/v1/alert-rules/{created['id']}", json={}).status_code == 422
    assert (
        client.patch(f"/api/v1/alert-rules/{uuid4()}", json={"enabled": False}).status_code == 404
    )
    assert client.delete(f"/api/v1/alert-rules/{uuid4()}").status_code == 404
