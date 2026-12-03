# TraceLens architecture

TraceLens is a small observability platform: applications ship events/logs to it,
it persists them in PostgreSQL, exposes a searchable API, and derives
reliability metrics, dashboards, alerts and anomalies from them. This document
describes the system as built through Milestone 8.

## System overview

```
 producers                     TraceLens                            operators
 ─────────                     ─────────                            ─────────
 app A ─┐   POST /api/v1/events   ┌──────────────────────┐
 app B ─┼───── X-API-Key ───────▶  │  FastAPI API service │ ◀── Bearer admin token ── engineer / UI
 app C ─┘                         │  (uvicorn, N replicas│ ◀── GET /health, /ready ── orchestrator
                                  │   + 1 "worker")      │
                                  └──────────┬───────────┘
                                             │ SQLAlchemy (psycopg 3)
                                             ▼
                                  ┌──────────────────────┐
                                  │      PostgreSQL      │  services, events
                                  └──────────────────────┘

                                  GET /metrics (Prometheus exposition)
                                             │ scrape every 15s
                                             ▼
                                  ┌──────────────────────┐     ┌──────────────────────┐
                                  │      Prometheus      │ ──▶ │       Grafana        │  provisioned
                                  └──────────────────────┘     └──────────────────────┘  dashboard
                                                                          ▲              + Tempo
                                  OTLP/HTTP spans (opt-in)                │              datasource
                                  ┌──────────────────────┐                │
                                  │     Grafana Tempo    │ ───────────────┘
                                  └──────────────────────┘

 Production shape (deploy/): migrate job → api replicas (jobs off) + worker (jobs on, advisory-lock
 elected) + Redis (stream fan-out) behind nginx/ALB; PostgreSQL on RDS. See docs/runbook.md.
```

## Layering inside the API service

```
 api/            HTTP only: routers, dependencies, error envelope, middleware
   │  calls
 services/       use-cases: registration, ingestion, timeline queries
   │  calls
 repositories/   SQLAlchemy queries; no business rules
   │  uses
 db/             engine/session factory, declarative base, ORM models
 ─────────────────────────────────────────────────────────────────────
 schemas/        Pydantic request/response models (shared by api + services)
 core/           cross-cutting: settings, logging, exception types
```

Rules: a layer only imports from the layer directly below it (plus `schemas`
and `core`). Routers never touch the session directly; repositories never raise
HTTP-specific errors; services raise `core.exceptions.AppError` subclasses that
`api/errors.py` renders.

## Request flows

**Ingest** — `POST /api/v1/events` → `BodySizeLimitMiddleware` rejects bodies over
`max_request_body_bytes` (413) → `authenticate_ingest` resolves `X-API-Key` to its
service (401 if missing-when-required, malformed, unknown or revoked; `last_used_at`
refreshed at most once a minute) → `check_rate_limit` spends one token per event
from the key's (or client IP's) bucket (429 + `Retry-After`) → body validated (`EventBatchIn`) →
`IngestionService.ingest` rejects events for any service other than the key's (403),
checks batch size, resolves every `service` name to a
registered row in one query, rejects the whole batch with 422 if any is
unknown, inserts all rows and commits once → `201 {accepted, ids}`.

**Query** — `GET /api/v1/events?…` → query model validated (`EventQueryParams`)
→ `EventQueryService.search` decodes the cursor, builds an `EventSearch`
criteria object → repository issues one `SELECT … JOIN services … ORDER BY
timestamp DESC, id DESC LIMIT n+1` → page plus `next_cursor`.

Every request gets an `X-Request-ID` (incoming value honoured if well-formed)
that is bound to a context variable, included in every log line, echoed in
the response, and present even on 500s.

**Tracing** (when `TRACELENS_OTEL_ENABLED=true`) — the OpenTelemetry FastAPI
middleware is the outermost layer and opens a SERVER span per request
(`/health`, `/ready` and `/metrics` excluded). `RequestContextMiddleware` runs
inside it and renames the span to `METHOD /route/{template}`, setting
`http.route` and `tracelens.request_id`. Every SQL statement issued through the
engine becomes a CLIENT child span (`db.system`, `db.statement`). Spans are
exported with a `BatchSpanProcessor` over OTLP/HTTP; log lines emitted inside
a span carry `trace_id`/`span_id`, so a log line can be jumped to its trace.
The lifespan shuts the provider down (flushing the batch) before disposing the
engine.

