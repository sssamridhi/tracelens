# Retention and the `events` table

## What ships (Milestone 7)

* **Policies** (`retention_policies`, `POST /api/v1/retention-policies`): a
  number of days for a scope. Scopes are `service + environment`, `service`,
  `environment`, or global. The most specific matching policy governs an
  event; with no matching policy, `TRACELENS_DEFAULT_RETENTION_DAYS` applies
  (`0` = keep forever, the default).
* **Purge**: `RetentionPurger.run()` walks policies from most to least
  specific. Each broader scope excludes the `(service, environment)`
  combinations already governed by a narrower policy, so a 10-day global
  policy never deletes what a 30-day service policy keeps. Rows are deleted
  oldest-first in batches of `TRACELENS_RETENTION_BATCH_SIZE`, committing after
  each batch, so a backlog never holds one long transaction.
* **Schedule**: the in-process scheduler runs a purge every
  `TRACELENS_RETENTION_PURGE_INTERVAL_MINUTES` (default 60) when
  `TRACELENS_RETENTION_ENABLED`; `POST /api/v1/retention/purge` runs one now
  and `?dry_run=true` only counts.
* Only `events` are purged. Alert instances, anomalies and notifications are
  small, reference their own time range, and are kept; cascading deletes
  handle rule/service removal.

## Partitioning evaluation

The purge above is `DELETE … WHERE timestamp < cutoff` driven by
`ix_events_timestamp` (or `ix_events_service_id_timestamp` for service scopes).
That is fine while the table is small enough that the deleted fraction per
run is modest and autovacuum keeps up. It stops being fine when a run deletes
tens of millions of rows: each batch rewrites index entries, dead tuples pile
up until vacuum, and the table does not shrink without `VACUUM FULL`.

**Range partitioning by `timestamp`** (daily or weekly partitions via
`PARTITION BY RANGE (timestamp)`) would turn a purge into `DROP TABLE
events_2026_11_03`: instant, no dead tuples, no index churn. The costs, and
why it is not done yet:

| Concern | Impact |
|---|---|
| Primary key | PostgreSQL requires the partition key in every unique index, so the PK becomes `(id, timestamp)`; `GET /events/{id}` must look up by id without the key and scans every partition's index (acceptable, N small) or the API must carry `timestamp` in the URL. |
| Foreign keys | Fine: `events` only references `services`. Nothing references `events`. |
| Partition management | New partitions must exist ahead of time (a scheduler job or `pg_partman`); a missing partition fails ingestion. |
| Per-scope policies | Dropping a partition deletes every service in it. Policies with different periods per service still need row deletes inside the oldest retained partitions, or one partitioned table per retention class. |
| Alembic | Partition DDL is hand-written in migrations; autogenerate does not understand it. |
| Query plans | Partition pruning needs `timestamp` predicates, which every TraceLens query already has; the per-service metrics and search indexes are created per partition automatically. |

**Decision**: stay unpartitioned until a deployment shows purge runs that
take minutes or bloat that vacuum cannot keep up with. At that point the
recommended shape is daily partitions with the PK `(id, timestamp)`, a
scheduler job that pre-creates 7 days of partitions, and `DROP` for whole
partitions older than the *longest* policy with row deletes only inside
the boundary partitions. This keeps the current API and all policies intact.

## Operating notes

* Watch `tracelens_retention_events_deleted_total` and `tracelens_retention_purges_total{outcome="error"}`.
* Use `POST /api/v1/retention/purge?dry_run=true` before adding an aggressive policy; it reports counts per scope.
* A lower `TRACELENS_RETENTION_BATCH_SIZE` means shorter locks and more statements; 10 000 is a good default on modest hardware.
