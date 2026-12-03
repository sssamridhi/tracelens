"""Evaluator state machine, webhook outbox and the on-demand evaluate endpoint."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from tracelens.services.alerting import AlertEvaluator
from tracelens.services.notifications import EVENT_HEADER, WebhookNotifier

T0 = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)  # fixed, far from the wall clock
HOOK = "https://hooks.example.com/tracelens"


class FakeWebhook:
    """Records every request; answers with the queued status codes (default 200)."""

    def __init__(self) -> None:
        self.requests: list[httpx2.Request] = []
        self.responses: list[int | Exception] = []

    def transport(self) -> httpx2.MockTransport:
        return httpx2.MockTransport(self._handle)

    def _handle(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        outcome = self.responses.pop(0) if self.responses else 200
        if isinstance(outcome, Exception):
            raise outcome
        return httpx2.Response(outcome, json={"ok": outcome < 300})

    def payloads(self) -> list[dict[str, Any]]:
        return [json.loads(r.content) for r in self.requests]


def register(client: TestClient, *names: str) -> None:
    for name in names:
        assert client.post("/api/v1/services", json={"name": name}).status_code == 201


def ingest(client: TestClient, events: list[dict[str, Any]]) -> None:
    response = client.post("/api/v1/events", json={"events": events})
    assert response.status_code == 201, response.text


def make(at: datetime, *, service: str = "checkout-api", **overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "timestamp": at.isoformat(),
        "service": service,
        "environment": "production",
        "route": "/api/orders",
        "method": "POST",
        "status_code": 200,
        "latency_ms": 50,
        "level": "INFO",
        "message": "ok",
    }
    return {**base, **overrides}


def create_rule(client: TestClient, **overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "name": "checkout 5xx",
        "metric": "error_rate",
        "threshold": 0.5,
        "service": "checkout-api",
        "window_minutes": 5,
        "for_minutes": 0,
        "min_samples": 2,
        "webhook_url": HOOK,
    }
    body.update(overrides)
    response = client.post("/api/v1/alert-rules", json=body)
    assert response.status_code == 201, response.text
    result: dict[str, Any] = response.json()
    return result


def seed_errors(client: TestClient, at: datetime, errors: int, oks: int) -> None:
    events = [make(at, status_code=500, level="ERROR", message="boom") for _ in range(errors)]
    events += [make(at) for _ in range(oks)]
    ingest(client, events)


@pytest.fixture()
def evaluator(app: FastAPI, db_session: Session) -> AlertEvaluator:
    return AlertEvaluator(db_session, app.state.settings, app.state.metrics)


@pytest.fixture()
def webhook(app: FastAPI) -> Iterator[FakeWebhook]:
    fake = FakeWebhook()
    previous = app.state.webhook_transport
    app.state.webhook_transport = fake.transport()
    yield fake
    app.state.webhook_transport = previous


def notifier(app: FastAPI, db_session: Session, webhook: FakeWebhook) -> WebhookNotifier:
    return WebhookNotifier(
        db_session, app.state.settings, app.state.metrics, transport=webhook.transport()
    )


def metric_value(exposition: str, series: str) -> float:
    for line in exposition.splitlines():
        if line.startswith(series + " "):
            return float(line.split()[-1])
    raise AssertionError(f"{series} not exposed")


def alerts(client: TestClient, **params: Any) -> list[dict[str, Any]]:
    response = client.get("/api/v1/alerts", params=params)
    assert response.status_code == 200, response.text
    items: list[dict[str, Any]] = response.json()["items"]
    return items


# --------------------------------------------------------------- state machine


def test_no_breach_creates_nothing(client: TestClient, evaluator: AlertEvaluator) -> None:
    register(client, "checkout-api")
    create_rule(client)
    seed_errors(client, T0 - timedelta(minutes=1), errors=1, oks=9)
    result = evaluator.evaluate(T0)
    assert result.rules_evaluated == 1
    assert result.transitions == []
    assert alerts(client) == []


def test_min_samples_suppresses_noisy_windows(
    client: TestClient, evaluator: AlertEvaluator
) -> None:
    register(client, "checkout-api")
    create_rule(client, min_samples=5)
    seed_errors(client, T0 - timedelta(minutes=1), errors=2, oks=0)  # rate 1.0 but 2 samples
    assert evaluator.evaluate(T0).transitions == []


def test_breach_fires_immediately_when_for_is_zero_and_resolves_when_clear(
    client: TestClient, evaluator: AlertEvaluator
) -> None:
    register(client, "checkout-api")
    rule = create_rule(client)
    seed_errors(client, T0 - timedelta(minutes=1), errors=3, oks=1)

    result = evaluator.evaluate(T0)
    (t,) = result.transitions
    assert (t.from_state, t.to_state.value) == (None, "firing")
    assert t.value == 0.75 and t.samples == 4 and t.rule_id.hex == rule["id"].replace("-", "")
    assert result.notifications_queued == 1

    (alert,) = alerts(client)
    assert alert["state"] == "firing"
    assert alert["fired_at"] == alert["started_at"] == T0.isoformat().replace("+00:00", "Z")
    assert alert["last_value"] == 0.75

    # Still breaching: no new transition, instance updated in place.
    assert evaluator.evaluate(T0 + timedelta(minutes=1)).transitions == []
    assert len(alerts(client)) == 1

    # Window slides past the errors: resolved, resolved notification queued.
    result = evaluator.evaluate(T0 + timedelta(minutes=6))
    (t,) = result.transitions
    assert (t.from_state.value, t.to_state.value) == ("firing", "resolved")  # type: ignore[union-attr]
    assert result.notifications_queued == 1
    (alert,) = alerts(client)
    assert alert["state"] == "resolved" and alert["resolved_at"] is not None
    assert alert["last_value"] is None  # no events left in the window

    detail = client.get(f"/api/v1/alerts/{alert['id']}").json()
    assert [n["kind"] for n in detail["notifications"]] == ["firing", "resolved"]
    assert all(n["status"] == "pending" for n in detail["notifications"])


def test_for_duration_holds_in_pending_then_fires(
    client: TestClient, evaluator: AlertEvaluator
) -> None:
    register(client, "checkout-api")
    create_rule(client, for_minutes=3, window_minutes=10)
    seed_errors(client, T0 - timedelta(minutes=1), errors=3, oks=1)

    (t,) = evaluator.evaluate(T0).transitions
    assert (t.from_state, t.to_state.value) == (None, "pending")
    assert evaluator.evaluate(T0 + timedelta(minutes=2)).transitions == []
    assert alerts(client)[0]["state"] == "pending"

    (t,) = evaluator.evaluate(T0 + timedelta(minutes=3)).transitions
    assert (t.from_state.value, t.to_state.value) == ("pending", "firing")  # type: ignore[union-attr]
    alert = alerts(client)[0]
    assert alert["started_at"] == T0.isoformat().replace("+00:00", "Z")
    assert alert["fired_at"] == (T0 + timedelta(minutes=3)).isoformat().replace("+00:00", "Z")


def test_pending_that_clears_resolves_silently(
    client: TestClient, evaluator: AlertEvaluator
) -> None:
    register(client, "checkout-api")
    create_rule(client, for_minutes=5, window_minutes=2)
    seed_errors(client, T0 - timedelta(minutes=1), errors=3, oks=1)
    assert evaluator.evaluate(T0).transitions[0].to_state.value == "pending"

    result = evaluator.evaluate(T0 + timedelta(minutes=3))  # window no longer covers the errors
    (t,) = result.transitions
    assert (t.from_state.value, t.to_state.value) == ("pending", "resolved")  # type: ignore[union-attr]
    assert result.notifications_queued == 0
    (alert,) = alerts(client)
    assert alert["fired_at"] is None and alert["resolved_at"] is not None


def test_p95_latency_rule_and_scope_filters(client: TestClient, evaluator: AlertEvaluator) -> None:
    register(client, "checkout-api", "auth-api")
    create_rule(client, name="slow checkout", metric="p95_latency_ms", threshold=300, min_samples=3)
    at = T0 - timedelta(minutes=1)
    ingest(client, [make(at, latency_ms=ms) for ms in (100, 120, 900)])
    ingest(client, [make(at, service="auth-api", latency_ms=5000) for _ in range(3)])

    (t,) = evaluator.evaluate(T0).transitions
    assert t.rule_name == "slow checkout" and t.to_state.value == "firing"
    assert t.value is not None and t.value > 300
    assert t.samples == 3  # auth-api is out of scope


def test_disabled_rules_are_skipped(client: TestClient, evaluator: AlertEvaluator) -> None:
    register(client, "checkout-api")
    create_rule(client, enabled=False)
    seed_errors(client, T0 - timedelta(minutes=1), errors=5, oks=0)
    result = evaluator.evaluate(T0)
    assert result.rules_evaluated == 0 and result.transitions == []


# -------------------------------------------------------------------- webhooks


def test_webhook_is_delivered_with_payload_and_headers(
    app: FastAPI,
    client: TestClient,
    db_session: Session,
    evaluator: AlertEvaluator,
    webhook: FakeWebhook,
) -> None:
    register(client, "checkout-api")
    rule = create_rule(client)
    seed_errors(client, T0 - timedelta(minutes=1), errors=3, oks=1)
    evaluator.evaluate(T0)

    summary = notifier(app, db_session, webhook).deliver_due(T0)
    assert summary.model_dump() == {"delivered": 1, "retrying": 0, "failed": 0}

    (request,) = webhook.requests
    assert str(request.url) == HOOK
    assert request.headers[EVENT_HEADER] == "firing"
    assert request.headers["user-agent"].startswith("tracelens/")
    (payload,) = webhook.payloads()
    assert payload["type"] == "alert.firing"
    assert payload["rule"]["id"] == rule["id"]
    assert payload["alert"]["state"] == "firing"
    assert payload["alert"]["last_value"] == 0.75

    (alert,) = alerts(client)
    (note,) = client.get(f"/api/v1/alerts/{alert['id']}").json()["notifications"]
    assert note["status"] == "delivered" and note["attempts"] == 1
    assert note["response_status"] == 200 and note["delivered_at"] is not None


def test_webhook_retries_with_backoff_then_fails(
    app: FastAPI,
    client: TestClient,
    db_session: Session,
    evaluator: AlertEvaluator,
    webhook: FakeWebhook,
) -> None:
    register(client, "checkout-api")
    create_rule(client)
    seed_errors(client, T0 - timedelta(minutes=1), errors=3, oks=1)
    evaluator.evaluate(T0)
    sender = notifier(app, db_session, webhook)
    webhook.responses = [503, httpx2.ConnectError("refused"), 500]

    assert sender.deliver_due(T0).retrying == 1
    (alert,) = alerts(client)
    note = client.get(f"/api/v1/alerts/{alert['id']}").json()["notifications"][0]
    assert note["status"] == "pending" and note["attempts"] == 1
    assert note["response_status"] == 503 and "503" in note["last_error"]
    retry_at = datetime.fromisoformat(note["next_attempt_at"].replace("Z", "+00:00"))
    assert retry_at == T0 + timedelta(seconds=60)  # backoff base from test settings

    # Not due yet: nothing happens.
    assert sender.deliver_due(T0 + timedelta(seconds=30)).model_dump() == {
        "delivered": 0, "retrying": 0, "failed": 0
    }  # fmt: skip
    assert sender.deliver_due(retry_at).retrying == 1  # attempt 2: connection error
    note = client.get(f"/api/v1/alerts/{alert['id']}").json()["notifications"][0]
    assert note["response_status"] is None and "ConnectError" in note["last_error"]
    assert datetime.fromisoformat(note["next_attempt_at"].replace("Z", "+00:00")) == (
        retry_at + timedelta(seconds=120)
    )

    assert sender.deliver_due(T0 + timedelta(hours=1)).failed == 1  # attempt 3 of 3
    note = client.get(f"/api/v1/alerts/{alert['id']}").json()["notifications"][0]
    assert note["status"] == "failed" and note["attempts"] == 3
    assert len(webhook.requests) == 3
    assert sender.deliver_due(T0 + timedelta(hours=2)).model_dump() == {
        "delivered": 0, "retrying": 0, "failed": 0
    }  # fmt: skip


def test_rules_without_webhook_queue_nothing(client: TestClient, evaluator: AlertEvaluator) -> None:
    register(client, "checkout-api")
    create_rule(client, webhook_url=None)
    seed_errors(client, T0 - timedelta(minutes=1), errors=3, oks=1)
    result = evaluator.evaluate(T0)
    assert result.transitions[0].to_state.value == "firing"
    assert result.notifications_queued == 0


# ---------------------------------------------------------------- HTTP surface


def test_evaluate_endpoint_runs_a_pass_and_delivers(
    client: TestClient, webhook: FakeWebhook
) -> None:
    register(client, "checkout-api")
    create_rule(client)
    now = datetime.now(tz=timezone.utc)
    seed_errors(client, now - timedelta(minutes=1), errors=3, oks=1)

    response = client.post("/api/v1/alerts/evaluate")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["rules_evaluated"] == 1
    assert [t["to_state"] for t in body["transitions"]] == ["firing"]
    assert body["notifications"] == {"delivered": 1, "retrying": 0, "failed": 0}
    assert webhook.payloads()[0]["type"] == "alert.firing"

    # Counters are cumulative for the session-scoped app; the gauge is a point-in-time value.
    metrics = client.get("/metrics").text
    assert "tracelens_alerts_firing 1.0" in metrics
    assert metric_value(metrics, 'tracelens_alert_transitions_total{to_state="firing"}') >= 1
    assert metric_value(metrics, 'tracelens_alert_notifications_total{outcome="delivered"}') >= 1


def test_alert_listing_filters(client: TestClient, evaluator: AlertEvaluator) -> None:
    register(client, "checkout-api", "auth-api")
    r1 = create_rule(client, name="checkout", webhook_url=None)
    create_rule(client, name="auth", service="auth-api", webhook_url=None)
    seed_errors(client, T0 - timedelta(minutes=1), errors=3, oks=1)
    ingest(client, [make(T0 - timedelta(minutes=1), service="auth-api", status_code=503)] * 2)
    evaluator.evaluate(T0)
    evaluator.evaluate(T0 + timedelta(minutes=10))  # both resolve

    assert len(alerts(client)) == 2
    assert [a["rule_name"] for a in alerts(client, service="auth-api")] == ["auth"]
    assert [a["rule_name"] for a in alerts(client, rule_id=r1["id"])] == ["checkout"]
    assert alerts(client, state="FIRING") == []
    assert len(alerts(client, state="resolved")) == 2
    assert alerts(client, **{"from": (T0 + timedelta(minutes=1)).isoformat()}) == []
    assert client.get("/api/v1/alerts", params={"limit": 1000}).status_code == 422
    assert client.get(f"/api/v1/alerts/{r1['id']}").status_code == 404  # a rule id, not an alert
