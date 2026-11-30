"""Unit tests for PostgreSQL backup/restore helpers (no real database)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from devsandbox.common.errors import ConfigError, DatabaseBackupError
from devsandbox.db import backup as backup_module
from devsandbox.db.backup import (
    BackupManifest,
    backup_database,
    manifest_path_for,
    parse_postgres_url,
    restore_database,
    verify_backup,
)

URL = "postgresql+asyncpg://dbuser:topsecret@db.example:5433/devsandbox"


def test_parse_postgres_url_and_sanitized_url() -> None:
    target = parse_postgres_url(URL)

    assert target.host == "db.example"
    assert target.port == 5433
    assert target.username == "dbuser"
    assert target.database == "devsandbox"
    assert target.driver == "asyncpg"
    assert "topsecret" not in target.sanitized_url
    assert "db.example" in target.sanitized_url


def test_sanitize_database_url_hides_password() -> None:
    rendered = backup_module.sanitize_database_url(URL)

    assert "topsecret" not in rendered
    assert "db.example" in rendered
    assert rendered.startswith("postgresql+asyncpg://")
    assert backup_module.sanitize_database_url("not a url") == "<invalid database URL>"


def test_query_options_are_forwarded_as_libpq_environment() -> None:
    target = parse_postgres_url(URL + "?sslmode=require&connect_timeout=5")
    env = backup_module._postgres_env(target, None)

    assert env["PGSSLMODE"] == "require"
    assert env["PGCONNECT_TIMEOUT"] == "5"
    assert "topsecret" not in repr(env)


def test_parse_postgres_url_rejects_other_backends() -> None:
    with pytest.raises(ConfigError, match="PostgreSQL"):
        parse_postgres_url("sqlite+aiosqlite:///devsandbox.db")


async def test_backup_uses_private_passfile_and_keeps_password_out_of_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    observed: dict[str, object] = {}

    def _fake_run(args: list[str], *, env: dict[str, str], password: str | None = None) -> None:
        observed["args"] = list(args)
        observed["env"] = dict(env)
        passfile = Path(env["PGPASSFILE"])
        observed["passfile_exists"] = passfile.exists()
        observed["passfile_mode"] = passfile.stat().st_mode & 0o777
        observed["passfile_text"] = passfile.read_text(encoding="utf-8")
        destination = Path(args[args.index("--file") + 1])
        destination.write_bytes(b"custom dump")

    async def _revision(_url: str) -> str:
        return "0007"

    monkeypatch.setattr(backup_module, "_tool", lambda name: f"/fake/{name}")
    monkeypatch.setattr(backup_module, "_run_tool", _fake_run)
    monkeypatch.setattr(backup_module, "current_alembic_revision", _revision)

    result = await backup_database(
        URL,
        tmp_path / "backup.dump",
        clock=lambda: datetime(2026, 1, 1, tzinfo=UTC),
    )

    args = observed["args"]
    assert isinstance(args, list)
    assert "/fake/pg_dump" in args
    assert "topsecret" not in " ".join(args)
    env = observed["env"]
    assert isinstance(env, dict)
    assert "PGPASSWORD" not in env
    assert env["PGDATABASE"] == "devsandbox"
    assert observed["passfile_exists"] is True
    assert observed["passfile_mode"] == 0o600
    passfile_text = observed["passfile_text"]
    assert isinstance(passfile_text, str)
    assert "topsecret" in passfile_text
    # The temporary passfile is gone after the subprocess returns.
    assert not Path(str(env["PGPASSFILE"])).exists()

    assert Path(result.path) == tmp_path / "backup.dump"
    assert Path(result.path).read_bytes() == b"custom dump"
    assert result.manifest.alembic_revision == "0007"
    assert result.manifest.bytes == len(b"custom dump")
    assert result.manifest.sha256
    assert Path(result.manifest_path) == manifest_path_for(result.path)
    assert Path(result.manifest_path).is_file()


def test_backup_refuses_to_overwrite_without_flag(tmp_path: Path) -> None:
    destination = tmp_path / "backup.dump"
    destination.write_bytes(b"existing")

    with pytest.raises(ConfigError, match="already exists"):
        import asyncio

        asyncio.run(backup_database(URL, destination))


def test_backup_unwritable_destination_is_a_config_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _read_only(_self: Path, *_args: object, **_kwargs: object) -> None:
        raise OSError(30, "Read-only file system")

    monkeypatch.setattr(Path, "mkdir", _read_only)

    with pytest.raises(ConfigError, match=r"cannot create backup directory.*Read-only file system"):
        import asyncio

        asyncio.run(backup_database(URL, tmp_path / "backups" / "backup.dump"))


async def test_backup_manifest_write_failure_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _fake_run(args: list[str], *, env: dict[str, str], password: str | None = None) -> None:
        Path(args[args.index("--file") + 1]).write_bytes(b"custom dump")

    async def _revision(_url: str) -> str:
        return "0007"

    monkeypatch.setattr(backup_module, "_tool", lambda name: f"/fake/{name}")
    monkeypatch.setattr(backup_module, "_run_tool", _fake_run)
    monkeypatch.setattr(backup_module, "current_alembic_revision", _revision)
    monkeypatch.setattr(
        backup_module, "manifest_path_for", lambda _path: Path("/read-only/manifest.json")
    )

    with pytest.raises(DatabaseBackupError, match="cannot write backup manifest"):
        await backup_database(URL, tmp_path / "backup.dump")


def test_restore_missing_source_is_rejected(tmp_path: Path) -> None:
    import asyncio

    with pytest.raises(ConfigError, match="not found"):
        asyncio.run(restore_database(URL, tmp_path / "missing.dump"))


def test_restore_sql_drops_newer_client_transaction_timeout_header() -> None:
    lines = [
        "SET statement_timeout = 0;\n",
        "SET lock_timeout = 0;\n",
        "SET idle_in_transaction_session_timeout = 0;\n",
        "SET transaction_timeout = 0;\n",
        "SET client_encoding = 'UTF8';\n",
    ]

    assert list(backup_module._restore_sql(lines)) == [
        "SET statement_timeout = 0;\n",
        "SET lock_timeout = 0;\n",
        "SET idle_in_transaction_session_timeout = 0;\n",
        "SET client_encoding = 'UTF8';\n",
    ]


def test_restore_sql_keeps_copy_data_and_unrelated_statements() -> None:
    lines = [
        "COPY public.log (message) FROM stdin;\n",
        "SET idle_in_transaction_session_timeout = 0;\n",
        "SET transaction_timeout = 0;\n",
        "\\.\n",
        "SELECT 1;\n",
        "SET transaction_timeout = 0;\n",
    ]

    assert list(backup_module._restore_sql(lines)) == lines


async def test_restore_streams_through_psql(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dump = tmp_path / "backup.dump"
    dump.write_bytes(b"custom dump")
    observed: dict[str, object] = {}

    def _fake_restore(
        args: list[str],
        *,
        psql: str,
        env: dict[str, str],
        database: str,
        password: str | None = None,
    ) -> None:
        observed.update(args=list(args), psql=psql, database=database, password=password)

    monkeypatch.setattr(backup_module, "_tool", lambda name: f"/fake/{name}")
    monkeypatch.setattr(backup_module, "_run_restore", _fake_restore)

    result = await restore_database(URL, dump)

    assert result.database == "devsandbox"
    assert result.cleaned is True
    assert observed["psql"] == "/fake/psql"
    args = observed["args"]
    assert isinstance(args, list)
    assert args[0] == "/fake/pg_restore"
    assert "--file=-" in args
    assert args[-1] == str(dump)
    assert observed["database"] == "devsandbox"
    assert observed["password"] == "topsecret"


def test_restore_rejects_checksum_mismatch(tmp_path: Path) -> None:
    import asyncio

    dump = tmp_path / "backup.dump"
    dump.write_bytes(b"tampered")
    manifest = BackupManifest(
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
        database="devsandbox",
        host="db.example",
        port=5433,
        username="dbuser",
        sha256="0" * 64,
        bytes=dump.stat().st_size,
    )
    manifest_path_for(dump).write_text(manifest.model_dump_json(), encoding="utf-8")

    with pytest.raises(ConfigError, match="checksum"):
        asyncio.run(restore_database(URL, dump))


def test_run_tool_scrubs_password_from_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    def _failed(*args: object, **kwargs: object) -> SimpleNamespace:
        return SimpleNamespace(
            returncode=1,
            stdout="",
            stderr="connection failed for password topsecret",
        )

    monkeypatch.setattr(backup_module.subprocess, "run", _failed)

    with pytest.raises(DatabaseBackupError) as caught:
        backup_module._run_tool(
            ["/fake/pg_dump"],
            env={"PGPASSWORD": "topsecret"},
            password="topsecret",
        )

    assert "topsecret" not in str(caught.value)
    assert "[REDACTED]" in str(caught.value)


def test_missing_postgres_tool_is_a_config_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(backup_module.shutil, "which", lambda _name: None)

    with pytest.raises(ConfigError, match="not found on PATH"):
        backup_module._tool("pg_dump")


def _write_manifest(dump: Path, *, sha256: str | None = None, size: int | None = None) -> None:
    import hashlib

    digest = sha256 or hashlib.sha256(dump.read_bytes()).hexdigest()
    manifest = BackupManifest(
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
        database="devsandbox",
        host="db.example",
        port=5433,
        username="dbuser",
        sha256=digest,
        bytes=size if size is not None else dump.stat().st_size,
    )
    manifest_path_for(dump).write_text(manifest.model_dump_json(), encoding="utf-8")


async def test_verify_backup_checks_manifest_and_digest(tmp_path: Path) -> None:
    dump = tmp_path / "backup.dump"
    dump.write_bytes(b"custom dump")
    _write_manifest(dump)

    result = await verify_backup(dump)

    assert result.checksum_verified is True
    assert result.manifest is not None
    assert result.manifest.database == "devsandbox"
    assert result.bytes == len(b"custom dump")
    assert result.detail == "manifest and checksum verified"


async def test_verify_backup_without_manifest_is_unverified(tmp_path: Path) -> None:
    dump = tmp_path / "backup.dump"
    dump.write_bytes(b"custom dump")

    result = await verify_backup(dump)

    assert result.checksum_verified is False
    assert result.manifest is None
    assert "no manifest" in result.detail

    with pytest.raises(ConfigError, match="manifest not found"):
        await verify_backup(dump, require_manifest=True)


async def test_verify_backup_rejects_checksum_and_size_mismatch(tmp_path: Path) -> None:
    dump = tmp_path / "backup.dump"
    dump.write_bytes(b"custom dump")
    _write_manifest(dump, sha256="0" * 64)

    with pytest.raises(ConfigError, match="checksum"):
        await verify_backup(dump)

    _write_manifest(dump, size=1)
    with pytest.raises(ConfigError, match="size"):
        await verify_backup(dump)


async def test_restore_require_manifest_rejects_missing_sidecar(tmp_path: Path) -> None:
    dump = tmp_path / "backup.dump"
    dump.write_bytes(b"custom dump")

    with pytest.raises(ConfigError, match="manifest not found"):
        await restore_database(URL, dump, require_manifest=True)