**Alerting** — `AlertScheduler` (an asyncio task started by the lifespan when
`TRACELENS_ALERTING_ENABLED`) ticks every
`TRACELENS_ALERT_EVALUATION_INTERVAL_SECONDS` and runs, in a worker thread with
its own session, `AlertEvaluator.evaluate()` then
`WebhookNotifier.deliver_due()`. `POST /api/v1/alerts/evaluate` runs the same
pair synchronously. Evaluation measures each enabled rule with the metrics
repository over `[now - window, now)` and drives its single open
`alert_instances` row:

```
(none) ──breach──▶ pending ──held ≥ for_minutes──▶ firing ──clear──▶ resolved (+ webhook)
                     │ clear                         ▲
                     ▼                               │ for_minutes = 0 → fires at once (+ webhook)
                  resolved (fired_at NULL: never fired, no webhook)
```

A breach is `value > threshold` with at least `min_samples` events (or latency
samples) in the window; with fewer, the rule is not evaluated, so a single
error cannot fire a rate alert. Notifications are outbox rows committed with
the transition; delivery POSTs the due ones and either marks them `delivered`,
reschedules with exponential backoff, or marks them `failed` after
`alert_webhook_max_attempts`. Retries therefore survive restarts and ride on
the next tick.

**Anomaly detection** — on the same tick (before alert evaluation),
`AnomalyDetector.detect()` scores, for every registered service and for both
`error_rate` and `p95_latency_ms`, the latest *completed* bucket: `now` is
aligned down to a `TRACELENS_ANOMALY_BUCKET_MINUTES` boundary, the bucket just
before it is scored and the `TRACELENS_ANOMALY_BASELINE_BUCKETS` buckets before
that form the baseline (one `timeseries` query per service and metric). With
mean/stddev of the non-empty baseline buckets:

```
score = max(0, (value - mean) / max(stddev, floor))      floor: 0.01 (rate), 5 ms (p95)
```

A bucket is scorable only with ≥ `anomaly_min_samples` events (latency samples
for p95) and ≥ `anomaly_min_baseline_buckets` non-empty baseline buckets.
Scores ≥ `anomaly_score_threshold` are inserted into `anomalies` with
`ON CONFLICT DO NOTHING` on `(service, metric, bucket_start)`, so repeated
ticks inside one bucket period are idempotent. Alert rules with
`metric = anomaly_score` reuse the same scoring for their scope (service,
environment, route) and take the higher of the two metric scores, so an
anomaly can fire an alert and a webhook like any threshold rule.

**Live stream** — after an ingest batch commits, `IngestionService` hands the
stored rows (as `EventOut` JSON) to the app's broadcaster. `InProcessBroadcaster`
fans out to asyncio queues, one per WebSocket subscription, via
`call_soon_threadsafe` (ingestion runs in the thread pool). With
`TRACELENS_REDIS_URL`, `RedisBroadcaster` publishes each batch to a Redis
channel and one listener task per replica feeds the local fan-out, so every
replica's subscribers see every event. `/api/v1/events/stream` validates the
query-string filters (`StreamFilter`, same fields as search), sends
`subscribed`, then `event` messages that match and a `heartbeat` on idle; a
full queue drops the oldest event and the next heartbeat reports the count.

**Retention** — `RetentionPurger` (scheduler, hourly; or
`POST /retention/purge`) plans one scope per policy from most to least
specific, excluding combinations governed by narrower policies, and deletes
oldest-first in batches with a commit per batch. Details and the partitioning
evaluation are in [retention.md](retention.md).

## Key decisions

