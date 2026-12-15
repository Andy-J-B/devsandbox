"""Guardrails for the fixture-repo helper."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
import tests.context_helpers as context_helpers
from tests.context_helpers import build_fixture_repo

ROOT = Path(__file__).resolve().parents[2]


def test_fixture_copy_skips_generated_build_caches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repos = tmp_path / "repos"
    fixture = repos / "demo"
    (fixture / "src").mkdir(parents=True)
    (fixture / "src" / "app.py").write_text("print('ok')\n", encoding="utf-8")
    for generated in (
        ".gradle/9.8.1",
        "build/classes",
        "target/classes",
        "__pycache__",
        ".ruff_cache",
    ):
        directory = fixture / generated
        directory.mkdir(parents=True)
        (directory / "cache.bin").write_bytes(b"cache")

    monkeypatch.setattr(context_helpers, "FIXTURE_REPOS", repos)
    built = build_fixture_repo(tmp_path / "work", "demo")

    assert (built.source / "src" / "app.py").is_file()
    for generated in (".gradle", "build", "target", "__pycache__", ".ruff_cache"):
        assert not (built.source / generated).exists(), generated

    tracked = subprocess.run(
        ["git", "ls-files"],
        cwd=built.source,
        text=True,
        capture_output=True,
        check=True,
    ).stdout.splitlines()
    assert tracked == ["src/app.py"]


def test_gradle_caches_are_gitignored() -> None:
    gitignore = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()

    assert ".gradle/" in gitignore
