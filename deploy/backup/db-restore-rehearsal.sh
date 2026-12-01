#!/usr/bin/env bash
# Rehearse a DevSandbox restore into a scratch database.
#
# An untested backup is not a backup.  This script verifies the dump and its
# sidecar, refuses to target the production database (or anything without the
# expected scratch suffix), and then restores with --require-manifest.
#
# Usage:
#   db-restore-rehearsal.sh --from DUMP --scratch-url URL
#
# REHEARSAL_DATABASE_URL may replace --scratch-url.  REHEARSAL_DB_SUFFIX
# defaults to "_restore_test"; the scratch database name must end with it.
set -euo pipefail
umask 077

BACKUP_CLI="${BACKUP_CLI:-/opt/devsandbox/.venv/bin/devsandbox}"
REHEARSAL_DB_SUFFIX="${REHEARSAL_DB_SUFFIX:-_restore_test}"

usage() {
  cat <<'EOF'
usage: db-restore-rehearsal.sh --from DUMP [--scratch-url URL]

Restores DUMP into a scratch database after verifying its manifest.
The scratch database must already exist and its name must end with
REHEARSAL_DB_SUFFIX (default: _restore_test).  It must not be the production
database from DEVSANDBOX_DATABASE_URL.
EOF
}

dump=""
scratch_url="${REHEARSAL_DATABASE_URL:-}"

while (( $# )); do
  case "$1" in
    --from)
      dump="${2:?--from requires a path}"
      shift 2
      ;;
    --scratch-url)
      scratch_url="${2:?--scratch-url requires a URL}"
      shift 2
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "unknown argument: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

if [[ -z "$dump" ]]; then
  echo "missing required --from DUMP" >&2
  usage >&2
  exit 2
fi
if [[ ! -f "$dump" ]]; then
  echo "backup file not found: $dump" >&2
  exit 2
fi
if [[ -z "$scratch_url" ]]; then
  echo "missing --scratch-url (or REHEARSAL_DATABASE_URL)" >&2
  exit 2
fi
if [[ ! -x "$BACKUP_CLI" ]]; then
  echo "devsandbox executable not found: $BACKUP_CLI" >&2
  exit 1
fi

database_name() {
  local url="${1%%\?*}"
  printf '%s\n' "${url##*/}"
}

scratch_db="$(database_name "$scratch_url")"
production_db="$(database_name "${DEVSANDBOX_DATABASE_URL:-}")"

if [[ -z "$scratch_db" ]]; then
  echo "cannot determine a database name from --scratch-url" >&2
  exit 2
fi
if [[ -n "$production_db" && "$scratch_db" == "$production_db" ]]; then
  echo "refusing rehearsal: $scratch_db is the production database" >&2
  exit 2
fi
if [[ "$scratch_db" != *"$REHEARSAL_DB_SUFFIX" ]]; then
  echo "refusing rehearsal: scratch database '$scratch_db' must end with '$REHEARSAL_DB_SUFFIX'" >&2
  exit 2
fi

echo "verifying backup $dump"
"$BACKUP_CLI" db verify --from "$dump" --require-manifest

echo "restoring $dump into scratch database $scratch_db"
DEVSANDBOX_DATABASE_URL="$scratch_url" \
  "$BACKUP_CLI" db restore --from "$dump" --require-manifest --yes

echo "restore rehearsal complete: $dump -> database=$scratch_db"
