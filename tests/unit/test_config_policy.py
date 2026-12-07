"""Unit tests for DevSandbox settings and security policy."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from devsandbox.common.types import (
    NetworkPolicy,
    ProjectMode,
    ResourceProfile,
    host_matches_allowlist,
)
from devsandbox.config.policy import SecurityPolicy, is_digest_pinned
from devsandbox.config.settings import (
    AgentConfig,
    CIFixSettings,
    DevSandboxSettings,
    PullRequestSettings,
    RetriesConfig,
    SecurityConfig,
    ValidationSettings,
)
from devsandbox.validation.config import ValidationConfig

DIGEST_IMAGE = "registry.example/devsandbox/agent@sha256:" + "a" * 64
LOCAL_DIGEST_IMAGE = "sha256:" + "b" * 64


def test_settings_defaults() -> None:
    settings = DevSandboxSettings()
    assert settings.limits.max_global_concurrency >= 1
    assert settings.retries.default_max_retries >= 0
    assert settings.security.allow_push is False


def test_settings_rejects_removed_main_merge_setting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The main-merge path does not exist; the setting must fail closed."""
    monkeypatch.setenv("DEVSANDBOX_SECURITY__ALLOW_MAIN_MERGE", "true")
    with pytest.raises(ValidationError, match="allow_main_merge"):
        DevSandboxSettings(_env_file=None)


def test_settings_rejects_negative_retries() -> None:
    with pytest.raises(ValidationError):
        RetriesConfig(default_max_retries=-1)


def test_policy_allows_push_only_when_configured() -> None:
    policy = SecurityPolicy(DevSandboxSettings())
    assert policy.push_allowed() is False


def _pull_request_settings(**overrides: object) -> PullRequestSettings:
    values: dict[str, object] = {"enabled": True, "token_ref": "github_token"}
    values.update(overrides)
    return PullRequestSettings(**values)  # type: ignore[arg-type]


def test_pull_requests_disabled_by_default() -> None:
    settings = DevSandboxSettings()
    assert settings.pull_requests.enabled is False
    assert SecurityPolicy(settings).pull_requests_allowed() is False


def test_pull_requests_require_push_and_token() -> None:
    with pytest.raises(ValidationError, match=r"security\.allow_push"):
        DevSandboxSettings(pull_requests=_pull_request_settings())

    with pytest.raises(ValidationError, match="token_ref"):
        DevSandboxSettings(
            security=SecurityConfig(allow_push=True),
            pull_requests=PullRequestSettings(enabled=True),
        )


def test_pull_requests_allowed_only_after_push_is_enabled() -> None:
    settings = DevSandboxSettings(
        security=SecurityConfig(allow_push=True),
        pull_requests=_pull_request_settings(provider="github"),
    )
    assert SecurityPolicy(settings).pull_requests_allowed() is True


def test_pull_request_api_base_must_be_safe() -> None:
    assert (
        _pull_request_settings(api_base="https://ghe.example/api/v3/").api_base
        == "https://ghe.example/api/v3"
    )
    assert _pull_request_settings(api_base="http://127.0.0.1:8080/api/v4").api_base is not None
    for value in (
        "http://github.example/api",
        "https://user:pass@github.example/api",
        "https://github.example/api?token=x",
        "ftp://github.example/api",
        "not-a-url",
    ):
        with pytest.raises(ValidationError):
            _pull_request_settings(api_base=value)


def test_pull_request_title_template_is_restricted() -> None:
    assert (
        _pull_request_settings(title_template="{project_name} ({project_id})").title_template
        == "{project_name} ({project_id})"
    )
    for value in ("", "{unknown}", "{project_name.__class__}", "ok {project_name!r}"):
        with pytest.raises(ValidationError):
            _pull_request_settings(title_template=value)


def test_pull_request_base_branch_is_validated() -> None:
    with pytest.raises(ValidationError):
        _pull_request_settings(base_branch="bad branch")
    assert _pull_request_settings(base_branch="release/1.0").base_branch == "release/1.0"


