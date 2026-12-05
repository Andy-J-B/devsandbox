"""GitHub ``workflow_run`` webhook parsing and intake policy (plan 13).

Parsing is pure: the API route verifies the HMAC over the raw body, then this
module validates the event shape and applies the operator's allowlists before
anything is persisted.
"""

from __future__ import annotations

import hashlib
import hmac
import re
from typing import Any

from ..config.settings import CIFixSettings
from .models import CIFailure, RepairDecision
from .normalize import is_failure_conclusion

_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
SUPPORTED_EVENTS = frozenset({"push", "pull_request", "workflow_dispatch"})
SUPPORTED_ACTIONS = frozenset({"completed"})


class WebhookPayloadError(ValueError):
    """Raised when a webhook body does not match the expected GitHub shape."""


def verify_signature(secret: str, body: bytes, signature: str | None) -> bool:
    """Verify ``X-Hub-Signature-256`` with a constant-time comparison."""
    if not secret or not signature or not signature.startswith("sha256="):
        return False
    expected = "sha256=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)


def webhook_action(payload: dict[str, Any]) -> str:
    """Return the top-level webhook action, or an empty string."""
    action = payload.get("action")
    return action.strip() if isinstance(action, str) else ""


def parse_workflow_run(payload: dict[str, Any], *, delivery_id: str | None = None) -> CIFailure:
    """Normalize a ``workflow_run`` payload without applying policy filters."""
    run = _mapping(payload.get("workflow_run"), "workflow_run")
    repository = _mapping(payload.get("repository"), "repository")

    full_name = _required_str(repository, "full_name")
    if full_name.count("/") != 1:
        raise WebhookPayloadError("repository.full_name must be owner/name")
    default_branch = _required_str(repository, "default_branch")

    run_id = _required_int(run, "id")
    run_attempt = _optional_int(run.get("run_attempt")) or 1
    workflow_name = _required_str(run, "name")
    workflow_path = _optional_str(run.get("path"))
    event = _required_str(run, "event")
    conclusion = _optional_str(run.get("conclusion")) or ""
    head_branch = _required_str(run, "head_branch")
    head_sha = _required_str(run, "head_sha").lower()
    if not _SHA_RE.match(head_sha):
        raise WebhookPayloadError("workflow_run.head_sha must be a full 40-character SHA")

    head_repository = run.get("head_repository")
    head_full_name = None
    if isinstance(head_repository, dict):
        head_full_name = _optional_str(head_repository.get("full_name"))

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

    repo_url = _optional_str(repository.get("clone_url")) or f"https://github.com/{full_name}.git"
    run_url = (
        _optional_str(run.get("html_url"))
        or f"https://github.com/{full_name}/actions/runs/{run_id}"
    )

    return CIFailure(
        repository=full_name,
        repo_url=repo_url,
        head_repository=head_full_name,
        run_id=run_id,
        run_attempt=run_attempt,
        workflow_name=workflow_name,
        workflow_path=workflow_path,
        event=event,
        conclusion=conclusion,
        head_branch=head_branch,
        head_sha=head_sha,
        base_branch=base_branch,
        default_branch=default_branch,
        pr_number=pr_number,
        run_url=run_url,
        delivery_id=delivery_id,
    )


def intake_decision(failure: CIFailure, settings: CIFixSettings) -> RepairDecision:
    """Apply operator policy to a parsed event.

    Database-dependent checks (delivery replay, run dedupe, rate limits) live in
    the service.  This function only answers whether the event is in scope.
    """
    if not settings.enabled:
        return RepairDecision(action="ignore", reason="intake_disabled")
    if not is_failure_conclusion(failure.conclusion):
        return RepairDecision(
            action="ignore", reason=f"conclusion_not_failure:{failure.conclusion or 'none'}"
        )
    if failure.event not in SUPPORTED_EVENTS:
        return RepairDecision(action="ignore", reason=f"event_not_supported:{failure.event}")
    if not _repository_allowed(failure.repository, settings.allowed_repositories):
        return RepairDecision(action="ignore", reason="repository_not_allowed")
    if (
        failure.head_repository is not None
        and failure.head_repository.casefold() != failure.repository.casefold()
    ):
        return RepairDecision(action="ignore", reason="fork_run")
    for prefix in settings.ignore_branch_prefixes:
        if failure.head_branch.startswith(prefix):
            return RepairDecision(action="ignore", reason="repair_branch")
    if settings.default_branch_only and failure.head_branch != failure.default_branch:
        return RepairDecision(action="ignore", reason="non_default_branch")
    if _workflow_allowed(failure.workflow_name, settings.ignore_workflows):
        return RepairDecision(action="ignore", reason="workflow_ignored")
    if settings.allowed_workflows and not _workflow_allowed(
        failure.workflow_name, settings.allowed_workflows
    ):
        return RepairDecision(action="ignore", reason="workflow_not_allowed")
    if settings.dry_run:
        return RepairDecision(action="dry_run", reason="dry_run")
    if settings.mode == "supervised":
        return RepairDecision(action="supervised", reason="supervised_mode")
    return RepairDecision(action="repair")


def _mapping(value: object, field: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise WebhookPayloadError(f"{field} must be an object")
    return value


def _required_str(mapping: dict[str, Any], field: str) -> str:
    value = mapping.get(field)
    if not isinstance(value, str) or not value.strip():
        raise WebhookPayloadError(f"{field} must be a non-empty string")
    return value.strip()


def _optional_str(value: object) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _required_int(mapping: dict[str, Any], field: str) -> int:
    value = mapping.get(field)
    if not isinstance(value, int) or isinstance(value, bool):
        raise WebhookPayloadError(f"{field} must be an integer")
    return value


def _optional_int(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


def _repository_allowed(repository: str, allowed: list[str]) -> bool:
    target = repository.casefold()
    return any(entry.casefold() == target for entry in allowed)


def _workflow_allowed(workflow: str, entries: list[str]) -> bool:
    target = workflow.casefold()
    return any(entry.casefold() == target for entry in entries)


__all__ = [
    "SUPPORTED_ACTIONS",
    "SUPPORTED_EVENTS",
    "WebhookPayloadError",
    "intake_decision",
    "parse_workflow_run",
    "verify_signature",
    "webhook_action",
]
