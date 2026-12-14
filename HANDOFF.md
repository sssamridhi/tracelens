# TraceLens handoff

Read this first when picking the project up on a new machine. It says what TraceLens is, where
it stands, how to get it running again, and what is worth doing next. Written 2026-12-14.

## What TraceLens is

A small, production-style observability platform. Applications send their logs and request
events to it; TraceLens stores them in PostgreSQL and turns that one stream into search, reliability
metrics (error rate, latency percentiles, time series), a Prometheus/Grafana dashboard, OpenTelemetry
traces, threshold alerts with webhooks, statistical anomaly detection, an incident timeline, a live
WebSocket feed and retention policies. It is hardened with per-service API keys, an admin token,
rate and body limits, and ships production Compose/ECS/RDS definitions, a runbook and measured
capacity numbers.

Stack: Python 3.10+, FastAPI, SQLAlchemy 2 + psycopg 3, Alembic, Pydantic 2, prometheus_client,
OpenTelemetry SDK, Redis (optional fan-out), httpx2, pytest. Docker Compose for the local stack
(PostgreSQL, API, Redis, Prometheus, Grafana, Tempo), GitHub Actions for CI.

Deeper reading, in order:

1. `README.md` - what works, quick starts, every setting, how to deploy.
2. `docs/architecture.md` - layering, request flows, every design decision with its reason,
   database schema, metric families, full API table.
3. `docs/milestones.md` - the eight milestones, what each shipped and what it deliberately left out.
4. `docs/runbook.md`, `docs/capacity.md`, `docs/retention.md`, `deploy/ecs/README.md`,
   `deploy/rds/README.md` - operations.

## Where it stands

All eight planned milestones are implemented, tested and pushed. The last commit is
`6f535a7 feat: milestone 8 - hardening and deployment` (2026-12-03) and CI run #6 passed every job.
270 tests pass against a real PostgreSQL, locally and in CI (Python 3.10 and 3.12).

Repository: https://github.com/sssamridhi/tracelens (private). `origin/main` is identical to the
working tree at the time of this handoff.

What was **never run live** while building, because Docker could not start on the original
machine (WSL 2 was missing) and no AWS account was available:

- the Docker Compose stacks (`docker-compose.yml`, `deploy/compose.prod.yml`), Grafana, Tempo, Redis;
- the ECS task definitions and RDS parameter group.

They are validated structurally by tests (valid YAML/JSON, every `TRACELENS_*` variable is a real
setting, dashboard queries match the metric registry) and mirror the tested configuration, but the
first real `docker compose up --build` is a verification step still to do. The Redis broadcaster
was tested only with fakeredis.

## Getting it running on a new machine

```powershell
git clone https://github.com/sssamridhi/tracelens.git   # or use the copied folder, it is the same repo
cd tracelens
python -m venv .venv
.venv\Scripts\activate
pip install -e ".[dev,localdb]"     # localdb = embedded PostgreSQL for tests, no Docker needed
pytest                              # ~2-3 min; first run downloads/starts the embedded server into .pgdata/
ruff check . ; ruff format --check . ; mypy
```

With Docker available: `cp .env.example .env` then `docker compose up --build`, API on
http://localhost:8000/docs, Grafana on http://localhost:3000 (admin/admin), Prometheus on 9090.

Without Docker but with your own PostgreSQL: set `TRACELENS_DATABASE_URL` in `.env`,
`alembic upgrade head`, `uvicorn tracelens.main:app --reload`.

Tools used by the workflow: `gh` (GitHub CLI) for CI status (`gh run list`, `gh run watch`), `make`
targets in `Makefile` (`make test`, `make lint`, `make revision m="..."`, `make loadtest`).

## Working conventions that were followed

- One milestone at a time: explain, implement, add tests, run ruff + mypy + pytest, commit as
  `feat: milestone N - ...`, push, check CI. README changed only when behaviour changed.
- **Nothing is documented that does not exist.** When something could not be verified, the docs say
  so explicitly. Keep that rule.
- Layering: `api/` -> `services/` -> `repositories/` -> `db/`; `schemas/` and `core/` are shared.
  Routers never touch the session; repositories never raise HTTP errors.
- Schema changes only via Alembic; a test fails if models and migrations drift
  (`make revision m="..."` autogenerates against a database).
- Background jobs are deterministic functions of a clock (`evaluate(now)`, `detect(now)`,
  `run(now)`) so tests drive them with fixed times. Test time anchors are fixed past dates
  (2026-06-01); never anchor on "today", it drifts into the wall clock.
- Never run two pytest processes at once: they share the embedded PostgreSQL in `.pgdata/`.
- CI installs redis-py 8.2 (needs Python 3.11); a 3.10 venv gets 8.1. Typing differences between
  them show up only in CI.

## What can be done next

Ordered roughly by value. None of these are started.

1. **Verify the live stack.** On a machine with Docker: `docker compose up --build`, send events,
   open the Grafana dashboard, check traces in Tempo, connect a second API replica and confirm
   the Redis fan-out. Then `docker compose -f deploy/compose.prod.yml up -d` with real secrets.
   Fix whatever that reveals; it is the biggest unknown.
2. **Shared rate limiter.** The ingest limiter is per API process (N replicas = N x the limit).
   A Redis-backed token bucket (the connection already exists for the stream) makes it global.
3. **Faster ingest path.** Measured at ~1k events/s per process on a laptop; the ORM
   `add_all` insert is the main cost. Options: Core `insert().values(...)` with `executemany`,
   or `COPY` via psycopg, plus moving per-event Prometheus updates out of the hot loop.
4. **Events table partitioning by time.** `docs/retention.md` specifies the shape (monthly range
   partitions, purge = drop partition). Worth it once purge volume hurts; not before.
5. **Seasonality-aware anomaly baselines.** The detector compares against the preceding 12
   buckets; a weekly profile (same hour last 7 days) would cut false positives at daily peaks.
6. **Users and roles.** One admin token protects the management API. Per-user tokens with
   read-only vs admin scopes would be the next step if several teams share an instance.
7. **A small UI.** Everything is API-only today; a thin React/HTMX page over the incident
   timeline, alerts and live stream would make it demoable.
8. **Alert notification channels** beyond webhooks (Slack, email) through the existing outbox.
9. **Auto-registration of services** as an opt-in flag (today unknown service names are rejected
   on purpose).
10. **Multi-process Prometheus mode** if uvicorn `--workers` is used for the API with the
    default registry (today each worker exposes its own counters; the production layout avoids
    the issue by scaling with single-worker tasks).

## Files worth knowing by name

| File | Why |
| --- | --- |
| `src/tracelens/app.py` | `create_app()` wires everything; start here to trace any request |
| `src/tracelens/core/config.py` | every setting, with validation (production requires the admin token) |
| `src/tracelens/services/scheduler.py` | the background tick: advisory lock, anomalies, alerts, webhooks, purge |
| `src/tracelens/services/alerting.py`, `anomalies.py`, `retention.py` | the three engines |
| `src/tracelens/streaming/broadcaster.py` | in-process and Redis fan-out for the WebSocket stream |
| `src/tracelens/api/auth.py` | API-key and admin-token dependencies |
| `tests/conftest.py` | how the embedded PostgreSQL and the shared app fixtures work |
| `docker/grafana/dashboards/tracelens-overview.json` | the dashboard; a test checks its queries |
| `scripts/loadtest.py` | ingest load generator used for `docs/capacity.md` |
