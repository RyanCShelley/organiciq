#!/bin/sh
# Keep Uvicorn available for liveness and readiness probes after a failed migration.
set -u

PORT="${PORT:-8000}"
MIGRATION_STATE_FILE="${MIGRATION_STATE_FILE:-/tmp/organiciq-migration-state}"
MIGRATION_LOG="${MIGRATION_LOG:-/tmp/organiciq-migration.log}"
MIGRATION_BOOT_STATE=unknown
export MIGRATION_STATE_FILE MIGRATION_LOG MIGRATION_BOOT_STATE

echo "Preparing to run alembic upgrade head..."
if ! rm -f -- "$MIGRATION_STATE_FILE"; then
  echo "Could not clear the migration state file. Skipping migrations." >&2
elif alembic upgrade head >"$MIGRATION_LOG" 2>&1; then
  cat "$MIGRATION_LOG"
  if printf 'ok' >"$MIGRATION_STATE_FILE"; then
    MIGRATION_BOOT_STATE=ok
  fi
else
  MIGRATION_BOOT_STATE=failed
  printf 'failed' >"$MIGRATION_STATE_FILE"
  echo "MIGRATION FAILED. Starting the API with readiness blocked." >&2
  cat "$MIGRATION_LOG" >&2
fi

# Process sync jobs in-process until a dedicated Railway worker service is stable.
# Set EMBEDDED_WORKER=false when running a separate worker service.
if [ "$MIGRATION_BOOT_STATE" = "ok" ] && [ "${EMBEDDED_WORKER:-true}" = "true" ]; then
  echo "Starting embedded sync worker..."
  python -m app.worker &
fi

echo "Starting API on 0.0.0.0:${PORT}"
exec uvicorn app.main:app --host 0.0.0.0 --port "${PORT}"
