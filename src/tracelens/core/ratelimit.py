"""In-process token-bucket rate limiter for the ingest path.

One bucket per key (API key id or client address). The bucket holds one
minute's worth of events and refills continuously, so a client may burst up to
its per-minute allowance and then sustain that rate. The limiter is local to
the process: with N API replicas a client's effective limit is N times the
configured value. That is documented rather than hidden; a shared (Redis)
limiter is the natural next step if per-tenant fairness across replicas matters.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

# Buckets idle for this long are dropped on the next sweep.
IDLE_SECONDS = 300.0
SWEEP_EVERY = 1024  # acquisitions


@dataclass(frozen=True)
class Decision:
    allowed: bool
    remaining: int
    retry_after: float  # seconds until ``cost`` tokens would be available (0 when allowed)


@dataclass
class _Bucket:
    tokens: float
    updated: float


class TokenBucketLimiter:
    def __init__(self, per_minute: int, *, clock: Callable[[], float] = time.monotonic) -> None:
        if per_minute < 0:
            raise ValueError("per_minute must be >= 0")
        self.per_minute = per_minute
        self._capacity = float(per_minute)
        self._rate = per_minute / 60.0  # tokens per second
        self._clock = clock
        self._buckets: dict[str, _Bucket] = {}
        self._lock = threading.Lock()
        self._acquisitions = 0

    @property
    def enabled(self) -> bool:
        return self.per_minute > 0

    def try_acquire(self, key: str, cost: int = 1) -> Decision:
        if not self.enabled:
            return Decision(allowed=True, remaining=-1, retry_after=0.0)
        if cost <= 0:
            raise ValueError("cost must be positive")
        now = self._clock()
        with self._lock:
            bucket = self._buckets.get(key)
            if bucket is None:
                bucket = _Bucket(tokens=self._capacity, updated=now)
                self._buckets[key] = bucket
            else:
                refill = (now - bucket.updated) * self._rate
                bucket.tokens = min(self._capacity, bucket.tokens + refill)
                bucket.updated = now
            self._acquisitions += 1
            if self._acquisitions % SWEEP_EVERY == 0:
                self._sweep(now)
            if cost > self._capacity:
                # Can never be satisfied; tell the client how long a full refill takes.
                return Decision(allowed=False, remaining=int(bucket.tokens), retry_after=60.0)
            if bucket.tokens >= cost:
                bucket.tokens -= cost
                return Decision(allowed=True, remaining=int(bucket.tokens), retry_after=0.0)
            deficit = cost - bucket.tokens
            return Decision(
                allowed=False, remaining=int(bucket.tokens), retry_after=deficit / self._rate
            )

    def _sweep(self, now: float) -> None:
        stale = [k for k, b in self._buckets.items() if now - b.updated > IDLE_SECONDS]
        for key in stale:
            del self._buckets[key]

    def __len__(self) -> int:
        return len(self._buckets)
