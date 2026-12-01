"""Guardrails for the scheduled backup and restore-rehearsal assets."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BACKUP_SCRIPT = ROOT / "deploy" / "backup" / "db-backup.sh"
REHEARSAL_SCRIPT = ROOT / "deploy" / "backup" / "db-restore-rehearsal.sh"
BACKUP_SERVICE = ROOT / "deploy" / "systemd" / "devsandbox-backup.service"
BACKUP_TIMER = ROOT / "deploy" / "systemd" / "devsandbox-backup.timer"
ENV_EXAMPLE = ROOT / "deploy" / "systemd" / "devsandbox.env.example"
DB_DOC = ROOT / "docs" / "db.md"
DEPLOYMENT_DOC = ROOT / "docs" / "deployment.md"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _normalized(path: Path) -> str:
    return " ".join(_read(path).split())


def test_backup_assets_exist_and_scripts_are_executable() -> None:
    for path in (BACKUP_SCRIPT, REHEARSAL_SCRIPT):
        assert path.is_file(), path
        assert os.access(path, os.X_OK), path

    for path in (BACKUP_SERVICE, BACKUP_TIMER):
        assert path.is_file(), path


def test_scripts_pass_bash_syntax_check() -> None:
    for path in (BACKUP_SCRIPT, REHEARSAL_SCRIPT):
        result = subprocess.run(
            ["bash", "-n", str(path)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, (path, result.stderr)


def test_backup_script_verifies_and_ships_both_files() -> None:
    text = _read(BACKUP_SCRIPT)

    assert "set -euo pipefail" in text
    assert 'db backup --out "$dump"' in text
    assert 'db verify --from "$dump" --require-manifest' in text
    assert 'rsync -a -- "$dump" "$sidecar" "$BACKUP_REMOTE"' in text
    assert "-mtime" in text
    assert "BACKUP_RETENTION_DAYS" in text
    # Wrapper settings must not look like DevSandbox settings: unknown
    # DEVSANDBOX_* variables are rejected by the settings model.
    assert "DEVSANDBOX_BACKUP_" not in text


def test_backup_service_runs_the_wrapper_as_the_service_user() -> None:
    text = _read(BACKUP_SERVICE)

    assert "Type=oneshot" in text
    assert "User=devsandbox" in text
    assert "EnvironmentFile=/etc/devsandbox/devsandbox.env" in text
    assert "ExecStart=/opt/devsandbox/bin/db-backup.sh" in text
    assert "ProtectSystem=strict" in text
    assert "ReadWritePaths=/var/backups/devsandbox" in text
    assert "NoNewPrivileges=yes" in text
    assert "CapabilityBoundingSet=" in text


def test_backup_script_fails_closed_without_an_explicit_database(
    tmp_path: Path,
) -> None:
    result = subprocess.run(
        [str(BACKUP_SCRIPT)],
        capture_output=True,
        text=True,
        check=False,
        env={
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "BACKUP_CLI": sys.executable,
            "BACKUP_ENV_FILE": str(tmp_path / "missing.env"),
            "BACKUP_DIR": str(tmp_path / "backups"),
        },
    )

    assert result.returncode == 1
    assert "DEVSANDBOX_DATABASE_URL is not set" in result.stderr
    assert not (tmp_path / "backups").exists()


def test_backup_timer_is_daily_and_catches_up() -> None:
    text = _read(BACKUP_TIMER)

    assert re.search(r"^OnCalendar=\*-\*-\* \d{2}:\d{2}:00$", text, re.MULTILINE)
    assert "Persistent=true" in text
    assert "Unit=devsandbox-backup.service" in text
    assert "WantedBy=timers.target" in text


def test_env_example_documents_wrapper_settings_without_secrets() -> None:
    text = _read(ENV_EXAMPLE)

    assert "# BACKUP_DIR=/var/backups/devsandbox" in text
    assert "# BACKUP_RETENTION_DAYS=14" in text
    assert "# BACKUP_REMOTE=" in text
    assert "DEVSANDBOX_BACKUP_" not in text
    assert "sk-" not in text


def test_local_backup_directory_is_gitignored() -> None:
    gitignore = _read(ROOT / ".gitignore")

    assert "/backups/" in gitignore


def test_rehearsal_requires_a_manifest_and_a_scratch_database(
    tmp_path: Path,
) -> None:
    text = _read(REHEARSAL_SCRIPT)

    assert 'db verify --from "$dump" --require-manifest' in text
    assert 'db restore --from "$dump" --require-manifest --yes' in text
    assert "_restore_test" in text
    assert "is the production database" in text

    dump = tmp_path / "devsandbox-20261130T010203Z.dump"
    dump.write_bytes(b"custom dump")
    result = subprocess.run(
        [
            str(REHEARSAL_SCRIPT),
            "--from",
            str(dump),
            "--scratch-url",
            "postgresql+asyncpg://u:p@localhost:5432/devsandbox",
        ],
        capture_output=True,
        text=True,
        check=False,
        env={
            **os.environ,
            "BACKUP_CLI": sys.executable,
            "DEVSANDBOX_DATABASE_URL": "postgresql+asyncpg://u:p@localhost:5432/devsandbox",
        },
    )

    assert result.returncode == 2
    assert "production database" in result.stderr


def test_rehearsal_missing_arguments_fail_closed() -> None:
    result = subprocess.run(
        [str(REHEARSAL_SCRIPT)],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 2
    assert "missing required --from" in result.stderr


def test_docs_describe_the_scheduled_backup_workflow() -> None:
    db_doc = _normalized(DB_DOC)

    assert "Scheduled backups and restore rehearsals" in db_doc
    assert "deploy/systemd/devsandbox-backup.timer" in db_doc
    assert "db verify --from" in db_doc
    assert "--require-manifest" in db_doc
    assert "cron" in db_doc
    assert "BACKUP_REMOTE" in db_doc
    assert "Ship the sidecar off-host" in db_doc
    assert "An untested backup is not a backup" in db_doc
    assert "Legacy dumps without a sidecar" in db_doc

    deployment_doc = _normalized(DEPLOYMENT_DOC)
    assert "systemd timer or cron" in deployment_doc
    assert "restore rehearsal" in deployment_doc
