# Ingest capacity

Measured with `scripts/loadtest.py` against a real TraceLens process and a real PostgreSQL.
These are **lower-bound numbers from a laptop**, published so sizing starts from a measurement
rather than a guess; they are not a guarantee for any other hardware.

## Set-up (2026-12-03)

| | |
| --- | --- |
| Machine | Intel Core i3-1005G1 (2 cores / 4 threads, 1.2 GHz base), 7.8 GB RAM, SATA SSD, Windows 11 |
| TraceLens | this commit, Python 3.10.11, uvicorn (1 worker, then `--workers 4`), `TRACELENS_ENV=production`, API key auth on, rate limit off, scheduler off, in-process stream broadcaster, no WebSocket subscribers |
| PostgreSQL | embedded `pgserver` (PostgreSQL 16) on the **same machine**, fresh `tracelens_load` database with the full migration chain, default `postgresql.conf` |
| Load generator | `scripts/loadtest.py` on the same machine, keep-alive HTTP, events mimic a web service (routes, methods, 3 % 5xx, log-normal latency), batches posted back-to-back per coroutine |

Everything shares two cores, so the API, the database and the client compete for CPU. On a
dedicated API task next to RDS the same code has more headroom than shown here.

## Results

`c` = concurrent clients, `b` = events per batch, 20 s runs after a 10 s warm-up (15 s for `c=1`).
Latency is the full HTTP round trip per batch. Every request returned 201; no transport errors.

### One uvicorn worker

| c | b | events/s | requests/s | p50 ms | p95 ms | p99 ms |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 100 | **1 171** | 11.7 | 70 | 151 | 177 |
| 8 | 100 | 857 | 8.6 | 780 | 1 648 | 3 466 |
| 16 | 200 | 878 | 4.4 | 3 574 | 4 620 | 5 495 |
| 32 | 500 | 931 | 1.9 | 20 006 | 21 109 | 21 189 |
| 8 | 1000 | 802 | 0.8 | 9 335 | 12 675 | 12 897 |

### Four uvicorn workers (`--workers 4`)

| c | b | events/s | requests/s | p50 ms | p95 ms | p99 ms |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 100 | 466 | 4.7 | 187 | 417 | 609 |
| 8 | 100 | 1 083 | 10.8 | 338 | 2 240 | 2 757 |
| 16 | 200 | 1 167 | 5.8 | 2 527 | 5 549 | 6 665 |
| 32 | 500 | 1 322 | 2.6 | 9 728 | 15 777 | 16 460 |
| 8 | 1000 | **1 438** | 1.4 | 3 328 | 10 497 | 10 689 |

## Reading the numbers

* **One process sustains about 1 000 events/s on this machine**, with batch latency of roughly
  70 ms per 100 events at `c=1`. Adding concurrency to a single worker does not add throughput:
  requests queue (p50 grows almost linearly with `c`) because ingest is CPU-bound Python plus one
  synchronous `INSERT` per batch, serialised through the thread pool and the GIL.
* **Four workers reach ~1 100-1 400 events/s**, only 20-50 % more, because the two physical cores
  are already shared with PostgreSQL and the load generator. The `c=1` four-worker row is lower
  than one worker's: with one client at a time the extra processes are idle and only add
  scheduling noise. Expect closer to linear scaling per worker on a machine where PostgreSQL is
  elsewhere, up to the database's write capacity.
* **Where the time goes** (measured in-process on the same machine, 1 000-event batch of 267 KB):
  Pydantic validation of the JSON body 50 ms, serialising the accepted rows for the live stream
  55 ms, and the remainder of the roughly 850-1 000 ms per 1 000 events is the ORM
  `INSERT`, per-event Prometheus counters and the commit, while the database contends for the
  same cores. The ORM insert path (`Session.add_all` + `insertmanyvalues`) is the first
  optimisation target if more throughput per process is needed; a `COPY`-based path would be
  the second.
* **Batch size.** Per-event cost is nearly flat from 100 to 1 000 events per batch, so larger
  batches mostly trade latency for fewer requests. 100-500 events per batch keeps p95 under a few
  seconds at moderate concurrency; producers should flush on size *or* a time limit (1-5 s).

## Sizing from this

* Plan for **~800 events/s per API task (1 vCPU)** as a conservative figure on cloud hardware,
  and verify with `scripts/loadtest.py` against your own stack before relying on it:
  `python scripts/loadtest.py --url https://HOST --admin-token ... --concurrency 16 --batch-size 200 --duration 60`.
* Set `TRACELENS_INGEST_RATE_LIMIT_PER_MINUTE` per key to about half a task's measured capacity
  (the default production files use 60 000/min = 1 000/s) so one noisy producer cannot starve the
  others, remembering the limit is per API process.
* Pool: ingest holds one connection for the duration of the `INSERT`; `pool_size=10` is ample for
  one task at these rates. The limit on the database side is write throughput and autovacuum
  keeping up with retention purges, not connection count.
* Storage was not measured here. After a day of real traffic run
  `SELECT pg_size_pretty(pg_total_relation_size('events')), count(*) FROM events;` to get bytes
  per event including indexes, multiply by your daily volume, and set
  `TRACELENS_DEFAULT_RETENTION_DAYS` from that (see `docs/retention.md`).

## Reproducing

```bash
# API with an admin token, API key auth on, scheduler off (any PostgreSQL)
TRACELENS_ENV=production TRACELENS_ADMIN_TOKEN=... TRACELENS_ALERTING_ENABLED=false \
TRACELENS_RETENTION_ENABLED=false TRACELENS_LOG_LEVEL=WARNING \
uvicorn tracelens.main:app --port 8000 --workers 1 --no-access-log

python scripts/loadtest.py --url http://127.0.0.1:8000 --admin-token ... \
  --concurrency 8 --batch-size 100 --duration 20 --json run.json
```

The script registers `loadtest-api`, issues a key, posts batches until the deadline and prints a
JSON summary (requests, events, per-second rates, status counts, p50/p95/p99/max latency).
