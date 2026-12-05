"""Manual/API intake helpers for GitHub Actions runs (plan 13).

The webhook payload and the REST API return different shapes for the same
workflow run.  These helpers normalize the REST shape without trusting any
value for paths, refs, or prompts.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from ..common.redaction import get_redactor
from .models import CIFailure
from .normalize import parse_github_time

_REPOSITORY_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_SHA_RE = re.compile(r"^[0-9a-f]{40}$")


class ManualIntakeError(ValueError):
    """Raised when a manual/API run payload cannot be normalized safely."""


def validate_repository(repository: str) -> str:
    """Return a normalized ``owner/name`` or raise."""
    value = repository.strip()
    if not _REPOSITORY_RE.match(value) or value.count("/") != 1:
        raise ManualIntakeError("repository must be owner/name")
    owner, name = value.split("/", 1)
    if owner in {".", ".."} or name in {".", ".."}:
        raise ManualIntakeError("repository must be owner/name")
    return value


def failure_from_api_run(
    repository: str, repository_payload: dict[str, Any], run: dict[str, Any]
) -> CIFailure:
    """Normalize one GitHub REST workflow-run object into ``CIFailure``."""
    repository = validate_repository(repository)
    run_id = _required_int(run.get("id"), "id")
    head_sha = _required_str(run.get("head_sha"), "head_sha").lower()
    if not _SHA_RE.match(head_sha):
        raise ManualIntakeError("head_sha must be a full 40-character SHA")
    head_branch = _optional_str(run.get("head_branch")) or ""
    default_branch = _optional_str(repository_payload.get("default_branch")) or ""
    event = _optional_str(run.get("event")) or ""
    conclusion = _optional_str(run.get("conclusion")) or ""
    workflow_name = (
        _optional_str(run.get("name"))
        or _optional_str(run.get("workflow_name"))
        or "unknown workflow"
    )
    workflow_path = _optional_str(run.get("path")) or _optional_str(run.get("workflow_path"))

    pr_number: int | None = None
    base_branch = default_branch
    pull_requests = run.get("pull_requests")
    if isinstance(pull_requests, list) and pull_requests:
        first = pull_requests[0]
        if isinstance(first, dict):
            pr_number = _optional_int(first.get("number"))
            base = first.get("base")
            if isinstance(base, dict):
                base_ref = _optional_str(base.get("ref"))
                if base_ref:
                    base_branch = base_ref

    head_repository = run.get("head_repository")
    head_full_name = None
    if isinstance(head_repository, dict):
        head_full_name = _optional_str(head_repository.get("full_name"))

    repo_url = (
        _optional_str(repository_payload.get("clone_url")) or f"https://github.com/{repository}.git"
    )
    run_url = (
        _optional_str(run.get("html_url"))
        or f"https://github.com/{repository}/actions/runs/{run_id}"
    )
    return CIFailure(
        repository=repository,
        repo_url=repo_url,
        head_repository=head_full_name,
        run_id=run_id,
        run_attempt=_optional_int(run.get("run_attempt")) or 1,
        workflow_name=get_redactor().redact_text(workflow_name)[:255],
        workflow_path=workflow_path[:1024] if workflow_path else None,
        event=event[:32],
        conclusion=conclusion[:32],
        head_branch=head_branch[:255],
        head_sha=head_sha,
        base_branch=(base_branch or default_branch)[:255],
        default_branch=default_branch[:255],
        pr_number=pr_number,
        run_url=run_url[:1024],
    )


def run_created_at(run: dict[str, Any]) -> datetime | None:
    """Return the parsed ``created_at`` instant, if present."""
    return parse_github_time(_optional_str(run.get("created_at")))


def _required_int(value: object, field: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise ManualIntakeError(f"{field} must be an integer")
    return value


def _required_str(value: object, field: str) -> str:
    text = _optional_str(value)
    if not text:
        raise ManualIntakeError(f"{field} must be a non-empty string")
    return text


def _optional_str(value: object) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _optional_int(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


__all__ = [
    "ManualIntakeError",
    "failure_from_api_run",
    "run_created_at",
    "validate_repository",
]
