"""DevSandbox application settings loaded from env (``DEVSANDBOX_*``) and ``devsandbox.toml``."""

from __future__ import annotations

import re
import string
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from ..common.types import normalize_allowed_host

_LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}

_GITHUB_REPOSITORY_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/[A-Za-z0-9._-]{1,100}$")
_BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]*$")


def _validate_branch_name(value: str) -> str:
    """Validate a conservative, git-safe branch name.

    Git accepts a surprisingly large grammar; repair intake only ever sees
    branches from GitHub, so a narrow allowlist is safer than trying to
    reimplement ``git check-ref-format``.
    """
    value = value.strip()
    if (
        not value
        or len(value) > 255
        or not _BRANCH_RE.match(value)
        or value.startswith(("-", "/"))
        or value.endswith(("/", ".", ".lock"))
        or ".." in value
        or "//" in value
        or "@{" in value
        or any(character.isspace() for character in value)
    ):
        raise ValueError(f"invalid branch name: {value!r}")
    return value


def _validate_workflow_name(value: str) -> str:
    value = value.strip()
    if not value or len(value) > 255 or any(character in "\r\n\x00" for character in value):
        raise ValueError(f"invalid workflow name: {value!r}")
    return value


class LimitsConfig(BaseModel):
    """Runtime resource limits and scheduling pressure thresholds."""

    max_global_concurrency: int = 1
    max_project_concurrency: int = 1
    cpu_headroom_pct: float = 10.0
    mem_headroom_pct: float = 10.0
    disk_min_free_mb: int = 1024
    pressure_cpu_pct: float = 90.0
    pressure_mem_pct: float = 90.0
    # Promote a project whose ready work has been deferred this many
    # consecutive rounds ahead of non-starving projects.  ``0`` disables the
    # fairness gate.  This is operator policy and cannot be widened by a spec.
    fairness_starvation_rounds: int = 10

    @field_validator("fairness_starvation_rounds")
    @classmethod
    def _fairness_non_negative(cls, value: int) -> int:
        if value < 0:
            raise ValueError("fairness_starvation_rounds must be >= 0")
        return value

    @field_validator("cpu_headroom_pct", "mem_headroom_pct", "pressure_cpu_pct", "pressure_mem_pct")
    @classmethod
    def _pct_in_range(cls, value: float) -> float:
        if not 0.0 <= value <= 100.0:
            raise ValueError("percent values must be between 0 and 100")
        return value


class MigrationsConfig(BaseModel):
    """Startup database migration behavior for container/systemd deployments.

    ``auto_upgrade`` applies the packaged Alembic chain before the API or
    orchestration engine starts.  PostgreSQL deployments serialize the upgrade
    with an advisory lock, so overlapping service restarts cannot race the
    schema.  Set it to false only when migrations are run as a separate deploy
    step.
    """

    auto_upgrade: bool = True
    lock_timeout_seconds: float = 120.0

    @field_validator("lock_timeout_seconds")
    @classmethod
    def _positive_lock_timeout(cls, value: float) -> float:
        if value <= 0.0:
            raise ValueError("migrations.lock_timeout_seconds must be > 0")
        return value


class RetriesConfig(BaseModel):
    """Retry / backoff policy."""

    default_max_retries: int = 2
    backoff_base_seconds: float = 1.0
    backoff_max_seconds: float = 30.0
    # Provider model calls use a separate bounded retry policy.  Retries apply
    # only to transient failures (timeouts, transport errors, HTTP 429/5xx).
    model_call_max_retries: int = 3
    model_call_backoff_base_seconds: float = 1.0
    model_call_backoff_max_seconds: float = 30.0

    @field_validator("default_max_retries", "model_call_max_retries")
    @classmethod
    def _retries_non_negative(cls, value: int) -> int:
        if value < 0:
            raise ValueError("retry counts must be >= 0")
        return value

    @field_validator(
        "backoff_base_seconds",
        "backoff_max_seconds",
        "model_call_backoff_base_seconds",
        "model_call_backoff_max_seconds",
    )
    @classmethod
    def _backoff_non_negative(cls, value: float) -> float:
        if value < 0.0:
            raise ValueError("backoff values must be >= 0")
        return value


