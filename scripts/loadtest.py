"""Load test for the ingest path.

Posts batches of synthetic events to ``POST /api/v1/events`` from ``--concurrency``
coroutines for ``--duration`` seconds and reports throughput and latency
percentiles. Registers the service and issues an API key when ``--admin-token`` is
given (the key is used for ingest), otherwise ingests anonymously.

    python scripts/loadtest.py --url http://127.0.0.1:8000 --concurrency 16 \
        --batch-size 200 --duration 30 [--admin-token ...] [--json results.json]

Only the standard library plus httpx2 (already a runtime dependency) is used.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import statistics
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx2

ROUTES = ["/api/orders", "/api/orders/{id}", "/api/cart", "/api/search", "/healthz"]
METHODS = ["GET", "GET", "GET", "POST", "PUT", "DELETE"]
LEVELS = ["INFO"] * 90 + ["WARNING"] * 7 + ["ERROR"] * 3


def make_batch(service: str, size: int, rng: random.Random, now: datetime) -> dict[str, Any]:
    events = []
    for i in range(size):
        common = [200, 200, 200, 201, 204, 400, 404, 500]
        status = rng.choice(common) if rng.random() < 0.97 else 503
        events.append(
            {
                "timestamp": (now - timedelta(milliseconds=rng.randint(0, 5000))).isoformat(),
                "service": service,
                "environment": "loadtest",
                "route": rng.choice(ROUTES),
                "method": rng.choice(METHODS),
                "status_code": status,
                "latency_ms": round(rng.lognormvariate(4.0, 0.6), 2),
                "level": rng.choice(LEVELS),
                "message": f"synthetic event {i}",
                "correlation_id": f"lt-{rng.getrandbits(48):012x}",
            }
        )
    return {"events": events}


@dataclass
class Results:
    latencies_ms: list[float] = field(default_factory=list)
    statuses: dict[int, int] = field(default_factory=dict)
    events_accepted: int = 0
    transport_errors: int = 0

    def record(self, status: int, elapsed: float, accepted: int) -> None:
        self.latencies_ms.append(elapsed * 1000)
        self.statuses[status] = self.statuses.get(status, 0) + 1
        self.events_accepted += accepted


def percentile(values: list[float], pct: float) -> float:
    if not values:
        return float("nan")
    ordered = sorted(values)
    k = min(len(ordered) - 1, max(0, round(pct / 100 * (len(ordered) - 1))))
    return ordered[k]


async def worker(
    client: httpx2.AsyncClient,
    url: str,
    headers: dict[str, str],
    service: str,
    batch_size: int,
    deadline: float,
    results: Results,
    seed: int,
) -> None:
    rng = random.Random(seed)
    while time.perf_counter() < deadline:
        payload = make_batch(service, batch_size, rng, datetime.now(timezone.utc))
        started = time.perf_counter()
        try:
            response = await client.post(f"{url}/api/v1/events", json=payload, headers=headers)
        except httpx2.HTTPError:
            results.transport_errors += 1
            continue
        elapsed = time.perf_counter() - started
        accepted = response.json().get("accepted", 0) if response.status_code == 201 else 0
        results.record(response.status_code, elapsed, accepted)
        if response.status_code == 429:
            await asyncio.sleep(float(response.headers.get("retry-after", "1")))


async def prepare(
    client: httpx2.AsyncClient, url: str, service: str, admin: str | None
) -> dict[str, str]:
    auth = {"Authorization": f"Bearer {admin}"} if admin else {}
    response = await client.post(f"{url}/api/v1/services", json={"name": service}, headers=auth)
    if response.status_code not in (201, 409):
        sys.exit(f"could not register service: {response.status_code} {response.text}")
    if not admin:
        return {}
    response = await client.post(
        f"{url}/api/v1/services/{service}/api-keys", json={"name": "loadtest"}, headers=auth
    )
    if response.status_code != 201:
        sys.exit(f"could not issue api key: {response.status_code} {response.text}")
    return {"X-API-Key": response.json()["key"]}


async def run(args: argparse.Namespace) -> dict[str, Any]:
    limits = httpx2.Limits(
        max_connections=args.concurrency, max_keepalive_connections=args.concurrency
    )
    async with httpx2.AsyncClient(timeout=30.0, limits=limits) as client:
        headers = await prepare(client, args.url, args.service, args.admin_token)
        results = Results()
        deadline = time.perf_counter() + args.duration
        started = time.perf_counter()
        await asyncio.gather(
            *(
                worker(
                    client, args.url, headers, args.service, args.batch_size, deadline, results, i
                )
                for i in range(args.concurrency)
            )
        )
        wall = time.perf_counter() - started
    requests = len(results.latencies_ms)
    return {
        "url": args.url,
        "concurrency": args.concurrency,
        "batch_size": args.batch_size,
        "duration_seconds": round(wall, 2),
        "requests": requests,
        "requests_per_second": round(requests / wall, 1),
        "events_accepted": results.events_accepted,
        "events_per_second": round(results.events_accepted / wall, 1),
        "statuses": dict(sorted(results.statuses.items())),
        "transport_errors": results.transport_errors,
        "latency_ms": {
            "p50": round(percentile(results.latencies_ms, 50), 1),
            "p95": round(percentile(results.latencies_ms, 95), 1),
            "p99": round(percentile(results.latencies_ms, 99), 1),
            "max": round(max(results.latencies_ms), 1) if results.latencies_ms else None,
            "mean": round(statistics.fmean(results.latencies_ms), 1)
            if results.latencies_ms
            else None,
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--service", default="loadtest-api")
    parser.add_argument("--concurrency", type=int, default=8)
    parser.add_argument("--batch-size", type=int, default=100)
    parser.add_argument("--duration", type=float, default=20.0)
    parser.add_argument("--admin-token", default=None, help="Issue and use an API key for ingest")
    parser.add_argument("--json", default=None, help="Also write the summary to this file")
    args = parser.parse_args()

    summary = asyncio.run(run(args))
    print(json.dumps(summary, indent=2))
    if args.json:
        with open(args.json, "w", encoding="utf-8") as fh:
            json.dump(summary, fh, indent=2)


if __name__ == "__main__":
    main()
