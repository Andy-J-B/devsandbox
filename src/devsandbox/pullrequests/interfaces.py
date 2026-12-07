"""Pull/merge request creation contracts (policy-gated, post-push)."""

from __future__ import annotations

from typing import Literal, Protocol, runtime_checkable

from pydantic import BaseModel, SecretStr


class PullRequestSpec(BaseModel):
    """A request to ensure one open pull/merge request exists for a branch."""

    project_id: str
    project_name: str
    repo_url: str
    head_branch: str
    base_branch: str = "main"
    title: str
    staging_commit: str | None = None
    draft: bool = False


class PullRequestResult(BaseModel):
    """Outcome of an idempotent pull/merge request attempt."""

    status: Literal["created", "existing", "ready", "commented", "skipped", "error"] = "skipped"
    provider: str = ""
    number: int | None = None
    url: str | None = None
    detail: str = ""


class SecretResolver(Protocol):
    """Resolves a configured secret reference to a redacted secret value."""

    def resolve(self, secret_ref: str) -> SecretStr: ...


@runtime_checkable
class PullRequestManager(Protocol):
    """Protocol used by the orchestrator to open pull/merge requests."""

    async def ensure_pull_request(self, spec: PullRequestSpec) -> PullRequestResult: ...

    async def mark_ready(self, spec: PullRequestSpec, number: int) -> PullRequestResult: ...

    async def comment(self, spec: PullRequestSpec, number: int, body: str) -> PullRequestResult: ...
