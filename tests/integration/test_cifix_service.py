"""Integration tests for CI failure intake, claim, and repair startup."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from sqlalchemy.ext.asyncio import async_sessionmaker
from tests.fakes.context import FakeContextManager
from tests.fakes.gitmgr import FakeGitManager
from tests.fakes.planner import FakePlanner
from tests.fakes.pullrequests import FakePullRequestManager

from devsandbox.cifix.models import CIFailure, CIFailureStatus, RepairDecision
from devsandbox.cifix.service import CIFixService
from devsandbox.common.time import utcnow
from devsandbox.common.types import ProjectStatus
from devsandbox.config.policy import SecurityPolicy
from devsandbox.db.repositories import CiFailureRepo, ProjectRepo, TaskRepo
from devsandbox.orchestrator.project_service import ProjectService

SHA = "a" * 40
OTHER_SHA = "b" * 40


class FakeProvider:
    """Deterministic GitHub Actions API double."""

    def __init__(self) -> None:
        self.logs: dict[int, str] = {
            7: (
                "##[group]Run pytest -q\n"
                "pytest -q tests/test_app.py\n"
                "##[error]Process completed with exit code 1.\n"
                "FAILED tests/test_app.py::test_health - AssertionError: 500 != 200\n"
            )
        }
        self.jobs: list[dict[str, Any]] = [
            {
                "id": 7,
                "name": "test (3.12)",
                "conclusion": "failure",
                "html_url": "https://github.com/acme/widgets/runs/7",
                "steps": [{"name": "Run tests", "conclusion": "failure"}],
            },
            {
                "id": 8,
                "name": "lint",
                "conclusion": "success",
                "steps": [],
            },
        ]
        self.fetch_run_calls = 0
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
            "created_at": utcnow().isoformat(),
            "head_commit": {"message": "Break the health check"},
        }

    async def fetch_run(self, repository: str, run_id: int) -> dict[str, Any]:
        self.fetch_run_calls += 1
        return dict(self.run, id=run_id)

    async def fetch_repository(self, repository: str) -> dict[str, Any]:
        return {
            "full_name": repository,
            "default_branch": "main",
            "clone_url": f"https://github.com/{repository}.git",
        }

    async def list_runs_for_branch(
        self, repository: str, branch: str, *, per_page: int = 30
    ) -> list[dict[str, Any]]:
        return [self.run]

    async def list_jobs(self, repository: str, run_id: int) -> list[dict[str, Any]]:
        return self.jobs

    async def fetch_job_log(self, repository: str, job_id: int) -> str:
        return self.logs.get(job_id, "")

    async def list_runs_for_sha(self, repository: str, sha: str) -> list[dict[str, Any]]:
        return list(self.sha_runs)

    async def list_check_runs(self, repository: str, sha: str) -> list[dict[str, Any]]:
        return []


def _failure(
    *,
    run_id: int = 12345,
    head_sha: str = SHA,
    head_branch: str = "main",
    base_branch: str = "main",
    delivery_id: str | None = None,
) -> CIFailure:
    return CIFailure(
        repository="acme/widgets",
        repo_url="https://github.com/acme/widgets.git",
        head_repository="acme/widgets",
        run_id=run_id,
        workflow_name="CI",
        workflow_path=".github/workflows/ci.yml",
        event="push",
        conclusion="failure",
        head_branch=head_branch,
        head_sha=head_sha,
        base_branch=base_branch,
        default_branch="main",
        run_url=f"https://github.com/acme/widgets/actions/runs/{run_id}",
        delivery_id=delivery_id,
    )


def _ci_settings(settings: Any, **overrides: Any) -> Any:
    overrides.setdefault("enabled", True)
    overrides.setdefault("allowed_repositories", ["acme/widgets"])
    return settings.model_copy(update={"ci_fix": settings.ci_fix.model_copy(update=overrides)})


def _service(
    maker,
    settings,
    *,
    provider: FakeProvider | None = None,
    projects: ProjectService | None = None,
    data_root=None,
    git: FakeGitManager | None = None,
    pull_requests: FakePullRequestManager | None = None,
) -> CIFixService:
    git = git or FakeGitManager()
    if projects is None:
        projects = ProjectService(
            maker,
            git=git,
            context=FakeContextManager(),
            planner=FakePlanner(),
            policy=SecurityPolicy(settings),
            settings=settings,
        )
    return CIFixService(
        maker,
        projects=projects,
        policy=SecurityPolicy(settings),
        settings=settings,
        provider=provider or FakeProvider(),
        data_root=data_root,
        git=git,
        pull_requests=pull_requests,
    )


async def test_ingest_is_idempotent_by_delivery_and_run(db_engine, settings, tmp_path) -> None:
    maker = async_sessionmaker(bind=db_engine, expire_on_commit=False)
    service = _service(maker, settings, data_root=tmp_path)

    first = await service.ingest(
        _failure(delivery_id="delivery-1"), RepairDecision(action="repair")
    )
    assert first.status == "accepted"

    replay = await service.ingest(
        _failure(delivery_id="delivery-1"), RepairDecision(action="repair")
    )
    assert replay.status == "duplicate"
    assert replay.reason == "duplicate_delivery"
    assert replay.failure_id == first.failure_id

    same_run = await service.ingest(
        _failure(delivery_id="delivery-2"), RepairDecision(action="repair")
    )
    assert same_run.status == "duplicate"
    assert same_run.reason == "duplicate_run"
    assert same_run.failure_id == first.failure_id

    async with maker() as session:
        row = await CiFailureRepo(session).get(first.failure_id)
    assert row is not None
    assert row.status == CIFailureStatus.RECEIVED.value


async def test_ingest_records_policy_ignore_without_queueing(db_engine, settings, tmp_path) -> None:
    maker = async_sessionmaker(bind=db_engine, expire_on_commit=False)
    service = _service(maker, settings, data_root=tmp_path)

    result = await service.ingest(_failure(), RepairDecision(action="ignore", reason="fork_run"))

    async with maker() as session:
        row = await CiFailureRepo(session).get(result.failure_id)
    assert result.status == "ignored"
    assert result.reason == "fork_run"
    assert row is not None
    assert row.status == CIFailureStatus.IGNORED.value


async def test_ingest_enforces_hourly_and_commit_limits(db_engine, settings, tmp_path) -> None:
    maker = async_sessionmaker(bind=db_engine, expire_on_commit=False)
    hourly = _ci_settings(settings, max_repairs_per_hour=1)
    service = _service(maker, hourly, data_root=tmp_path)

    first = await service.ingest(_failure(run_id=1), RepairDecision(action="repair"))
    second = await service.ingest(_failure(run_id=2), RepairDecision(action="repair"))

    assert first.status == "accepted"
    assert second.status == "ignored"
    assert second.reason == "rate_limit_hourly_global"

    commit_service = _service(
        maker,
        _ci_settings(settings, max_repairs_per_hour=0, max_repairs_per_commit=1),
        data_root=tmp_path,
    )
    committed = await commit_service.ingest(
        _failure(run_id=3, head_sha=OTHER_SHA), RepairDecision(action="repair")
    )
    same_commit = await commit_service.ingest(
        _failure(run_id=4, head_sha=OTHER_SHA), RepairDecision(action="repair")
    )

    assert committed.status == "accepted"
    assert same_commit.status == "ignored"
    assert same_commit.reason == "rate_limit_commit"


async def test_dry_run_records_diagnostics_without_creating_a_project(
    db_engine, settings, tmp_path
) -> None:
    maker = async_sessionmaker(bind=db_engine, expire_on_commit=False)
    settings = _ci_settings(settings, dry_run=True)
    service = _service(maker, settings, provider=FakeProvider(), data_root=tmp_path)

    accepted = await service.ingest(_failure(), RepairDecision(action="dry_run"))
    assert await service.process_one(accepted.failure_id) is True

    async with maker() as session:
        row = await CiFailureRepo(session).get(accepted.failure_id)
        project = await ProjectRepo(session).get(f"ci-{accepted.failure_id}")
    assert row is not None
    assert row.status == CIFailureStatus.READY.value, row.reason
    assert row.reason == "dry_run"
    assert row.project_id is None
    assert row.diagnostics_json is not None
    assert row.diagnostics_json["failing_commands"] == ["pytest -q"]
    assert project is None


async def test_worker_claims_and_starts_an_autonomous_repair(db_engine, settings, tmp_path) -> None:
    maker = async_sessionmaker(bind=db_engine, expire_on_commit=False)
    provider = FakeProvider()
    service = _service(maker, settings, provider=provider, data_root=tmp_path)

    accepted = await service.ingest(_failure(), RepairDecision(action="repair"))
    assert await service.process_one() is True

    async with maker() as session:
        row = await CiFailureRepo(session).get(accepted.failure_id)
        project = await ProjectRepo(session).get(f"ci-{accepted.failure_id}")
    assert row is not None
    assert row.status == CIFailureStatus.REPAIRING.value
    assert row.project_id == f"ci-{accepted.failure_id}"
    assert row.fingerprint is not None
    assert provider.fetch_run_calls == 1
    assert project is not None
    assert project.status == ProjectStatus.EXECUTING.value
    assert project.main_branch == "main"
    assert project.base_branch == "main"
    assert project.active_plan_id is not None
    async with maker() as session:
        tasks = await TaskRepo(session).list_for_plan(project.active_plan_id)
    assert len(tasks) == 1
    assert tasks[0].title == "Fix failing CI: CI / test (3.12)"


async def test_supervised_repair_waits_for_approval(db_engine, settings, tmp_path) -> None:
    maker = async_sessionmaker(bind=db_engine, expire_on_commit=False)
    settings = _ci_settings(settings, mode="supervised")
    service = _service(maker, settings, data_root=tmp_path)

    accepted = await service.ingest(_failure(), RepairDecision(action="supervised"))
    assert await service.process_one(accepted.failure_id) is True

    async with maker() as session:
        row = await CiFailureRepo(session).get(accepted.failure_id)
        project = await ProjectRepo(session).get(f"ci-{accepted.failure_id}")
    assert row is not None
    assert row.status == CIFailureStatus.AWAITING_APPROVAL.value
    assert project is not None
    assert project.status == ProjectStatus.AWAITING_APPROVAL.value


async def test_manual_ingest_and_scan_use_the_provider(db_engine, settings, tmp_path) -> None:
    maker = async_sessionmaker(bind=db_engine, expire_on_commit=False)
    settings = _ci_settings(settings, dry_run=True)
    provider = FakeProvider()
    service = _service(maker, settings, provider=provider, data_root=tmp_path)

    accepted = await service.ingest_run("acme/widgets", 12345)
    scanned = await service.scan("acme/widgets", lookback_minutes=60)

    assert accepted.status == "accepted", accepted.reason
    assert [item.status for item in scanned] == ["duplicate"]
    assert scanned[0].failure_id == accepted.failure_id


async def test_manual_ingest_rejects_unlisted_or_malformed_repositories(
    db_engine, settings, tmp_path
) -> None:
    maker = async_sessionmaker(bind=db_engine, expire_on_commit=False)
    service = _service(maker, settings, data_root=tmp_path)

    unlisted = await service.ingest_run("evil/widgets", 12345)
    malformed = await service.ingest_run("not-a-repo", 12345)

    assert unlisted.reason == "repository_not_allowed"
    assert malformed.status == "ignored"


async def test_requeue_stale_returns_abandoned_claims(db_engine, settings, tmp_path) -> None:
    maker = async_sessionmaker(bind=db_engine, expire_on_commit=False)
    service = _service(maker, settings, data_root=tmp_path)
    accepted = await service.ingest(_failure(), RepairDecision(action="repair"))

    async with maker() as session:
        repo = CiFailureRepo(session)
        await repo.update_fields(
            accepted.failure_id,
            status=CIFailureStatus.FETCHING.value,
            claimed_by="dead-worker",
            claimed_at=utcnow() - timedelta(hours=1),
        )
        await session.commit()

    assert await service.requeue_stale() == [accepted.failure_id]

    async with maker() as session:
        row = await CiFailureRepo(session).get(accepted.failure_id)
    assert row is not None
    assert row.status == CIFailureStatus.RECEIVED.value
    assert row.claimed_by is None


VERIFY_SHA = "c" * 40


def _verification_failure(
    *, project_id: str, run_id: int = 999, conclusion: str = "failure"
) -> CIFailure:
    return CIFailure(
        repository="acme/widgets",
        repo_url="https://github.com/acme/widgets.git",
        head_repository="acme/widgets",
        run_id=run_id,
        workflow_name="CI",
        workflow_path=".github/workflows/ci.yml",
        event="push",
        conclusion=conclusion,
        head_branch=f"devsandbox/{project_id}/staging",
        head_sha=VERIFY_SHA,
        base_branch="main",
        default_branch="main",
        run_url=f"https://github.com/acme/widgets/actions/runs/{run_id}",
    )


async def test_verified_repair_marks_the_draft_pr_ready(db_engine, settings, tmp_path) -> None:
    maker = async_sessionmaker(bind=db_engine, expire_on_commit=False)
    provider = FakeProvider()
    provider.sha_runs = [
        {
            "id": 999,
            "head_sha": VERIFY_SHA,
            "conclusion": "success",
            "html_url": "https://github.com/acme/widgets/actions/runs/999",
        }
    ]
    pull_requests = FakePullRequestManager()
    pull_requests.result = pull_requests.result.model_copy(
        update={"url": "https://github.com/acme/widgets/pull/9"}
    )
    git = FakeGitManager()
    service = _service(
        maker,
        settings,
        provider=provider,
        data_root=tmp_path,
        git=git,
        pull_requests=pull_requests,
    )

    accepted = await service.ingest(_failure(), RepairDecision(action="repair"))
    assert await service.process_one(accepted.failure_id) is True
    project_id = f"ci-{accepted.failure_id}"
    async with maker() as session:
        await ProjectRepo(session).transition(
            project_id,
            [ProjectStatus.EXECUTING],
            ProjectStatus.COMPLETED,
            "test repair finished",
        )
        await session.commit()
    git.staging_heads[project_id] = [VERIFY_SHA]

    assert await service.verify_pending() >= 1

    async with maker() as session:
        row = await CiFailureRepo(session).get(accepted.failure_id)
    assert row is not None
    assert row.verification_sha == VERIFY_SHA
    assert row.verification_status == "passed"
    assert row.status == CIFailureStatus.COMPLETED.value
    assert row.reason is None
    assert row.pr_url == "https://github.com/acme/widgets/pull/9"
    assert row.pr_ready_at is not None
    assert pull_requests.calls and pull_requests.calls[0].draft is True
    assert pull_requests.ready_calls and pull_requests.ready_calls[0][1] == 9
    assert pull_requests.comments
    assert VERIFY_SHA in pull_requests.comments[0][2]


async def test_remote_ci_failure_is_terminal_when_continuation_is_disabled(
    db_engine, settings, tmp_path
) -> None:
    maker = async_sessionmaker(bind=db_engine, expire_on_commit=False)
    service = _service(
        maker,
        _ci_settings(settings, max_attempts=1),
        data_root=tmp_path,
    )
    accepted = await service.ingest(_failure(), RepairDecision(action="repair"))
    assert await service.process_one(accepted.failure_id) is True
    project_id = f"ci-{accepted.failure_id}"
    async with maker() as session:
        row = await CiFailureRepo(session).get(accepted.failure_id)
        assert row is not None
        await CiFailureRepo(session).update_fields(
            row.id, verification_sha=VERIFY_SHA, verification_status="pending"
        )
        await session.commit()

    result = await service.handle_verification_webhook(_verification_failure(project_id=project_id))

    assert result is not None
    assert result.status == "accepted"
    async with maker() as session:
        row = await CiFailureRepo(session).get(accepted.failure_id)
    assert row is not None
    assert row.status == CIFailureStatus.FAILED_REMOTE_CI.value
    assert row.verification_status == "failed"
    assert row.verification_attempts == 1
    assert row.reason == "remote_ci_failed"


async def test_remote_ci_failure_starts_one_continuation_repair(
    db_engine, settings, tmp_path
) -> None:
    maker = async_sessionmaker(bind=db_engine, expire_on_commit=False)
    service = _service(
        maker,
        _ci_settings(settings, max_attempts=2),
        data_root=tmp_path,
    )
    accepted = await service.ingest(_failure(), RepairDecision(action="repair"))
    assert await service.process_one(accepted.failure_id) is True
    project_id = f"ci-{accepted.failure_id}"
    async with maker() as session:
        row = await CiFailureRepo(session).get(accepted.failure_id)
        assert row is not None
        await CiFailureRepo(session).update_fields(
            row.id, verification_sha=VERIFY_SHA, verification_status="pending"
        )
        await session.commit()

    result = await service.handle_verification_webhook(_verification_failure(project_id=project_id))

    assert result is not None
    assert result.status == "accepted"
    continuation_id = f"ci-{accepted.failure_id}-r2"
    async with maker() as session:
        row = await CiFailureRepo(session).get(accepted.failure_id)
        project = await ProjectRepo(session).get(continuation_id)
    assert row is not None
    assert row.project_id == continuation_id
    assert row.repair_depth == 1
    assert row.status == CIFailureStatus.REPAIRING.value
    assert row.verification_status is None
    assert row.verification_sha is None
    assert project is not None
    assert project.status == ProjectStatus.EXECUTING.value
