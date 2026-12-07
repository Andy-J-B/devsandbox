"""Unit tests for CI repair bootstrap wiring."""

from __future__ import annotations

from typing import Any, cast

from sqlalchemy.ext.asyncio import async_sessionmaker

from devsandbox.api.bootstrap import _build_ci_fix
from devsandbox.config.policy import SecurityPolicy
from devsandbox.config.settings import CIFixSettings, DevSandboxSettings
from devsandbox.orchestrator.project_service import ProjectService


def _settings(**overrides: Any) -> DevSandboxSettings:
    base = DevSandboxSettings()
    ci_fix = CIFixSettings(
        enabled=True,
        allowed_repositories=["acme/widgets"],
        token_ref="CI_FIX_TOKEN",
        webhook_secret_ref="CI_FIX_WEBHOOK_SECRET",
        **overrides,
    )
    return base.model_copy(update={"ci_fix": ci_fix})


def test_ci_fix_bootstrap_is_disabled_by_default(tmp_path) -> None:
    settings = DevSandboxSettings()
    service, worker, secret = _build_ci_fix(
        settings,
        cast(Any, object()),
        cast(ProjectService, object()),
        SecurityPolicy(settings),
        tmp_path,
        cast(Any, object()),
        cast(Any, object()),
    )

    assert service is None
    assert worker is None
    assert secret is None


def test_ci_fix_bootstrap_builds_a_host_side_client_and_worker(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("CI_FIX_TOKEN", "github-token-value")
    monkeypatch.setenv("CI_FIX_WEBHOOK_SECRET", "webhook-secret-value")
    settings = _settings(worker_interval_seconds=7)
    maker = cast(async_sessionmaker, object())

    service, worker, secret = _build_ci_fix(
        settings,
        maker,
        cast(ProjectService, object()),
        SecurityPolicy(settings),
        tmp_path,
        cast(Any, object()),
        cast(Any, object()),
    )

    assert service is not None
    assert worker is not None
    assert secret is not None
    assert secret.get_secret_value() == "webhook-secret-value"
    assert worker.service is service
    assert worker.interval_seconds == 7
