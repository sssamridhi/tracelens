#!/usr/bin/env bash
# Logical backup of the TraceLens database with pg_dump (custom format, compressed).
#
#   TRACELENS_DATABASE_URL=postgresql://user:pass@host:5432/tracelens \
#   BACKUP_DIR=/var/backups/tracelens BACKUP_KEEP_DAYS=14 [BACKUP_S3_URI=s3://bucket/tracelens] \
#   deploy/scripts/backup.sh
#
# Produces BACKUP_DIR/tracelens-YYYYmmddTHHMMSSZ.dump, prunes local dumps older than
# BACKUP_KEEP_DAYS, and uploads the new dump when BACKUP_S3_URI is set. Exit status is non-zero
# if any step fails, so a cron/systemd timer can alert on it. Restore with restore.sh.
set -euo pipefail

: "${TRACELENS_DATABASE_URL:?TRACELENS_DATABASE_URL is required}"
BACKUP_DIR="${BACKUP_DIR:-/var/backups/tracelens}"
BACKUP_KEEP_DAYS="${BACKUP_KEEP_DAYS:-14}"

# pg_dump speaks libpq URLs; strip the SQLAlchemy driver suffix if present.
PG_URL="${TRACELENS_DATABASE_URL/postgresql+psycopg:\/\//postgresql://}"

mkdir -p "$BACKUP_DIR"
stamp="$(date -u +%Y%m%dT%H%M%SZ)"
target="$BACKUP_DIR/tracelens-$stamp.dump"
tmp="$target.partial"

echo "backup: dumping to $target"
pg_dump --format=custom --compress=6 --no-owner --no-privileges --file="$tmp" "$PG_URL"
mv "$tmp" "$target"

# A dump that cannot be listed is not a backup.
pg_restore --list "$target" > /dev/null
size="$(du -h "$target" | cut -f1)"
echo "backup: ok ($size)"

if [[ -n "${BACKUP_S3_URI:-}" ]]; then
  echo "backup: uploading to $BACKUP_S3_URI/"
  aws s3 cp --only-show-errors "$target" "$BACKUP_S3_URI/$(basename "$target")"
fi

echo "backup: pruning local dumps older than $BACKUP_KEEP_DAYS days"
find "$BACKUP_DIR" -name 'tracelens-*.dump' -type f -mtime +"$BACKUP_KEEP_DAYS" -print -delete
