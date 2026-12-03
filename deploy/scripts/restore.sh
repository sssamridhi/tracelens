#!/usr/bin/env bash
# Restore a pg_dump custom-format dump produced by backup.sh into an EXISTING database.
#
#   TARGET_DATABASE_URL=postgresql://user:pass@host:5432/tracelens_restore \
#   deploy/scripts/restore.sh /var/backups/tracelens/tracelens-20261203T020000Z.dump [--yes]
#
# The target's TraceLens tables are dropped and recreated from the dump (--clean --if-exists).
# Without --yes the script prints the target and asks for confirmation. Always restore into a
# scratch database first and verify (see docs/runbook.md, "Restore drill") before touching
# production. Stop the API/worker before restoring into the live database.
set -euo pipefail

dump="${1:?usage: restore.sh <dump-file> [--yes]}"
confirm="${2:-}"
: "${TARGET_DATABASE_URL:?TARGET_DATABASE_URL is required}"
PG_URL="${TARGET_DATABASE_URL/postgresql+psycopg:\/\//postgresql://}"

[[ -f "$dump" ]] || { echo "restore: $dump does not exist" >&2; exit 1; }
pg_restore --list "$dump" > /dev/null || { echo "restore: $dump is not a valid dump" >&2; exit 1; }

target_display="$(printf '%s' "$PG_URL" | sed -E 's#//[^@]*@#//***@#')"
if [[ "$confirm" != "--yes" ]]; then
  read -r -p "restore: overwrite TraceLens tables in $target_display from $(basename "$dump")? [y/N] " answer
  [[ "$answer" == "y" || "$answer" == "Y" ]] || { echo "restore: aborted"; exit 2; }
fi

echo "restore: restoring into $target_display"
pg_restore --clean --if-exists --no-owner --no-privileges --exit-on-error \
  --dbname="$PG_URL" "$dump"

echo "restore: verifying"
psql "$PG_URL" --quiet --tuples-only --no-align <<'SQL'
SELECT 'alembic_version=' || version_num FROM alembic_version;
SELECT 'services=' || count(*) FROM services;
SELECT 'events=' || count(*) FROM events;
SELECT 'alert_rules=' || count(*) FROM alert_rules;
SQL
echo "restore: done. Run 'alembic upgrade head' if the dump predates the current release."