| Decision | Choice | Why |
|---|---|---|
| DB access style | Synchronous SQLAlchemy 2.0 + psycopg 3, endpoints run in FastAPI's thread pool | Simpler transactions and tests; adequate throughput for this scale. Can move to async later without changing the API surface. |
| Service registration | Explicit (`POST /services`) — ingest rejects unknown names | Prevents typo'd service names from silently creating junk series. Auto-registration can be added as an opt-in flag. |
| Batch semantics | Atomic: all-or-nothing per request | Producers can retry a whole batch safely; no partial-write ambiguity. |
| Pagination | Keyset on `(timestamp DESC, id DESC)` with an opaque cursor | O(page) at any depth and stable while new events arrive; OFFSET degrades on large event tables. |
| Time handling | Producers must send an offset; everything is stored/returned in UTC | Avoids ambiguous local times across services. `from` is inclusive, `to` exclusive. |
| Schema changes | Alembic only; tests assert models and migrations are in sync and that `downgrade` works | Migrations are the source of truth for production schemas. |
| Errors | One JSON envelope `{"error": {code, message, details}}` for every non-2xx | Clients handle one shape; validation errors never echo input back. |
| Configuration | `pydantic-settings`, `TRACELENS_*` env vars, `database_url` required | No credentials in code; twelve-factor style. |
| Logging | stdlib `logging` with JSON or console formatter, request-id aware | No extra dependency; JSON lines feed any log shipper. |
| Metrics maths | Computed in PostgreSQL (`count … FILTER`, `percentile_cont`, `date_bin`) | One round-trip per metric, exact percentiles, no in-process aggregation over raw rows. |
| Error definition | `status_code >= 500 OR level IN (ERROR, CRITICAL)` in `repositories/metrics.py` | One definition shared by every metric; 4xx are client faults, not service failures. |
| Metric windows | Half-open, `to` defaults to now, `from` to `to - default window`; time-series buckets aligned to `from` | Same semantics as search; charts get stable, gap-filled bucket edges. |
| Prometheus registry | One private `CollectorRegistry` per app instance, rendered by `GET /metrics` | Several apps can live in one process (tests); no global state. Single-process uvicorn only; multi-process mode is not wired. |
| HTTP `route` label | Request path matched against the app's own OpenAPI route templates | Bounded cardinality (`/api/v1/events/{event_id}`, never raw ids) without depending on FastAPI routing internals. |
| Grafana dashboard | Committed JSON, provisioned read-only; a test checks every PromQL query against the registry | The dashboard cannot silently drift from the instrumentation. |
| Tracer provider | Per app instance on `app.state.tracing`, never installed globally; SQLAlchemy instrumented per engine with `EngineTracer` | Same reasoning as the registry: independent apps in one process, deterministic tests with an in-memory exporter. |
| Alert evaluation | In-process asyncio loop, sync work in a worker thread, deterministic `evaluate(now)` | One deployable unit for this scale; the evaluator is a pure function of the clock so tests drive it with fixed times. |
| Scheduler across replicas | Every tick takes `pg_try_advisory_lock` on a dedicated connection; losers skip and count `scheduler_ticks{outcome="skipped"}` | Exactly-once evaluation and webhook delivery per interval without a separate coordination service; the production layout still runs the jobs in one `worker` so API replicas stay stateless and cheap. |
| Ingest authentication | Per-service random keys (`tl_` + 32 bytes), SHA-256 at rest, prefix kept for display, bound to one service | A leaked key can only write that service's events; hashing is cheap because keys are high-entropy secrets, not passwords. Mandatory in production by default. |
| Management authentication | One admin bearer token from the environment, constant-time compared; required in production | The management surface is small and operator-only; per-user auth/RBAC would be the next step if several teams share an instance. |
| Rate limiting | Token bucket per key/client in process memory, cost = events in the batch | No extra dependency and no hot path round-trip; the trade-off (limit is per replica) is documented rather than hidden. |
| Request size | Pure-ASGI limit on `Content-Length` and on streamed bytes | Rejects before parsing; the edge proxy has a slightly larger cap so the API's JSON 413 is what clients see. |
| Statement timeout | libpq `options=-c statement_timeout=…` on every pooled connection | A runaway query cannot hold a pool slot forever; migrations run with the timeout off. |
| Notification delivery | Database outbox with per-row backoff schedule, no in-process sleeping | Retries survive crashes, are visible via the API, and never block an evaluation pass. |
| Anomaly model | Mean/stddev z-score of the latest completed bucket vs. the preceding N non-empty buckets, one-sided, with a stddev floor and minimum sample/bucket counts | Transparent and explainable (`GET /anomalies/baseline` shows every input); a flat baseline cannot produce infinite scores; idle periods are gaps, not zeros. Seasonality-aware baselines are a later refinement. |
| Stream fan-out | In-process queues by default; Redis pub/sub when configured; bounded per-subscriber queue, drop-oldest | No broker needed for one replica; horizontal scale is a config change; a slow client can never stall ingestion. |
| Retention | Policies by scope with most-specific-wins, batched deletes, no partitioning yet | Keeps `GET /events/{id}` and all indexes unchanged; partitioning is specified in retention.md for when purge volume demands it. |
| Trace context on events | `trace_id`/`span_id` columns; `traceparent` accepted on ingest and parsed, never stored verbatim | Producers can forward their W3C header unchanged; TraceLens stores the canonical ids and indexes `trace_id` for Tempo → events lookups. |

