"""`devsandbox serve` accepts every supported API token source."""

from __future__ import annotations

import importlib
from pathlib import Path

import pytest
from tests.api_helpers import make_settings
from typer.testing import CliRunner

from devsandbox.cli.app import app
from devsandbox.config.settings import DevSandboxSettings

cli_app_module = importlib.import_module("devsandbox.cli.app")
api_server_module = importlib.import_module("devsandbox.api.server")

runner = CliRunner()


def _settings_with_token_file(tmp_path: Path, token_file: Path) -> DevSandboxSettings:
    settings = make_settings(str(tmp_path / "data"))
    return settings.model_copy(
        update={
            "api": settings.api.model_copy(update={"token": None, "token_file": str(token_file)})
        }
    )


def _patch_serve(monkeypatch: pytest.MonkeyPatch, settings: DevSandboxSettings) -> list[object]:
    calls: list[object] = []
    monkeypatch.setattr(cli_app_module, "get_settings", lambda: settings)
    monkeypatch.setattr(
        api_server_module,
        "run",
        lambda *args, **kwargs: calls.append((args, kwargs)),
    )
    return calls


def test_serve_accepts_a_token_file_without_a_primary_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    token_file = tmp_path / "api-tokens"
    token_file.write_text("rotation-token\n", encoding="utf-8")
    calls = _patch_serve(monkeypatch, _settings_with_token_file(tmp_path, token_file))

    result = runner.invoke(app, ["serve", "--no-engine"])

    assert result.exit_code == 0, result.output
    assert len(calls) == 1


def test_serve_rejects_an_empty_token_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    token_file = tmp_path / "api-tokens"
    token_file.write_text("\n\n", encoding="utf-8")
    calls = _patch_serve(monkeypatch, _settings_with_token_file(tmp_path, token_file))

    result = runner.invoke(app, ["serve"])

    assert result.exit_code == 2
    assert "api.token_file" in result.output
    assert not calls


def test_serve_rejects_a_missing_token_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    token_file = tmp_path / "missing-tokens"
    calls = _patch_serve(monkeypatch, _settings_with_token_file(tmp_path, token_file))

    result = runner.invoke(app, ["serve"])

    assert result.exit_code == 2
    assert "cannot read api token file" in result.output.lower()
    assert not calls
