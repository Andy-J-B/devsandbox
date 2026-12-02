"""Typed error hierarchy for DevSandbox."""

from __future__ import annotations


class DevSandboxError(Exception):
    """Base class for all DevSandbox errors."""


class ConfigError(DevSandboxError):
    """Raised when configuration is invalid."""


class PolicyViolation(DevSandboxError):
    """Raised when an operation violates security policy."""


class SandboxError(DevSandboxError):
    """Raised when sandbox container operations fail."""


class GitError(DevSandboxError):
    """Raised when git workspace / integration operations fail."""


class GitChangeLimitError(GitError):
    """Raised when collected changes exceed a hard git collection limit.

    This is attributable to the agent (for example a single blob larger than
    ``git.max_blob_bytes``), so the orchestrator classifies it as a retryable
    size-limit failure rather than an infrastructure error.
    """


class ValidationError(DevSandboxError):
    """Raised when validation checks fail or report an error."""


class ContextError(DevSandboxError):
    """Raised when context analysis or artifact generation fails."""


class SpecError(DevSandboxError):
    """Raised when a project spec cannot be loaded or is invalid."""


class InvalidTransition(DevSandboxError):
    """Raised when a task status transition is illegal or loses a CAS race."""


class TaskNotFoundError(DevSandboxError):
    """Raised when a task record cannot be found."""


class BudgetExceeded(DevSandboxError):
    """Raised when a model inference budget would be exceeded."""


class PlannerError(DevSandboxError):
    """Raised when planning fails or produces an unusable plan."""


class PlanNotFoundError(DevSandboxError):
    """Raised when a plan record cannot be found."""


class ProjectNotFoundError(DevSandboxError):
    """Raised when a project record cannot be found."""


class PlanStateError(DevSandboxError):
    """Raised when a plan lifecycle operation is illegal for the current state."""


class PlanApprovalRequired(PlanStateError):
    """Raised when a plan has warnings that the approver has not acknowledged."""


class PlanValidationError(PlannerError):
    """Raised when a plan fails graph validation."""


class PlanLimitError(PlannerError):
    """Raised when a plan would exceed a configured planning limit."""


class LLMError(PlannerError):
    """Raised when an LLM call fails or returns unusable output."""


class SchedulerError(DevSandboxError):
    """Raised when scheduling, admission, or resource bookkeeping fails."""


class OrchestratorError(DevSandboxError):
    """Raised when orchestration cannot proceed (lease, lifecycle, recovery)."""


class OrchestratorAlreadyRunning(OrchestratorError):
    """Raised when a second orchestrator tries to acquire the active lease."""


class LeaseLostError(OrchestratorError):
    """Raised when the orchestrator lease is lost mid-run."""


class RecoveryError(OrchestratorError):
    """Raised when crash recovery cannot converge to a safe state."""


class DatabaseBackupError(DevSandboxError):
    """Raised when database backup/restore tooling fails."""
