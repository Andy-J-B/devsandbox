"""Idempotent pull/merge request service gated by operator policy."""

from __future__ import annotations

from dataclasses import dataclass

import httpx

from ..common.redaction import get_redactor
from ..config.settings import DevSandboxSettings
from .interfaces import PullRequestResult, PullRequestSpec, SecretResolver
from .providers import GitHubPullRequests, GitLabPullRequests
from .remote import (
    ProviderKind,
    RemoteRepository,
    default_api_base,
    detect_provider,
    parse_remote_url,
)


@dataclass(frozen=True)
class _Target:
    """Resolved provider, remote, API base, and token for one request."""

    provider: ProviderKind
    remote: RemoteRepository
    api_base: str
    token: str


class PullRequestService:
    """Ensures one open pull/merge request per staging branch.

    The service never stores provider state: it asks the provider for an open
    PR/MR for the branch first, which makes repeated calls after each integrated
    task safe across restarts.  All failures are returned as results (never
    raised) because PR creation is best-effort after an already-validated,
    already-integrated task.
    """

    def __init__(
        self,
        settings: DevSandboxSettings,
        *,
        secret_resolver: SecretResolver,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._settings = settings
        self._secret_resolver = secret_resolver
        self._transport = transport

    async def ensure_pull_request(self, spec: PullRequestSpec) -> PullRequestResult:
        """Create a PR/MR for ``spec.head_branch`` unless one is already open."""
        target = await self._prepare(spec)
        if isinstance(target, PullRequestResult):
            return target
        config = self._settings.pull_requests
        title = get_redactor().redact_text(_render_title(config.title_template, spec))
        prepared = spec.model_copy(update={"title": title, "draft": config.draft or spec.draft})
        client = self._client(target)
        result = await client.ensure(target.remote, prepared)
        return self._redact_result(result)

    async def mark_ready(self, spec: PullRequestSpec, number: int) -> PullRequestResult:
        """Clear the draft flag on an already-open PR/MR (never merges it)."""
        if number <= 0:
            return PullRequestResult(status="error", detail="invalid pull request number")
        target = await self._prepare(spec)
        if isinstance(target, PullRequestResult):
            return target
        config = self._settings.pull_requests
        title = get_redactor().redact_text(_render_title(config.title_template, spec))
        prepared = spec.model_copy(update={"title": title})
        client = self._client(target)
        result = await client.mark_ready(target.remote, prepared, number)
        return self._redact_result(result)

    async def comment(self, spec: PullRequestSpec, number: int, body: str) -> PullRequestResult:
        """Post a deterministic, redacted comment on an open PR/MR."""
        if number <= 0:
            return PullRequestResult(status="error", detail="invalid pull request number")
        target = await self._prepare(spec)
        if isinstance(target, PullRequestResult):
            return target
        clean = get_redactor().redact_text(body)[:4_000]
        client = self._client(target)
        result = await client.comment(target.remote, spec, number, clean)
        return self._redact_result(result)

    async def _prepare(self, spec: PullRequestSpec) -> _Target | PullRequestResult:
        """Apply policy gates and resolve provider/credentials, or return why not."""
        config = self._settings.pull_requests
        if not config.enabled:
            return PullRequestResult(
                status="skipped", detail="pull requests are disabled by policy"
            )
        if not self._settings.security.allow_push:
            return PullRequestResult(
                status="skipped", detail="push is disabled by policy (security.allow_push is false)"
            )

        remote = parse_remote_url(spec.repo_url)
        if remote is None:
            return PullRequestResult(
                status="skipped", detail="remote URL is not a supported git URL"
            )
        provider = detect_provider(config.provider, remote.host)
        if provider is None:
            return PullRequestResult(
                status="skipped",
                detail=(
                    "cannot detect GitHub/GitLab from the remote host; "
                    "set pull_requests.provider for a self-hosted instance"
                ),
            )
        mismatch = _provider_host_mismatch(provider, remote)
        if mismatch is not None:
            return PullRequestResult(status="skipped", detail=mismatch)
        api_base = config.api_base or default_api_base(provider, remote)
        if api_base is None:
            return PullRequestResult(
                status="skipped",
                detail=(
                    "pull_requests.api_base is required for a self-hosted provider "
                    "(never derive an API host from a spec-controlled remote URL)"
                ),
            )
        if not config.token_ref:
            return PullRequestResult(
                status="error",
                provider=provider,
                detail="pull_requests.token_ref is not configured",
            )

        try:
            token = self._secret_resolver.resolve(config.token_ref).get_secret_value()
        except Exception as exc:
            return PullRequestResult(
                status="error",
                provider=provider,
                detail=get_redactor().redact_text(
                    f"cannot resolve pull request token: {type(exc).__name__}: {exc}"
                ),
            )
        return _Target(provider=provider, remote=remote, api_base=api_base, token=token)

    def _client(self, target: _Target) -> GitHubPullRequests | GitLabPullRequests:
        return _client_for(
            target.provider,
            api_base=target.api_base,
            token=target.token,
            timeout=self._settings.pull_requests.timeout_seconds,
            transport=self._transport,
        )

    @staticmethod
    def _redact_result(result: PullRequestResult) -> PullRequestResult:
        result.detail = get_redactor().redact_text(result.detail)
        if result.url is not None:
            result.url = get_redactor().redact_text(result.url)
        return result


def _client_for(
    provider: ProviderKind,
    *,
    api_base: str,
    token: str,
    timeout: float,
    transport: httpx.AsyncBaseTransport | None,
) -> GitHubPullRequests | GitLabPullRequests:
    if provider == "github":
        return GitHubPullRequests(
            api_base=api_base, token=token, timeout=timeout, transport=transport
        )
    return GitLabPullRequests(api_base=api_base, token=token, timeout=timeout, transport=transport)


def _render_title(template: str, spec: PullRequestSpec) -> str:
    # The settings validator only permits these four fields and rejects format
    # specs/conversions, so this cannot reach object attributes.
    return template.format(
        project_name=spec.project_name,
        project_id=spec.project_id,
        head_branch=spec.head_branch,
        base_branch=spec.base_branch,
    )


def _provider_host_mismatch(provider: ProviderKind, remote: RemoteRepository) -> str | None:
    """Refuse obvious cross-provider misconfiguration for official hosts."""
    if provider == "github" and remote.host.endswith("gitlab.com"):
        return "configured provider github does not match the gitlab.com remote"
    if provider == "gitlab" and remote.host.endswith("github.com"):
        return "configured provider gitlab does not match the github.com remote"
    return None


__all__ = ["PullRequestService"]
