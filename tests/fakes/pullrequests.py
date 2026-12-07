"""Fake pull request manager used by orchestrator and API tests."""

from __future__ import annotations

from devsandbox.pullrequests.interfaces import PullRequestResult, PullRequestSpec


class FakePullRequestManager:
    """Records requests and returns a scriptable result (or raises)."""

    def __init__(self) -> None:
        self.calls: list[PullRequestSpec] = []
        self.ready_calls: list[tuple[PullRequestSpec, int]] = []
        self.comments: list[tuple[PullRequestSpec, int, str]] = []
        self.result = PullRequestResult(
            status="created",
            provider="github",
            number=7,
            url="https://github.com/acme/project/pull/7",
            detail="pull/merge request created",
        )
        self.ready_result = PullRequestResult(
            status="ready",
            provider="github",
            number=7,
            url="https://github.com/acme/project/pull/7",
            detail="pull/merge request marked ready for review",
        )
        self.error: BaseException | None = None

    async def ensure_pull_request(self, spec: PullRequestSpec) -> PullRequestResult:
        self.calls.append(spec)
        if self.error is not None:
            raise self.error
        return self.result

    async def mark_ready(self, spec: PullRequestSpec, number: int) -> PullRequestResult:
        self.ready_calls.append((spec, number))
        if self.error is not None:
            raise self.error
        return self.ready_result

    async def comment(self, spec: PullRequestSpec, number: int, body: str) -> PullRequestResult:
        self.comments.append((spec, number, body))
        return PullRequestResult(
            status="commented",
            provider="github",
            number=number,
            detail="comment posted",
        )
