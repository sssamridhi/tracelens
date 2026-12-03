# PostgreSQL on Amazon RDS for TraceLens

TraceLens needs PostgreSQL 14 or newer (the test matrix runs 16). This directory holds the
parameter group TraceLens is tuned for and the commands to create an instance with backups,
encryption and deletion protection turned on. Nothing here has been applied to a real AWS
account as part of this repository: the files are reviewed and schema-checked by the test suite
(`tests/unit/test_deploy_assets.py`), not exercised against AWS.

## Parameter group

`parameters.json` (apply with `modify-db-parameter-group`, see below):

| Parameter | Value | Why |
| --- | --- | --- |
| `rds.force_ssl` | 1 | Clients must use TLS. Add `?sslmode=require` to `TRACELENS_DATABASE_URL`. |
| `shared_preload_libraries`, `pg_stat_statements.track` | `pg_stat_statements`, `all` | Query-level statistics for the runbook's slow-query step. Needs a reboot. |
| `track_io_timing` | 1 | Makes `EXPLAIN (ANALYZE, BUFFERS)` and `pg_stat_statements` report I/O time. |
| `log_min_duration_statement` | 500 ms | Logs slow statements only; the API's own statement timeout is 30 s. |
| `log_lock_waits`, `log_temp_files` | on / 0 | Surface lock contention (purge vs. ingest) and spills from percentile sorts. |
| `idle_in_transaction_session_timeout` | 60 s | Kills abandoned transactions before they block autovacuum. |
| `statement_timeout` | 120 s | Backstop for sessions that do not set their own (psql, ad-hoc tools). |
| `work_mem` | 16 MB | `percentile_cont` and `date_bin` aggregations sort in memory for typical windows. |
| `random_page_cost` | 1.1 | gp3/io2 storage is SSD; favours the index scans the event queries rely on. |
| `autovacuum_vacuum_scale_factor`, `autovacuum_analyze_scale_factor` | 0.02 / 0.01 | `events` is append-heavy and purged in batches; vacuum early so bloat stays bounded. |
| `autovacuum_vacuum_cost_limit` | 1000 | Lets vacuum keep up with purge churn on a busy instance. |

### Connections

Every API or worker task opens at most `TRACELENS_DB_POOL_SIZE + TRACELENS_DB_MAX_OVERFLOW`
connections (20 with the shipped task definitions). Size `max_connections` (or the instance
class, which sets it) for `tasks x 20 + 10` for migrations and operators; a `db.t4g.medium`
defaults to about 400, which covers 15 tasks. Above that, put RDS Proxy in front.

## Create the instance

```bash
REGION=eu-west-1
aws rds create-db-parameter-group --region "$REGION" \
  --db-parameter-group-name tracelens-pg16 --db-parameter-group-family postgres16 \
  --description "TraceLens tuning"
aws rds modify-db-parameter-group --region "$REGION" \
  --db-parameter-group-name tracelens-pg16 --parameters file://deploy/rds/parameters.json

aws rds create-db-instance --region "$REGION" \
  --db-instance-identifier tracelens --engine postgres --engine-version 16 \
  --db-instance-class db.t4g.medium --allocated-storage 100 --storage-type gp3 \
  --master-username tracelens --manage-master-user-password \
  --db-name tracelens --db-parameter-group-name tracelens-pg16 \
  --vpc-security-group-ids sg-REPLACE --db-subnet-group-name REPLACE --no-publicly-accessible \
  --storage-encrypted --deletion-protection \
  --backup-retention-period 14 --preferred-backup-window 02:00-03:00 \
  --copy-tags-to-snapshot --enable-performance-insights --performance-insights-retention-period 7 \
  --enable-cloudwatch-logs-exports postgresql \
  --multi-az
```

`--manage-master-user-password` stores the password in Secrets Manager; build
`TRACELENS_DATABASE_URL` from it (`postgresql+psycopg://tracelens:<pw>@<endpoint>:5432/tracelens?sslmode=require`)
and store that URL as the `tracelens/database-url` secret referenced by the task definitions.

## Backups

* **Automated backups** with `--backup-retention-period 14` give point-in-time recovery for 14
  days. Restoring creates a new instance (`aws rds restore-db-instance-to-point-in-time`); repoint
  the `tracelens/database-url` secret and redeploy the services.
* **Manual snapshot before every migration**: `aws rds create-db-snapshot --db-instance-identifier
  tracelens --db-snapshot-identifier tracelens-pre-$(date +%Y%m%d%H%M)` and wait for
  `aws rds wait db-snapshot-available` before running the migrate task.
* **Logical dumps** for off-account copies or local debugging: `deploy/scripts/backup.sh` works
  against RDS as well (run it from a host inside the VPC).
* **Quarterly restore drill**: restore the latest snapshot to a scratch instance, run
  `alembic current` against it and compare `SELECT count(*) FROM events` with production.
  Document the elapsed time; that is your real recovery time objective.
