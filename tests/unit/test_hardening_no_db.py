"""Auth, body-size and header behaviour that needs no database."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from tracelens.app import create_app
from tracelens.core.config import Settings

ADMIN = "unit-admin-token-0123456789"


@pytest.fixture(scope="module")
def secured_client(unit_settings: Settings) -> Iterator[TestClient]:
    settings = unit_settings.model_copy(
        update={"admin_token": ADMIN, "max_request_body_bytes": 1024}
    )
    settings = Settings(_env_file=None, **settings.model_dump())
    with TestClient(create_app(settings)) as client:
        yield client


def test_security_headers_on_every_response(unit_client: TestClient) -> None:
    response = unit_client.get("/health")
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["cache-control"] == "no-store"
    assert unit_client.get("/nope").headers["x-content-type-options"] == "nosniff"


def test_management_api_requires_admin_token(secured_client: TestClient) -> None:
    response = secured_client.get("/api/v1/services")
    assert response.status_code == 401
    assert response.headers["www-authenticate"].startswith("Bearer")
    assert response.json()["error"]["code"] == "unauthorized"
    assert "x-request-id" in response.headers


@pytest.mark.parametrize(
    "authorization",
    ["Bearer wrong-token-0123456789", "Basic dXNlcjpwYXNz", f"Token {ADMIN}", "Bearer "],
)
def test_wrong_scheme_or_token_is_rejected(secured_client: TestClient, authorization: str) -> None:
    response = secured_client.get("/api/v1/alert-rules", headers={"Authorization": authorization})
    assert response.status_code == 401


def test_health_metrics_and_docs_stay_open(secured_client: TestClient) -> None:
    assert secured_client.get("/health").status_code == 200
    assert secured_client.get("/metrics").status_code == 200
    assert secured_client.get("/openapi.json").status_code == 200


def test_openapi_declares_both_security_schemes(secured_client: TestClient) -> None:
    schemes = secured_client.get("/openapi.json").json()["components"]["securitySchemes"]
    assert schemes["AdminToken"]["scheme"] == "bearer"
    assert schemes["ServiceApiKey"] == {
        "type": "apiKey",
        "in": "header",
        "name": "X-API-Key",
        "description": schemes["ServiceApiKey"]["description"],
    }


def test_stream_handshake_requires_admin_token(secured_client: TestClient) -> None:
    with (
        pytest.raises(WebSocketDisconnect) as exc,
        secured_client.websocket_connect("/api/v1/events/stream"),
    ):
        pass
    assert exc.value.code == 1008


def test_declared_oversized_body_is_413_before_reading(secured_client: TestClient) -> None:
    body = b'{"events": [' + b"x" * 2000 + b"]}"
    response = secured_client.post(
        "/api/v1/events", content=body, headers={"Content-Type": "application/json"}
    )
    assert response.status_code == 413
    error = response.json()["error"]
    assert error["code"] == "payload_too_large"
    assert error["details"] == {"max_request_body_bytes": 1024, "content_length": len(body)}


def test_streamed_oversized_body_is_413(secured_client: TestClient) -> None:
    def chunks() -> Iterator[bytes]:
        yield b'{"events": ['
        yield b"x" * 700
        yield b"y" * 700
        yield b"]}"

    response = secured_client.post(
        "/api/v1/events",
        content=chunks(),
        headers={"Content-Type": "application/json", "Transfer-Encoding": "chunked"},
    )
    assert response.status_code == 413
    assert response.json()["error"]["details"] == {"max_request_body_bytes": 1024}


def test_small_body_passes_the_limit(secured_client: TestClient) -> None:
    # 422 proves the body reached validation (the unit app has no database to hit).
    response = secured_client.post("/api/v1/events", json={"events": []})
    assert response.status_code == 422


def test_requests_too_large_counter_is_exposed(secured_client: TestClient) -> None:
    text = secured_client.get("/metrics").text
    assert "tracelens_requests_too_large_total" in text
    assert 'tracelens_scheduler_ticks_total{outcome="skipped"}' in text