## Database schema

```
services
  id            uuid          PK
  name          varchar(100)  UNIQUE, NOT NULL     ^[a-z0-9][a-z0-9._-]{0,99}$
  description   text          NULL
  created_at    timestamptz   NOT NULL DEFAULT now()
  updated_at    timestamptz   NOT NULL DEFAULT now()

events
  id              uuid          PK (server generated)
  timestamp       timestamptz   NOT NULL   producer's event time, UTC
  received_at     timestamptz   NOT NULL DEFAULT now()
  service_id      uuid          NOT NULL FK → services.id ON DELETE RESTRICT
  environment     varchar(50)   NOT NULL
  route           varchar(255)  NULL
  method          varchar(10)   NULL
  status_code     smallint      NULL   CHECK 100..599
  latency_ms      double        NULL   CHECK >= 0
  level           varchar(10)   NOT NULL CHECK IN (DEBUG, INFO, WARNING, ERROR, CRITICAL)
  message         text          NOT NULL
  correlation_id  varchar(128)  NULL
  trace_id        varchar(32)   NULL   W3C trace id, lowercase hex (M4)
  span_id         varchar(16)   NULL   W3C span id, lowercase hex (M4)

indexes
  ix_events_service_id_timestamp (service_id, timestamp)   -- "service X, newest first"
  ix_events_timestamp            (timestamp)               -- global timeline
  ix_events_correlation_id       (correlation_id) WHERE correlation_id IS NOT NULL
  ix_events_trace_id             (trace_id)       WHERE trace_id IS NOT NULL

alert_rules (M5)
  id              uuid          PK
  name            varchar(100)  UNIQUE NOT NULL
  description     text          NULL
  enabled         boolean       NOT NULL DEFAULT true
  metric          varchar(20)   NOT NULL CHECK IN (error_rate, p95_latency_ms)
  threshold       double        NOT NULL CHECK >= 0
  service_id      uuid          NULL FK → services.id ON DELETE RESTRICT   (NULL = every service)
  environment     varchar(50)   NULL
  route           varchar(255)  NULL
  window_minutes  integer       NOT NULL CHECK 1..1440
  for_minutes     integer       NOT NULL DEFAULT 0 CHECK 0..1440
  min_samples     integer       NOT NULL DEFAULT 1 CHECK >= 1
  webhook_url     varchar(2048) NULL
  created_at, updated_at timestamptz NOT NULL

alert_instances (M5)
  id              uuid          PK
  rule_id         uuid          NOT NULL FK → alert_rules.id ON DELETE CASCADE
  state           varchar(10)   NOT NULL CHECK IN (pending, firing, resolved)
  started_at      timestamptz   NOT NULL   condition first observed
  fired_at        timestamptz   NULL
  resolved_at     timestamptz   NULL
  last_evaluated_at timestamptz NOT NULL
  last_value      double        NULL
  threshold       double        NOT NULL   snapshot of the rule's threshold
  samples         integer       NOT NULL

indexes
  ix_alert_instances_rule_id_started_at (rule_id, started_at)
  ix_alert_instances_started_at         (started_at)
  uq_alert_instances_open_rule          (rule_id) UNIQUE WHERE state <> 'resolved'

notifications (M5)  -- webhook outbox
  id              uuid          PK
  instance_id     uuid          NOT NULL FK → alert_instances.id ON DELETE CASCADE
  kind            varchar(10)   NOT NULL CHECK IN (firing, resolved)
  url             varchar(2048) NOT NULL
  status          varchar(10)   NOT NULL DEFAULT pending CHECK IN (pending, delivered, failed)
  attempts        integer       NOT NULL DEFAULT 0
  next_attempt_at timestamptz   NOT NULL
  response_status smallint      NULL
  last_error      text          NULL
  created_at      timestamptz   NOT NULL DEFAULT now()
  delivered_at    timestamptz   NULL

indexes
  ix_notifications_pending (next_attempt_at) WHERE status = 'pending'

anomalies (M6)
  id              uuid          PK
  service_id      uuid          NOT NULL FK → services.id ON DELETE CASCADE
  metric          varchar(20)   NOT NULL CHECK IN (error_rate, p95_latency_ms)
  bucket_start    timestamptz   NOT NULL
  bucket_end      timestamptz   NOT NULL
  value           double        NOT NULL
  samples         integer       NOT NULL
  baseline_mean   double        NOT NULL
  baseline_stddev double        NOT NULL
  baseline_buckets integer      NOT NULL
  score           double        NOT NULL CHECK >= 0
  detected_at     timestamptz   NOT NULL DEFAULT now()
  UNIQUE (service_id, metric, bucket_start)

indexes
  ix_anomalies_bucket_start (bucket_start)
```

