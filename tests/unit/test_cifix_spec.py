"""Unit tests for CI repair spec construction."""

from __future__ import annotations

from devsandbox.cifix.models import CIDiagnostics, CIFailure, CIJob, CIStep
from devsandbox.cifix.spec import build_repair_spec, command_checks
from devsandbox.common.types import ProjectMode
from devsandbox.config.settings import DevSandboxSettings

SHA = "a" * 40


def _failure(**overrides: object) -> CIFailure:
    values: dict[str, object] = {
        "repository": "acme/widgets",
        "repo_url": "https://github.com/acme/widgets.git",
        "head_repository": "acme/widgets",
        "run_id": 12345,
        "run_attempt": 1,
        "workflow_name": "CI",
        "workflow_path": ".github/workflows/ci.yml",
        "event": "push",
        "conclusion": "failure",
        "head_branch": "main",
        "head_sha": SHA,
        "base_branch": "main",
        "default_branch": "main",
        "run_url": "https://github.com/acme/widgets/actions/runs/12345",
    }
    values.update(overrides)
    return CIFailure(**values)  # type: ignore[arg-type]


def _diagnostics(**overrides: object) -> CIDiagnostics:
    values: dict[str, object] = {
        "failure_id": "fail-1",
        "repository": "acme/widgets",
        "run_url": "https://github.com/acme/widgets/actions/runs/12345",
        "workflow_name": "CI",
        "workflow_path": ".github/workflows/ci.yml",
        "event": "push",
        "conclusion": "failure",
        "head_branch": "main",
        "head_sha": SHA,
        "base_branch": "main",
        "jobs": [
            CIJob(
                id=7,
                name="test (3.12)",
                conclusion="failure",
                steps=[
                    CIStep(name="Run tests", conclusion="failure"),
                    CIStep(name="Checkout", conclusion="success"),
                ],
            )
        ],
        "error_excerpt": "FAILED tests/test_app.py::test_health - AssertionError",
        "failing_commands": ["pytest -q"],
        "fingerprint": "f" * 64,
    }
    values.update(overrides)
    return CIDiagnostics(**values)  # type: ignore[arg-type]


def test_build_repair_spec_pins_exact_commit_and_base_branch_separately() -> None:
    spec = build_repair_spec(
        _failure(),
        _diagnostics(),
        mode=ProjectMode.AUTONOMOUS,
        settings=DevSandboxSettings(),
    )

    assert spec.mode is ProjectMode.AUTONOMOUS
    assert spec.repo.url == "https://github.com/acme/widgets.git"
    assert spec.repo.ref == SHA
    assert spec.name.startswith("ci-fix: acme/widgets / CI @ aaaaaaaa")
    assert any("test (3.12)" in requirement for requirement in spec.requirements)
    assert any("pytest -q" in requirement for requirement in spec.requirements)
    assert ".github/workflows/**" in spec.constraints.restricted_paths
    assert ".devsandbox/**" in spec.constraints.restricted_paths
    assert spec.limits.max_concurrency == 1
    assert spec.limits.max_retries <= 1
    assert [check.run for check in spec.validation.commands] == ["pytest -q"]
    assert all(check.required for check in spec.validation.commands)


def test_build_repair_spec_adds_sanity_check_when_no_command_was_extracted() -> None:
    spec = build_repair_spec(
        _failure(),
        _diagnostics(failing_commands=[]),
        mode=ProjectMode.SUPERVISED,
        settings=DevSandboxSettings(),
    )

    assert [check.run for check in spec.validation.commands] == ["git diff --check"]
    assert spec.validation.commands[0].required is True


def test_command_checks_redacts_and_deduplicates() -> None:
    checks = command_checks(
        [
            "pytest -q",
            "pytest -q",
            "curl -H 'Authorization: Bearer abcdefghijklmnop'",
            "",
        ],
        timeout_seconds=120,
    )

    assert len(checks) == 2
    assert checks[0].name == "ci-failure-1"
    assert checks[0].run == "pytest -q"
    assert checks[0].required is True
    assert "abcdefghijklmnop" not in str(checks[1].run)


def test_command_checks_skips_multiline_and_overlong_commands() -> None:
    checks = command_checks(
        ["echo ok\necho bad", "x" * 501, "echo safe"],
        timeout_seconds=120,
    )

    assert [check.run for check in checks] == ["echo safe"]
