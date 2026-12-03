"""WebSocket pump for the live event stream."""

from __future__ import annotations

import asyncio
import contextlib
import logging

from fastapi import WebSocket, WebSocketDisconnect

from tracelens.schemas.streaming import (
    EventMessage,
    HeartbeatMessage,
    StreamFilter,
    SubscribedMessage,
)

log = logging.getLogger(__name__)


async def stream_events(websocket: WebSocket, filters: StreamFilter) -> None:
    app = websocket.app
    broadcaster = app.state.broadcaster
    metrics = app.state.metrics
    heartbeat = app.state.settings.stream_heartbeat_seconds

    await websocket.accept()
    subscription = broadcaster.subscribe()
    metrics.stream_subscribers.inc()
    await websocket.send_text(
        SubscribedMessage(
            filters=filters.model_dump(mode="json", exclude_none=True)
        ).model_dump_json()
    )

    async def watch_client() -> None:
        # The client sends nothing useful; receiving is how we notice it went away.
        while True:
            await websocket.receive_text()

    async def pump() -> None:
        while True:
            try:
                payload = await asyncio.wait_for(subscription.queue.get(), timeout=heartbeat)
            except (TimeoutError, asyncio.TimeoutError):  # distinct classes before Python 3.11
                message = HeartbeatMessage(dropped=subscription.take_dropped())
                await websocket.send_text(message.model_dump_json())
                continue
            if filters.matches(payload):
                await websocket.send_text(
                    EventMessage.model_validate({"event": payload}).model_dump_json()
                )

    watcher = asyncio.create_task(watch_client())
    pumper = asyncio.create_task(pump())
    try:
        done, _pending = await asyncio.wait({watcher, pumper}, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            exc = task.exception()
            if exc is not None and not isinstance(exc, WebSocketDisconnect):
                log.warning("stream closed with error", extra={"error": repr(exc)})
    finally:
        for task in (watcher, pumper):
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, WebSocketDisconnect, Exception):
                await task
        broadcaster.unsubscribe(subscription)
        metrics.stream_subscribers.dec()
        with contextlib.suppress(Exception):
            await websocket.close()
