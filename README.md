# TraceLens

A small, production-style observability platform. Applications send events/logs
to TraceLens; it stores them in PostgreSQL, exposes a searchable API and
computes reliability metrics (error rate, latency percentiles, time series),
exports Prometheus metrics, ships a provisioned Grafana dashboard, can emit
OpenTelemetry traces to Grafana Tempo, evaluates alert rules with webhook
notifications and an incident timeline, and flags statistical anomalies in
error rate and latency, streams events live over WebSocket, enforces
retention policies, and is hardened for deployment: per-service ingest API
keys, an admin token, rate and body-size limits, a leader-elected scheduler,
production Compose/ECS definitions, RDS tuning, backups and a runbook. Health
probes, structured logs and a migration-managed schema throughout.

**Status:** all eight milestones in [docs/milestones.md](docs/milestones.md)
are complete (foundation & ingestion, reliability metrics, Prometheus &
Grafana, OpenTelemetry tracing, alert rules & incidents, anomaly detection,
live streaming & retention, hardening & deployment). Everything below exists
and is covered by tests. What was *not* possible to verify while building
(live Docker/AWS deployment) is called out where it matters.

## What works today

- Service registration: `POST/GET /api/v1/services`
- Atomic batch ingestion: `POST /api/v1/events` (1..`TRACELENS_MAX_BATCH_SIZE`)
- Timeline search: `GET /api/v1/events` with filters (`service`, `environment`,
  `level`, `status_code`, `status_class`, `route`, `method`, `correlation_id`,
  `trace_id`, `from`, `to`) and cursor pagination
- Trace correlation on ingest: events may carry `trace_id`/`span_id` or a W3C
  `traceparent` header value, stored and searchable alongside `correlation_id`
- Single event lookup: `GET /api/v1/events/{id}`
- Live stream: WebSocket `/api/v1/events/stream` with the same filters as search.
  Every accepted event is pushed to matching subscribers as it is stored; slow
  clients lose the oldest buffered events and are told how many in the next
  heartbeat. With `TRACELENS_REDIS_URL` set, events fan out across API replicas
  through Redis pub/sub (the Compose stack does this)
- Retention: `POST/GET/PATCH/DELETE /api/v1/retention-policies` keep events for N
  days per scope (service + environment, service, environment, or global; the
  most specific wins) and `TRACELENS_DEFAULT_RETENTION_DAYS` for the rest. The
  scheduler purges in batches hourly; `POST /api/v1/retention/purge` runs it now
  (`?dry_run=true` only counts). See [docs/retention.md](docs/retention.md),
  including the partitioning evaluation
- Reliability metrics computed in PostgreSQL, all filterable by `service`,
  `environment`, `route`, `from`, `to` (default window: the last hour):
  - `GET /api/v1/metrics/error-rate`: total, errors, error rate. An error is a
    5xx status or a level of ERROR/CRITICAL
  - `GET /api/v1/metrics/latency`: count, avg/min/max, p50/p95/p99
  - `GET /api/v1/metrics/timeseries?bucket=5m`: both metrics per bucket
    (`1m`, `5m`, `15m`, `1h`, `1d`), aligned to the window start and gap-filled
  - `GET /api/v1/metrics/services`: per-service summary for a dashboard
    landing page, including services with no recent events
- Alert rules: `POST/GET/PATCH/DELETE /api/v1/alert-rules`. A rule watches
  `error_rate` (0..1), `p95_latency_ms` or `anomaly_score` over a sliding window, optionally scoped
  to a service/environment/route, and fires when the value exceeds `threshold`
  for `for_minutes` (needs at least `min_samples` events). Rules are evaluated
  every `TRACELENS_ALERT_EVALUATION_INTERVAL_SECONDS` by a background loop in the
  API process, and on demand with `POST /api/v1/alerts/evaluate`
- Alert instances: `GET /api/v1/alerts` (filter by `rule_id`, `state`, `service`,
  `from`, `to`) and `GET /api/v1/alerts/{id}` with the notification log. States:
  `pending` → `firing` → `resolved`; one open instance per rule
