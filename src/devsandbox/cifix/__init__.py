"""Autonomous CI-failure repair (plan 13).

The package is intentionally split so the webhook path only parses and stores
events, while the worker owns log fetches, project creation, and verification.
"""

from __future__ import annotations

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

__all__ = [
    "FAILURE_CONCLUSIONS",
    "CIDiagnostics",
    "CIFailure",
    "CIFailureClass",
    "CIFailureStatus",
    "CIJob",
    "CIStep",
    "CIVerificationStatus",
    "RepairDecision",
    "classify_failure",
    "compact_text",
    "error_signature",
    "extract_commands",
    "extract_error_excerpt",
    "extract_exit_codes",
    "fingerprint_failure",
    "is_failure_conclusion",
    "normalize_log",
    "normalize_text",
    "parse_github_time",
    "redact_and_cap",
    "strip_ansi",
    "truncate_text",
]
