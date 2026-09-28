"""API behaviour that does not need a database: probes, envelopes, request ids."""

from __future__ import annotations

from fastapi.testclient import TestClient

from tracelens import __version__
from tracelens.app import create_app
from tracelens.core.config import Settings
from tracelens.core.exceptions import ConflictError


def test_health_reports_ok_and_version(unit_client: TestClient) -> None:
    response = unit_client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "version": __version__}


def test_ready_is_503_when_database_is_unreachable(unit_client: TestClient) -> None:
    response = unit_client.get("/ready")
    assert response.status_code == 503
    assert response.json() == {"status": "not_ready", "checks": {"database": "unavailable"}}


def test_request_id_is_generated_when_absent(unit_client: TestClient) -> None:
    request_id = unit_client.get("/health").headers["x-request-id"]
    assert len(request_id) == 32
    assert int(request_id, 16)  # hex


def test_safe_incoming_request_id_is_echoed(unit_client: TestClient) -> None:
    response = unit_client.get("/health", headers={"X-Request-ID": "trace-abc.123:xyz"})
    assert response.headers["x-request-id"] == "trace-abc.123:xyz"


def test_unsafe_incoming_request_id_is_replaced(unit_client: TestClient) -> None:
    response = unit_client.get("/health", headers={"X-Request-ID": "bad id\twith spaces"})
    assert response.headers["x-request-id"] != "bad id\twith spaces"
    assert len(response.headers["x-request-id"]) == 32


def test_unknown_route_uses_error_envelope(unit_client: TestClient) -> None:
    response = unit_client.get("/nope")
    assert response.status_code == 404
    assert response.json() == {
        "error": {"code": "not_found", "message": "Not Found", "details": None}
    }


def test_method_not_allowed_uses_error_envelope(unit_client: TestClient) -> None:
    response = unit_client.delete("/health")
    assert response.status_code == 405
    assert response.json()["error"]["code"] == "method_not_allowed"


def test_body_validation_error_envelope_never_echoes_input(unit_client: TestClient) -> None:
    response = unit_client.post("/api/v1/services", json={"name": "Bad Name", "secret": "x"})
    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "validation_error"
    locs = [detail["loc"] for detail in error["details"]]
    assert ["body", "name"] in locs
    assert all(set(detail) == {"loc", "msg", "type"} for detail in error["details"])
    assert "Bad Name" not in response.text


def test_query_validation_error_envelope(unit_client: TestClient) -> None:
    response = unit_client.get(
        "/api/v1/events", params={"from": "2026-01-02T00:00:00Z", "to": "2026-01-01T00:00:00Z"}
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


def test_app_errors_and_crashes_are_rendered_with_envelope(unit_settings: Settings) -> None:
    app = create_app(unit_settings)

    @app.get("/boom-conflict")
    def boom_conflict() -> None:
        raise ConflictError("already there", details={"name": "x"})

    @app.get("/boom-crash")
    def boom_crash() -> None:
        raise RuntimeError("kaboom")

    with TestClient(app) as client:  # raise_server_exceptions=True: nothing may escape
        conflict = client.get("/boom-conflict")
        assert conflict.status_code == 409
        assert conflict.json() == {
            "error": {"code": "conflict", "message": "already there", "details": {"name": "x"}}
        }

        crash = client.get("/boom-crash")
        assert crash.status_code == 500
        assert crash.json() == {
            "error": {"code": "internal_error", "message": "Internal server error", "details": None}
        }
        assert "kaboom" not in crash.text
        assert "x-request-id" in crash.headers