`alert_rules.metric` additionally allows `anomaly_score` since M6.

```
retention_policies (M7)
  id              uuid          PK
  service_id      uuid          NULL FK → services.id ON DELETE CASCADE
  environment     varchar(50)   NULL
  scope_key       varchar(200)  UNIQUE NOT NULL   "service=<name|*>|environment=<env|*>"
  days            integer       NOT NULL CHECK 1..3650
  created_at, updated_at timestamptz NOT NULL
```

```
api_keys
  id              uuid          PK
  service_id      uuid          NOT NULL FK → services.id ON DELETE CASCADE   ix_api_keys_service_id
  name            varchar(100)  NOT NULL
  key_prefix      varchar(16)   NOT NULL                 first characters, for display
  key_hash        varchar(64)   UNIQUE NOT NULL          sha256(plaintext); the plaintext is never stored
  created_at      timestamptz   NOT NULL
  last_used_at    timestamptz                            refreshed at most once a minute
  revoked_at      timestamptz                            NULL while active
```

Constraint and index names follow the convention in `db/base.py` so Alembic
can always generate reversible migrations. Retention/partitioning of `events`
is deferred to the retention milestone.

Index review for the metric queries (Milestone 2): every aggregate filters on
`timestamp` and optionally `service_id`, which `ix_events_timestamp` and
`ix_events_service_id_timestamp` already serve as range scans. `environment`
and `route` are applied as post-filters on those scans, and the per-service
summary groups a single range scan by `service_id`. No new index was added;
a `(service_id, route, timestamp)` index is the first candidate if route-level
dashboards become hot.

## Prometheus metric families

| Family | Type | Labels | Meaning |
|---|---|---|---|
| `tracelens_info` | info | `version` | build information |
| `tracelens_http_requests_total` | counter | `method`, `route`, `status` | requests handled by the TraceLens API |
| `tracelens_http_request_duration_seconds` | histogram | `method`, `route` | request latency |
| `tracelens_http_requests_in_progress` | gauge | | in-flight requests (the scrape counts itself) |
| `tracelens_ingest_batches_total` | counter | `outcome` | `accepted`, `rejected_unknown_service`, `rejected_too_large`, `rejected_unauthenticated`, `rejected_forbidden`, `rejected_rate_limited` |
| `tracelens_events_ingested_total` | counter | `service`, `environment`, `status_class`, `error` | events accepted by the ingest API; `error` uses the metrics-API definition |
| `tracelens_event_latency_seconds` | histogram | `service`, `environment` | reported `latency_ms` of ingested events |
| `tracelens_db_pool_connections` | gauge | `state` | SQLAlchemy pool `size`, `checked_in`, `checked_out`, `overflow` |
| `tracelens_alert_evaluations_total` | counter | `outcome` | evaluation passes: `ok`, `error` |
| `tracelens_alert_transitions_total` | counter | `to_state` | instance transitions into `pending`, `firing`, `resolved` |
| `tracelens_alerts_firing` | gauge | | instances in `firing` after the last pass |
| `tracelens_alert_notifications_total` | counter | `outcome` | webhook attempts: `delivered`, `retry`, `failed` |
| `tracelens_anomaly_detections_total` | counter | `outcome` | detection passes: `ok`, `error` |
| `tracelens_anomalies_detected_total` | counter | `metric` | anomalies recorded, by metric |
| `tracelens_stream_subscribers` | gauge | | open WebSocket subscriptions |
| `tracelens_stream_events_published_total` | counter | | events handed to the stream after ingestion |
| `tracelens_stream_events_dropped_total` | counter | | events dropped for slow subscribers |
| `tracelens_retention_purges_total` | counter | `outcome` | purge runs: `ok`, `error` |
| `tracelens_retention_events_deleted_total` | counter | | events deleted by purges |
| `tracelens_requests_too_large_total` | counter | | requests rejected with 413 by the body-size limit |
| `tracelens_scheduler_ticks_total` | counter | `outcome` | scheduler ticks: `ok`, `skipped` (lock held elsewhere), `error` |

