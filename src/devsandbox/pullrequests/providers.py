"""GitHub and GitLab pull/merge request API clients.

The clients are intentionally small and synchronous per call: list open PRs for
the head branch, then create one if none exists.  That makes creation idempotent
across engine restarts without persisting provider state.  Tokens are supplied
per call, sent only to the configured/derived API host, and never logged.
"""

from __future__ import annotations

from typing import Any, Literal
from urllib.parse import quote

import httpx

from ..common.redaction import get_redactor
from .interfaces import PullRequestResult, PullRequestSpec
from .remote import ProviderKind, RemoteRepository

_STATUS_DETAIL_LIMIT = 500


def _redact(text: str) -> str:
    return get_redactor().redact_text(text)


class PullRequestApiError(Exception):
    """Raised internally when a provider API call fails."""


def _error_detail(provider: str, response: httpx.Response) -> str:
    """Return a redacted, bounded provider error description."""
    text = response.text
    try:
        payload = response.json()
    except ValueError:
        payload = None
    if payload is not None:
        text = str(payload)
    text = text[:_STATUS_DETAIL_LIMIT]
    return _redact(f"{provider} API {response.status_code}: {text}")


def _existing_result(
    provider: ProviderKind, number: int | None, url: str | None
) -> PullRequestResult:
    return PullRequestResult(
        status="existing",
        provider=provider,
        number=number,
        url=url,
        detail="an open pull/merge request already exists for this branch",
    )


def _created_result(
    provider: ProviderKind, number: int | None, url: str | None
) -> PullRequestResult:
    return PullRequestResult(
        status="created",
        provider=provider,
        number=number,
        url=url,
        detail="pull/merge request created",
    )