def test_agent_image_defaults_and_can_be_overridden() -> None:
    assert DevSandboxSettings().agent.image == "devsandbox/agent:latest"
    settings = DevSandboxSettings(agent=AgentConfig(image=DIGEST_IMAGE))
    assert settings.agent.image == DIGEST_IMAGE


def test_digest_pinning_detection() -> None:
    assert is_digest_pinned(DIGEST_IMAGE)
    assert is_digest_pinned(LOCAL_DIGEST_IMAGE)
    assert not is_digest_pinned("devsandbox/agent:latest")
    assert not is_digest_pinned("registry.example/devsandbox/agent")


def test_image_pinning_is_optional_for_local_development() -> None:
    policy = SecurityPolicy(DevSandboxSettings())
    assert policy.image_violation("devsandbox/agent:latest") is None


def test_image_pinning_rejects_tags_when_required() -> None:
    settings = DevSandboxSettings(security=SecurityConfig(require_pinned_images=True))
    policy = SecurityPolicy(settings)

    violation = policy.image_violation("devsandbox/agent:latest")

    assert violation is not None
    assert "not pinned by digest" in violation
    assert policy.image_violation(DIGEST_IMAGE) is None
    assert policy.image_violation(LOCAL_DIGEST_IMAGE) is None


def test_image_allowlist_is_checked_before_pinning() -> None:
    settings = DevSandboxSettings(
        security=SecurityConfig(
            require_pinned_images=True,
            allowed_images=[DIGEST_IMAGE],
        )
    )
    violation = SecurityPolicy(settings).image_violation("evil:latest")

    assert violation is not None
    assert "not allowed" in violation


def test_proxy_image_pinning_is_optional_for_local_development() -> None:
    policy = SecurityPolicy(DevSandboxSettings())
    assert policy.proxy_image_violation("devsandbox/egress-proxy:latest") is None


def test_proxy_image_pinning_rejects_tags_when_required() -> None:
    settings = DevSandboxSettings(security=SecurityConfig(require_pinned_images=True))
    policy = SecurityPolicy(settings)

    violation = policy.proxy_image_violation("devsandbox/egress-proxy:latest")

    assert violation is not None
    assert "not pinned by digest" in violation
    assert policy.proxy_image_violation(DIGEST_IMAGE) is None


@pytest.mark.parametrize(
    "entry",
    ["http://example.com", "example.com/path", "example.com:99999", "", "*.", "exa mple.com"],
)
def test_invalid_allowlist_entries_are_rejected(entry: str) -> None:
    with pytest.raises(ValidationError):
        NetworkPolicy(mode="allowlist", allowed_hosts=[entry])


def test_allowlist_host_matching_handles_wildcards_and_ports() -> None:
    entries = ["*.example.com:443", "api.test.com"]
    assert host_matches_allowlist("a.example.com", 443, entries)
    assert not host_matches_allowlist("example.com", 443, entries)
    assert host_matches_allowlist("api.test.com", 80, entries)
    assert host_matches_allowlist("api.test.com", 443, entries)
    assert not host_matches_allowlist("api.test.com", 8080, entries)


def test_policy_max_retries_caps_request() -> None:
    policy = SecurityPolicy(DevSandboxSettings())
    assert policy.max_retries(10) == 2


def test_effective_network_narrows_to_none() -> None:
    settings = DevSandboxSettings()
    settings.security.allow_network_default = False
    policy = SecurityPolicy(settings)
    effective = policy.effective_network(NetworkPolicy(mode="full", allowed_hosts=["example.com"]))
    assert effective.mode == "none"
    assert effective.allowed_hosts == []


def test_effective_network_allowlist_is_disabled_by_default() -> None:
    policy = SecurityPolicy(DevSandboxSettings())
    effective = policy.effective_network(
        NetworkPolicy(mode="allowlist", allowed_hosts=["api.openai.com"])
    )
    assert effective.mode == "none"
    assert effective.allowed_hosts == []


