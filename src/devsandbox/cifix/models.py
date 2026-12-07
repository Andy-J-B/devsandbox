"""Typed CI failure data for autonomous repair (plan 13).

These models are the wire and persistence shape for GitHub Actions failures.
They deliberately contain no credentials: the provider adds the token to HTTP
requests only, and diagnostics are redacted before they reach a model.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class CIFailureStatus(StrEnum):
    """Lifecycle of one ``ci_failures`` row."""

    RECEIVED = "received"
    FETCHING = "fetching"
    READY = "ready"
    REPAIRING = "repairing"
    AWAITING_APPROVAL = "awaiting_approval"
    COMPLETED = "completed"
    FAILED = "failed"
    IGNORED = "ignored"
    CANCELLED = "cancelled"
    FAILED_REMOTE_CI = "failed_remote_ci"


class CIVerificationStatus(StrEnum):
    """Remote CI verification state for a repair branch."""

    PENDING = "pending"
    RUNNING = "running"
    PASSED = "passed"
    FAILED = "failed"
    TIMED_OUT = "timed_out"


class CIFailureClass(StrEnum):
    """Coarse classification used to seed the repair brief."""

    TEST = "test"
    LINT = "lint"
    BUILD = "build"
    DEPENDENCY = "dependency"
    PERMISSION = "permission"
    TIMEOUT = "timeout"
    RESOURCE = "resource"
    UNKNOWN = "unknown"


class CIStep(BaseModel):
    """One step inside a failed job."""

    model_config = ConfigDict(extra="forbid")

    name: str
    number: int | None = None
    status: str | None = None
    conclusion: str | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None


class CIJob(BaseModel):
    """One failed GitHub Actions job and the evidence collected for it."""

    model_config = ConfigDict(extra="forbid")

    id: int | None = None
    name: str
    conclusion: str | None = None
    html_url: str | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None
    steps: list[CIStep] = Field(default_factory=list)
    log_excerpt: str = ""
    commands: list[str] = Field(default_factory=list)
    exit_codes: list[int] = Field(default_factory=list)
    log_bytes: int = 0
    truncated: bool = False


class CIDiagnostics(BaseModel):
    """Redacted, bounded evidence for one CI failure."""

    model_config = ConfigDict(extra="forbid")

    failure_id: str
    repository: str
    run_url: str
    workflow_name: str
    workflow_path: str | None = None
    event: str
    conclusion: str
    head_branch: str
    head_sha: str
    base_branch: str
    commit_message: str | None = None
    changed_files: list[str] = Field(default_factory=list)
    jobs: list[CIJob] = Field(default_factory=list)
    error_excerpt: str = ""
    failing_commands: list[str] = Field(default_factory=list)
    fingerprint: str
    failure_class: CIFailureClass = CIFailureClass.UNKNOWN


class CIFailure(BaseModel):
    """Normalized event metadata for a workflow run.

    ``head_repository`` is kept separate from ``repository`` so the intake
    policy can reject fork runs before any project is created.
    """

    model_config = ConfigDict(extra="forbid")

    provider: Literal["github"] = "github"
    repository: str
    repo_url: str
    head_repository: str | None = None
    run_id: int
    run_attempt: int = 1
    workflow_name: str
    workflow_path: str | None = None
    event: str
    conclusion: str
    head_branch: str
    head_sha: str
    base_branch: str
    default_branch: str
    pr_number: int | None = None
    run_url: str
    delivery_id: str | None = None


class RepairDecision(BaseModel):
    """Policy outcome for one failure before persistence."""

    model_config = ConfigDict(extra="forbid")

    action: Literal["repair", "dry_run", "supervised", "ignore"]
    reason: str | None = None


__all__ = [
    "CIDiagnostics",
    "CIFailure",
    "CIFailureClass",
    "CIFailureStatus",
    "CIJob",
    "CIStep",
    "CIVerificationStatus",
    "RepairDecision",
]