class GitHubPullRequests:
    """GitHub REST v3 client for pull requests."""

    provider: Literal["github"] = "github"

    def __init__(
        self,
        *,
        api_base: str,
        token: str,
        timeout: float,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._api_base = api_base.rstrip("/")
        self._headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        self._timeout = timeout
        self._transport = transport

    async def ensure(self, remote: RemoteRepository, spec: PullRequestSpec) -> PullRequestResult:
        """Return an existing open PR or create one."""
        repo_path = quote(remote.path, safe="/")
        async with httpx.AsyncClient(
            headers=self._headers,
            timeout=self._timeout,
            transport=self._transport,
            follow_redirects=False,
        ) as client:
            try:
                existing = await self._find_open(client, repo_path, remote, spec.head_branch)
            except (httpx.HTTPError, PullRequestApiError, ValueError) as exc:
                return PullRequestResult(
                    status="error",
                    provider=self.provider,
                    detail=_redact(f"github request failed: {type(exc).__name__}: {exc}"),
                )
            if existing is not None:
                return existing

            payload: dict[str, Any] = {
                "title": spec_title(spec),
                "head": spec.head_branch,
                "base": spec.base_branch,
                "body": request_body(spec),
            }
            if spec.draft:
                payload["draft"] = True
            try:
                response = await client.post(
                    f"{self._api_base}/repos/{repo_path}/pulls", json=payload
                )
            except httpx.HTTPError as exc:
                return PullRequestResult(
                    status="error",
                    provider=self.provider,
                    detail=_redact(f"github request failed: {type(exc).__name__}: {exc}"),
                )
            if response.status_code == 422:
                # A concurrent create or an already-open PR: re-check before
                # reporting an error so retries stay idempotent.
                try:
                    existing = await self._find_open(client, repo_path, remote, spec.head_branch)
                except (httpx.HTTPError, PullRequestApiError, ValueError):
                    existing = None
                if existing is not None:
                    return existing
            if response.status_code >= 400:
                return PullRequestResult(
                    status="error",
                    provider=self.provider,
                    detail=_error_detail("github", response),
                )
            data = _json_object(response)
            return _created_result(
                self.provider,
                _optional_int(data.get("number")),
                _optional_str(data.get("html_url")),
            )

    async def mark_ready(
        self, remote: RemoteRepository, spec: PullRequestSpec, number: int
    ) -> PullRequestResult:
        """Clear GitHub's draft flag for an existing pull request."""
        repo_path = quote(remote.path, safe="/")
        async with httpx.AsyncClient(
            headers=self._headers,
            timeout=self._timeout,
            transport=self._transport,
            follow_redirects=False,
        ) as client:
            try:
                response = await client.patch(
                    f"{self._api_base}/repos/{repo_path}/pulls/{number}",
                    json={"draft": False},
                )
            except httpx.HTTPError as exc:
                return PullRequestResult(
                    status="error",
                    provider=self.provider,
                    number=number,
                    detail=_redact(f"github request failed: {type(exc).__name__}: {exc}"),
                )
            if response.status_code >= 400:
                return PullRequestResult(
                    status="error",
                    provider=self.provider,
                    number=number,
                    detail=_error_detail("github", response),
                )
            data = _json_object(response)
            return PullRequestResult(
                status="ready",
                provider=self.provider,
                number=_optional_int(data.get("number")) or number,
                url=_optional_str(data.get("html_url")),
                detail="pull request marked ready for review",
            )

    async def comment(
        self, remote: RemoteRepository, spec: PullRequestSpec, number: int, body: str
    ) -> PullRequestResult:
        """Post a deterministic comment on a pull request."""
        repo_path = quote(remote.path, safe="/")
        async with httpx.AsyncClient(
            headers=self._headers,
            timeout=self._timeout,
            transport=self._transport,
            follow_redirects=False,
        ) as client:
            try:
                response = await client.post(
                    f"{self._api_base}/repos/{repo_path}/issues/{number}/comments",
                    json={"body": body},
                )
            except httpx.HTTPError as exc:
                return PullRequestResult(
                    status="error",
                    provider=self.provider,
                    number=number,
                    detail=_redact(f"github request failed: {type(exc).__name__}: {exc}"),
                )
            if response.status_code >= 400:
                return PullRequestResult(
                    status="error",
                    provider=self.provider,
                    number=number,
                    detail=_error_detail("github", response),
                )
            data = _json_object(response)
            return PullRequestResult(
                status="commented",
                provider=self.provider,
                number=number,
                url=_optional_str(data.get("html_url")),
                detail="pull request comment posted",
            )

    async def _find_open(
        self,
        client: httpx.AsyncClient,
        repo_path: str,
        remote: RemoteRepository,
        head_branch: str,
    ) -> PullRequestResult | None:
        response = await client.get(
            f"{self._api_base}/repos/{repo_path}/pulls",
            params={"head": f"{remote.owner}:{head_branch}", "state": "open"},
        )
        if response.status_code >= 400:
            raise PullRequestApiError(_error_detail("github", response))
        payload = response.json()
        if not isinstance(payload, list):
            return None
        for item in payload:
            if not isinstance(item, dict):
                continue
            head = item.get("head")
            head_ref = head.get("ref") if isinstance(head, dict) else None
            if head_ref not in {head_branch, f"{remote.owner}:{head_branch}"}:
                continue
            head_repo = head.get("repo") if isinstance(head, dict) else None
            head_full_name = head_repo.get("full_name") if isinstance(head_repo, dict) else None
            if isinstance(head_full_name, str) and head_full_name.lower() != remote.path.lower():
                # Same branch name from a fork in the same owner namespace.
                continue
            return _existing_result(
                self.provider,
                _optional_int(item.get("number")),
                _optional_str(item.get("html_url")),
            )
        return None


class GitLabPullRequests:
    """GitLab REST v4 client for merge requests."""

    provider: Literal["gitlab"] = "gitlab"

    def __init__(
        self,
        *,
        api_base: str,
        token: str,
        timeout: float,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._api_base = api_base.rstrip("/")
        self._headers = {"PRIVATE-TOKEN": token}
        self._timeout = timeout
        self._transport = transport

    async def ensure(self, remote: RemoteRepository, spec: PullRequestSpec) -> PullRequestResult:
        """Return an existing open MR or create one."""
        project_id = quote(remote.path, safe="")
        async with httpx.AsyncClient(
            headers=self._headers,
            timeout=self._timeout,
            transport=self._transport,
            follow_redirects=False,
        ) as client:
            try:
                existing = await self._find_open(client, project_id, spec.head_branch)
            except (httpx.HTTPError, PullRequestApiError, ValueError) as exc:
                return PullRequestResult(
                    status="error",
                    provider=self.provider,
                    detail=_redact(f"gitlab request failed: {type(exc).__name__}: {exc}"),
                )
            if existing is not None:
                return existing

            title = spec_title(spec)
            if spec.draft and not title.lower().startswith(("draft:", "wip:")):
                title = f"Draft: {title}"
            payload: dict[str, Any] = {
                "source_branch": spec.head_branch,
                "target_branch": spec.base_branch,
                "title": title,
                "description": request_body(spec),
                "remove_source_branch": False,
            }
            try:
                response = await client.post(
                    f"{self._api_base}/projects/{project_id}/merge_requests", json=payload
                )
            except httpx.HTTPError as exc:
                return PullRequestResult(
                    status="error",
                    provider=self.provider,
                    detail=_redact(f"gitlab request failed: {type(exc).__name__}: {exc}"),
                )
            if response.status_code in {400, 409}:
                try:
                    existing = await self._find_open(client, project_id, spec.head_branch)
                except (httpx.HTTPError, PullRequestApiError, ValueError):
                    existing = None
                if existing is not None:
                    return existing
            if response.status_code >= 400:
                return PullRequestResult(
                    status="error",
                    provider=self.provider,
                    detail=_error_detail("gitlab", response),
                )
            data = _json_object(response)
            return _created_result(
                self.provider,
                _optional_int(data.get("iid")),
                _optional_str(data.get("web_url")),
            )

    async def mark_ready(
        self, remote: RemoteRepository, spec: PullRequestSpec, number: int
    ) -> PullRequestResult:
        """Remove GitLab's ``Draft:``/``WIP:`` title prefix."""
        project_id = quote(remote.path, safe="")
        title = _strip_draft_prefix(spec_title(spec))
        async with httpx.AsyncClient(
            headers=self._headers,
            timeout=self._timeout,
            transport=self._transport,
            follow_redirects=False,
        ) as client:
            try:
                response = await client.put(
                    f"{self._api_base}/projects/{project_id}/merge_requests/{number}",
                    json={"title": title},
                )
            except httpx.HTTPError as exc:
                return PullRequestResult(
                    status="error",
                    provider=self.provider,
                    number=number,
                    detail=_redact(f"gitlab request failed: {type(exc).__name__}: {exc}"),
                )
            if response.status_code >= 400:
                return PullRequestResult(
                    status="error",
                    provider=self.provider,
                    number=number,
                    detail=_error_detail("gitlab", response),
                )
            data = _json_object(response)
            return PullRequestResult(
                status="ready",
                provider=self.provider,
                number=_optional_int(data.get("iid")) or number,
                url=_optional_str(data.get("web_url")),
                detail="merge request marked ready for review",
            )

    async def comment(
        self, remote: RemoteRepository, spec: PullRequestSpec, number: int, body: str
    ) -> PullRequestResult:
        """Post a deterministic note on a merge request."""
        project_id = quote(remote.path, safe="")
        async with httpx.AsyncClient(
            headers=self._headers,
            timeout=self._timeout,
            transport=self._transport,
            follow_redirects=False,
        ) as client:
            try:
                response = await client.post(
                    f"{self._api_base}/projects/{project_id}/merge_requests/{number}/notes",
                    json={"body": body},
                )
            except httpx.HTTPError as exc:
                return PullRequestResult(
                    status="error",
                    provider=self.provider,
                    number=number,
                    detail=_redact(f"gitlab request failed: {type(exc).__name__}: {exc}"),
                )
            if response.status_code >= 400:
                return PullRequestResult(
                    status="error",
                    provider=self.provider,
                    number=number,
                    detail=_error_detail("gitlab", response),
                )
            return PullRequestResult(
                status="commented",
                provider=self.provider,
                number=number,
                detail="merge request note posted",
            )

    async def _find_open(
        self,
        client: httpx.AsyncClient,
        project_id: str,
        head_branch: str,
    ) -> PullRequestResult | None:
        response = await client.get(
            f"{self._api_base}/projects/{project_id}/merge_requests",
            params={"source_branch": head_branch, "state": "opened"},
        )
        if response.status_code >= 400:
            raise PullRequestApiError(_error_detail("gitlab", response))
        payload = response.json()
        if not isinstance(payload, list):
            return None
        for item in payload:
            if not isinstance(item, dict):
                continue
            if item.get("source_branch") != head_branch:
                continue
            return _existing_result(
                self.provider,
                _optional_int(item.get("iid")),
                _optional_str(item.get("web_url")),
            )
        return None


def _json_object(response: httpx.Response) -> dict[str, Any]:
    try:
        payload = response.json()
    except ValueError:
        return {}
    return payload if isinstance(payload, dict) else {}


def _optional_int(value: object) -> int | None:
    return value if isinstance(value, int) else None


def _optional_str(value: object) -> str | None:
    return value if isinstance(value, str) else None


def spec_title(spec: PullRequestSpec) -> str:
    """Return the final PR title (bounded to the provider's practical limit)."""
    return spec.title[:250]


def _strip_draft_prefix(title: str) -> str:
    """Remove one leading ``Draft:`` or ``WIP:`` marker (case-insensitive)."""
    lowered = title.lower()
    for prefix in ("draft:", "wip:"):
        if lowered.startswith(prefix):
            return title[len(prefix) :].lstrip()
    return title


def request_body(spec: PullRequestSpec) -> str:
    """Build a deterministic, redacted body without agent-authored text."""
    commit = spec.staging_commit or "unknown"
    return _redact(
        f"Automated work from DevSandbox project **{spec.project_name}** "
        f"(`{spec.project_id}`).\n\n"
        f"- Source branch: `{spec.head_branch}`\n"
        f"- Target branch: `{spec.base_branch}`\n"
        f"- Latest staging commit: `{commit}`\n\n"
        "Every included task passed independent validation in a fresh container. "
        f"DevSandbox never merges to `{spec.base_branch}`; review the diff and "
        "merge manually when it is safe.\n"
    )
