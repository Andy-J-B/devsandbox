"""End-to-end security coverage for the CI repair seam (plan 13).

The test drives the public webhook, the repair planner, the real execution
engine with fakes, staging integration, draft-PR creation, and the signed
verification webhook in one flow.  It is intentionally host-side: no Docker,
GitHub, or LLM is contacted.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from datetime import UTC, datetime
from typing import Any

import httpx
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import async_sessionmaker
from tests.api_helpers import make_app, make_container, make_settings
from tests.fakes.agents import FakeAgentAdapter
from tests.fakes.context import FakeContextManager
from tests.fakes.gitmgr import FakeGitManager
from tests.fakes.planner import FakePlanner
from tests.fakes.pullrequests import FakePullRequestManager
from tests.fakes.sandbox import FakeSandboxManager
from tests.fakes.scheduler import FakeResourceMonitor, FakeScheduler
from tests.fakes.validation import FakeValidator
from tests.orchestrator_helpers import FakeClock

from devsandbox.agents.interfaces import AgentRunResult
from devsandbox.cifix.models import CIFailureStatus
from devsandbox.cifix.service import CIFixService
from devsandbox.common.types import ProjectStatus
from devsandbox.config.policy import SecurityPolicy
from devsandbox.config.settings import CIFixSettings
from devsandbox.db.repositories import CiFailureRepo, ProjectRepo
from devsandbox.orchestrator.engine import OrchestratorEngine
from devsandbox.orchestrator.models import OrchestratorConfig
from devsandbox.orchestrator.project_service import ProjectService

WEBHOOK_SECRET = "e2e-webhook-secret"
SHA = "a" * 40
VERIFY_SHA = "b" * 40


class _Provider:
    """Deterministic GitHub Actions API double."""

    def __init__(self) -> None:
        self.sha_runs: list[dict[str, Any]] = []
        self.run = {
            "id": 12345,
            "run_attempt": 1,
            "name": "CI",
            "path": ".github/workflows/ci.yml",
            "event": "push",
            "conclusion": "failure",
            "head_branch": "main",
            "head_sha": SHA,
            "html_url": "https://github.com/acme/widgets/actions/runs/12345",
            "head_repository": {"full_name": "acme/widgets"},
            "created_at": datetime.now(UTC).isoformat(),
        }

    async def fetch_repository(self, repository: str) -> dict[str, Any]:
        return {
            "full_name": repository,
            "default_branch": "main",
            "clone_url": f"https://github.com/{repository}.git",
        }

    async def fetch_run(self, repository: str, run_id: int) -> dict[str, Any]:
        return dict(self.run, id=run_id)

    async def list_runs_for_branch(
        self, repository: str, branch: str, *, per_page: int = 30
    ) -> list[dict[str, Any]]:
        return [self.run]

    async def list_jobs(self, repository: str, run_id: int) -> list[dict[str, Any]]:
        return [
            {
                "id": 7,
                "name": "test (3.12)",
                "conclusion": "failure",
                "steps": [{"name": "Run tests", "conclusion": "failure"}],
            }
        ]

    async def fetch_job_log(self, repository: str, job_id: int) -> str:
        return (
            "##[group]Run pytest -q\n"
            "pytest -q tests/test_app.py\n"
            "##[error]Process completed with exit code 1.\n"
            "FAILED tests/test_app.py::test_health - AssertionError: 500 != 200\n"
        )

    async def list_runs_for_sha(self, repository: str, sha: str) -> list[dict[str, Any]]:
        return list(self.sha_runs)

    async def list_check_runs(self, repository: str, sha: str) -> list[dict[str, Any]]:
        return []


def _settings(tmp_path):
    return make_settings(str(tmp_path / "data")).model_copy(
        update={
            "ci_fix": CIFixSettings(
                enabled=True,
                allowed_repositories=["acme/widgets"],
                token_ref="unused-token-ref",
                webhook_secret_ref="unused-webhook-ref",
                mode="autonomous",
                dry_run=False,
            )
        }
    )


def _payload(
    *,
    run_id: int = 12345,
    sha: str = SHA,
    branch: str = "main",
    conclusion: str = "failure",
) -> dict[str, Any]:
    return {
        "action": "completed",
        "repository": {
            "full_name": "acme/widgets",
            "default_branch": "main",
            "clone_url": "https://github.com/acme/widgets.git",
        },
        "workflow_run": {
            "id": run_id,
            "run_attempt": 1,
            "name": "CI",
            "path": ".github/workflows/ci.yml",
            "event": "push",
            "conclusion": conclusion,
            "head_branch": branch,
            "head_sha": sha,
            "html_url": f"https://github.com/acme/widgets/actions/runs/{run_id}",
            "head_repository": {"full_name": "acme/widgets"},
        },
    }


def _headers(body: bytes, *, event: str = "workflow_run") -> dict[str, str]:
    signature = "sha256=" + hmac.new(WEBHOOK_SECRET.encode(), body, hashlib.sha256).hexdigest()
    return {
        "Content-Type": "application/json",
        "X-GitHub-Event": event,
        "X-GitHub-Delivery": "e2e-delivery",
        "X-Hub-Signature-256": signature,
    }


def _engine(
    maker,
    settings,
    git: FakeGitManager,
    projects: ProjectService,
    agent: FakeAgentAdapter,
    clock: FakeClock,
) -> OrchestratorEngine:
    context = FakeContextManager()
    config = OrchestratorConfig(
        backoff_base_seconds=0.0,
        backoff_max_seconds=0.0,
        backoff_jitter_ratio=0.0,
        idle_sleep_seconds=0.001,
        tick_seconds=0.001,
        shutdown_timeout_seconds=1.0,
    )
    return OrchestratorEngine(
        session_factory=maker,
        git=git,
        context=context,
        agent=agent,
        validator=FakeValidator(),
        scheduler=FakeScheduler(),
        monitor=FakeResourceMonitor(),
        sandbox=FakeSandboxManager(),
        settings=settings,
        policy=SecurityPolicy(settings),
        config=config,
        project_service=projects,
        clock=clock,
        sleep=clock.sleep,
    )


async def test_full_webhook_to_draft_pr_to_verification_flow(db_engine, tmp_path) -> None:
    maker = async_sessionmaker(bind=db_engine, expire_on_commit=False)
    settings = _settings(tmp_path)
    git = FakeGitManager()
    context = FakeContextManager()
    pull_requests = FakePullRequestManager()
    provider = _Provider()
    policy = SecurityPolicy(settings)
    projects = ProjectService(
        maker,
        git=git,
        context=context,
        planner=FakePlanner(),
        policy=policy,
        settings=settings,
    )
    service = CIFixService(
        maker,
        projects=projects,
        policy=policy,
        settings=settings,
        provider=provider,
        data_root=tmp_path,
        git=git,
        pull_requests=pull_requests,
    )
    container = make_container(
        settings=settings,
        session_factory=maker,
        git=git,
        context=context,
        ci_fix=service,
        ci_webhook_secret=SecretStr(WEBHOOK_SECRET),
    )

    transport = httpx.ASGITransport(app=make_app(container))
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        body = json.dumps(_payload()).encode()
        accepted = await client.post("/v1/ci/github/webhook", content=body, headers=_headers(body))
        assert accepted.status_code == 202, accepted.text
        failure_id = accepted.json()["failure_id"]

        # The worker processes the exact failed run and creates one repair task.
        assert await service.process_one(failure_id) is True
        project_id = f"ci-{failure_id}"

        clock = FakeClock()
        agent = FakeAgentAdapter()
        agent.queue_result(
            AgentRunResult(
                exit_status="exited_ok",
                exit_code=0,
                log_path=None,
                summary="fixed the health check",
                token_usage=None,
                duration_seconds=1.0,
            )
        )
        engine = _engine(maker, settings, git, projects, agent, clock)
        await engine.run_until_idle()

        async with maker() as session:
            project = await ProjectRepo(session).get(project_id)
        assert project is not None
        assert project.status == ProjectStatus.COMPLETED.value
        # The fake integration commit is not a SHA; pin a realistic staging head
        # so the signed verification webhook can pass payload validation.
        git.staging_heads[project_id] = [VERIFY_SHA]
        staging_sha = await git.staging_head(await projects.repo_handle(project_id))
        assert staging_sha
        # No PR is opened while the task is still running.
        assert pull_requests.calls == []

        # Completing the project opens one draft PR and records the staging SHA.
        assert await service.verify_pending() >= 1
        assert len(pull_requests.calls) == 1
        assert pull_requests.calls[0].draft is True
        async with maker() as session:
            row = await CiFailureRepo(session).get(failure_id)
        assert row is not None
        assert row.verification_status == "running"
        assert row.verification_sha == staging_sha
        assert row.pr_url

        # The signed verification webhook is correlated by the exact SHA and
        # marks the draft PR ready with a redacted comment.
        provider.sha_runs = [
            {
                "id": 999,
                "head_sha": staging_sha,
                "conclusion": "success",
                "html_url": "https://github.com/acme/widgets/actions/runs/999",
            }
        ]
        verification_body = json.dumps(
            _payload(
                run_id=999,
                sha=staging_sha,
                branch=f"devsandbox/{project_id}/staging",
                conclusion="success",
            )
        ).encode()
        verified = await client.post(
            "/v1/ci/github/webhook", content=verification_body, headers=_headers(verification_body)
        )
        assert verified.status_code == 202, verified.text
        assert verified.json()["failure_id"] == failure_id

    async with maker() as session:
        row = await CiFailureRepo(session).get(failure_id)
    assert row is not None
    assert row.status == CIFailureStatus.COMPLETED.value
    assert row.verification_status == "passed"
    assert row.pr_ready_at is not None
    assert pull_requests.ready_calls and pull_requests.ready_calls[0][1] == 7
    assert pull_requests.comments
    assert staging_sha in pull_requests.comments[0][2]
