"""Per-service API keys: issuing, revoking and authenticating ingest with them."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from tracelens.app import create_app
from tracelens.core.config import Settings
from tracelens.db.models import ApiKey
from tracelens.services.api_keys import ApiKeyService

ADMIN = "integration-admin-token-0123456789"
AUTH = {"Authorization": f"Bearer {ADMIN}"}


@pytest.fixture(scope="module")
def secured_app(settings: Settings) -> FastAPI:
    """Same database, but admin token + mandatory ingest keys + a tight rate limit."""
    values = settings.model_dump() | {
        "admin_token": ADMIN,
        "ingest_auth_required": True,
        "ingest_rate_limit_per_minute": 10,
    }
    return create_app(Settings(_env_file=None, **values))


@pytest.fixture()
def secured(secured_app: FastAPI, clean_tables: None) -> Iterator[TestClient]:
    secured_app.state.rate_limiter._buckets.clear()
    with TestClient(secured_app) as client:
        yield client


def event(service: str = "checkout-api", **overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "timestamp": "2026-12-03T10:00:00Z",
        "service": service,
        "environment": "production",
        "level": "INFO",
        "message": "hello",
    }
    return base | overrides


def issue(client: TestClient, service: str, name: str = "agents") -> dict[str, Any]:
    response = client.post(
        f"/api/v1/services/{service}/api-keys", json={"name": name}, headers=AUTH
    )
    assert response.status_code == 201, response.text
    body: dict[str, Any] = response.json()
    return body


def test_issue_list_and_revoke_key(secured: TestClient, db_session: Any) -> None:
    assert (
        secured.post("/api/v1/services", json={"name": "checkout-api"}, headers=AUTH).status_code
        == 201
    )

    created = issue(secured, "checkout-api")
    assert created["service"] == "checkout-api"
    assert created["key"].startswith("tl_") and created["key_prefix"] == created["key"][:11]
    assert created["last_used_at"] is None and created["revoked_at"] is None

    listed = secured.get("/api/v1/services/checkout-api/api-keys", headers=AUTH).json()
    assert listed["total"] == 1
    assert "key" not in listed["items"][0]  # never shown again
    stored = db_session.scalar(select(ApiKey))
    assert stored.key_hash != created["key"] and created["key"] not in stored.key_hash

    revoked = secured.delete(
        f"/api/v1/services/checkout-api/api-keys/{created['id']}", headers=AUTH
    )
    assert revoked.status_code == 200 and revoked.json()["revoked_at"] is not None
    again = secured.delete(f"/api/v1/services/checkout-api/api-keys/{created['id']}", headers=AUTH)
    assert again.json()["revoked_at"] == revoked.json()["revoked_at"]  # idempotent


def test_key_management_404s(secured: TestClient) -> None:
    assert (
        secured.post(
            "/api/v1/services/ghost/api-keys", json={"name": "x"}, headers=AUTH
        ).status_code
        == 404
    )
    assert secured.post("/api/v1/services", json={"name": "a"}, headers=AUTH).status_code == 201
    assert secured.post("/api/v1/services", json={"name": "b"}, headers=AUTH).status_code == 201
    key = issue(secured, "a")
    # A key can only be revoked through its own service.
    assert (
        secured.delete(f"/api/v1/services/b/api-keys/{key['id']}", headers=AUTH).status_code == 404
    )


def test_ingest_requires_a_valid_key_when_enforced(secured: TestClient) -> None:
    secured.post("/api/v1/services", json={"name": "checkout-api"}, headers=AUTH)
    batch = {"events": [event()]}

    missing = secured.post("/api/v1/events", json=batch)
    assert missing.status_code == 401
    assert missing.headers["www-authenticate"].startswith("ApiKey")

    garbage = secured.post("/api/v1/events", json=batch, headers={"X-API-Key": "nope"})
    assert garbage.status_code == 401 and garbage.json()["error"]["message"] == "Malformed API key"

    unknown = "tl_" + "A" * 43
    assert (
        secured.post("/api/v1/events", json=batch, headers={"X-API-Key": unknown}).status_code
        == 401
    )

    key = issue(secured, "checkout-api")["key"]
    ok = secured.post("/api/v1/events", json=batch, headers={"X-API-Key": key})
    assert ok.status_code == 201 and ok.json()["accepted"] == 1


def test_key_is_bound_to_its_service(secured: TestClient) -> None:
    for name in ("checkout-api", "search-api"):
        secured.post("/api/v1/services", json={"name": name}, headers=AUTH)
    key = issue(secured, "checkout-api")["key"]

    mixed = {"events": [event(), event("search-api")]}
    response = secured.post("/api/v1/events", json=mixed, headers={"X-API-Key": key})
    assert response.status_code == 403
    assert response.json()["error"]["details"] == {
        "allowed_service": "checkout-api",
        "rejected_services": ["search-api"],
    }
    # Nothing from the batch was stored.
    listed = secured.get("/api/v1/events", headers=AUTH).json()
    assert listed["items"] == []


def test_revoked_key_stops_working_and_last_used_is_tracked(
    secured: TestClient, db_session: Any
) -> None:
    secured.post("/api/v1/services", json={"name": "checkout-api"}, headers=AUTH)
    created = issue(secured, "checkout-api")
    headers = {"X-API-Key": created["key"]}

    assert (
        secured.post("/api/v1/events", json={"events": [event()]}, headers=headers).status_code
        == 201
    )
    listed = secured.get("/api/v1/services/checkout-api/api-keys", headers=AUTH).json()
    first_use = listed["items"][0]["last_used_at"]
    assert first_use is not None

    # Within the touch interval the timestamp is not rewritten on every request.
    assert (
        secured.post("/api/v1/events", json={"events": [event()]}, headers=headers).status_code
        == 201
    )
    listed = secured.get("/api/v1/services/checkout-api/api-keys", headers=AUTH).json()
    assert listed["items"][0]["last_used_at"] == first_use

    later = datetime.now(timezone.utc) + timedelta(minutes=5)
    ApiKeyService(db_session).authenticate(created["key"], now=later)
    listed = secured.get("/api/v1/services/checkout-api/api-keys", headers=AUTH).json()
    assert listed["items"][0]["last_used_at"] != first_use

    secured.delete(f"/api/v1/services/checkout-api/api-keys/{created['id']}", headers=AUTH)
    denied = secured.post("/api/v1/events", json={"events": [event()]}, headers=headers)
    assert denied.status_code == 401
    assert denied.json()["error"]["message"] == "Unknown or revoked API key"


def test_ingest_is_rate_limited_per_key(secured: TestClient) -> None:
    secured.post("/api/v1/services", json={"name": "checkout-api"}, headers=AUTH)
    key_a = issue(secured, "checkout-api", "a")["key"]
    key_b = issue(secured, "checkout-api", "b")["key"]

    batch = {"events": [event() for _ in range(6)]}
    assert (
        secured.post("/api/v1/events", json=batch, headers={"X-API-Key": key_a}).status_code == 201
    )
    limited = secured.post("/api/v1/events", json=batch, headers={"X-API-Key": key_a})
    assert limited.status_code == 429
    assert int(limited.headers["retry-after"]) >= 1
    details = limited.json()["error"]["details"]
    assert details["limit_events_per_minute"] == 10 and details["batch_events"] == 6
    # Another key for the same service has its own bucket.
    assert (
        secured.post("/api/v1/events", json=batch, headers={"X-API-Key": key_b}).status_code == 201
    )

    text = secured.get("/metrics").text
    assert 'tracelens_ingest_batches_total{outcome="rejected_rate_limited"} 1.0' in text


def test_optional_key_is_still_validated_when_not_enforced(client: TestClient) -> None:
    """The shared app does not require keys, but a presented key must be right."""
    client.post("/api/v1/services", json={"name": "checkout-api"})
    anonymous = client.post("/api/v1/events", json={"events": [event()]})
    assert anonymous.status_code == 201
    bad = client.post(
        "/api/v1/events", json={"events": [event()]}, headers={"X-API-Key": "tl_" + "B" * 43}
    )
    assert bad.status_code == 401
