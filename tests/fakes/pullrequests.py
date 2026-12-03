"""Fake pull request manager used by orchestrator and API tests."""

from __future__ import annotations

from devsandbox.pullrequests.interfaces import PullRequestResult, PullRequestSpec


class FakePullRequestManager:
    """Records requests and returns a scriptable result (or raises)."""

    def __init__(self) -> None:
        self.calls: list[PullRequestSpec] = []
        self.result = PullRequestResult(
            status="created",
            provider="github",
            number=7,
            url="https://github.com/acme/project/pull/7",
            detail="pull/merge request created",
        )
        self.error: BaseException | None = None

    async def ensure_pull_request(self, spec: PullRequestSpec) -> PullRequestResult:
        self.calls.append(spec)
        if self.error is not None:
            raise self.error
        return self.result
