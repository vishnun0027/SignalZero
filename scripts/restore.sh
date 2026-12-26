#!/bin/bash
# Restore a dump made by backup.sh. Replaces all SignalZero data.
#   ./scripts/restore.sh backups/signalzero-20261222-033000.dump
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$PROJECT_DIR"
FILE="${1:-}"
if [ -z "$FILE" ] || [ ! -f "$FILE" ]; then
    echo "Usage: $0 <backup file>"
    exit 2
fi

docker compose exec -T db pg_restore --list < "$FILE" > /dev/null
echo "This replaces every paper, signal, setting and run with the contents of $FILE."
if [ "${2:-}" != "--yes" ]; then
    read -r -p "Type 'restore' to continue: " answer
    [ "$answer" = "restore" ] || { echo "Cancelled."; exit 1; }
fi

# The migrations install pgvector inside the signalzero schema, so dropping the schema also drops the
# extension, and a schema-only dump does not contain extensions. Recreate both first, then restore
# everything except the dump's own CREATE SCHEMA entry.
LIST="$(mktemp)"
trap 'rm -f "$LIST"' EXIT
docker compose exec -T db pg_restore --list < "$FILE" | grep -vE '^[0-9]+; [0-9]+ [0-9]+ SCHEMA - signalzero ' > "$LIST"

docker compose up -d --wait db
docker compose stop app worker
trap 'rm -f "$LIST"; echo "Restore failed: app and worker are stopped. Fix the error above and run this script again." >&2' ERR
docker compose exec -T db psql -U signalzero -d signalzero -v ON_ERROR_STOP=1 -q \
    -c "DROP SCHEMA IF EXISTS signalzero CASCADE" \
    -c "CREATE SCHEMA signalzero" \
    -c "CREATE EXTENSION IF NOT EXISTS vector SCHEMA signalzero" < /dev/null
docker compose cp "$LIST" db:/tmp/signalzero-restore.list
docker compose exec -T db pg_restore -U signalzero -d signalzero --no-owner --exit-on-error \
    -L /tmp/signalzero-restore.list < "$FILE"
docker compose exec -T db rm -f /tmp/signalzero-restore.list < /dev/null
docker compose start app worker
echo "Restored $FILE. Saved secrets need the same SECRET_KEY as when the backup was made."