Prometheus scrapes `api:8000/metrics` every 15 s (`docker/prometheus/prometheus.yml`).
Grafana is provisioned with that datasource and the `TraceLens overview`
dashboard (`docker/grafana/`).

## API surface (Milestones 1-8)

Authentication: `POST /api/v1/events` takes `X-API-Key` (required when
`ingest_auth_enforced`); every other `/api/v1` route, including the WebSocket
handshake, takes `Authorization: Bearer <admin token>` when one is configured.
`/health`, `/ready`, `/metrics` and `/docs` are unauthenticated.

| Method | Path | Purpose | Success |
|---|---|---|---|
| GET | `/health` | Liveness; no dependencies touched | 200 |
| GET | `/ready` | Readiness; runs `SELECT 1` | 200 / 503 |
| GET | `/metrics` | Prometheus text exposition | 200 |
| POST | `/api/v1/services` | Register a service | 201 |
| GET | `/api/v1/services` | List services | 200 |
| GET | `/api/v1/services/{name}` | Get one service | 200 / 404 |
| POST | `/api/v1/services/{name}/api-keys` | Issue an ingest key (plaintext returned once) | 201 / 404 |
| GET | `/api/v1/services/{name}/api-keys` | List keys: prefixes, usage, revocation | 200 / 404 |
| DELETE | `/api/v1/services/{name}/api-keys/{id}` | Revoke a key (idempotent) | 200 / 404 |
| POST | `/api/v1/events` | Ingest 1..N events atomically | 201 / 401 / 403 / 413 / 429 |
| GET | `/api/v1/events` | Search with filters + cursor pagination | 200 |
| GET | `/api/v1/events/{id}` | Get one event | 200 / 404 |
| WS | `/api/v1/events/stream` | Live feed of accepted events matching the filters | 1008 on bad filters |
| GET | `/api/v1/metrics/error-rate` | total, errors, error_rate for a window | 200 / 404 |
| GET | `/api/v1/metrics/latency` | count, avg/min/max, p50/p95/p99 | 200 / 404 |
| GET | `/api/v1/metrics/timeseries` | both metrics per bucket (`1m`,`5m`,`15m`,`1h`,`1d`) | 200 / 404 / 422 |
| GET | `/api/v1/metrics/services` | per-service summary incl. idle services | 200 |
| POST | `/api/v1/alert-rules` | Create an alert rule | 201 / 409 / 422 |
| GET | `/api/v1/alert-rules` | List rules | 200 |
| GET | `/api/v1/alert-rules/{id}` | Get one rule | 200 / 404 |
| PATCH | `/api/v1/alert-rules/{id}` | Partial update (scope is immutable) | 200 / 404 / 422 |
| DELETE | `/api/v1/alert-rules/{id}` | Delete rule and its alert history | 204 / 404 |
| GET | `/api/v1/alerts` | List alert instances, newest first | 200 / 422 |
| GET | `/api/v1/alerts/{id}` | One alert with its notification log | 200 / 404 |
| POST | `/api/v1/alerts/evaluate` | Evaluate all rules now and deliver due webhooks | 200 |
| GET | `/api/v1/incidents/timeline` | Alert transitions, anomalies + error events in a window | 200 / 404 / 422 |
| GET | `/api/v1/anomalies` | List recorded anomalies, newest bucket first | 200 / 422 |
| GET | `/api/v1/anomalies/{id}` | One anomaly | 200 / 404 |
| GET | `/api/v1/anomalies/baseline` | Live score of the latest completed bucket for a scope | 200 / 404 |
| POST | `/api/v1/anomalies/detect` | Run detection for every service now | 200 |
| POST | `/api/v1/retention-policies` | Create a retention policy for a scope | 201 / 409 / 422 |
| GET | `/api/v1/retention-policies` | List policies and the default | 200 |
| GET | `/api/v1/retention-policies/{id}` | One policy | 200 / 404 |
| PATCH | `/api/v1/retention-policies/{id}` | Change `days` | 200 / 404 |
| DELETE | `/api/v1/retention-policies/{id}` | Delete a policy | 204 / 404 |
| POST | `/api/v1/retention/purge` | Purge now (`?dry_run=true` counts only) | 200 |

