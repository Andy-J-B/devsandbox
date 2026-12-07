"""Minimal GitHub Actions client for CI repair intake and verification.

The client is read-only.  It never sends the token anywhere except the
configured API host, and it drops ``Authorization`` whenever a job-log request
is redirected to signed storage.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import quote, urljoin, urlsplit

import httpx

from ..common.redaction import Redactor, get_redactor
from ..common.types import host_matches_allowlist

_REDIRECT_STATUSES = {301, 302, 303, 307, 308}
_ERROR_DETAIL_LIMIT = 500
_JOB_LIMIT = 100


class GitHubActionsError(Exception):
    """Raised when a GitHub Actions API request fails or is unsafe."""


class GitHubActionsClient:
    """Read-only GitHub Actions REST client with strict redirect handling."""

    def __init__(
        self,
        *,
        api_base: str,
        token: str,
        timeout: float,
        transport: httpx.AsyncBaseTransport | None = None,
        max_log_bytes: int = 262_144,
        max_log_lines: int = 5_000,
        redirect_hosts: list[str] | None = None,
        redactor: Redactor | None = None,
    ) -> None:
        self._api_base = api_base.rstrip("/")
        self._token = token
        self._timeout = timeout
        self._transport = transport
        self._max_log_bytes = max_log_bytes
        self._max_log_lines = max_log_lines
        self._redirect_hosts = redirect_hosts or [
            "api.github.com",
            "github.com",
            "*.githubusercontent.com",
            "*.blob.core.windows.net",
            "pipelines.actions.githubusercontent.com",
        ]
        self._redactor = redactor or get_redactor()

    @property
    def _api_headers(self) -> dict[str, str]:
        return {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {self._token}",
            "X-GitHub-Api-Version": "2022-11-28",
        }

    def _redact(self, text: str) -> str:
        return self._redactor.redact_text(text)[:_ERROR_DETAIL_LIMIT]

    async def fetch_run(self, repository: str, run_id: int) -> dict[str, Any]:
        """Return one workflow run."""
        return await self._get_json(f"/repos/{_repo_path(repository)}/actions/runs/{run_id}")

    async def fetch_repository(self, repository: str) -> dict[str, Any]:
        """Return repository metadata (used for the default branch and clone URL)."""
        return await self._get_json(f"/repos/{_repo_path(repository)}")

    async def list_jobs(self, repository: str, run_id: int) -> list[dict[str, Any]]:
        """Return the latest jobs for a workflow run (bounded to 100)."""
        payload = await self._get_json(
            f"/repos/{_repo_path(repository)}/actions/runs/{run_id}/jobs",
            params={"filter": "latest", "per_page": _JOB_LIMIT},
        )
        jobs = payload.get("jobs")
        if not isinstance(jobs, list):
            return []
        return [job for job in jobs if isinstance(job, dict)][:_JOB_LIMIT]

    async def fetch_job_log(self, repository: str, job_id: int) -> str:
        """Fetch a job log, following at most one allowlisted redirect.

        The API redirects to signed object storage.  The redirect request never
        includes the GitHub token.  Output is capped by ``max_log_bytes``; the
        caller normalizes, redacts, and line-caps it.
        """
        url = f"{self._api_base}/repos/{_repo_path(repository)}/actions/jobs/{job_id}/logs"
        async with httpx.AsyncClient(
            timeout=self._timeout,
            transport=self._transport,
            follow_redirects=False,
        ) as client:
            response = await client.send(
                client.build_request("GET", url, headers=self._api_headers),
                stream=True,
            )
            try:
                if response.status_code in _REDIRECT_STATUSES:
                    location = response.headers.get("location")
                    if not location:
                        raise GitHubActionsError("github log redirect has no location")
                    redirected = urljoin(str(response.url), location)
                    if not self._redirect_allowed(redirected):
                        raise GitHubActionsError(
                            f"github log redirect host is not allowed: {_host_label(redirected)}"
                        )
                    await response.aclose()
                    response = await client.send(
                        client.build_request(
                            "GET",
                            redirected,
                            headers={"Accept": "text/plain"},
                        ),
                        stream=True,
                    )
                    if response.status_code in _REDIRECT_STATUSES:
                        raise GitHubActionsError("github log request redirected more than once")
                if response.status_code >= 400:
                    detail = await self._read_response(response, max_bytes=_ERROR_DETAIL_LIMIT)
                    raise GitHubActionsError(
                        f"github log request failed ({response.status_code}): "
                        f"{self._redact(detail)}"
                    )
                return await self._read_response(response, max_bytes=self._max_log_bytes)
            finally:
                await response.aclose()

    async def list_runs_for_sha(self, repository: str, sha: str) -> list[dict[str, Any]]:
        """Return recent workflow runs whose head SHA is ``sha``."""
        payload = await self._get_json(
            f"/repos/{_repo_path(repository)}/actions/runs",
            params={"head_sha": sha, "per_page": 30},
        )
        runs = payload.get("workflow_runs")
        if not isinstance(runs, list):
            return []
        return [run for run in runs if isinstance(run, dict)]

    async def list_runs_for_branch(
        self, repository: str, branch: str, *, per_page: int = 30
    ) -> list[dict[str, Any]]:
        """Return recent workflow runs for one branch (newest first)."""
        payload = await self._get_json(
            f"/repos/{_repo_path(repository)}/actions/runs",
            params={"branch": branch, "per_page": max(1, min(per_page, 100))},
        )
        runs = payload.get("workflow_runs")
        if not isinstance(runs, list):
            return []
        return [run for run in runs if isinstance(run, dict)]

    async def list_check_runs(self, repository: str, sha: str) -> list[dict[str, Any]]:
        """Return check runs for a commit."""
        payload = await self._get_json(
            f"/repos/{_repo_path(repository)}/commits/{quote(sha, safe='')}/check-runs"
        )
        runs = payload.get("check_runs")
        if not isinstance(runs, list):
            return []
        return [run for run in runs if isinstance(run, dict)]

    async def _get_json(self, path: str, *, params: dict[str, Any] | None = None) -> dict[str, Any]:
        url = f"{self._api_base}{path}"
        async with httpx.AsyncClient(
            headers=self._api_headers,
            timeout=self._timeout,
            transport=self._transport,
            follow_redirects=False,
        ) as client:
            try:
                response = await client.get(url, params=params)
            except httpx.HTTPError as exc:
                raise GitHubActionsError(f"github request failed: {type(exc).__name__}") from exc
        if response.status_code >= 400:
            raise GitHubActionsError(
                f"github request failed ({response.status_code}): {self._redact(response.text)}"
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise GitHubActionsError("github response was not JSON") from exc
        if not isinstance(payload, dict):
            raise GitHubActionsError("github response was not a JSON object")
        return payload

    def _redirect_allowed(self, url: str) -> bool:
        parts = urlsplit(url)
        if parts.scheme != "https" or parts.hostname is None:
            return False
        port = parts.port or 443
        return host_matches_allowlist(parts.hostname, port, self._redirect_hosts)

    async def _read_response(self, response: httpx.Response, *, max_bytes: int) -> str:
        chunks: list[bytes] = []
        total = 0
        async for chunk in response.aiter_bytes():
            remaining = max_bytes - total
            if remaining <= 0:
                break
            if len(chunk) > remaining:
                chunks.append(chunk[:remaining])
                total = max_bytes
                break
            chunks.append(chunk)
            total += len(chunk)
        raw = b"".join(chunks)
        if raw.startswith(b"PK\x03\x04"):
            raise GitHubActionsError("compressed github log archives are not supported")
        text = raw.decode("utf-8", errors="replace")
        lines = text.splitlines()
        if len(lines) > self._max_log_lines:
            head = self._max_log_lines * 2 // 3
            tail = self._max_log_lines - head
            text = "\n".join(
                [
                    *lines[:head],
                    f"[... {len(lines) - self._max_log_lines} lines omitted ...]",
                    *lines[-tail:],
                ]
            )
        return text


def _repo_path(repository: str) -> str:
    if repository.count("/") != 1:
        raise GitHubActionsError(f"invalid repository: {repository!r}")
    return quote(repository, safe="/")


def _host_label(url: str) -> str:
    parts = urlsplit(url)
    return parts.hostname or "<unknown>"


__all__ = ["GitHubActionsClient", "GitHubActionsError"]
