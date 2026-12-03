"""Fan-out of freshly ingested events to live subscribers.

Two backends share one interface:

* ``InProcessBroadcaster`` — subscribers are asyncio queues in this process.
  Enough for a single API replica.
* ``RedisBroadcaster`` — publishes each batch to a Redis channel and runs one
  listener task that feeds the local in-process fan-out, so every API replica
  sees every event (``TRACELENS_REDIS_URL``).

``publish`` is synchronous and thread-safe because ingestion runs in FastAPI's
thread pool; it hands the payload to the event loop with
``call_soon_threadsafe``. Each subscription has a bounded queue: a slow client
loses the oldest messages and is told how many were dropped, instead of
stalling ingestion or growing memory without bound.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, cast

import redis
import redis.asyncio as aioredis

log = logging.getLogger(__name__)

CHANNEL = "tracelens:events"
Payload = dict[str, Any]


@dataclass(eq=False)  # identity semantics: subscriptions live in a set
class Subscription:
    queue: asyncio.Queue[Payload]
    dropped: int = 0

    def offer(self, payload: Payload) -> None:
        try:
            self.queue.put_nowait(payload)
        except asyncio.QueueFull:
            # Drop the oldest so the client eventually catches up with recent data.
            with contextlib.suppress(asyncio.QueueEmpty):
                self.queue.get_nowait()
            self.queue.put_nowait(payload)
            self.dropped += 1

    def take_dropped(self) -> int:
        count, self.dropped = self.dropped, 0
        return count


@dataclass
class InProcessBroadcaster:
    queue_size: int = 1000
    on_dropped: Callable[[int], None] | None = None
    _loop: asyncio.AbstractEventLoop | None = field(default=None, init=False, repr=False)
    _subscriptions: set[Subscription] = field(default_factory=set, init=False, repr=False)

    async def start(self) -> None:
        self._loop = asyncio.get_running_loop()

    async def stop(self) -> None:
        self._loop = None
        self._subscriptions.clear()

    @property
    def subscriber_count(self) -> int:
        return len(self._subscriptions)

    def subscribe(self) -> Subscription:
        subscription = Subscription(queue=asyncio.Queue(maxsize=self.queue_size))
        self._subscriptions.add(subscription)
        return subscription

    def unsubscribe(self, subscription: Subscription) -> None:
        self._subscriptions.discard(subscription)

    def publish(self, payloads: list[Payload]) -> None:
        """Thread-safe; silently a no-op before ``start`` (no subscriber can exist yet)."""
        loop = self._loop
        if loop is None or not payloads or not self._subscriptions:
            return
        loop.call_soon_threadsafe(self._fanout, payloads)

    def _fanout(self, payloads: list[Payload]) -> None:
        for subscription in list(self._subscriptions):
            before = subscription.dropped
            for payload in payloads:
                subscription.offer(payload)
            if self.on_dropped is not None and subscription.dropped > before:
                self.on_dropped(subscription.dropped - before)


class RedisBroadcaster:
    """Redis pub/sub in front of an ``InProcessBroadcaster``.

    ``publish`` goes to Redis (one message per batch); the listener task
    receives every replica's messages and fans them out locally.
    """

    def __init__(
        self,
        url: str,
        *,
        queue_size: int = 1000,
        on_dropped: Callable[[int], None] | None = None,
        sync_client: redis.Redis | None = None,
        async_client: aioredis.Redis | None = None,
    ) -> None:
        self._local = InProcessBroadcaster(queue_size=queue_size, on_dropped=on_dropped)
        self._sync = sync_client or redis.Redis.from_url(url)
        self._async = async_client or aioredis.Redis.from_url(url)
        self._task: asyncio.Task[None] | None = None
        self._ready = asyncio.Event()

    @property
    def subscriber_count(self) -> int:
        return self._local.subscriber_count

    def subscribe(self) -> Subscription:
        return self._local.subscribe()

    def unsubscribe(self, subscription: Subscription) -> None:
        self._local.unsubscribe(subscription)

    async def start(self) -> None:
        await self._local.start()
        self._ready = asyncio.Event()
        self._task = asyncio.create_task(self._listen(), name="tracelens-redis-listener")
        await asyncio.wait_for(self._ready.wait(), timeout=10)

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        await self._local.stop()
        await self._async.aclose()
        self._sync.close()

    def publish(self, payloads: list[Payload]) -> None:
        if not payloads:
            return
        self._sync.publish(CHANNEL, json.dumps(payloads, default=str))

    async def _listen(self) -> None:
        pubsub = self._async.pubsub()
        await pubsub.subscribe(CHANNEL)
        self._ready.set()
        try:
            async for message in pubsub.listen():
                if message.get("type") != "message":
                    continue
                try:
                    payloads = json.loads(message["data"])
                except (TypeError, ValueError):
                    log.warning("ignoring malformed stream message")
                    continue
                self._local._fanout(payloads)
        finally:
            with contextlib.suppress(Exception):
                await pubsub.unsubscribe(CHANNEL)
                # redis-py < 8.2 leaves aclose() untyped; the cast keeps mypy happy on both.
                await cast(Callable[[], Awaitable[None]], pubsub.aclose)()


Broadcaster = InProcessBroadcaster | RedisBroadcaster
