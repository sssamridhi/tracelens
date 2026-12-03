"""Live stream without a database: filters, broadcasters, and the WebSocket endpoint."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import fakeredis
import fakeredis.aioredis
import pytest
from fastapi.testclient import TestClient

from tracelens.schemas.streaming import StreamFilter
from tracelens.streaming.broadcaster import InProcessBroadcaster, RedisBroadcaster


@pytest.fixture()
def anyio_backend() -> str:
    return "asyncio"


def event(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "id": "00000000-0000-0000-0000-000000000001",
        "timestamp": "2026-12-03T12:00:00Z",
        "received_at": "2026-12-03T12:00:01Z",
        "service": "checkout-api",
        "environment": "production",
        "route": "/api/orders",
        "method": "POST",
        "status_code": 503,
        "latency_ms": 10.0,
        "level": "ERROR",
        "message": "boom",
        "correlation_id": "c-1",
        "trace_id": "4bf92f3577b34da6a3ce929d0e0e4736",
        "span_id": "00f067aa0ba902b7",
    }
    return {**base, **overrides}


@pytest.mark.parametrize(
    "filters, expected",
    [
        ({}, True),
        ({"service": "checkout-api"}, True),
        ({"service": "auth-api"}, False),
        ({"status_class": "5xx"}, True),
        ({"status_class": "2xx"}, False),
        ({"level": "error", "method": "post"}, True),
        ({"trace_id": "4BF92F3577B34DA6A3CE929D0E0E4736"}, True),
        ({"correlation_id": "other"}, False),
    ],
)
def test_stream_filter_matches(filters: dict[str, Any], expected: bool) -> None:
    assert StreamFilter(**filters).matches(event()) is expected


def test_status_class_filter_skips_events_without_status() -> None:
    assert StreamFilter(status_class="5xx").matches(event(status_code=None)) is False


def test_unknown_filter_is_rejected() -> None:
    with pytest.raises(ValueError):
        StreamFilter(limit=5)  # type: ignore[call-arg]


@pytest.mark.anyio
async def test_in_process_broadcaster_fans_out_and_drops_oldest() -> None:
    dropped: list[int] = []
    broadcaster = InProcessBroadcaster(queue_size=2, on_dropped=dropped.append)
    await broadcaster.start()
    a, b = broadcaster.subscribe(), broadcaster.subscribe()
    assert broadcaster.subscriber_count == 2

    broadcaster.publish([event(message="1"), event(message="2"), event(message="3")])
    await asyncio.sleep(0)  # let call_soon_threadsafe run
    assert [m["message"] for m in (a.queue.get_nowait(), a.queue.get_nowait())] == ["2", "3"]
    assert a.take_dropped() == 1 and a.take_dropped() == 0
    assert b.queue.qsize() == 2 and dropped == [1, 1]

    broadcaster.unsubscribe(a)
    broadcaster.publish([event()])
    await asyncio.sleep(0)
    assert a.queue.qsize() == 0 and b.queue.qsize() == 2  # b was full: oldest replaced
    await broadcaster.stop()


@pytest.mark.anyio
async def test_redis_broadcaster_round_trips_through_pubsub() -> None:
    server = fakeredis.FakeServer()
    broadcaster = RedisBroadcaster(
        "redis://unused",
        sync_client=fakeredis.FakeRedis(server=server),
        async_client=fakeredis.aioredis.FakeRedis(server=server),
    )
    await broadcaster.start()
    try:
        subscription = broadcaster.subscribe()
        broadcaster.publish([event(message="via redis")])
        payload = await asyncio.wait_for(subscription.queue.get(), timeout=5)
        assert payload["message"] == "via redis"
    finally:
        await broadcaster.stop()


def test_websocket_stream_delivers_matching_events_only(unit_client: TestClient) -> None:
    app = unit_client.app
    with unit_client.websocket_connect(
        "/api/v1/events/stream?service=checkout-api&status_class=5xx"
    ) as ws:
        hello = ws.receive_json()
        assert hello == {
            "type": "subscribed", "filters": {"service": "checkout-api", "status_class": "5xx"}
        }  # fmt: skip
        app.state.broadcaster.publish(  # type: ignore[attr-defined]
            [
                event(message="skip", status_code=200),
                event(message="take"),
                event(service="auth-api"),
            ]
        )
        message = ws.receive_json()
        assert message["type"] == "event" and message["event"]["message"] == "take"
        assert message["event"]["service"] == "checkout-api"
    assert app.state.broadcaster.subscriber_count == 0  # type: ignore[attr-defined]


@pytest.mark.parametrize("query", ["status_code=9", "bogus=1"])
def test_websocket_rejects_invalid_filters(unit_client: TestClient, query: str) -> None:
    from starlette.websockets import WebSocketDisconnect

    with (
        pytest.raises(WebSocketDisconnect) as info,
        unit_client.websocket_connect(f"/api/v1/events/stream?{query}") as ws,
    ):
        ws.receive_json()
    assert info.value.code == 1008


def test_websocket_heartbeat_reports_drops(unit_settings) -> None:  # type: ignore[no-untyped-def]
    from tracelens.app import create_app
    from tracelens.core.config import Settings

    settings = Settings(
        _env_file=None,
        **{**unit_settings.model_dump(), "stream_heartbeat_seconds": 0.2, "stream_queue_size": 10},
    )
    app = create_app(settings)
    with TestClient(app) as client, client.websocket_connect("/api/v1/events/stream") as ws:
        assert ws.receive_json()["type"] == "subscribed"
        beat = ws.receive_json()
        assert beat == {"type": "heartbeat", "dropped": 0}
        app.state.broadcaster.publish([event(message=str(i)) for i in range(15)])
        got = [ws.receive_json() for _ in range(10)]
        assert [m["event"]["message"] for m in got] == [str(i) for i in range(5, 15)]
        beat = ws.receive_json()
        assert beat["type"] == "heartbeat" and beat["dropped"] == 5
    assert "tracelens_stream_events_dropped_total 5.0" in app.state.metrics.render().decode()
    assert json.loads(json.dumps(beat))  # sanity: messages are plain JSON
