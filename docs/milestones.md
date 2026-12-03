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

## M5 — Alert rules & incidents 🔜

* `alert_rules` table + CRUD API: metric (error-rate / p95 latency), scope
  (service/env/route), threshold, window, `for` duration.
* Evaluation loop (background task, later a separate worker) writing
  `alert_instances` with firing/resolved transitions.
* Incident timeline endpoint: alerts and notable events for a service/window.
* Webhook notification channel with retries; notification log.

## M6 — Anomaly detection ⬜

* Baseline per service/route from rolling windows (mean/stddev, EWMA);
  flag latency and error-rate spikes as `anomalies` with a score.
* Surface anomalies on the incident timeline and as an alert source.

## M7 — Live streaming & retention ⬜

* WebSocket `/api/v1/events/stream` with the same filters as search; Redis
  pub/sub so multiple API replicas fan out.
* Retention policies per service/environment; scheduled purge; evaluate
  time-based partitioning of `events`.

## M8 — Hardening & deployment ⬜

* Per-service API keys for ingestion, rate limiting, request size limits.
* Production Compose/ECS task definitions, RDS parameters, backups, runbook.
* Load test of the ingest path and documented capacity numbers.
