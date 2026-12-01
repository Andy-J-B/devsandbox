#!/usr/bin/env bash
# Scheduled DevSandbox database backup.
#
# Wraps `devsandbox db backup` with a UTC timestamp, an immediate
# `--require-manifest` verification, optional off-host shipping of the dump and
# its .json sidecar, and local retention.  The CLI remains an offline operator
# tool; this script is the cron/systemd entry point around it.
#
# Environment (non-DEVSANDBOX_ names so they cannot collide with settings):
#   BACKUP_CLI             devsandbox executable
#   BACKUP_DIR             local directory (default /var/backups/devsandbox)
#   BACKUP_RETENTION_DAYS  local retention in days; 0 disables cleanup
#   BACKUP_REMOTE          rsync destination, e.g. backup@host:/srv/devsandbox/
#   BACKUP_ENV_FILE        fallback env file when the settings are not already
#                          in the environment (readable files only)
set -euo pipefail
umask 077

BACKUP_CLI="${BACKUP_CLI:-/opt/devsandbox/.venv/bin/devsandbox}"
BACKUP_DIR="${BACKUP_DIR:-/var/backups/devsandbox}"
BACKUP_RETENTION_DAYS="${BACKUP_RETENTION_DAYS:-14}"
BACKUP_REMOTE="${BACKUP_REMOTE:-}"
BACKUP_ENV_FILE="${BACKUP_ENV_FILE:-/etc/devsandbox/devsandbox.env}"

if [[ ! -x "$BACKUP_CLI" ]]; then
  echo "devsandbox executable not found: $BACKUP_CLI" >&2
  exit 1
fi

# systemd injects EnvironmentFile values itself.  When run under cron, load
# them only if the operator has made the file readable by this user.
if [[ -z "${DEVSANDBOX_DATABASE_URL:-}" && -r "$BACKUP_ENV_FILE" ]]; then
  set -a
  # shellcheck disable=SC1090
  . "$BACKUP_ENV_FILE"
  set +a
fi

# Refuse to back up the CLI's local-development default by accident.  A
# scheduled production job must name its database explicitly.
if [[ -z "${DEVSANDBOX_DATABASE_URL:-}" ]]; then
  echo "DEVSANDBOX_DATABASE_URL is not set; export it or make $BACKUP_ENV_FILE readable" >&2
  exit 1
fi

mkdir -p -m 700 "$BACKUP_DIR"

stamp="$(date -u +%Y%m%dT%H%M%SZ)"
dump="$BACKUP_DIR/devsandbox-$stamp.dump"
sidecar="$dump.json"

if [[ -e "$dump" || -e "$sidecar" ]]; then
  echo "backup destination already exists: $dump" >&2
  exit 1
fi

echo "backing up database to $dump"
"$BACKUP_CLI" db backup --out "$dump"

# A dump that cannot be verified is not a backup.  This also proves that the
# .json sidecar was written before we ship or prune anything.
"$BACKUP_CLI" db verify --from "$dump" --require-manifest

if [[ -n "$BACKUP_REMOTE" ]]; then
  if ! command -v rsync >/dev/null 2>&1; then
    echo "BACKUP_REMOTE is set but rsync is not installed" >&2
    exit 1
  fi
  echo "shipping dump and sidecar to $BACKUP_REMOTE"
  # The dump and its manifest must travel together; the manifest carries the
  # checksum used by `db verify`/`db restore --require-manifest`.
  rsync -a -- "$dump" "$sidecar" "$BACKUP_REMOTE"
fi

# Retention runs only after a successful local backup, verification, and
# optional off-host copy.  Never let it remove the dump we just wrote.
if [[ "$BACKUP_RETENTION_DAYS" =~ ^[0-9]+$ ]] && (( BACKUP_RETENTION_DAYS > 0 )); then
  find "$BACKUP_DIR" -maxdepth 1 -type f \
    \( -name 'devsandbox-*.dump' -o -name 'devsandbox-*.dump.json' \) \
    -mtime +"$BACKUP_RETENTION_DAYS" -print -delete
fi

echo "backup complete: $dump"
