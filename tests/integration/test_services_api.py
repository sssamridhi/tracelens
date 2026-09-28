from __future__ import annotations

from fastapi.testclient import TestClient


def test_register_then_fetch_and_list(client: TestClient) -> None:
    created = client.post(
        "/api/v1/services", json={"name": "checkout-api", "description": "Checkout"}
    )
    assert created.status_code == 201
    body = created.json()
    assert body["name"] == "checkout-api"
    assert body["description"] == "Checkout"
    assert body["created_at"] == body["updated_at"]

    fetched = client.get("/api/v1/services/checkout-api")
    assert fetched.status_code == 200
    assert fetched.json() == body

    client.post("/api/v1/services", json={"name": "auth-api"})
    listed = client.get("/api/v1/services")
    assert listed.status_code == 200
    assert listed.json()["total"] == 2
    assert [item["name"] for item in listed.json()["items"]] == ["auth-api", "checkout-api"]


def test_duplicate_registration_is_a_conflict(client: TestClient) -> None:
    assert client.post("/api/v1/services", json={"name": "checkout-api"}).status_code == 201
    duplicate = client.post("/api/v1/services", json={"name": "checkout-api"})
    assert duplicate.status_code == 409
    assert duplicate.json()["error"]["code"] == "conflict"
    assert "checkout-api" in duplicate.json()["error"]["message"]


def test_unknown_service_is_404(client: TestClient) -> None:
    response = client.get("/api/v1/services/ghost")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


def test_ready_is_200_with_a_live_database(client: TestClient) -> None:
    response = client.get("/ready")
    assert response.status_code == 200
    assert response.json() == {"status": "ready", "checks": {"database": "ok"}}