- Webhook notifications: rules with a `webhook_url` get a JSON POST when an
  alert fires and when it resolves, through a database outbox with exponential
  backoff retries (`TRACELENS_ALERT_WEBHOOK_MAX_ATTEMPTS`) and a per-attempt log
- Anomaly detection: on every alerting tick (and via `POST /api/v1/anomalies/detect`)
  each service's latest completed 5-minute bucket is scored against the 12
  buckets before it, for error rate and p95 latency. A bucket at least
  `TRACELENS_ANOMALY_SCORE_THRESHOLD` standard deviations above the baseline mean
  (one-sided, with a minimum sample count and a stddev floor) is recorded once
  as an anomaly. `GET /api/v1/anomalies` lists them; `GET /api/v1/anomalies/baseline`
  shows the live score and why a bucket is or is not scorable. An alert rule with
  `metric: anomaly_score` turns spikes into alerts and webhooks
- Incident timeline: `GET /api/v1/incidents/timeline?service=&from=&to=` merges
  alert firings/resolutions, anomalies and error events (5xx or ERROR/CRITICAL),
  newest first, with a summary and truncation flag
- `GET /metrics`: Prometheus exposition of the API's own request metrics, ingest
  outcomes, ingested-event counters by service/environment/status class/error,
  an event-latency histogram and DB pool gauges (families listed in
  [docs/architecture.md](docs/architecture.md#prometheus-metric-families))
- Prometheus and Grafana in the Compose stack, with a provisioned datasource and
  the `TraceLens overview` dashboard (ingest rate, error rate, latency p50/p95/p99,
  API request rate and duration, batch outcomes, DB pool, alerting and anomaly activity)
- Opt-in OpenTelemetry tracing (`TRACELENS_OTEL_ENABLED=true`): a server span
  per API request named by route template (probes and `/metrics` excluded) with
  SQLAlchemy client spans for every statement, exported over OTLP/HTTP; log lines
  inside a span carry `trace_id`/`span_id`. The Compose stack ships Grafana
  Tempo as the trace backend and a provisioned Tempo datasource
- `GET /health` (liveness) and `GET /ready` (readiness, checks PostgreSQL)
- JSON or console structured logs, one access line per request, `X-Request-ID`
  on every response, and a single JSON error envelope for all non-2xx responses
- Security: per-service ingest API keys (`POST /api/v1/services/{name}/api-keys`,
  shown once, SHA-256 hashed at rest, revocable, `last_used_at`) presented as
  `X-API-Key`; a key may only ingest its own service's events (403 otherwise).
  Keys are required when `TRACELENS_INGEST_AUTH_REQUIRED` is on (the production
  default) and always validated when presented. The management API (everything
  else under `/api/v1`, including the WebSocket stream) takes
  `Authorization: Bearer $TRACELENS_ADMIN_TOKEN`; production refuses to start
  without that token
- Limits: token-bucket rate limiting of ingest per key / client IP
  (`TRACELENS_INGEST_RATE_LIMIT_PER_MINUTE`, 429 + `Retry-After`), request body
  cap (`TRACELENS_MAX_REQUEST_BODY_BYTES`, 413 for declared and streamed bodies),
  PostgreSQL `statement_timeout` on every connection, `nosniff`/`no-store` headers
- Scheduler leader election: each tick takes a PostgreSQL advisory lock, so any
  number of replicas can run the background jobs without duplicate evaluations
  or webhooks
- Deployment: `deploy/compose.prod.yml` (migrate → api ×2 + worker + Redis +
  nginx), ECS Fargate task definitions, RDS parameter group and creation
  commands, backup/restore scripts, [docs/runbook.md](docs/runbook.md) and
  measured ingest capacity in [docs/capacity.md](docs/capacity.md). See
  [Deploying to production](#deploying-to-production)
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
| Redis | `redis:6379` (internal) | fan-out for the live event stream across API replicas |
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

# Alert when checkout-api's 5-minute error rate exceeds 5% for 2 minutes (at least 20 events)
curl -s -X POST localhost:8000/api/v1/alert-rules \
  -H 'content-type: application/json' \
  -d '{"name": "checkout 5xx", "metric": "error_rate", "threshold": 0.05, "service": "checkout-api",
       "window_minutes": 5, "for_minutes": 2, "min_samples": 20,
       "webhook_url": "https://hooks.example.com/tracelens"}'

curl -s -X POST localhost:8000/api/v1/alerts/evaluate      # evaluate now instead of waiting a tick
curl -s 'localhost:8000/api/v1/alerts?state=firing'
curl -s 'localhost:8000/api/v1/incidents/timeline?service=checkout-api'

# Watch events live (any WebSocket client; here with the `websockets` CLI):
python -m websockets 'ws://localhost:8000/api/v1/events/stream?service=checkout-api&status_class=5xx'
# {"type": "subscribed", "filters": {...}}  then  {"type": "event", "event": {...}}  and heartbeats

# Keep checkout-api's production events for 30 days, everything else 7 days
curl -s -X POST localhost:8000/api/v1/retention-policies -H 'content-type: application/json' \
  -d '{"service": "checkout-api", "environment": "production", "days": 30}'
curl -s -X POST localhost:8000/api/v1/retention-policies -H 'content-type: application/json' -d '{"days": 7}'
curl -s -X POST 'localhost:8000/api/v1/retention/purge?dry_run=true'

# What does the anomaly detector see for checkout-api right now?
curl -s 'localhost:8000/api/v1/anomalies/baseline?service=checkout-api&metric=p95_latency_ms'
# {"metric": "p95_latency_ms", "bucket_start": ..., "value": 812.4, "samples": 37, "baseline_buckets": 12,
#  "mean": 120.3, "stddev": 14.9, "score": 46.4, "scorable": true, "reason": null, "threshold": 3.0, "is_anomaly": true}
```

Webhook payloads are `{"type": "alert.firing" | "alert.resolved", "alert": {...}, "rule": {...}, "sent_at": ...}`
with an `X-TraceLens-Event` header; any 2xx response counts as delivered.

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
| `TRACELENS_DB_POOL_TIMEOUT_SECONDS` | `30` | Wait for a pooled connection before failing |
| `TRACELENS_DB_STATEMENT_TIMEOUT_MS` | `30000` | PostgreSQL `statement_timeout` per connection; `0` = unlimited |
| `TRACELENS_DB_ECHO` | `false` | Log SQL statements |
| `TRACELENS_ADMIN_TOKEN` | — | Bearer token for the management API (≥ 16 chars); **required in production** |
| `TRACELENS_INGEST_AUTH_REQUIRED` | `true` in production, else `false` | Require `X-API-Key` on ingest; a presented key is always validated |
| `TRACELENS_INGEST_RATE_LIMIT_PER_MINUTE` | `0` | Events/minute per API key (per client IP without one), per API process; `0` = unlimited |
| `TRACELENS_MAX_REQUEST_BODY_BYTES` | `5242880` | Larger request bodies get 413 |
| `TRACELENS_ALERTING_ENABLED` | `true` | Run the alert evaluation loop inside the API process |
| `TRACELENS_ALERT_EVALUATION_INTERVAL_SECONDS` | `30` | Seconds between evaluation passes (`1`..`3600`) |
| `TRACELENS_ALERT_WEBHOOK_TIMEOUT_SECONDS` | `5` | Per-request webhook timeout |
| `TRACELENS_ALERT_WEBHOOK_MAX_ATTEMPTS` | `3` | Delivery attempts before a notification is marked `failed` |
| `TRACELENS_ALERT_WEBHOOK_BACKOFF_SECONDS` | `30` | Base retry delay; doubles each attempt (retries ride on evaluation ticks) |
| `TRACELENS_MAX_TIMELINE_ITEMS` | `500` | Largest incident-timeline page |
| `TRACELENS_REDIS_URL` | — | `redis://host:6379/0`; enables cross-replica fan-out of the live stream |
| `TRACELENS_STREAM_QUEUE_SIZE` | `1000` | Buffered events per WebSocket subscriber before dropping |
| `TRACELENS_STREAM_HEARTBEAT_SECONDS` | `30` | Idle interval between heartbeat messages |
| `TRACELENS_RETENTION_ENABLED` | `true` | Run the scheduled purge |
| `TRACELENS_DEFAULT_RETENTION_DAYS` | `0` | Retention when no policy matches; `0` keeps forever |
| `TRACELENS_RETENTION_PURGE_INTERVAL_MINUTES` | `60` | How often the scheduler purges |
| `TRACELENS_RETENTION_BATCH_SIZE` | `10000` | Rows per DELETE during a purge |
| `TRACELENS_ANOMALY_DETECTION_ENABLED` | `true` | Run anomaly detection on each alerting tick |
| `TRACELENS_ANOMALY_BUCKET_MINUTES` | `5` | Bucket size for scoring |
| `TRACELENS_ANOMALY_BASELINE_BUCKETS` | `12` | Preceding buckets that form the baseline |
| `TRACELENS_ANOMALY_MIN_BASELINE_BUCKETS` | `6` | Non-empty baseline buckets needed before scoring |
| `TRACELENS_ANOMALY_MIN_SAMPLES` | `20` | Events (or latency samples) the scored bucket needs |
| `TRACELENS_ANOMALY_SCORE_THRESHOLD` | `3.0` | Standard deviations above the mean that count as a spike |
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
deploy/          compose.prod.yml  nginx/  ecs/ (Fargate task definitions)  rds/ (parameter group)  scripts/ (backup, restore)
scripts/         loadtest.py (ingest load generator)
docs/            architecture.md  milestones.md  retention.md  runbook.md  capacity.md
```

## Deploying to production

`deploy/` holds a production-shaped deployment. It differs from the development
`docker-compose.yml` in the ways that matter: no default credentials
(`TRACELENS_DATABASE_URL`, `TRACELENS_ADMIN_TOKEN` and the image tag are
required variables), PostgreSQL is external (RDS, or the opt-in `bundled-db`
profile), migrations run once before the API starts, scheduled jobs run in one
`worker` container, two stateless `api` replicas sit behind nginx (WebSocket
upgrade, `/metrics` restricted to private networks), containers are read-only
with CPU/memory limits and log rotation.

```bash
export TRACELENS_IMAGE=ghcr.io/you/tracelens:1.0.0
export TRACELENS_DATABASE_URL='postgresql+psycopg://user:pass@db-host:5432/tracelens?sslmode=require'
export TRACELENS_ADMIN_TOKEN="$(openssl rand -base64 32)"
docker compose -f deploy/compose.prod.yml config -q   # validate
docker compose -f deploy/compose.prod.yml up -d
```

- ECS Fargate: [deploy/ecs/README.md](deploy/ecs/README.md) (api/worker/migrate
  task definitions, release and rollback commands, ALB and autoscaling notes)
- RDS: [deploy/rds/README.md](deploy/rds/README.md) (parameter group, instance
  creation with backups/encryption/Multi-AZ, backup strategy)
- Operations: [docs/runbook.md](docs/runbook.md); capacity: [docs/capacity.md](docs/capacity.md)

**Honesty note.** These files are validated by the test suite (valid YAML/JSON,
every `TRACELENS_*` variable is a real setting, secrets are required not
defaulted, health checks and limits present, shell scripts parse) and mirror the
development stack, but they have not been deployed to a real Docker host or AWS
account from this repository: neither was available while it was built. Treat
the first deployment as a verification step, not a formality.

## Roadmap

All planned milestones are complete; see [docs/milestones.md](docs/milestones.md)
for what each one deliberately left out (per-process rate limiting, no table
partitioning yet, seasonality-naive anomaly baselines) as candidates for later work.
