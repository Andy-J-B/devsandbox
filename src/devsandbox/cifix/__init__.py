"""Autonomous CI-failure repair (plan 13).

The package is intentionally split so the webhook path only parses and stores
events, while the worker owns log fetches, project creation, and verification.
"""

from __future__ import annotations

from .github import GitHubActionsClient, GitHubActionsError
from .models import (
    CIDiagnostics,
    CIFailure,
    CIFailureClass,
    CIFailureStatus,
    CIJob,
    CIStep,
    CIVerificationStatus,
    RepairDecision,
)
from .normalize import (
    FAILURE_CONCLUSIONS,
    classify_failure,
    compact_text,
    error_signature,
    extract_commands,
    extract_error_excerpt,
    extract_exit_codes,
    fingerprint_failure,
    is_failure_conclusion,
    normalize_log,
    normalize_text,
    parse_github_time,
    redact_and_cap,
    strip_ansi,
    truncate_text,
)
from .planner import RepairPlanner
from .service import CIFixService, CIFixWorker, IntakeResult
from .spec import build_repair_spec, command_checks
from .webhook import (
    SUPPORTED_ACTIONS,
    SUPPORTED_EVENTS,
    WebhookPayloadError,
    intake_decision,
    parse_workflow_run,
    verify_signature,
    webhook_action,
)

__all__ = [
    "FAILURE_CONCLUSIONS",
    "SUPPORTED_ACTIONS",
    "SUPPORTED_EVENTS",
    "CIDiagnostics",
    "CIFailure",
    "CIFailureClass",
    "CIFailureStatus",
    "CIFixService",
    "CIFixWorker",
    "CIJob",
    "CIStep",
    "CIVerificationStatus",
    "GitHubActionsClient",
    "GitHubActionsError",
    "IntakeResult",
    "RepairDecision",
    "RepairPlanner",
    "WebhookPayloadError",
    "build_repair_spec",
    "classify_failure",
    "command_checks",
    "compact_text",
    "error_signature",
    "extract_commands",
    "extract_error_excerpt",
    "extract_exit_codes",
    "fingerprint_failure",
    "intake_decision",
    "is_failure_conclusion",
    "normalize_log",
    "normalize_text",
    "parse_github_time",
    "parse_workflow_run",
    "redact_and_cap",
    "strip_ansi",
    "truncate_text",
    "verify_signature",
    "webhook_action",
]