Filters on `GET /api/v1/events`: `service`, `environment`, `level`,
`status_code`, `status_class` (`1xx`..`5xx`), `route`, `method`,
`correlation_id`, `trace_id`, `from`, `to`, `limit`, `cursor`.

Ingest payloads (`POST /api/v1/events`) accept, per event, optional `trace_id`
(32 hex) and `span_id` (16 hex), or a `traceparent`
(`00-<trace_id>-<span_id>-<flags>`) which is parsed into them.

Filters on `/api/v1/metrics/*`: `service` (404 if unregistered),
`environment`, `route`, `from`, `to`; `timeseries` adds `bucket` and rejects
windows that would exceed `TRACELENS_MAX_TIMESERIES_POINTS`.

Filters on `GET /api/v1/alerts`: `rule_id`, `state`, `service`, `from`/`to`
(on `started_at`), `limit`. On `GET /api/v1/incidents/timeline`: `service`
(404 if unregistered; global rules are included), `environment`, `from`, `to`,
`limit` (≤ `TRACELENS_MAX_TIMELINE_ITEMS`). On `GET /api/v1/anomalies`:
`service`, `metric`, `min_score`, `from`/`to` (on `bucket_start`), `limit`; on
`/anomalies/baseline`: `service`, `environment`, `route`, `metric`.
Interactive docs at `/docs`.

## Repository layout

```
src/tracelens/
  app.py            create_app() factory        main.py   ASGI entry point
  core/             config.py  logging.py  exceptions.py  security.py (key hashing)  ratelimit.py (token bucket)
  api/              deps.py  auth.py  errors.py  middleware.py  limits.py (body size)  health.py  prometheus.py
                    stream.py (WebSocket pump)
                    v1/{router,services,api_keys,events,metrics,alert_rules,alerts,incidents,anomalies,retention}.py
  streaming/        broadcaster.py (in-process + Redis fan-out)
  observability/    metrics.py (registry, collectors)  routes.py (route templates)  tracing.py
  schemas/          common.py  pagination.py  services.py  api_keys.py  events.py  metrics.py  alerts.py  incidents.py
                    anomalies.py  streaming.py  retention.py  health.py
  services/         registry.py  api_keys.py  ingestion.py  queries.py  metrics.py  alerting.py  notifications.py
                    incidents.py  anomalies.py  retention.py  scheduler.py
  repositories/     services.py  api_keys.py  events.py  metrics.py  alerts.py  anomalies.py  retention.py
  db/               base.py  session.py  models/{service,api_key,event,alert,anomaly,retention}.py
alembic/            env.py + versions/          tests/   unit/  integration/  conftest.py
docker/             prometheus/prometheus.yml  grafana/provisioning/  grafana/dashboards/  tempo/tempo.yml
deploy/             compose.prod.yml  nginx/tracelens.conf  ecs/*.json + README  rds/parameters.json + README  scripts/{backup,restore}.sh
scripts/            loadtest.py
docker-compose.yml  Dockerfile  .github/workflows/ci.yml  Makefile  docs/ (architecture, milestones, retention, runbook, capacity)
```
