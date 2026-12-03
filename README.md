# TraceLens

A small, production-style observability platform. Applications send events/logs
to TraceLens; it stores them in PostgreSQL, exposes a searchable API and
computes reliability metrics (error rate, latency percentiles, time series),
exports Prometheus metrics, ships a provisioned Grafana dashboard and can emit
OpenTelemetry traces to Grafana Tempo, with health probes, structured logs and
a migration-managed schema. Alerting and anomaly detection are on the
[roadmap](docs/milestones.md).

**Status:** Milestones 1 (foundation & ingestion), 2 (reliability metrics),
3 (Prometheus & Grafana) and 4 (OpenTelemetry tracing) are complete. Everything
below exists and is covered by tests.

## What works today

- Service registration: `POST/GET /api/v1/services`
- Atomic batch ingestion: `POST /api/v1/events` (1..`TRACELENS_MAX_BATCH_SIZE`)
- Timeline search: `GET /api/v1/events` with filters (`service`, `environment`,
  `level`, `status_code`, `status_class`, `route`, `method`, `correlation_id`,
  `trace_id`, `from`, `to`) and cursor pagination
- Trace correlation on ingest: events may carry `trace_id`/`span_id` or a W3C
  `traceparent` header value, stored and searchable alongside `correlation_id`
- Single event lookup: `GET /api/v1/events/{id}`
- Reliability metrics computed in PostgreSQL, all filterable by `service`,
  `environment`, `route`, `from`, `to` (default window: the last hour):
  - `GET /api/v1/metrics/error-rate`: total, errors, error rate. An error is a
    5xx status or a level of ERROR/CRITICAL
  - `GET /api/v1/metrics/latency`: count, avg/min/max, p50/p95/p99
  - `GET /api/v1/metrics/timeseries?bucket=5m`: both metrics per bucket
    (`1m`, `5m`, `15m`, `1h`, `1d`), aligned to the window start and gap-filled
  - `GET /api/v1/metrics/services`: per-service summary for a dashboard
    landing page, including services with no recent events
- `GET /metrics`: Prometheus exposition of the API's own request metrics, ingest
  outcomes, ingested-event counters by service/environment/status class/error,
  an event-latency histogram and DB pool gauges (families listed in
  [docs/architecture.md](docs/architecture.md#prometheus-metric-families))
- Prometheus and Grafana in the Compose stack, with a provisioned datasource and
  the `TraceLens overview` dashboard (ingest rate, error rate, latency p50/p95/p99,
  API request rate and duration, batch outcomes, DB pool)
- Opt-in OpenTelemetry tracing (`TRACELENS_OTEL_ENABLED=true`): a server span
  per API request named by route template (probes and `/metrics` excluded) with
  SQLAlchemy client spans for every statement, exported over OTLP/HTTP; log lines
  inside a span carry `trace_id`/`span_id`. The Compose stack ships Grafana
  Tempo as the trace backend and a provisioned Tempo datasource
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

| Service | URL | Notes |
|---|---|---|
| API | <http://localhost:8000> | `/docs`, `/health`, `/ready`, `/metrics` |
| Prometheus | <http://localhost:9090> | scrapes the API every 15 s (`docker/prometheus/prometheus.yml`) |
| Grafana | <http://localhost:3000> | login from `.env` (`admin`/`admin` by default); dashboard *TraceLens › TraceLens overview*; *Explore › Tempo* for traces |
| Tempo | <http://localhost:3200> | receives the API's OTLP traces on `tempo:4318` (`docker/tempo/tempo.yml`) |

Send a few events (see below), then open the Grafana dashboard: the panels
are driven by `tracelens_events_ingested_total` and
`tracelens_event_latency_seconds`, so they fill as soon as data arrives. Each
API request also produces a trace: in Grafana choose *Explore*, the *Tempo*
datasource, and search for service name `tracelens`.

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

curl -s 'localhost:8000/api/v1/metrics/latency?service=checkout-api&from=2026-09-26T00:00:00Z&to=2026-09-27T00:00:00Z'
# {"window": {...}, "scope": {...}, "count": 1, "avg_ms": 812.4, "min_ms": 812.4, "max_ms": 812.4,
#  "p50_ms": 812.4, "p95_ms": 812.4, "p99_ms": 812.4}

curl -s 'localhost:8000/api/v1/metrics/timeseries?bucket=1h&from=2026-09-26T00:00:00Z&to=2026-09-27T00:00:00Z'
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
| `TRACELENS_DEFAULT_METRICS_WINDOW_MINUTES` | `60` | Metrics window when `from`/`to` are omitted |
| `TRACELENS_MAX_TIMESERIES_POINTS` | `1000` | Largest number of buckets a `timeseries` call may return |
| `TRACELENS_DB_POOL_SIZE` / `_DB_MAX_OVERFLOW` | `5` / `10` | Connection pool |
| `TRACELENS_DB_ECHO` | `false` | Log SQL statements |
| `TRACELENS_OTEL_ENABLED` | `false` | Emit OpenTelemetry traces (requires an endpoint or console export) |
| `TRACELENS_OTEL_EXPORTER_OTLP_ENDPOINT` | — | OTLP/HTTP traces URL, e.g. `http://tempo:4318/v1/traces` |
| `TRACELENS_OTEL_SERVICE_NAME` | `tracelens` | `service.name` resource attribute |
| `TRACELENS_OTEL_SAMPLE_RATIO` | `1.0` | Head sampling ratio (`0`..`1`), parent-based |
| `TRACELENS_OTEL_CONSOLE_EXPORT` | `false` | Also print spans to stdout (development) |
| `GRAFANA_ADMIN_USER` / `GRAFANA_ADMIN_PASSWORD` | `admin` / `admin` | Compose-only: Grafana login |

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
src/tracelens/   api/ (HTTP)  services/ (use-cases)  repositories/ (SQL)  db/ (models)  schemas/  core/  observability/
alembic/         migration environment and versions
docker/          Prometheus config, Grafana provisioning and dashboards, Tempo config
tests/           unit/ (no DB)  integration/ (PostgreSQL)  conftest.py
docs/            architecture.md  milestones.md
```

## Roadmap

See [docs/milestones.md](docs/milestones.md): alert rules &
incidents → anomaly detection → live streaming & retention → hardening &
deployment.
