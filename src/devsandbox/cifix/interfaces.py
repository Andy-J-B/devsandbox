"""Provider protocol used by the CI intake service."""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class CIActionsProvider(Protocol):
    """Read-only GitHub Actions operations needed for intake and verification."""

    async def fetch_run(self, repository: str, run_id: int) -> dict[str, Any]: ...

    async def fetch_repository(self, repository: str) -> dict[str, Any]: ...

    async def list_jobs(self, repository: str, run_id: int) -> list[dict[str, Any]]: ...

    async def fetch_job_log(self, repository: str, job_id: int) -> str: ...

    async def list_runs_for_branch(
        self, repository: str, branch: str, *, per_page: int = 30
    ) -> list[dict[str, Any]]: ...

    async def list_runs_for_sha(self, repository: str, sha: str) -> list[dict[str, Any]]: ...

    async def list_check_runs(self, repository: str, sha: str) -> list[dict[str, Any]]: ...


__all__ = ["CIActionsProvider"]