def test_effective_network_allowlist_intersects_with_policy_ceiling() -> None:
    settings = DevSandboxSettings(
        security=SecurityConfig(
            allow_network_allowlist=True,
            allowlist_hosts=["api.openai.com", "github.com"],
        )
    )
    policy = SecurityPolicy(settings)
    effective = policy.effective_network(
        NetworkPolicy(
            mode="allowlist",
            allowed_hosts=["api.openai.com", "evil.example"],
        )
    )
    assert effective.mode == "allowlist"
    assert effective.allowed_hosts == ["api.openai.com"]


def test_effective_network_allowlist_empty_ceiling_denies_all() -> None:
    settings = DevSandboxSettings(security=SecurityConfig(allow_network_allowlist=True))
    policy = SecurityPolicy(settings)
    effective = policy.effective_network(
        NetworkPolicy(mode="allowlist", allowed_hosts=["api.openai.com"])
    )
    assert effective.mode == "none"
    assert effective.allowed_hosts == []


def test_effective_network_allowlist_does_not_widen_ports() -> None:
    settings = DevSandboxSettings(
        security=SecurityConfig(
            allow_network_allowlist=True,
            allowlist_hosts=["registry.example:443"],
        )
    )
    policy = SecurityPolicy(settings)
    effective = policy.effective_network(
        NetworkPolicy(
            mode="allowlist",
            allowed_hosts=["registry.example:8080", "registry.example"],
        )
    )
    assert effective.mode == "none"
    assert effective.allowed_hosts == []


def test_effective_resources_clamped_to_policy_maxima() -> None:
    policy = SecurityPolicy(DevSandboxSettings())
    effective = policy.effective_resources(
        ResourceProfile(cpu_cores=99.0, memory_mb=99999, disk_mb=99999, pids_limit=9999)
    )
    assert effective.cpu_cores <= SecurityPolicy.MAX_CPU_CORES
    assert effective.memory_mb <= SecurityPolicy.MAX_MEMORY_MB
    assert effective.disk_mb <= SecurityPolicy.MAX_DISK_MB
    assert effective.pids_limit <= SecurityPolicy.MAX_PIDS_LIMIT


def test_validation_settings_reject_bad_limits() -> None:
    with pytest.raises(ValidationError):
        ValidationSettings(max_output_bytes=0)
    with pytest.raises(ValidationError):
        ValidationSettings(assert_removal_threshold=-1)


def test_validation_config_from_settings_and_overrides() -> None:
    settings = DevSandboxSettings(
        validation=ValidationSettings(
            image="custom/validator:1",
            max_output_bytes=1024,
            tamper_mode="warn",
        )
    )
    config = ValidationConfig.from_settings(settings, max_output_bytes=2048)
    assert config.image == "custom/validator:1"
    assert config.max_output_bytes == 2048
    assert config.tamper_mode == "warn"
    assert config.network.mode == "none"


def _ci_fix_settings(**overrides: object) -> CIFixSettings:
    values: dict[str, object] = {
        "enabled": True,
        "allowed_repositories": ["acme/widgets"],
        "token_ref": "github_token",
        "webhook_secret_ref": "github_webhook",
    }
    values.update(overrides)
    return CIFixSettings(**values)  # type: ignore[arg-type]


def test_ci_fix_is_disabled_by_default() -> None:
    settings = DevSandboxSettings()
    assert settings.ci_fix.enabled is False
    assert settings.ci_fix.mode == "autonomous"
    assert settings.ci_fix.draft_pr is True
    assert SecurityPolicy(settings).ci_fix_allowed() is False


def test_ci_fix_enabled_requires_repository_token_and_secret() -> None:
    with pytest.raises(ValidationError, match="allowed_repositories"):
        _ci_fix_settings(allowed_repositories=[])
    with pytest.raises(ValidationError, match="token_ref"):
        _ci_fix_settings(token_ref=None)
    with pytest.raises(ValidationError, match="webhook_secret_ref"):
        _ci_fix_settings(webhook_secret_ref=None)


