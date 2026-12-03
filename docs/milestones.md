# Milestone plan

Each milestone ships working, tested code; nothing is documented before it
exists. Status legend: ✅ done · 🔜 next · ⬜ planned.

## M1 — Foundation & ingestion ✅

Project skeleton, environment-based configuration, structured logging with
request ids, error envelope, PostgreSQL schema with Alembic migrations,
service registration, atomic batch ingestion, timeline search with filters and
keyset pagination, `/health` + `/ready`, Docker Compose (API + PostgreSQL),
unit + integration tests, GitHub Actions CI (lint, type-check, tests on
Python 3.10/3.12 against a PostgreSQL service, Docker build).

Acceptance: `pytest` green against a real PostgreSQL; migrations are
reversible and in sync with the models; `docker compose up` serves `/docs`.

## M2 — Reliability metrics ✅

* `GET /api/v1/metrics/error-rate` — total, errors (5xx or level
  ERROR/CRITICAL), ratio; filters: service/environment/route/window.
* `GET /api/v1/metrics/latency` — count, avg/min/max, p50/p95/p99 via
  `percentile_cont`; same filters.
* `GET /api/v1/metrics/timeseries` — both metrics per bucket (`1m`, `5m`,
  `15m`, `1h`, `1d`) using `date_bin`, aligned to the window start and
  gap-filled; capped by `TRACELENS_MAX_TIMESERIES_POINTS`.
* `GET /api/v1/metrics/services` — per-service summary including services
  with no events in the window.
* Window defaults (`TRACELENS_DEFAULT_METRICS_WINDOW_MINUTES`), 404 for an
  unregistered `service` filter, index review documented in architecture.md.

Acceptance: integration tests assert exact `percentile_cont` values,
bucket alignment/gap filling and filter behaviour on a real PostgreSQL.

## M3 — Prometheus & Grafana ✅

* `GET /metrics` (prometheus_client, private registry per app): HTTP request
  count/duration/in-progress labelled by route template, ingest batch outcomes,
  ingested-event counters by service/environment/status class/error, an
  event-latency histogram and live DB pool gauges.
* Prometheus (`v3.15.0`) and Grafana (`13.2.2`) in Compose with a provisioned
  datasource and the committed `TraceLens overview` dashboard (ingest rate,
  error rate, latency percentiles, API request rate/duration, batches, pool).
* Tests: exposition and label behaviour without a DB, counters after real
  ingests, the Prometheus `error` label agreeing with the SQL error definition,
  and every dashboard query validated against the registry.

## M4 — OpenTelemetry ✅

* OTel SDK wired behind `TRACELENS_OTEL_*` settings (off by default): a
  per-app tracer provider, FastAPI SERVER spans named by route template
  (probes and `/metrics` excluded) and SQLAlchemy CLIENT spans per statement,
  exported over OTLP/HTTP with parent-based ratio sampling, optional console
  exporter, provider flushed at shutdown.
* Log lines inside a span carry `trace_id`/`span_id`; the server span carries
  `tracelens.request_id`, so request ids, logs and traces cross-reference.
* Events accept `trace_id`/`span_id` or a W3C `traceparent` on ingest
  (parsed, validated, lower-cased); stored in new indexed columns (migration
  `b7c3e9a1f2d4`) and searchable via `?trace_id=`.
* Compose: Grafana Tempo (`2.10.10`) as the trace backend, the API exporting to
  it, and a provisioned Tempo datasource in Grafana. (Tempo receives OTLP
  directly, so no separate Collector is needed for the single-service stack.)
* Tests: tracing is off by default; span naming/attributes and exclusions with
  an in-memory exporter; SQL child spans share the request trace against a real
  DB; log formatter trace ids; `traceparent` parsing and conflicts; ingest
  round-trip and search by trace id; migration up/down and metadata sync;
  Tempo/Compose/Grafana provisioning consistency.

## M5 — Alert rules & incidents ✅

* `alert_rules` (migration `f4e4eb61a0de`) + CRUD API under `/api/v1/alert-rules`:
  metric `error_rate` or `p95_latency_ms`, scope service/environment/route
  (service optional = global), `threshold`, `window_minutes`, `for_minutes`,
  `min_samples`, optional `webhook_url`; 409 on duplicate names, 422 for
  unregistered services or an error-rate threshold above 1.
* `AlertEvaluator`: deterministic `evaluate(now)` reusing the metrics SQL;
  `alert_instances` move `pending → firing → resolved` with one open instance
  per rule (partial unique index); pending that clears resolves silently.
* `AlertScheduler`: asyncio loop in the API process (interval configurable,
  off via `TRACELENS_ALERTING_ENABLED=false`), survives failures and counts
  them; `POST /api/v1/alerts/evaluate` runs the same pass on demand.
* Webhooks: JSON POST (`alert.firing` / `alert.resolved`, `X-TraceLens-Event`
  header) from a `notifications` outbox with exponential backoff and a capped
  attempt count; per-attempt status/error visible on `GET /api/v1/alerts/{id}`.
* `GET /api/v1/incidents/timeline`: alert firings/resolutions and error events
  merged newest-first for a service/environment/window, with summary counts
  and a truncation flag.
* Prometheus: evaluation/transition/notification counters and a firing gauge;
  new `Alerting` row on the Grafana dashboard.
