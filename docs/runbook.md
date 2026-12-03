# TraceLens operations runbook

For the people on call. Each section says how to tell something is wrong, what to look at, and
what to do. Commands assume the production Compose deployment (`deploy/compose.prod.yml`); the
ECS equivalents are in `deploy/ecs/README.md`. Metrics names refer to the `/metrics` endpoint and
the shipped Grafana dashboard.

## Topology recap

| Component | Role | Scale |
| --- | --- | --- |
| `api` | HTTP + WebSocket; ingest, queries, management API | N replicas, stateless |
| `worker` | Same image with scheduled jobs on (alerts, anomalies, webhooks, retention purge) | 1 (more is safe: PostgreSQL advisory lock elects one per tick) |
| `migrate` | `alembic upgrade head` before each release | one-shot |
| PostgreSQL | System of record | RDS (preferred) or bundled container |
| Redis | Live-stream fan-out between API replicas only; no data at rest | 1 |
| nginx / ALB | TLS edge, WebSocket upgrade, `/metrics` restricted to the monitoring network | - |

Auth: the management API needs `Authorization: Bearer $TRACELENS_ADMIN_TOKEN`; ingest needs a
per-service `X-API-Key`. `/health`, `/ready`, `/metrics` and `/docs` are open (restrict `/metrics`
at the edge).

## Deploy and roll back

1. Snapshot the database (RDS snapshot, or `deploy/scripts/backup.sh`).
2. `docker compose -f deploy/compose.prod.yml pull && docker compose -f deploy/compose.prod.yml up -d`
   runs `migrate` first; `api` and `worker` only start once it exits 0. Watch
   `docker compose -f deploy/compose.prod.yml logs migrate`.
3. Verify: `curl -fsS https://HOST/ready` returns `{"status":"ready"...}`; `tracelens_info{version}`
   on `/metrics` shows the new version; the dashboard's request rate recovers.
4. Roll back by setting `TRACELENS_IMAGE` to the previous tag and repeating step 2. Migrations are
   additive in this project; only downgrade (`alembic downgrade -1`, same image/env) if the new
   migration itself is the problem.

## Symptoms and responses

### `/ready` returns 503 or the API is down

* `docker compose ps` / ECS service events: are containers restarting? `docker compose logs api
  --since 10m | grep -v '"level": "INFO"'`.
* Readiness fails only when `SELECT 1` fails: check the database (RDS console, `pg_isready`),
  security groups, and that the secret `TRACELENS_DATABASE_URL` still matches the instance
  endpoint after a failover (RDS keeps the DNS name; a restored instance does not).
* Start-up `ValidationError` in the logs means a bad setting; the message names it. In production
  `TRACELENS_ADMIN_TOKEN` is mandatory and `TRACELENS_OTEL_ENABLED=true` needs an endpoint.

### Ingest returning 401 / 403

* 401 "X-API-Key header required": the client sends no key and
  `TRACELENS_INGEST_AUTH_REQUIRED` is on (the production default). Issue a key:
  `POST /api/v1/services/{name}/api-keys` with the admin token; the plaintext key is in that
  response only.
* 401 "Unknown or revoked API key": wrong key or revoked. `GET /api/v1/services/{name}/api-keys`
  shows prefixes, `revoked_at` and `last_used_at`; match the prefix the client has.
* 403: the key belongs to a different service than the events in the batch (`details` lists the
  rejected service names). Each service ingests with its own key.

### Ingest returning 429

`tracelens_ingest_batches_total{outcome="rejected_rate_limited"}` rising. The limit is per API
key (or client IP) **per API process**: `TRACELENS_INGEST_RATE_LIMIT_PER_MINUTE` events/minute,
burstable to one minute's worth. Either the client is misbehaving (check `Retry-After` handling)
or the limit is too low for a legitimately busy service; raise it and redeploy the API. Batches
larger than the per-minute limit can never succeed; the client must shrink them.

### Ingest returning 413

Body above `TRACELENS_MAX_REQUEST_BODY_BYTES` (5 MiB default); `tracelens_requests_too_large_total`
counts them. A 1000-event batch is roughly 300-400 KB, so this is almost always a client bug or
an abusive source. If legitimate, raise the setting and nginx's `client_max_body_size` together.

### Database pool exhausted / slow queries

