#!/usr/bin/env bash
# Restore a backup made by scripts/backup.sh. Destructive: requires --yes.
# Compose stack (default): scripts/restore.sh --yes <backup-file>
#   stops the api, restores into the `db` container with pg_restore, then starts the api again.
# Direct database: DATABASE_URL=... scripts/restore.sh --yes <backup-file>  (stop the API first)
# The checksum next to the backup is verified before anything is touched.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PY="${PYTHON:-python3}"
[ "${1:-}" = "--yes" ] || { echo "refusing to overwrite the database without --yes" >&2; exit 2; }
BACKUP="${2:?backup file required}"
[ -f "$BACKUP" ] || { echo "no such file: $BACKUP" >&2; exit 1; }
[ -f "$BACKUP.sha256" ] || { echo "missing $BACKUP.sha256" >&2; exit 1; }
(cd "$(dirname "$BACKUP")" && sha256sum -c "$(basename "$BACKUP").sha256" >/dev/null) \
  || { echo "checksum mismatch; backup is corrupt" >&2; exit 1; }

if [ -z "${DATABASE_URL:-}" ]; then
  DATABASE_URL=compose
fi
BACKUP="$(cd "$(dirname "$BACKUP")" && pwd)/$(basename "$BACKUP")"

pg_url(){
  case "$1" in
    postgresql+psycopg://*) printf 'postgresql:%s' "${1#postgresql+psycopg:}" ;;
    postgresql+psycopg2://*) printf 'postgresql:%s' "${1#postgresql+psycopg2:}" ;;
    *) printf '%s' "$1" ;;
  esac
}

case "$DATABASE_URL" in
  compose)
    cd "$ROOT"
    docker compose exec -T db pg_restore --list <"$BACKUP" >/dev/null 2>&1 ||
      { echo "invalid PostgreSQL archive; database was not changed" >&2; exit 1; }
    docker compose stop api
    if ! docker compose exec -T db sh -c \
      'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --clean --if-exists --no-owner --single-transaction --exit-on-error' \
      <"$BACKUP"; then
      echo "pg_restore failed; restarting the api against the unchanged database" >&2
      docker compose up -d --wait api || true
      exit 1
    fi
    docker compose up -d --wait api
    ;;
  sqlite:///*)
    TARGET="${DATABASE_URL#sqlite:///}"
    "$PY" - "$BACKUP" <<'PYEOF'
import sqlite3
import sys

try:
    with sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True) as database:
        result = database.execute("pragma integrity_check").fetchone()
        if result != ("ok",):
            raise SystemExit(f"invalid SQLite backup: {result[0]}")
except sqlite3.DatabaseError as error:
    raise SystemExit(f"invalid SQLite backup: {error}") from error
PYEOF
    if [ -f "$TARGET" ]; then
      cp -p "$TARGET" "$TARGET.pre-restore"
    fi
    rm -f "$TARGET-wal" "$TARGET-shm" "$TARGET-journal"
    cp "$BACKUP" "$TARGET"
    ;;
  postgres://* | postgresql://* | postgresql+psycopg://* | postgresql+psycopg2://*)
    command -v pg_restore >/dev/null || { echo "pg_restore not found" >&2; exit 1; }
    pg_restore --list "$BACKUP" >/dev/null 2>&1 ||
      { echo "invalid PostgreSQL archive; database was not changed" >&2; exit 1; }
    pg_restore --clean --if-exists --no-owner --single-transaction --exit-on-error \
      --dbname="$(pg_url "$DATABASE_URL")" "$BACKUP"
    ;;
  *)
    echo "unsupported DATABASE_URL scheme" >&2
    exit 1
    ;;
esac
echo "restored from $BACKUP"
