# TraceLens

A small, production-style observability platform. Applications send events/logs
to TraceLens; it stores them in PostgreSQL and exposes a searchable API with
health probes, structured logs and a migration-managed schema. Reliability
metrics, Prometheus/Grafana dashboards, tracing and alerting are on the
[roadmap](docs/milestones.md).

**Status:** Milestone 1 (foundation & ingestion) is complete. Everything below
exists and is covered by tests.

## What works today

- Service registration: `POST/GET /api/v1/services`
- Atomic batch ingestion: `POST /api/v1/events` (1..`TRACELENS_MAX_BATCH_SIZE`)
- Timeline search: `GET /api/v1/events` with filters (`service`, `environment`,
  `level`, `status_code`, `status_class`, `route`, `method`, `correlation_id`,
  `from`, `to`) and cursor pagination
- Single event lookup: `GET /api/v1/events/{id}`
- `GET /health` (liveness) and `GET /ready` (readiness, checks PostgreSQL)
- JSON or console structured logs, one access line per request, `X-Request-ID`
  on every response, and a single JSON error envelope for all non-2xx responses
- Alembic migrations, Docker Compose stack, GitHub Actions CI

Design and schema details: [docs/architecture.md](docs/architecture.md).

## Quick start with Docker

```bash
cp .env.example .env
docker compose up --build
```

The API runs migrations and listens on <http://localhost:8000>; interactive
docs are at <http://localhost:8000/docs>. PostgreSQL is exposed on `5432` with
the development credentials from `.env`.

## Quick start without Docker

You need Python 3.10+ and a PostgreSQL 14+ instance.

```bash
python -m venv .venv && . .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
cp .env.example .env                              # set TRACELENS_DATABASE_URL to your server
alembic upgrade head
uvicorn tracelens.main:app --reload
```

## Try it

```bash
curl -s -X POST localhost:8000/api/v1/services \
  -H 'content-type: application/json' \
  -d '{"name": "checkout-api", "description": "Checkout service"}'

curl -s -X POST localhost:8000/api/v1/events \
  -H 'content-type: application/json' \
  -d '{"events": [{
        "timestamp": "2026-09-26T10:00:00+02:00", "service": "checkout-api",
        "environment": "production", "route": "/api/orders", "method": "POST",
        "status_code": 500, "latency_ms": 812.4, "level": "ERROR",
        "message": "db timeout", "correlation_id": "req-42"}]}'

curl -s 'localhost:8000/api/v1/events?service=checkout-api&status_class=5xx&limit=20'
```

Errors always look like:

```json
{"error": {"code": "unprocessable", "message": "Batch references unregistered service(s); register them first via POST /api/v1/services", "details": {"unknown_services": ["ghost"]}}}
```

## Configuration

All settings are environment variables prefixed with `TRACELENS_` (a local
`.env` file is read too). There are no defaults for credentials.

| Variable | Default | Purpose |
|---|---|---|
| `TRACELENS_DATABASE_URL` | *required* | `postgresql+psycopg://user:pass@host:5432/db` (`postgresql://` is accepted and normalised) |
| `TRACELENS_ENV` | `development` | `development` / `test` / `production` |
| `TRACELENS_LOG_LEVEL` | `INFO` | `DEBUG`..`CRITICAL` |
| `TRACELENS_LOG_FORMAT` | `json` | `json` or `console` |
| `TRACELENS_MAX_BATCH_SIZE` | `1000` | Max events per ingest request |
| `TRACELENS_DEFAULT_PAGE_SIZE` | `100` | Page size when `limit` is omitted |
| `TRACELENS_MAX_PAGE_SIZE` | `1000` | Largest accepted `limit` |
| `TRACELENS_DB_POOL_SIZE` / `_DB_MAX_OVERFLOW` | `5` / `10` | Connection pool |
| `TRACELENS_DB_ECHO` | `false` | Log SQL statements |

## Testing

Unit tests need nothing. Integration tests run against a **real PostgreSQL**,
apply the Alembic migrations, and truncate tables between tests. The database
is chosen in this order:

1. `TRACELENS_TEST_DATABASE_URL` (environment or `.env`) — e.g. the Compose
   database or CI's service container. The named database is created if missing.
2. Otherwise an embedded PostgreSQL via the optional `pgserver` package
   (`pip install -e ".[dev,localdb]"`), started in `.pgdata/` for the session.
3. Otherwise integration tests are skipped with an explanation.

```bash
pytest                      # everything
pytest tests/unit           # no database needed
pytest --cov                # with coverage
ruff check . && ruff format --check . && mypy
```

CI (`.github/workflows/ci.yml`) runs lint + mypy, the full suite on Python
3.10 and 3.12 against a PostgreSQL 16 service, and a Docker image build.

## Database migrations

```bash
alembic upgrade head                                   # apply
alembic downgrade -1                                   # roll back one
make revision m="add something"                        # autogenerate + format
```

The test-suite asserts that `downgrade base` / `upgrade head` work and that
the models produce no autogenerate diff, so schema drift fails CI.

## Project layout

```
src/tracelens/   api/ (HTTP)  services/ (use-cases)  repositories/ (SQL)  db/ (models)  schemas/  core/
alembic/         migration environment and versions
tests/           unit/ (no DB)  integration/ (PostgreSQL)  conftest.py
docs/            architecture.md  milestones.md
```

## Roadmap

See [docs/milestones.md](docs/milestones.md): reliability metrics → Prometheus
& Grafana → OpenTelemetry → alert rules & incidents → anomaly detection → live
streaming & retention → hardening & deployment.