* Tests: rule CRUD and validation; every state-machine path with a fixed clock
  (breach, `for` hold, silent clear, min_samples, p95 rule, scope, disabled
  rules); webhook payload/headers, retry schedule and permanent failure with a
  mock transport; evaluate endpoint and metrics; timeline merge, filters,
  edges, truncation; scheduler tick/stop behaviour against a dead database.
* Not done (deliberately): a separate worker process. Several API replicas
  would each evaluate and notify; run one replica or disable alerting on the
  others until that lands.

## M6 — Anomaly detection ✅

* `anomalies` table (migration `1b136791f400`) and `AnomalyDetector`: per
  service and metric (`error_rate`, `p95_latency_ms`), the latest completed
  bucket is scored as standard deviations above the mean of the preceding
  non-empty buckets (one-sided, stddev floor, minimum samples and baseline
  buckets); spikes ≥ threshold are recorded idempotently per bucket. Buckets,
  baseline length, minimums and threshold are `TRACELENS_ANOMALY_*` settings.
* Runs on the alerting tick (before rule evaluation) and on demand via
  `POST /api/v1/anomalies/detect`; `GET /api/v1/anomalies` lists/filters;
  `GET /api/v1/anomalies/baseline` exposes every scoring input for a scope.
* Alert source: rules may use `metric: anomaly_score` (max of both metric
  scores for the rule's scope), so anomalies flow into alerts and webhooks.
* Incident timeline shows anomalies (`type: anomaly`, at the bucket start) and
  counts them in the summary; Prometheus counters for detection passes and
  anomalies by metric; dashboard panel.
* Tests: pure scoring maths (floor, one-sidedness, noisy baselines, gaps,
  every unscorable reason, latency sample counts); detection against a real
  database (spikes found once, quiet/thin data ignored), list/filter/baseline
  endpoints, anomaly-driven alert firing and resolving, timeline integration.
* Not done: EWMA/seasonal baselines (the plan mentioned EWMA; mean/stddev over
  a short window was enough for a transparent first version and is documented
  as such).

## M7 — Live streaming & retention ✅

* WebSocket `/api/v1/events/stream` with the search filters; accepted events
  are pushed after commit with their stored ids; `subscribed` / `event` /
  `heartbeat` messages; bounded per-client queue with drop-oldest and a
  dropped count; invalid filters close with 1008.
* `InProcessBroadcaster` (default) and `RedisBroadcaster` (Redis pub/sub,
  `TRACELENS_REDIS_URL`) behind one interface; Redis added to Compose and
  enabled for the API there. The Redis path is tested with `fakeredis`.
* `retention_policies` (migration `d99032b5b5c4`) with CRUD API; most-specific
  scope wins; `TRACELENS_DEFAULT_RETENTION_DAYS` for everything else (0 = keep).
  `RetentionPurger` deletes oldest-first in batches with a commit per batch;
  runs hourly from the scheduler (now `BackgroundScheduler`, each job switched
  by its own setting) and on demand via `POST /api/v1/retention/purge`
  (`dry_run` to preview counts per scope).
* Partitioning of `events` evaluated and deliberately deferred; the trade-offs
  and the recommended shape when needed are in `docs/retention.md`.
* Prometheus: stream subscribers/published/dropped, purge runs and rows deleted.
* Tests: filter matching; in-process fan-out and drop-oldest; Redis round trip
  via fakeredis; WebSocket subscribe/filter/reject/heartbeat-with-drops;
  ingest → subscribers end to end; policy CRUD/validation; most-specific-wins
  purge with preview and idempotency; default retention; batching; endpoint
  and metrics.
* Not done: the Redis path has not been run against a real Redis server here
  (Docker unavailable); CI builds the Compose file but does not start it.

## M8 — Hardening & deployment ✅

* Per-service ingest API keys (`X-API-Key`, SHA-256 hashed at rest, shown once, revocable,
  `last_used_at`), bound to their service: a batch with another service's events is a 403.
  Required by default in production, optional (but always validated) elsewhere.
* Admin bearer token (`TRACELENS_ADMIN_TOKEN`) for the management API and the WebSocket
  stream; mandatory in production, where the app refuses to start without it.
* Token-bucket rate limiting of ingest per key / client IP (429 with `Retry-After`), request
  body size limit (413, both declared and streamed bodies), `nosniff` / `no-store` headers,
  PostgreSQL `statement_timeout` on every connection, pool checkout timeout.
* Scheduler leader election with a PostgreSQL advisory lock so several replicas/workers can run
  the jobs enabled without double evaluation or double webhooks.
* `deploy/compose.prod.yml` (migrate -> api x2 + worker + redis + nginx, required secrets,
  read-only containers, limits, log rotation), ECS Fargate task definitions for api/worker/migrate
  with Secrets Manager/SSM references, RDS parameter group and creation commands, backup/restore
  scripts, `docs/runbook.md`.
* Ingest load test (`scripts/loadtest.py`) with measured numbers in `docs/capacity.md`.

Not done / honest limits: the rate limiter is per process (N replicas = N x the limit per
client); the Compose and ECS files are structurally tested but were not deployed from this
repository (no Docker or AWS available while building); capacity numbers come from a laptop
running PostgreSQL on the same machine, so they are a lower bound, not a sizing guarantee.
