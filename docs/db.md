# DevSandbox database

- SQLAlchemy 2.x async models in `src/devsandbox/db/models.py`
- Alembic migrations in `src/devsandbox/db/migrations/versions/`
- Repositories in `src/devsandbox/db/repositories/`
- Transaction helper: `devsandbox.db.session.unit_of_work`
- Backup/restore helpers: `devsandbox.db.backup`

`TaskRepo.transition` is the single write path for task status changes: it
performs a compare-and-swap (`WHERE id = :id AND status = ANY(:from)`) in a single
transaction, bumps the optimistic-lock `version`, and writes the audit event.

## Migrations

```bash
make migrate                       # alembic upgrade head
devsandbox db upgrade [REVISION]   # default: head
devsandbox db downgrade [REVISION] # default: -1 (one step back)
```

Migrations are packaged with the installed module, not tied to a repository
checkout, so the CLI works from a wheel as well. `devsandbox serve` applies them
at startup by default (`migrations.auto_upgrade`), using a PostgreSQL advisory
lock so overlapping container/systemd restarts cannot race the schema. The
systemd unit and container image both rely on this behavior; see
[deployment.md](deployment.md#55-container-and-systemd-packaging-startup-migrations).

`tests/integration/test_db_migrations.py` covers:

- `upgrade head → downgrade base → upgrade head` on a clean PostgreSQL schema;
- `0007 → 0006 → 0007` (the reversible task-pause column);
- `0008 → 0007 → 0008` (the reversible task presentation-order column);
- `0009 → 0008 → 0009` (the reversible plan approval note/conditions/acknowledgement columns);
- `0010 → 0009 → 0010` (the reversible CI failure table and project base branch);
- a downgrade against an empty schema is a harmless no-op;
- idempotent startup upgrades and advisory-lock timeout behavior.

## CI failure intake

`ci_failures` (migration `0010`, `CiFailureModel`, `CiFailureRepo`) is the
single unit of work for autonomous CI repair (plan 13). One row is created per
GitHub Actions run attempt and is claimed with a compare-and-swap on `status`
(`received → fetching → repairing → verifying → completed/failed/ignored`), so
multiple server processes cannot repair the same failure. `delivery_id` is
unique per provider to make webhook replay idempotent, and the optional
`claimed_at` drives stale-claim requeueing. `verification_sha` stores the SHA
the repair branch is expected to verify, and `repair_depth` records the single
bounded continuation (`0` for the first project, `1` for the follow-up).
`projects.base_branch` is nullable: only CI repair projects set it, so a later
integration opens its PR against the failed run's base branch instead of
changing `projects.main_branch`.

## Backup and restore

Backups use `pg_dump --format=custom`; restore uses `pg_restore` and streams
its SQL through `psql`. Install the PostgreSQL client tools on the host that
runs the command. The client major version **must equal or exceed** the server
major version (`pg_dump` refuses a newer server). The orchestrator image pins
the PGDG client major with the `POSTGRES_CLIENT_MAJOR` build arg (default
`17`); override it when the database is newer:

```bash
# Host install example (Debian/Ubuntu): match the server, or go newer.
sudo apt-get install postgresql-client-17
pg_dump --version
```

```bash
# Production image for a PostgreSQL 18 server:
docker build \
  --build-arg POSTGRES_CLIENT_MAJOR=18 \
  -t devsandbox/orchestrator:local \
  -f docker/orchestrator/Dockerfile .
```

```bash
# Stop devsandbox serve first; restore is an offline operation.
# The destination directory must be on a writable filesystem. On macOS the
# system volume is read-only, so a path like /backups cannot be created; use
# a location such as "$HOME/backups" (or a mounted volume).
BACKUP_DIR="${BACKUP_DIR:-$HOME/backups}"
mkdir -p "$BACKUP_DIR"
devsandbox db backup --out "$BACKUP_DIR/devsandbox-$(date +%F).dump"

# Verify the dump + sidecar before a restore (no database connection needed).
devsandbox db verify --from "$BACKUP_DIR/devsandbox-2026-11-20.dump"

devsandbox db restore \
  --from "$BACKUP_DIR/devsandbox-2026-11-20.dump" \
  --yes
```

The backup directory must exist or be creatable by the operator. `db backup`
reports an error instead of a traceback when the destination is read-only or
otherwise unwritable (for example `/backups` on macOS).

`db verify` is a pre-flight check for runbooks: it checks that the file exists,
reads the sidecar, and compares the SHA-256 digest and byte size without running
`pg_restore`. It exits non-zero on a mismatch. If the dump has no sidecar it
reports the dump as readable but unverified; pass `--require-manifest` to make
a missing sidecar an error. `db restore --require-manifest` applies the same
rule to restore.

Streaming through `psql` lets the restore drop the `SET transaction_timeout`
header that `pg_restore` 17 and newer always emit. Older servers reject that
parameter, so a newer client can still restore into them. The statement only
disables a timeout (the default) and is removed before it reaches the server.

Each dump gets a `<dump>.json` sidecar containing the creation time, database
coordinates (no password), Alembic revision, SHA-256 digest, and byte size.
`restore` verifies the digest by default and refuses a mismatch unless
`--force` is passed. If a dump has no sidecar (for example one produced by
another host), it is restored without a checksum check. `--no-clean` keeps
existing objects instead of dropping them first; the default `--clean` is safer
for a full disaster recovery.

`devsandbox db backup` refuses to overwrite an existing file unless
`--overwrite` is passed. Both commands are offline operator commands: they read
`database_url` from the normal `DEVSANDBOX_*` settings and do not require the
HTTP API or its bearer token.

### Secret handling

The database password is never placed in a command line or the child process
environment. It is written to a temporary `PGPASSFILE` with mode `0600` in a
private temporary directory; host/port/user/database are passed as `PG*`
variables. Tool error output is redacted before it reaches the CLI or logs.
Use `--json` for machine-readable results.

## Scheduled backups and restore rehearsals

The backup commands remain offline operator tools. Two thin wrappers under
`deploy/backup/` turn them into a scheduled, verified workflow:

- `db-backup.sh` writes `devsandbox-<UTC timestamp>.dump`, immediately verifies
  it with `db verify --require-manifest`, optionally ships the dump **and** its
  `.json` sidecar off-host with `rsync`, then prunes local dumps older than
  `BACKUP_RETENTION_DAYS`.
- `db-restore-rehearsal.sh` verifies a dump and restores it into a scratch
  database. It refuses the production database and any scratch name that does
  not end with `_restore_test` (override with `REHEARSAL_DB_SUFFIX`).

### systemd timer (recommended)

```bash
sudo install -d -o devsandbox -g devsandbox -m 0750 /opt/devsandbox/bin
sudo install -o devsandbox -g devsandbox -m 0750 \
  deploy/backup/db-backup.sh /opt/devsandbox/bin/db-backup.sh
sudo install -o devsandbox -g devsandbox -m 0750 \
  deploy/backup/db-restore-rehearsal.sh /opt/devsandbox/bin/db-restore-rehearsal.sh
sudo install -d -o devsandbox -g devsandbox -m 0700 /var/backups/devsandbox

sudo install -m 0644 deploy/systemd/devsandbox-backup.service /etc/systemd/system/
sudo install -m 0644 deploy/systemd/devsandbox-backup.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now devsandbox-backup.timer

systemctl list-timers devsandbox-backup.timer
sudo systemctl start devsandbox-backup.service   # run one now
journalctl -u devsandbox-backup.service
```

The shipped timer runs daily at 02:30 local time with a randomized delay and
`Persistent=true`, so a missed run starts after the host comes back. Adjust
`OnCalendar` in the unit for your maintenance window. The service runs as the
`devsandbox` user with the normal `/etc/devsandbox/devsandbox.env`, so it uses
the same database settings as the orchestrator. Configure the wrapper in that
file:

```bash
# Backup wrapper settings; no DEVSANDBOX_ prefix on purpose.
BACKUP_DIR=/var/backups/devsandbox
BACKUP_RETENTION_DAYS=14
# Ship both files together; the trailing slash matters.
BACKUP_REMOTE=backup@backup-host:/srv/devsandbox/
```

`BACKUP_REMOTE` is optional. If you set it, install `rsync` and give the
service user the SSH key/known-hosts entry it needs. A remote copy failure
fails the unit (the verified local dump remains in place), so it is visible in
`systemctl status`/`journalctl` instead of silently shipping nothing.

`devsandbox-backup.service` uses `ProtectSystem=strict` and only allows writes
to `/var/backups/devsandbox`. If you change `BACKUP_DIR`, add a drop-in:

```ini
# /etc/systemd/system/devsandbox-backup.service.d/backup-dir.conf
[Service]
ReadWritePaths=/mnt/backups/devsandbox
```

### cron alternative

The timer is preferred because systemd handles locking, logging, and missed
runs. If you use cron, trigger the same unit (this keeps the environment and
permissions identical):

```cron
30 2 * * * root systemctl start devsandbox-backup.service
```

Or call the wrapper directly; wrap it in `flock` so two runs cannot overlap and
make sure the `devsandbox` user can read the environment file:

```cron
30 2 * * * devsandbox flock -n /var/lib/devsandbox/backup.lock \
  /opt/devsandbox/bin/db-backup.sh >>/var/log/devsandbox-backup.log 2>&1
```

The wrapper fails closed when it cannot find `DEVSANDBOX_DATABASE_URL`, so a
cron job cannot silently back up the CLI's local-development default database.
Point `BACKUP_ENV_FILE` at an env file the backup user can read, or trigger the
systemd unit instead.

### Ship the sidecar off-host

Copy the `.dump` and the `.dump.json` sidecar together. The sidecar is the
manifest: creation time, non-secret database coordinates, Alembic revision,
SHA-256 digest, and byte size. A dump without its sidecar cannot be checked by
`db verify --require-manifest` or `db restore --require-manifest`.

After any manual copy, verify on the destination host:

```bash
devsandbox db verify \
  --from /backups/devsandbox-YYYYMMDDTHHMMSSZ.dump \
  --require-manifest
```

Local retention is not a backup policy by itself. Keep several off-host
generations (versioned/immutable storage is preferable), and apply retention
there too; `BACKUP_RETENTION_DAYS` only prunes the local directory.

### Rehearse restores

An untested backup is not a backup. Periodically restore a real dump into a
scratch database:

```bash
# One-time: create the scratch database, e.g. with createdb.
createdb -h localhost -U devsandbox devsandbox_restore_test

devsandbox db verify --from /backups/devsandbox-YYYYMMDDTHHMMSSZ.dump --require-manifest

DEVSANDBOX_DATABASE_URL=postgresql+asyncpg://devsandbox:...@localhost:5432/devsandbox \
  deploy/backup/db-restore-rehearsal.sh \
  --from /backups/devsandbox-YYYYMMDDTHHMMSSZ.dump \
  --scratch-url postgresql+asyncpg://devsandbox:...@localhost:5432/devsandbox_restore_test
```

The role that creates the scratch database needs `CREATEDB`, or an administrator
can create it once and leave it in place; the normal application role usually
cannot. The restore itself only needs connect/create privileges inside that
scratch database.

The rehearsal script refuses to run when the scratch database name matches
`DEVSANDBOX_DATABASE_URL` or does not end with `_restore_test`. It still uses
the normal `db restore --clean` path inside that database, so do not point it
at anything you need to keep.

A rehearsal can run while `devsandbox serve` is up because it targets a
separate database. A **production** restore is different: stop the service
first, then run:

```bash
sudo systemctl stop devsandbox
devsandbox db restore --from /backups/devsandbox-YYYYMMDDTHHMMSSZ.dump \
  --require-manifest --yes
sudo systemctl start devsandbox
```

### Legacy dumps without a sidecar

The strict policy is to require the sidecar everywhere: `db backup` always
writes one, and `db verify`/`db restore` accept `--require-manifest` to reject
anything without it. Without a sidecar, restore proceeds without a checksum
check, so treat such a file as untrusted input.

If you must accept a legacy dump:

1. Quarantine it; do not drop it into the scheduled backup directory.
2. Obtain its SHA-256 out-of-band (from the host that produced it) and compare
   it locally with `sha256sum`.
3. Inspect it with `pg_restore --list` before restoring.
4. Restore manually into a scratch database first; never wire a manifest-less
   dump into an automatic restore job.

A checksum mismatch is always an error. `db restore --force` skips the
comparison for a known-good dump whose sidecar was regenerated, not for
unverified files.

## Tests

- `tests/unit/test_db_backup.py` covers URL parsing, passfile isolation,
  overwrite refusal, unwritable destinations, checksum verification, and
  password scrubbing without a database.
- `tests/unit/test_backup_assets.py` checks the systemd timer/service, wrapper
  scripts, env example, and runbook documentation stay wired together.
- `tests/integration/test_db_backup_restore.py` performs a real
  `pg_dump → drop schema → pg_restore` round trip (skipped when PostgreSQL
  client tools are unavailable).
- `tests/integration/test_db_migrations.py` covers upgrade, downgrade, and
  upgrade-again.