* `tracelens_db_pool_connections{state="checked_out"}` pinned at `pool_size + max_overflow`, HTTP
  latency p95 climbing, `QueuePool limit ... reached` in logs.
* Statements are capped at `TRACELENS_DB_STATEMENT_TIMEOUT_MS` (30 s); a burst of
  `statement timeout` errors identifies the slow query. On RDS, `pg_stat_statements` (enabled by
  the shipped parameter group) orders them: `SELECT calls, mean_exec_time, query FROM
  pg_stat_statements ORDER BY total_exec_time DESC LIMIT 10;`.
* Metrics endpoints over long windows (`/api/v1/metrics/*` with `from`/`to` days apart) are the
  usual culprit: they aggregate every event in the window. Shorten windows or add a service filter.
* Scale the pool only if the database has headroom (`max_connections` minus `tasks x 20`).

### Alerts not firing, webhooks not delivered

* The worker is the only place rules are evaluated: `tracelens_alert_evaluations_total` must
  increase every `TRACELENS_ALERT_EVALUATION_INTERVAL_SECONDS` on the worker's `/metrics`.
  `tracelens_scheduler_ticks_total{outcome="skipped"}` increasing on the worker means another
  process holds the advisory lock (a second worker, or a stuck one; restart it).
* `outcome="error"` ticks: read the worker log, the exception is logged with a traceback.
* Webhooks: `tracelens_alert_notifications_total{outcome="failed"}` and the `notifications` table
  (`status`, `attempts`, `last_error`, `next_attempt_at`). Delivery retries
  `TRACELENS_ALERT_WEBHOOK_MAX_ATTEMPTS` times with exponential backoff; after that the row is
  `failed` and stays for audit. Fix the receiver, then re-fire by resolving and re-breaching, or
  update the rule's `webhook_url`.

### Retention purge lagging or hurting ingest

* `tracelens_retention_events_deleted_total` flat while old events remain
  (`SELECT min(timestamp) FROM events;`): check `tracelens_retention_purges_total{outcome="error"}`
  and the worker log. Purges run hourly; `POST /api/v1/retention/purge?dry_run=true` previews.
* Purge contending with ingest shows as `log_lock_waits` entries on RDS: lower
  `TRACELENS_RETENTION_BATCH_SIZE` (each batch is one `DELETE` in its own transaction) or move
  `TRACELENS_RETENTION_PURGE_INTERVAL_MINUTES` to a quiet hour. Table bloat after a large purge
  is reclaimed by autovacuum (tuned aggressively in the RDS parameter group); `VACUUM (VERBOSE)
  events;` forces it.

### Live stream dropping events

`tracelens_stream_events_dropped_total` rising: a WebSocket client is slower than the ingest
rate; its queue (`TRACELENS_STREAM_QUEUE_SIZE`) drops oldest and reports the count in its next
heartbeat. This does not affect storage. If all replicas are not seeing all events, Redis is down
or `TRACELENS_REDIS_URL` is wrong: `tracelens_stream_events_published_total` rises on one replica
only and the API logs a Redis connection error.

## Routine operations

### Rotate the admin token

Generate a new one (`openssl rand -base64 32`), update the secret, roll `api` then `worker`.
There is a brief window where old and new tokens are each accepted by different replicas; do it
at a quiet time. Management clients and the load balancer health checks (`/ready`, no auth) are
unaffected.

### Rotate a service's API key

Issue a new key, deploy it to the service, then revoke the old one. Both work in between.
`last_used_at` (refreshed at most once a minute) confirms the old key has gone quiet before
revoking.

### Backups and restore drill

* RDS: automated backups (14 days) plus a manual snapshot before each release (see
  `deploy/rds/README.md`).
* Bundled/self-managed PostgreSQL: run `deploy/scripts/backup.sh` from a timer every 6 hours with
  `BACKUP_S3_URI` set; it fails loudly (non-zero exit) if the dump cannot be listed.
* Quarterly: restore the latest dump into a scratch database with `deploy/scripts/restore.sh`,
  compare `alembic_version`, `services` and `events` counts with production, and record how long
  it took. That number is the recovery time you can promise.

### Capacity

See `docs/capacity.md` for measured ingest throughput per API process and how to size replicas,
pool and rate limits from it.