def test_ci_fix_rejects_deferred_and_unsafe_modes() -> None:
    with pytest.raises(ValidationError, match="repair_pull_requests"):
        _ci_fix_settings(repair_pull_requests=True)
    with pytest.raises(ValidationError, match="default_branch_only"):
        _ci_fix_settings(default_branch_only=False)
    with pytest.raises(ValidationError, match="allowed_branches"):
        _ci_fix_settings(allowed_branches=["feature/x"])
    with pytest.raises(ValidationError, match="draft_pr"):
        _ci_fix_settings(draft_pr=False)


def test_ci_fix_repository_and_api_base_are_validated() -> None:
    with pytest.raises(ValidationError):
        _ci_fix_settings(allowed_repositories=["not-a-repository"])
    with pytest.raises(ValidationError):
        _ci_fix_settings(allowed_repositories=["owner/name/extra"])

    assert _ci_fix_settings(api_base="https://ghe.example/api/v3/").api_base == (
        "https://ghe.example/api/v3"
    )
    assert _ci_fix_settings(api_base="http://127.0.0.1:8080/api/v3").api_base is not None
    for value in (
        "http://github.example/api",
        "https://user:pass@github.example/api",
        "https://github.example/api?token=x",
        "ftp://github.example/api",
        "not-a-url",
    ):
        with pytest.raises(ValidationError):
            _ci_fix_settings(api_base=value)


def test_ci_fix_branch_and_prefix_validation() -> None:
    with pytest.raises(ValidationError):
        _ci_fix_settings(ignore_branch_prefixes=["../bad"])
    with pytest.raises(ValidationError):
        _ci_fix_settings(ignore_branch_prefixes=["dev sandbox/"])
    assert _ci_fix_settings(ignore_branch_prefixes=["devsandbox/"]).ignore_branch_prefixes == [
        "devsandbox/"
    ]


def test_ci_fix_limits_must_be_non_negative_or_positive() -> None:
    with pytest.raises(ValidationError):
        _ci_fix_settings(max_repairs_per_hour=-1)
    with pytest.raises(ValidationError):
        _ci_fix_settings(max_repairs_per_commit=0)
    with pytest.raises(ValidationError):
        _ci_fix_settings(max_log_bytes=0)
    with pytest.raises(ValidationError):
        _ci_fix_settings(verification_poll_seconds=0)


def test_ci_fix_log_redirect_hosts_are_normalized() -> None:
    settings = _ci_fix_settings(log_redirect_hosts=["API.GitHub.com", "*.blob.core.windows.net"])
    assert settings.log_redirect_hosts == ["api.github.com", "*.blob.core.windows.net"]


def test_ci_fix_mode_is_downgraded_by_security_policy() -> None:
    settings = DevSandboxSettings(
        security=SecurityConfig(allow_autonomous_mode=False),
        ci_fix=_ci_fix_settings(mode="autonomous"),
    )
    policy = SecurityPolicy(settings)

    assert policy.ci_fix_allowed() is True
    assert policy.effective_ci_fix_mode() is ProjectMode.SUPERVISED
    assert policy.ci_fix_autonomous_allowed() is False


def test_ci_fix_mode_stays_autonomous_when_allowed() -> None:
    settings = DevSandboxSettings(ci_fix=_ci_fix_settings(mode="autonomous"))
    policy = SecurityPolicy(settings)

    assert policy.effective_ci_fix_mode() is ProjectMode.AUTONOMOUS
    assert policy.ci_fix_autonomous_allowed() is True


def test_ci_fix_supervised_mode_never_escalates() -> None:
    settings = DevSandboxSettings(ci_fix=_ci_fix_settings(mode="supervised"))
    policy = SecurityPolicy(settings)

    assert policy.effective_ci_fix_mode() is ProjectMode.SUPERVISED
    assert policy.ci_fix_autonomous_allowed() is False
