"""Build a normal DevSandbox project spec from a CI failure (plan 13)."""

from __future__ import annotations

from collections.abc import Iterable

from ..common.redaction import redact
from ..common.types import CheckSpec, ProjectMode, RepoSource
from ..config.settings import DevSandboxSettings
from ..spec.models import ConstraintsSpec, LimitsSpec, ProjectSpec, ValidationSpec
from .models import CIDiagnostics, CIFailure

_RESTRICTED_PATHS = (".github/workflows/**", ".devsandbox/**")
_MAX_REQUIREMENTS = 20
_MAX_COMMANDS = 5


def build_repair_spec(
    failure: CIFailure,
    diagnostics: CIDiagnostics,
    *,
    mode: ProjectMode,
    settings: DevSandboxSettings,
) -> ProjectSpec:
    """Return the normal project spec used for one CI repair.

    The spec pins the exact failing commit.  The project's ``main_branch`` and
    ``base_branch`` are supplied separately to ``ProjectService`` so the engine
    never treats a SHA as a branch name.
    """
    timeout = min(900, settings.planner.default_task_timeout_seconds)
    checks = command_checks(
        diagnostics.failing_commands,
        timeout_seconds=timeout,
        max_commands=_MAX_COMMANDS,
    )
    if not checks:
        checks = [
            CheckSpec(
                name="repo-sanity",
                run="git diff --check",
                required=True,
                timeout_seconds=min(300, timeout),
            )
        ]

    return ProjectSpec(
        name=_project_name(failure),
        description=_description(failure, diagnostics),
        mode=mode,
        repo=RepoSource(url=failure.repo_url, ref=failure.head_sha),
        goals=[
            f"Fix the failing workflow {failure.workflow_name!r} without weakening "
            "tests, lint, type checks, or CI configuration."
        ],
        requirements=_requirements(failure, diagnostics),
        constraints=ConstraintsSpec(
            restricted_paths=list(_RESTRICTED_PATHS),
        ),
        validation=ValidationSpec(commands=checks),
        limits=LimitsSpec(
            max_retries=min(1, settings.retries.default_max_retries),
            task_timeout_seconds=settings.planner.default_task_timeout_seconds,
            max_concurrency=1,
        ),
    )


def command_checks(
    commands: Iterable[str],
    *,
    timeout_seconds: int,
    max_commands: int = _MAX_COMMANDS,
) -> list[CheckSpec]:
    """Turn bounded log command lines into required validation checks."""
    checks: list[CheckSpec] = []
    seen: set[str] = set()
    for command in commands:
        cleaned = _clean_command(command)
        if not cleaned:
            continue
        cleaned = _clean_command(_redact(cleaned))
        if not cleaned or cleaned in seen:
            continue
        seen.add(cleaned)
        checks.append(
            CheckSpec(
                name=f"ci-failure-{len(checks) + 1}",
                run=cleaned,
                required=True,
                timeout_seconds=min(timeout_seconds, 900),
            )
        )
        if len(checks) >= max_commands:
            break
    return checks


def _project_name(failure: CIFailure) -> str:
    name = f"ci-fix: {failure.repository} / {failure.workflow_name} @ {failure.head_sha[:8]}"
    return name[:200]


def _description(failure: CIFailure, diagnostics: CIDiagnostics) -> str:
    jobs = ", ".join(job.name for job in diagnostics.jobs[:5]) or "unknown job"
    return _redact(
        f"Autonomous repair of GitHub Actions run {failure.run_id} "
        f"({failure.workflow_name}) on {failure.repository} at {failure.head_sha}. "
        f"Failed jobs: {jobs}. Run: {diagnostics.run_url}"
    )[:2000]


def _requirements(failure: CIFailure, diagnostics: CIDiagnostics) -> list[str]:
    items: list[str] = [f"Investigate and fix the failure from {diagnostics.run_url}"]
    for job in diagnostics.jobs[:5]:
        failed_steps = [
            step.name
            for step in job.steps
            if step.conclusion and step.conclusion not in {"success", "skipped", "neutral"}
        ]
        suffix = f" (steps: {', '.join(failed_steps)})" if failed_steps else ""
        items.append(f"Make the failed CI job pass: {job.name}{suffix}")
    for command in diagnostics.failing_commands[:_MAX_COMMANDS]:
        cleaned = _clean_command(command)
        if cleaned:
            items.append(f"Previously failing command must pass: {cleaned}")
    items.append("Do not edit .github/workflows/** or weaken test/CI checks.")
    return [_redact(item) for item in items[:_MAX_REQUIREMENTS]]


def _clean_command(command: str) -> str:
    command = command.strip()
    if not command or len(command) > 500:
        return ""
    if any(character in command for character in ("\x00", "\r", "\n")):
        return ""
    return command


def _redact(text: str) -> str:
    redacted = redact(text)
    return redacted if isinstance(redacted, str) else str(redacted)


__all__ = ["build_repair_spec", "command_checks"]
