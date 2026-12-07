"""Integration tests for CI repair project submission and planner override."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import async_sessionmaker
from tests.fakes.context import FakeContextManager
from tests.fakes.gitmgr import FakeGitManager
from tests.fakes.planner import FakePlanner
from tests.planner_helpers import make_spec

from devsandbox.cifix.models import CIDiagnostics
from devsandbox.cifix.planner import RepairPlanner
from devsandbox.common.types import ProjectMode, RepoSource
from devsandbox.config.policy import SecurityPolicy
from devsandbox.db.repositories import ProjectRepo
from devsandbox.orchestrator.models import OrchestratorConfig
from devsandbox.orchestrator.project_service import ProjectService

SHA = "a" * 40


def _service(maker, settings, *, planner=None) -> ProjectService:
    return ProjectService(
        maker,
        git=FakeGitManager(),
        context=FakeContextManager(),
        planner=planner or FakePlanner(),
        policy=SecurityPolicy(settings),
        settings=settings,
        config=OrchestratorConfig(),
    )


def _diagnostics() -> CIDiagnostics:
    return CIDiagnostics(
        failure_id="fail-1",
        repository="acme/widgets",
        run_url="https://github.com/acme/widgets/actions/runs/12345",
        workflow_name="CI",
        event="push",
        conclusion="failure",
        head_branch="main",
        head_sha=SHA,
        base_branch="release/1.x",
        error_excerpt="FAILED tests/test_app.py::test_health - AssertionError",
        failing_commands=["pytest -q tests/test_app.py"],
        fingerprint="f" * 64,
    )


async def test_submit_project_pins_exact_commit_and_keeps_branch_names(db_engine, settings) -> None:
    maker = async_sessionmaker(bind=db_engine, expire_on_commit=False)
    service = _service(maker, settings)
    spec = make_spec().model_copy(
        update={"repo": RepoSource(url="https://github.com/acme/widgets.git", ref=SHA)}
    )

    project = await service.submit_project(
        spec,
        project_id="ci-fail-1",
        main_branch="main",
        base_branch="release/1.x",
    )

    assert project.main_branch == "main"
    assert project.base_branch == "release/1.x"
    assert project.staging_branch == "devsandbox/ci-fail-1/staging"

    async with maker() as session:
        stored = await ProjectRepo(session).get("ci-fail-1")
    assert stored is not None
    assert stored.main_branch == "main"
    assert stored.base_branch == "release/1.x"


async def test_normal_submission_keeps_base_branch_null(db_engine, settings) -> None:
    maker = async_sessionmaker(bind=db_engine, expire_on_commit=False)
    service = _service(maker, settings)

    project = await service.submit_project(make_spec(), project_id="proj-1")

    assert project.main_branch == "main"
    assert project.base_branch is None


async def test_plan_accepts_a_repair_planner_override(db_engine, settings) -> None:
    maker = async_sessionmaker(bind=db_engine, expire_on_commit=False)
    default_planner = FakePlanner()
    service = _service(maker, settings, planner=default_planner)
    await service.submit_project(make_spec(), project_id="proj-1")
    await service.analyze("proj-1")

    plan = await service.plan("proj-1", planner=RepairPlanner(_diagnostics()))

    assert plan.status.value == "proposed"
    assert len(plan.tasks) == 1
    assert plan.tasks[0].title == "Fix failing CI: CI / workflow"
    assert default_planner.requests == []


async def test_autonomous_repair_override_auto_approves(db_engine, settings) -> None:
    maker = async_sessionmaker(bind=db_engine, expire_on_commit=False)
    service = _service(maker, settings)
    spec = make_spec().model_copy(update={"mode": ProjectMode.AUTONOMOUS})
    await service.submit_project(spec, project_id="proj-1")
    await service.analyze("proj-1")

    plan = await service.plan("proj-1", planner=RepairPlanner(_diagnostics()))

    assert plan.status.value == "active"