class GitSettings(BaseModel):
    """Git collection limits (plan 03).

    These limits are orchestrator policy: a project spec can never raise them.
    """

    # Largest single blob (uncompressed) an attempt may introduce.  Enforced
    # while collecting changes, before the content reaches the canonical
    # mirror, integration, validation, or reports.
    max_blob_bytes: int = 10 * 1024 * 1024

    @field_validator("max_blob_bytes")
    @classmethod
    def _positive_blob_cap(cls, value: int) -> int:
        if value <= 0:
            raise ValueError("git.max_blob_bytes must be > 0")
        return value


class SecurityConfig(BaseModel):
    """Security posture (never sourced from the project spec)."""

    # Fail closed on unknown nested keys.  Removing a setting must not turn a
    # stale operator override (for example ``ALLOW_MAIN_MERGE``) into a silent
    # no-op that looks like it was applied.
    model_config = ConfigDict(extra="forbid")

    allow_network_default: bool = False
    # Allowlist egress is disabled by default.  When enabled, a request can
    # only use hosts that also appear in ``allowlist_hosts``; an empty ceiling
    # denies all allowlist traffic.
    allow_network_allowlist: bool = False
    allowlist_hosts: list[str] = Field(default_factory=list)
    # Image for the per-attempt egress proxy.  The orchestrator starts one
    # proxy container per allowlisted attempt on an internal Docker network.
    allowlist_proxy_image: str = "devsandbox/egress-proxy:latest"
    allow_push: bool = False
    allow_autonomous_mode: bool = True
    allowed_images: list[str] = Field(default_factory=list)
    # When true, every agent/validator image must be content-addressed
    # (``repo@sha256:<digest>`` or ``sha256:<image-id>``).  Off for local
    # development where images are built and tagged locally; enable it in
    # deployments that pull from a registry.  See docs/images.md.
    require_pinned_images: bool = False
    # Optional host directory for per-attempt secret files.  Defaults to
    # <data_root>/secrets.  Point this at a host tmpfs (for example
    # /dev/shm/devsandbox-secrets on Linux) to keep secret files off disk.
    secret_dir: str | None = None
    # Seccomp profile applied to every agent/validator container.  The default
    # "hardened" profile is bundled with DevSandbox (Docker's default profile
    # plus explicit denials for namespace, mount, tracing, keyring, module, and
    # kernel-attack syscalls).  "docker-default" omits the option so Docker
    # applies its built-in profile, "unconfined" disables seccomp (not
    # recommended), and an absolute path loads a custom JSON profile.
    seccomp_profile: str = "hardened"
    # Optional AppArmor profile name already loaded on the host.  When unset,
    # Docker applies its built-in "docker-default" profile.  See
    # docker/apparmor/devsandbox-agent for a stricter profile.
    apparmor_profile: str | None = None
    # Optional user-namespace remapping.  Docker only accepts "private" when
    # the daemon itself is configured with userns-remap (see
    # docs/deployment.md); unset leaves the daemon default unchanged.
    userns_mode: Literal["private"] | None = None

    @field_validator("seccomp_profile")
    @classmethod
    def _seccomp_profile_not_empty(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("seccomp_profile must not be empty")
        return value

    @field_validator("apparmor_profile")
    @classmethod
    def _apparmor_profile_safe(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not value:
            raise ValueError("apparmor_profile must not be empty")
        if any(character.isspace() or character in ",=" for character in value):
            raise ValueError("apparmor_profile must be a single profile name")
        return value

    @field_validator("allowlist_hosts")
    @classmethod
    def _normalize_allowlist_hosts(cls, value: list[str]) -> list[str]:
        return [normalize_allowed_host(entry) for entry in value]


class PullRequestSettings(BaseModel):
    """Policy-gated pull/merge request creation after a staging push.

    This is operator policy, never project-spec input.  Enabling it requires
    ``security.allow_push`` because a pull request can only be opened for a
    branch that exists on the remote.  The API token is resolved through the
    normal secret provider from ``[secrets.<name>]`` (or a host env var/file);
    its value is never written to config, events, reports, or logs.

    ``provider = "auto"`` detects GitHub/GitLab from the remote host.  Set it
    explicitly for self-hosted instances and point ``api_base`` at the API root
    (for GitHub Enterprise ``https://ghe.example/api/v3``, for GitLab
    ``https://gitlab.example/api/v4``).
    """

    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    provider: Literal["auto", "github", "gitlab"] = "auto"
    api_base: str | None = None
    token_ref: str | None = None
    # Target branch; defaults to the project's main branch.
    base_branch: str | None = None
    draft: bool = False
    title_template: str = "DevSandbox: {project_name}"
    timeout_seconds: float = 30.0

    @field_validator("api_base")
    @classmethod
    def _api_base_is_safe(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip().rstrip("/")
        if not value:
            raise ValueError("pull_requests.api_base must not be empty")
        parts = urlsplit(value)
        if parts.scheme not in {"http", "https"}:
            raise ValueError("pull_requests.api_base must be an http(s) URL")
        if not parts.hostname:
            raise ValueError("pull_requests.api_base must include a host")
        if parts.username or parts.password:
            raise ValueError("pull_requests.api_base must not embed credentials")
        if parts.query or parts.fragment:
            raise ValueError("pull_requests.api_base must not include a query or fragment")
        if parts.scheme == "http" and parts.hostname not in _LOOPBACK_HOSTS:
            raise ValueError(
                "pull_requests.api_base must use https (http is allowed only for loopback)"
            )
        return value

    @field_validator("token_ref")
    @classmethod
    def _token_ref_not_empty(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not value:
            raise ValueError("pull_requests.token_ref must not be empty")
        return value

    @field_validator("base_branch")
    @classmethod
    def _base_branch_valid(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if (
            not value
            or value.startswith("-")
            or value.startswith("/")
            or value.endswith("/")
            or ".." in value
            or any(character.isspace() for character in value)
        ):
            raise ValueError("pull_requests.base_branch must be a valid branch name")
        return value

    @field_validator("title_template")
    @classmethod
    def _title_template_valid(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("pull_requests.title_template must not be empty")
        allowed = {"project_name", "project_id", "head_branch", "base_branch"}
        try:
            parsed = list(string.Formatter().parse(value))
        except ValueError as exc:
            raise ValueError(f"pull_requests.title_template is invalid: {exc}") from exc
        for _literal, field_name, format_spec, conversion in parsed:
            if field_name is None:
                continue
            if field_name not in allowed:
                raise ValueError(
                    "pull_requests.title_template may only use "
                    f"{sorted(allowed)}; got {field_name!r}"
                )
            if format_spec or conversion:
                raise ValueError(
                    "pull_requests.title_template does not support format specs or conversions"
                )
        return value

    @field_validator("timeout_seconds")
    @classmethod
    def _timeout_positive(cls, value: float) -> float:
        if value <= 0.0:
            raise ValueError("pull_requests.timeout_seconds must be > 0")
        return value

    @model_validator(mode="after")
    def _enabled_requires_token(self) -> PullRequestSettings:
        if self.enabled and not self.token_ref:
            raise ValueError("pull_requests.token_ref is required when pull_requests is enabled")
        return self


class CIFixSettings(BaseModel):
    """Autonomous CI-failure repair policy (plan 13).

    Every value is operator policy; a webhook payload, repository, workflow, or
    project spec can never enable or widen it.  The first release is
    deliberately narrow: GitHub Actions failures on the default branch only,
    draft pull requests, and one bounded continuation repair.
    """

    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    provider: Literal["github"] = "github"
    # Secret refs resolve through the normal ``[secrets.<name>]`` provider.
    webhook_secret_ref: str | None = None
    token_ref: str | None = None
    api_base: str = "https://api.github.com"
    allowed_repositories: list[str] = Field(default_factory=list)
    allowed_workflows: list[str] = Field(default_factory=list)
    # Reserved for the deferred PR-branch repair mode.  The MVP only accepts
    # default-branch failures and refuses to start with these widened.
    default_branch_only: bool = True
    repair_pull_requests: bool = False
    allowed_branches: list[str] = Field(default_factory=list)
    mode: Literal["autonomous", "supervised"] = "autonomous"
    draft_pr: bool = True
    dry_run: bool = False
    max_repairs_per_hour: int = 5
    max_repairs_per_commit: int = 1
    max_attempts: int = 2
    max_log_bytes: int = 262_144
    max_log_lines: int = 5_000
    max_diagnostic_chars: int = 6_000
    max_webhook_bytes: int = 1_048_576
    requeue_stale_after_seconds: int = 900
    worker_interval_seconds: int = 15
    verification_timeout_seconds: int = 3_600
    verification_poll_seconds: int = 60
    # Circuit breaker: pause repairs after this many consecutive remote-CI
    # failures.  ``0`` disables the breaker.
    max_consecutive_failures: int = 3
    circuit_breaker_cooldown_seconds: int = 3_600
    api_timeout_seconds: float = 30.0
    # GitHub job logs redirect to signed storage URLs outside github.com.  The
    # client follows at most one redirect, only to one of these hosts, and
    # always drops the Authorization header.
    log_redirect_hosts: list[str] = Field(
        default_factory=lambda: [
            "api.github.com",
            "github.com",
            "*.githubusercontent.com",
            "*.blob.core.windows.net",
            "pipelines.actions.githubusercontent.com",
        ]
    )
    ignore_workflows: list[str] = Field(default_factory=lambda: ["opencode-smoke"])
    ignore_branch_prefixes: list[str] = Field(default_factory=lambda: ["devsandbox/"])

    @field_validator("webhook_secret_ref", "token_ref")
    @classmethod
    def _secret_ref_not_empty(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not value:
            raise ValueError("secret refs must not be empty")
        return value

    @field_validator("api_base")
    @classmethod
    def _api_base_is_safe(cls, value: str) -> str:
        value = value.strip().rstrip("/")
        if not value:
            raise ValueError("ci_fix.api_base must not be empty")
        parts = urlsplit(value)
        if parts.scheme not in {"http", "https"}:
            raise ValueError("ci_fix.api_base must be an http(s) URL")
        if not parts.hostname:
            raise ValueError("ci_fix.api_base must include a host")
        if parts.username or parts.password:
            raise ValueError("ci_fix.api_base must not embed credentials")
        if parts.query or parts.fragment:
            raise ValueError("ci_fix.api_base must not include a query or fragment")
        if parts.scheme == "http" and parts.hostname not in _LOOPBACK_HOSTS:
            raise ValueError("ci_fix.api_base must use https (http is allowed only for loopback)")
        return value

    @field_validator("allowed_repositories")
    @classmethod
    def _validate_repositories(cls, value: list[str]) -> list[str]:
        repositories: list[str] = []
        for entry in value:
            entry = entry.strip()
            if not _GITHUB_REPOSITORY_RE.match(entry):
                raise ValueError(f"ci_fix.allowed_repositories entry must be owner/name: {entry!r}")
            if entry not in repositories:
                repositories.append(entry)
        return repositories

    @field_validator("allowed_workflows", "ignore_workflows")
    @classmethod
    def _validate_workflows(cls, value: list[str]) -> list[str]:
        workflows: list[str] = []
        for entry in value:
            entry = _validate_workflow_name(entry)
            if entry not in workflows:
                workflows.append(entry)
        return workflows

    @field_validator("allowed_branches")
    @classmethod
    def _validate_allowed_branches(cls, value: list[str]) -> list[str]:
        return [_validate_branch_name(entry) for entry in value]

    @field_validator("ignore_branch_prefixes")
    @classmethod
    def _validate_prefixes(cls, value: list[str]) -> list[str]:
        prefixes: list[str] = []
        for entry in value:
            entry = entry.strip()
            if (
                not entry
                or len(entry) > 255
                or ".." in entry
                or entry.startswith("/")
                or any(character.isspace() for character in entry)
            ):
                raise ValueError(f"invalid branch prefix: {entry!r}")
            if entry not in prefixes:
                prefixes.append(entry)
        return prefixes

    @field_validator("log_redirect_hosts")
    @classmethod
    def _normalize_log_redirect_hosts(cls, value: list[str]) -> list[str]:
        return [normalize_allowed_host(entry) for entry in value]

    @field_validator(
        "max_log_bytes",
        "max_log_lines",
        "max_diagnostic_chars",
        "max_webhook_bytes",
        "requeue_stale_after_seconds",
        "worker_interval_seconds",
        "verification_timeout_seconds",
        "verification_poll_seconds",
    )
    @classmethod
    def _positive_limits(cls, value: int) -> int:
        if value <= 0:
            raise ValueError("ci_fix limits must be > 0")
        return value

    @field_validator("api_timeout_seconds")
    @classmethod
    def _positive_timeout(cls, value: float) -> float:
        if value <= 0.0:
            raise ValueError("ci_fix.api_timeout_seconds must be > 0")
        return value

    @field_validator("max_repairs_per_hour", "max_consecutive_failures")
    @classmethod
    def _non_negative_limits(cls, value: int) -> int:
        if value < 0:
            raise ValueError("ci_fix limits must be >= 0")
        return value

    @field_validator("circuit_breaker_cooldown_seconds")
    @classmethod
    def _non_negative_cooldown(cls, value: int) -> int:
        if value < 0:
            raise ValueError("ci_fix.circuit_breaker_cooldown_seconds must be >= 0")
        return value

    @field_validator("max_attempts", "max_repairs_per_commit")
    @classmethod
    def _positive_counts(cls, value: int) -> int:
        if value < 1:
            raise ValueError("ci_fix counts must be >= 1")
        return value

    @model_validator(mode="after")
    def _validate_mvp_policy(self) -> CIFixSettings:
        # These are deliberately fixed for the first release.  Failing closed
        # is better than silently ignoring an operator setting that looks live.
        if self.repair_pull_requests:
            raise ValueError(
                "ci_fix.repair_pull_requests is reserved for a later release and must be false"
            )
        if not self.default_branch_only:
            raise ValueError(
                "ci_fix.default_branch_only must be true; PR-branch repair is not implemented"
            )
        if self.allowed_branches:
            raise ValueError(
                "ci_fix.allowed_branches is reserved for the deferred PR-branch repair mode"
            )
        if self.enabled:
            if not self.allowed_repositories:
                raise ValueError("ci_fix.allowed_repositories is required when ci_fix is enabled")
            if not self.token_ref:
                raise ValueError("ci_fix.token_ref is required when ci_fix is enabled")
            if not self.webhook_secret_ref:
                raise ValueError("ci_fix.webhook_secret_ref is required when ci_fix is enabled")
            if not self.draft_pr:
                raise ValueError(
                    "ci_fix.draft_pr must be true; repairs are drafts until remote CI passes"
                )
        return self


class ModelBudget(BaseModel):
    """Model inference budget per project."""

    max_tokens: int | None = None
    max_requests: int | None = None


class AgentConfig(BaseModel):
    """Default agent runtime / model configuration.

    ``default_model`` accepts either a bare model id (``qwen3:8b``) or a
    ``provider/model`` reference (``ollama/qwen3:8b``).  ``default_provider``
    can be set explicitly when the model id itself contains a slash.
    ``base_url`` and ``secret_ref`` configure OpenAI-compatible endpoints and
    the host secret that holds the provider key; the value itself never leaves
    the host.
    """

    default_runtime: str = "opencode"
    default_provider: str | None = None
    default_model: str | None = None
    # Agent sandbox image.  Local development uses the built tag; production
    # deployments should set a digest and enable security.require_pinned_images.
    image: str = "devsandbox/agent:latest"
    base_url: str | None = None
    secret_ref: str | None = None
    model_budget: ModelBudget = Field(default_factory=ModelBudget)
    # Process-wide provider launch throttle.  ``0`` disables it.  This gates
    # agent attempts before the container starts; the provider may still
    # throttle individual requests inside OpenCode.
    rate_limit_per_minute: float = 0.0
    rate_limit_burst: int = 1

    @field_validator("rate_limit_per_minute")
    @classmethod
    def _rate_non_negative(cls, value: float) -> float:
        if value < 0.0:
            raise ValueError("rate_limit_per_minute must be >= 0")
        return value

    @field_validator("rate_limit_burst")
    @classmethod
    def _burst_positive(cls, value: int) -> int:
        if value < 1:
            raise ValueError("rate_limit_burst must be >= 1")
        return value


class PlannerConfig(BaseModel):
    """Planning limits and defaults (owned by plan 06)."""

    max_tasks: int = 100
    max_depth: int = 12
    max_task_timeout_seconds: int = 7200
    default_task_timeout_seconds: int = 1800
    max_replans: int = 2
    min_priority: int = 0
    max_priority: int = 100
    max_expected_files: int = 200
    planner_version: str = "1.0"

    @field_validator("max_tasks", "max_depth", "max_task_timeout_seconds", "max_replans")
    @classmethod
    def _positive_int(cls, value: int) -> int:
        if value < 1:
            raise ValueError("planner limits must be >= 1")
        return value

    @field_validator("default_task_timeout_seconds")
    @classmethod
    def _default_timeout_positive(cls, value: int) -> int:
        if value <= 0:
            raise ValueError("default_task_timeout_seconds must be > 0")
        return value

    @field_validator("max_priority")
    @classmethod
    def _priority_range(cls, value: int) -> int:
        if value < 0:
            raise ValueError("max_priority must be >= 0")
        return value


class SecretRef(BaseModel):
    """Reference to a secret: host env var name or file path."""

    env_var: str | None = None
    path: str | None = None


class StorageSettings(BaseModel):
    """On-disk retention and garbage-collection policy.

    These values are operator policy, never project spec input.  The janitor
    only deletes workspaces, agent logs, and validation scratch trees; the
    canonical Git mirrors, integration scratch, and secrets are report-only.
    """

    enabled: bool = True
    # How often the running engine performs a collection pass.  A value of 0
    # disables periodic collection but still allows manual ``devsandbox gc``.
    gc_interval_seconds: int = 3600
    # Age is measured from the newest file modification time in the tree, so
    # recent agent activity keeps a workspace/log alive even if it was created
    # long ago.
    workspace_retention_hours: float = 72.0
    log_retention_hours: float = 168.0
    validation_retention_hours: float = 24.0
    # Keep the most recent N attempt log directories even when they are older
    # than the retention window.  Useful when an operator wants a short audit
    # tail without keeping every historical log.
    keep_latest_log_directories: int = 20

    @field_validator("gc_interval_seconds", "keep_latest_log_directories")
    @classmethod
    def _non_negative_int(cls, value: int) -> int:
        if value < 0:
            raise ValueError("storage limits must be >= 0")
        return value

    @field_validator(
        "workspace_retention_hours",
        "log_retention_hours",
        "validation_retention_hours",
    )
    @classmethod
    def _retention_non_negative(cls, value: float) -> float:
        if value < 0.0:
            raise ValueError("retention hours must be >= 0")
        return value


class ApiSettings(BaseModel):
    """HTTP API configuration (plan 10).

    ``token`` is required before the API serves requests.  It is intentionally
    a ``SecretStr`` so it can never be logged accidentally.  The CLI can also
    read the top-level ``DEVSANDBOX_API_TOKEN`` alias.

    ``additional_tokens`` accepts old tokens during a deliberate rotation
    window.  Every configured token authenticates; remove an entry once all
    clients use the new primary token.

    ``token_file`` adds newline-delimited tokens from a file that is re-read on
    ``SIGHUP``, so an operator can rotate without restarting the server.  The
    file and settings tokens are combined; duplicates are ignored.
    """

    host: str = "127.0.0.1"
    port: int = 8000
    token: SecretStr | None = None
    # Rotation overlap: old tokens remain valid until the operator removes
    # them.  Empty entries are ignored, so a blank env var is harmless.
    additional_tokens: list[SecretStr] = Field(default_factory=list)
    # Optional newline-delimited token file, re-read on SIGHUP.  Blank lines
    # and lines starting with '#' are ignored.
    token_file: str | None = None
    max_spec_bytes: int = 1_000_000
    max_log_bytes: int = 1_000_000
    max_log_lines: int = 5_000
    expensive_rate_limit_per_minute: int = 60
    request_id_header: str = "X-Request-ID"
    run_engine: bool = True
    # Prometheus exposition at /metrics.  It is unauthenticated like the health
    # probes and contains only aggregate counters/gauges (never project ids or
    # secrets), so disabling it is optional hardening for strict deployments.
    metrics_enabled: bool = True

    @field_validator("port")
    @classmethod
    def _port_in_range(cls, value: int) -> int:
        if not 1 <= value <= 65535:
            raise ValueError("api port must be between 1 and 65535")
        return value

    @field_validator("max_spec_bytes", "max_log_bytes", "max_log_lines")
    @classmethod
    def _positive_limit(cls, value: int) -> int:
        if value <= 0:
            raise ValueError("api limits must be > 0")
        return value

    @field_validator("token_file")
    @classmethod
    def _token_file_not_empty(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not value:
            raise ValueError("api.token_file must not be empty")
        return value

    @field_validator("expensive_rate_limit_per_minute")
    @classmethod
    def _non_negative_limit(cls, value: int) -> int:
        if value < 0:
            raise ValueError("expensive_rate_limit_per_minute must be >= 0")
        return value


class ValidationSettings(BaseModel):
    """Independent validation policy (plan 09).

    These values are orchestrator configuration, never derived from a project
    spec or agent output.  Per-project checks may *narrow* them (for example a
    check may request no network) but cannot widen the security posture.
    """

    image: str = "devsandbox/validator:latest"
    max_output_bytes: int = 16_384
    max_changed_files: int = 200
    max_diff_lines: int = 5_000
    tamper_mode: Literal["fail", "warn", "ignore"] = "fail"
    expected_files_mode: Literal["ignore", "warn", "fail"] = "warn"
    short_circuit_on_required_failure: bool = False
    fail_on_optional_failure: bool = False
    require_required_check: bool = True
    keep_scratch_on_failure: bool = False
    assert_removal_threshold: int = 2
    test_selection_enabled: bool = False
    flaky_reruns: int = 0
    flaky_pass_on_retry: bool = False
    reuse_identical_checks: bool = False
    forbidden_extensions: list[str] = Field(
        default_factory=lambda: [
            ".exe",
            ".dll",
            ".so",
            ".dylib",
            ".bin",
            ".o",
            ".a",
            ".class",
            ".jar",
            ".pyc",
            ".wasm",
        ]
    )
    test_config_patterns: list[str] = Field(
        default_factory=lambda: [
            "pytest.ini",
            "tox.ini",
            "setup.cfg",
            "conftest.py",
            "jest.config.*",
            "vitest.config.*",
            "karma.conf.*",
            ".mocharc.*",
            "phpunit.xml",
            ".github/workflows/**",
        ]
    )

    @field_validator("max_output_bytes", "max_changed_files", "max_diff_lines")
    @classmethod
    def _positive_limit(cls, value: int) -> int:
        if value <= 0:
            raise ValueError("validation limits must be > 0")
        return value

    @field_validator("assert_removal_threshold")
    @classmethod
    def _threshold_non_negative(cls, value: int) -> int:
        if value < 0:
            raise ValueError("assert_removal_threshold must be >= 0")
        return value

    @field_validator("flaky_reruns")
    @classmethod
    def _bounded_flaky_reruns(cls, value: int) -> int:
        if not 0 <= value <= 3:
            raise ValueError("flaky_reruns must be between 0 and 3")
        return value


class AuditSettings(BaseModel):
    """Audit-log shipping policy (plan 08/10).

    The database event table remains the authoritative append-only audit log.
    Shipping is an optional, at-least-once export to an operator-owned sink.
    The cursor is persisted separately so a crash re-sends at most one batch
    instead of losing events.
    """

    enabled: bool = False
    sink: Literal["file", "webhook"] = "file"
    # Defaults are resolved under ``data_root/audit`` by bootstrap.
    path: str | None = None
    state_path: str | None = None
    webhook_url: str | None = None
    webhook_token: SecretStr | None = None
    webhook_timeout_seconds: float = 10.0
    interval_seconds: float = 5.0
    batch_size: int = 200
    max_retries: int = 3
    retry_backoff_seconds: float = 1.0
    max_payload_bytes: int = 64_000

    @field_validator(
        "webhook_timeout_seconds",
        "interval_seconds",
        "retry_backoff_seconds",
    )
    @classmethod
    def _positive_durations(cls, value: float) -> float:
        if value <= 0:
            raise ValueError("audit durations must be > 0")
        return value

    @field_validator("batch_size", "max_payload_bytes")
    @classmethod
    def _positive_limits(cls, value: int) -> int:
        if value <= 0:
            raise ValueError("audit limits must be > 0")
        return value

    @field_validator("max_retries")
    @classmethod
    def _retries_non_negative(cls, value: int) -> int:
        if value < 0:
            raise ValueError("audit max_retries must be >= 0")
        return value

    @model_validator(mode="after")
    def _validate_sink(self) -> AuditSettings:
        if self.enabled and self.sink == "webhook":
            if not self.webhook_url:
                raise ValueError("audit.webhook_url is required for the webhook sink")
            if not self.webhook_url.startswith(("http://", "https://")):
                raise ValueError("audit.webhook_url must be an http(s) URL")
        return self


class DevSandboxSettings(BaseSettings):
    """Top-level DevSandbox settings."""

    model_config = SettingsConfigDict(
        env_prefix="DEVSANDBOX_",
        env_file=(".env", "devsandbox.toml"),
        # Only load prefixed keys from dotenv files.  A developer's .env often
        # contains unrelated provider credentials (for example
        # OPENCODE_API_KEY); those must never become settings inputs.
        dotenv_filtering="match_prefix",
        # Nested settings use ``DEVSANDBOX_<SECTION>__<FIELD>`` (for example
        # ``DEVSANDBOX_API__PORT`` and ``DEVSANDBOX_AGENT__DEFAULT_MODEL``).
        env_nested_delimiter="__",
        case_sensitive=False,
        extra="forbid",
    )

    data_root: str = "/var/lib/devsandbox"
    database_url: str = "postgresql+asyncpg://devsandbox:devsandbox@localhost:5432/devsandbox"
    migrations: MigrationsConfig = MigrationsConfig()
    limits: LimitsConfig = LimitsConfig()
    retries: RetriesConfig = RetriesConfig()
    git: GitSettings = GitSettings()
    security: SecurityConfig = SecurityConfig()
    pull_requests: PullRequestSettings = PullRequestSettings()
    ci_fix: CIFixSettings = CIFixSettings()
    agent: AgentConfig = AgentConfig()
    planner: PlannerConfig = PlannerConfig()
    validation: ValidationSettings = ValidationSettings()
    storage: StorageSettings = StorageSettings()
    audit: AuditSettings = AuditSettings()
    api: ApiSettings = ApiSettings()
    # Top-level alias so ``DEVSANDBOX_API_TOKEN`` works as documented.  The
    # nested ``DEVSANDBOX_API__TOKEN`` form is also supported.
    api_token: SecretStr | None = None
    secrets: dict[str, SecretRef] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _pull_requests_require_push(self) -> DevSandboxSettings:
        if self.pull_requests.enabled and not self.security.allow_push:
            raise ValueError(
                "pull_requests.enabled requires security.allow_push=true "
                "(the staging branch must exist on the remote before a PR can be opened)"
            )
        return self

    @property
    def effective_api_tokens(self) -> tuple[SecretStr, ...]:
        """Return every accepted API token in preference order.

        The top-level ``DEVSANDBOX_API_TOKEN`` alias wins over the nested
        ``api.token`` setting.  Rotation tokens follow the primary token;
        empty and duplicate values are ignored so an operator can leave a
        blank environment variable without disabling authentication.
        """
        primary = self.api_token or self.api.token
        candidates = ([] if primary is None else [primary]) + list(self.api.additional_tokens)
        tokens: list[SecretStr] = []
        seen: set[str] = set()
        for candidate in candidates:
            value = candidate.get_secret_value()
            if not value or value in seen:
                continue
            seen.add(value)
            tokens.append(candidate)
        return tuple(tokens)

    @property
    def effective_api_token(self) -> SecretStr | None:
        """Return the primary API token (top-level alias wins)."""
        tokens = self.effective_api_tokens
        return tokens[0] if tokens else None


_cached_settings: DevSandboxSettings | None = None


def get_settings() -> DevSandboxSettings:
    """Return the process-wide settings (cached)."""
    global _cached_settings
    if _cached_settings is None:
        _cached_settings = DevSandboxSettings()
    return _cached_settings


def reset_settings_cache() -> None:
    """Reset the cached settings (mainly for tests)."""
    global _cached_settings
    _cached_settings = None
