"""Retention policies and the batched purge."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from tracelens.core.config import Settings
from tracelens.db.models import Event
from tracelens.services.retention import RetentionPurger

NOW = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)  # fixed, far from the wall clock


def register(client: TestClient, *names: str) -> None:
    for name in names:
        assert client.post("/api/v1/services", json={"name": name}).status_code == 201


def policy(client: TestClient, **body: Any) -> dict[str, Any]:
    response = client.post("/api/v1/retention-policies", json=body)
    assert response.status_code == 201, response.text
    created: dict[str, Any] = response.json()
    return created


def ingest(client: TestClient, service: str, environment: str, age_days: int, n: int = 1) -> None:
    at = (NOW - timedelta(days=age_days)).isoformat()
    events = [
        {"timestamp": at, "service": service, "environment": environment, "message": f"{age_days}d"}
        for _ in range(n)
    ]
    assert client.post("/api/v1/events", json={"events": events}).status_code == 201


def remaining(db_session: Session) -> dict[tuple[str, str], int]:
    rows = db_session.execute(
        select(Event.environment, Event.message, func.count()).group_by(
            Event.environment, Event.message
        )
    ).all()
    return {(env, msg): count for env, msg, count in rows}


def purger(app: FastAPI, db_session: Session, **overrides: Any) -> RetentionPurger:
    settings = app.state.settings
    if overrides:
        settings = Settings(_env_file=None, **{**settings.model_dump(), **overrides})
    return RetentionPurger(db_session, settings, app.state.metrics)


def test_policy_crud_and_validation(client: TestClient) -> None:
    register(client, "checkout-api")
    created = policy(client, service="checkout-api", environment="production", days=30)
    assert created["service"] == "checkout-api" and created["environment"] == "production"

    listed = client.get("/api/v1/retention-policies").json()
    assert listed["default_days"] == 0 and [p["id"] for p in listed["items"]] == [created["id"]]

    dup = client.post(
        "/api/v1/retention-policies",
        json={"service": "checkout-api", "environment": "production", "days": 7},
    )
    assert dup.status_code == 409

    updated = client.patch(f"/api/v1/retention-policies/{created['id']}", json={"days": 14})
    assert updated.status_code == 200 and updated.json()["days"] == 14
    assert client.get(f"/api/v1/retention-policies/{created['id']}").json()["days"] == 14

    assert client.post("/api/v1/retention-policies", json={"days": 0}).status_code == 422
    assert (
        client.post("/api/v1/retention-policies", json={"service": "ghost", "days": 1}).status_code
        == 422
    )
    assert client.post("/api/v1/retention-policies", json={"days": 1, "x": 1}).status_code == 422

    assert client.delete(f"/api/v1/retention-policies/{created['id']}").status_code == 204
    assert client.get(f"/api/v1/retention-policies/{created['id']}").status_code == 404
    assert client.delete(f"/api/v1/retention-policies/{uuid4()}").status_code == 404


def test_most_specific_policy_wins(app: FastAPI, client: TestClient, db_session: Session) -> None:
    register(client, "checkout-api", "auth-api")
    policy(client, days=10)  # global
    policy(client, service="checkout-api", days=30)
    policy(client, service="checkout-api", environment="staging", days=2)
    policy(client, environment="staging", days=5)

    # (service, environment, age) → governed by:
    ingest(client, "checkout-api", "production", 20)  # checkout (30d): keep
    ingest(client, "checkout-api", "production", 40)  # checkout (30d): purge
    ingest(client, "checkout-api", "staging", 3)  # checkout+staging (2d): purge
    ingest(client, "checkout-api", "staging", 1)  # keep
    ingest(client, "auth-api", "staging", 7)  # staging (5d): purge
    ingest(client, "auth-api", "staging", 4)  # keep
    ingest(client, "auth-api", "production", 12)  # global (10d): purge
    ingest(client, "auth-api", "production", 9)  # keep

    preview = purger(app, db_session).run(NOW, dry_run=True)
    assert preview.dry_run and preview.total_events == 4 and preview.batches == 0
    by_scope = {(s.service, s.environment): s.events for s in preview.scopes}
    assert by_scope == {
        ("checkout-api", "staging"): 1,
        ("checkout-api", None): 1,
        (None, "staging"): 1,
        (None, None): 1,
    }
    assert sum(remaining(db_session).values()) == 8  # preview deleted nothing

    result = purger(app, db_session).run(NOW)
    assert result.total_events == 4 and result.batches == 4
    assert remaining(db_session) == {
        ("production", "20d"): 1,
        ("staging", "1d"): 1,
        ("staging", "4d"): 1,
        ("production", "9d"): 1,
    }
    # Idempotent.
    assert purger(app, db_session).run(NOW).total_events == 0


def test_default_retention_applies_when_no_global_policy(
    app: FastAPI, client: TestClient, db_session: Session
) -> None:
    register(client, "checkout-api")
    ingest(client, "checkout-api", "production", 100)
    ingest(client, "checkout-api", "production", 1)
    assert purger(app, db_session).run(NOW).total_events == 0  # default 0 = keep forever

    result = purger(app, db_session, default_retention_days=30).run(NOW)
    assert result.total_events == 1
    (scope,) = result.scopes
    assert scope.policy_id is None and scope.days == 30 and scope.service is None
    assert list(remaining(db_session)) == [("production", "1d")]


def test_purge_runs_in_batches(app: FastAPI, client: TestClient, db_session: Session) -> None:
    register(client, "checkout-api")
    policy(client, days=1)
    ingest(client, "checkout-api", "production", 5, n=25)
    ingest(client, "checkout-api", "production", 0, n=3)
    result = purger(app, db_session, retention_batch_size=100).run(NOW)
    assert result.total_events == 25
    assert result.batches == 1
    assert sum(remaining(db_session).values()) == 3


def test_purge_endpoint(client: TestClient) -> None:
    register(client, "checkout-api")
    policy(client, service="checkout-api", days=7)
    ingest(client, "checkout-api", "production", 30)
    preview = client.post("/api/v1/retention/purge", params={"dry_run": "true"}).json()
    assert preview["dry_run"] is True and preview["total_events"] == 1
    body = client.post("/api/v1/retention/purge").json()
    assert body["dry_run"] is False and body["total_events"] == 1 and body["batches"] == 1
    assert client.get("/api/v1/events").json()["items"] == []
    metrics = client.get("/metrics").text
    assert "tracelens_retention_events_deleted_total" in metrics
    assert 'tracelens_retention_purges_total{outcome="ok"}' in metrics


@pytest.mark.parametrize("batch_size", [100])
def test_settings_batch_size_floor(batch_size: int) -> None:
    with pytest.raises(ValueError):
        Settings(
            _env_file=None,
            database_url="postgresql://u:p@h/db",
            retention_batch_size=batch_size - 1,
        )
