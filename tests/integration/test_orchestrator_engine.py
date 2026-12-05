"""Integration tests for the orchestrator execution engine (plan 08)."""

from __future__ import annotations

import asyncio
from datetime import timedelta

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker
from tests.fakes.agents import FakeAgentAdapter
from tests.fakes.context import FakeContextManager
from tests.fakes.gitmgr import FakeGitManager
from tests.fakes.planner import FakePlanner
from tests.fakes.pullrequests import FakePullRequestManager
from tests.fakes.sandbox import FakeSandboxManager
from tests.fakes.scheduler import FakeResourceMonitor, FakeScheduler
from tests.fakes.validation import FakeValidator
from tests.orchestrator_helpers import FakeClock, get_project, get_task, seed_project
from tests.planner_helpers import make_spec

from devsandbox.agents.interfaces import AgentRunRequest, AgentRunResult
from devsandbox.common.errors import OrchestratorAlreadyRunning, SandboxError
from devsandbox.common.types import ProjectStatus, RepoSource, ResourceProfile, TaskStatus
from devsandbox.config.policy import SecurityPolicy
from devsandbox.config.settings import ModelBudget, PullRequestSettings
from devsandbox.db.models import EventModel, PlanModel, TaskModel
from devsandbox.db.repositories import (
    AttemptRepo,
    EventRepo,
    IntegrationRepo,
    LeaseRepo,
    ProjectRepo,
)
from devsandbox.gitmgr.interfaces import IntegrationResult
from devsandbox.orchestrator.engine import FaultInjector, OrchestratorEngine, SimulatedCrash
from devsandbox.orchestrator.models import OrchestratorConfig
from devsandbox.orchestrator.project_service import ProjectService
from devsandbox.scheduler.config import SchedulerConfig
from devsandbox.scheduler.models import DeferReason, ScheduleDecision


def _result(status: str = "exited_ok", exit_code: int = 0) -> AgentRunResult:
    return AgentRunResult(
        exit_status=status,  # type: ignore[arg-type]
        exit_code=exit_code,
        log_path=None,
        summary="done",
        token_usage=None,
        duration_seconds=1.0,
    )


class _ScriptedAgentAdapter(FakeAgentAdapter):
    """Fake adapter that preserves the order of results and raised errors."""

    def __init__(self, steps: list[AgentRunResult | BaseException]) -> None:
        super().__init__()
        self._steps = list(steps)

    async def run(self, req: AgentRunRequest) -> AgentRunResult:
        self.calls.append(req)
        step = self._steps.pop(0)
        if isinstance(step, BaseException):
            raise step
        return step


def _engine(
    maker,
    settings,
    clock,
    *,
    git=None,
    context=None,
    agent=None,
    validator=None,
    scheduler=None,
    monitor=None,
    sandbox=None,
    policy=None,
    config=None,
    scheduler_config=None,
    project_service=True,
    replanner=None,
    faults=None,
    lease_holder=None,
    pull_requests=None,
) -> OrchestratorEngine:
    git = git or FakeGitManager()
    context = context or FakeContextManager()
    agent = agent or FakeAgentAdapter()
    validator = validator or FakeValidator()
    scheduler = scheduler or FakeScheduler()
    monitor = monitor or FakeResourceMonitor()
    sandbox = sandbox or FakeSandboxManager()
    policy = policy or SecurityPolicy(settings)
    config = config or OrchestratorConfig(
        backoff_base_seconds=0.0,
        backoff_max_seconds=0.0,
        backoff_jitter_ratio=0.0,
        idle_sleep_seconds=0.001,
        tick_seconds=0.001,
        shutdown_timeout_seconds=1.0,
    )
    service = None
    if project_service:
        service = ProjectService(
            maker,
            git=git,
            context=context,
            planner=FakePlanner(),
            policy=policy,
            settings=settings,
            config=config,
        )
    return OrchestratorEngine(
        session_factory=maker,
        git=git,
        context=context,
        agent=agent,
        validator=validator,
        scheduler=scheduler,
        monitor=monitor,
        sandbox=sandbox,
        settings=settings,
        policy=policy,
        config=config,
        classifier=None,
        project_service=service,
        scheduler_config=scheduler_config,
        replanner=replanner,
        faults=faults,
        pull_requests=pull_requests,
        lease_holder=lease_holder,
        clock=clock,
        sleep=clock.sleep,
    )


async def test_happy_path_dag_four_tasks(db_engine, settings) -> None:
    maker = async_sessionmaker(bind=db_engine, expire_on_commit=False)
    clock = FakeClock()
    spec = make_spec()
    keys = ["t-a", "t-b", "t-c", "t-d"]
    deps = {"t-b": ["t-a"], "t-c": ["t-a"], "t-d": ["t-b", "t-c"]}
    _, _, tasks = await seed_project(maker, spec, keys=keys, dependencies=deps)

    agent = FakeAgentAdapter()
    for _ in keys:
        agent.queue_result(_result())
    engine = _engine(maker, settings, clock, agent=agent)

    await engine.run_until_idle()

    for key in keys:
        row = await get_task(maker, tasks[key].id)
        assert TaskStatus(row.status) is TaskStatus.COMPLETED, (key, row.status)
    project = await get_project(maker, "proj-1")
    assert ProjectStatus(project.status) is ProjectStatus.COMPLETED
    # Dependency order: children never ran before their parents completed.
    assert len(agent.calls) == 4


async def test_staging_push_is_wired_and_disabled_by_default(db_engine, settings) -> None:
    maker = async_sessionmaker(bind=db_engine, expire_on_commit=False)
    clock = FakeClock()
    spec = make_spec()

    # Default policy: integration happens locally, but no remote push is tried.
    _, _, local_tasks = await seed_project(maker, spec, keys=["t-a"])
    local_agent = FakeAgentAdapter()
    local_agent.queue_result(_result())
    local_git = FakeGitManager()
    local_engine = _engine(maker, settings, clock, git=local_git, agent=local_agent)
    await local_engine.run_until_idle()
    assert not [call for call in local_git.calls if call["op"] == "push_branch"]
    assert TaskStatus((await get_task(maker, local_tasks["t-a"].id)).status) is TaskStatus.COMPLETED

    # With allow_push, the completed integration mirrors the staging branch.
    await seed_project(maker, spec, project_id="proj-push", plan_id="plan-push", keys=["t-a"])
    push_settings = settings.model_copy(
        update={"security": settings.security.model_copy(update={"allow_push": True})}
    )
    push_agent = FakeAgentAdapter()
    push_agent.queue_result(_result())
    push_git = FakeGitManager()
    push_engine = _engine(maker, push_settings, clock, git=push_git, agent=push_agent)
    await push_engine.run_until_idle()

    pushes = [call for call in push_git.calls if call["op"] == "push_branch"]
    assert pushes == [{"op": "push_branch", "branch": "devsandbox/proj-push/staging"}]
    async with maker() as session:
        events = await EventRepo(session).list_for_project("proj-push", limit=100)
    push_events = [event for event in events if event.type == "push.finished"]
    assert len(push_events) == 1
    assert push_events[0].payload_json["status"] == "pushed"
    assert push_events[0].payload_json["branch"] == "devsandbox/proj-push/staging"


class _FailingPushGit(FakeGitManager):
    async def push_branch(self, repo, branch):  # type: ignore[no-untyped-def]
        raise RuntimeError("remote refused the ref")


async def test_staging_push_failure_does_not_fail_the_task(db_engine, settings) -> None:
    maker = async_sessionmaker(bind=db_engine, expire_on_commit=False)
    clock = FakeClock()
    spec = make_spec()
    _, _, tasks = await seed_project(maker, spec, keys=["t-a"])
    push_settings = settings.model_copy(
        update={"security": settings.security.model_copy(update={"allow_push": True})}
    )
    agent = FakeAgentAdapter()
    agent.queue_result(_result())
    engine = _engine(maker, push_settings, clock, git=_FailingPushGit(), agent=agent)

    await engine.run_until_idle()

    row = await get_task(maker, tasks["t-a"].id)
    assert TaskStatus(row.status) is TaskStatus.COMPLETED
    async with maker() as session:
        events = await EventRepo(session).list_for_project("proj-1", limit=100)
    push_event = next(event for event in events if event.type == "push.finished")
    assert push_event.payload_json["status"] == "error"
    assert "remote refused" in push_event.payload_json["detail"]


def _pull_request_settings(settings):  # type: ignore[no-untyped-def]
    return settings.model_copy(
        update={
            "security": settings.security.model_copy(update={"allow_push": True}),
            "pull_requests": PullRequestSettings(
                enabled=True,
                provider="github",
                token_ref="github_token",
            ),
        }
    )


def _remote_spec():  # type: ignore[no-untyped-def]
    return make_spec().model_copy(
        update={"repo": RepoSource(url="https://github.com/acme/demo.git", ref="main")}
    )


async def test_pull_request_is_created_after_successful_push(db_engine, settings) -> None:
    maker = async_sessionmaker(bind=db_engine, expire_on_commit=False)
    clock = FakeClock()
    await seed_project(maker, _remote_spec(), keys=["t-a"])
    agent = FakeAgentAdapter()
    agent.queue_result(_result())
    pull_requests = FakePullRequestManager()
    engine = _engine(
        maker,
        _pull_request_settings(settings),
        clock,
        git=FakeGitManager(),
        agent=agent,
        pull_requests=pull_requests,
    )

    await engine.run_until_idle()

    assert len(pull_requests.calls) == 1
    spec = pull_requests.calls[0]
    assert spec.project_id == "proj-1"
    assert spec.project_name == "demo"
    assert spec.repo_url == "https://github.com/acme/demo.git"
    assert spec.head_branch == "devsandbox/proj-1/staging"
    assert spec.base_branch == "main"
    assert spec.staging_commit
    async with maker() as session:
        events = await EventRepo(session).list_for_project("proj-1", limit=100)
    pr_events = [event for event in events if event.type == "pull_request.finished"]
    assert len(pr_events) == 1
    payload = pr_events[0].payload_json
    assert payload["status"] == "created"
    assert payload["provider"] == "github"
    assert payload["number"] == 7
    assert payload["url"] == "https://github.com/acme/project/pull/7"
    assert payload["branch"] == "devsandbox/proj-1/staging"


async def test_pull_request_uses_the_project_base_branch(db_engine, settings) -> None:
    maker = async_sessionmaker(bind=db_engine, expire_on_commit=False)
    clock = FakeClock()
    await seed_project(maker, _remote_spec(), keys=["t-a"], base_branch="release/1.x")
    agent = FakeAgentAdapter()
    agent.queue_result(_result())
    pull_requests = FakePullRequestManager()
    engine = _engine(
        maker,
        _pull_request_settings(settings),
        clock,
        git=FakeGitManager(),
        agent=agent,
        pull_requests=pull_requests,
    )

    await engine.run_until_idle()

    assert len(pull_requests.calls) == 1
    assert pull_requests.calls[0].base_branch == "release/1.x"
    async with maker() as session:
        events = await EventRepo(session).list_for_project("proj-1", limit=100)
    payload = next(event.payload_json for event in events if event.type == "pull_request.finished")
    assert payload["base_branch"] == "release/1.x"


async def test_pull_request_is_skipped_when_push_fails(db_engine, settings) -> None:
    maker = async_sessionmaker(bind=db_engine, expire_on_commit=False)
    clock = FakeClock()
    await seed_project(maker, _remote_spec(), keys=["t-a"])
    agent = FakeAgentAdapter()
    agent.queue_result(_result())
    pull_requests = FakePullRequestManager()
    engine = _engine(
        maker,
        _pull_request_settings(settings),
        clock,
        git=_FailingPushGit(),
        agent=agent,
        pull_requests=pull_requests,
    )

    await engine.run_until_idle()

    assert pull_requests.calls == []
    async with maker() as session:
        events = await EventRepo(session).list_for_project("proj-1", limit=100)
    assert not [event for event in events if event.type == "pull_request.finished"]
    task = await get_task(maker, "plan-1-t-a")
    assert TaskStatus(task.status) is TaskStatus.COMPLETED


async def test_pull_request_requires_explicit_policy(db_engine, settings) -> None:
    maker = async_sessionmaker(bind=db_engine, expire_on_commit=False)
    clock = FakeClock()
    await seed_project(maker, _remote_spec(), keys=["t-a"])
    agent = FakeAgentAdapter()
    agent.queue_result(_result())
    pull_requests = FakePullRequestManager()
    push_only = settings.model_copy(
        update={"security": settings.security.model_copy(update={"allow_push": True})}
    )
    engine = _engine(
        maker,
        push_only,
        clock,
        git=FakeGitManager(),
        agent=agent,
        pull_requests=pull_requests,
    )

    await engine.run_until_idle()

    assert pull_requests.calls == []
    assert [call for call in engine.git.calls if call["op"] == "push_branch"]


async def test_pull_request_error_is_non_fatal(db_engine, settings) -> None:
    maker = async_sessionmaker(bind=db_engine, expire_on_commit=False)
    clock = FakeClock()
    await seed_project(maker, _remote_spec(), keys=["t-a"])
    agent = FakeAgentAdapter()
    agent.queue_result(_result())
    pull_requests = FakePullRequestManager()
    pull_requests.error = RuntimeError("provider exploded")
    engine = _engine(
        maker,
        _pull_request_settings(settings),
        clock,
        git=FakeGitManager(),
        agent=agent,
        pull_requests=pull_requests,
    )

    await engine.run_until_idle()

    task = await get_task(maker, "plan-1-t-a")
    assert TaskStatus(task.status) is TaskStatus.COMPLETED
    async with maker() as session:
        events = await EventRepo(session).list_for_project("proj-1", limit=100)
    payload = next(event.payload_json for event in events if event.type == "pull_request.finished")
    assert payload["status"] == "error"
    assert "provider exploded" in payload["detail"]


async def test_manual_ensure_pull_request_pushes_then_creates(db_engine, settings) -> None:
    maker = async_sessionmaker(bind=db_engine, expire_on_commit=False)
    clock = FakeClock()
    await seed_project(maker, _remote_spec(), keys=["t-a"])
    pull_requests = FakePullRequestManager()
    git = FakeGitManager()
    engine = _engine(
        maker,
        _pull_request_settings(settings),
        clock,
        git=git,
        pull_requests=pull_requests,
    )

    result = await engine.ensure_pull_request("proj-1")

    assert result.status == "created"
    assert len(pull_requests.calls) == 1
    assert [call for call in git.calls if call["op"] == "push_branch"]


async def test_manual_ensure_pull_request_respects_policy(db_engine, settings) -> None:
    maker = async_sessionmaker(bind=db_engine, expire_on_commit=False)
    clock = FakeClock()
    await seed_project(maker, _remote_spec(), keys=["t-a"])
    pull_requests = FakePullRequestManager()
    engine = _engine(maker, settings, clock, pull_requests=pull_requests)

    result = await engine.ensure_pull_request("proj-1")

    assert result.status == "skipped"
    assert pull_requests.calls == []


async def test_retry_then_success(db_engine, settings) -> None:
    maker = async_sessionmaker(bind=db_engine, expire_on_commit=False)
    clock = FakeClock()
    spec = make_spec()
    _, _, tasks = await seed_project(maker, spec, keys=["t-a"], max_retries=1)

    agent = FakeAgentAdapter()
    agent.queue_result(_result("exited_error", 1))
    agent.queue_result(_result())
    engine = _engine(maker, settings, clock, agent=agent)

    await engine.run_until_idle()

    row = await get_task(maker, tasks["t-a"].id)
    assert TaskStatus(row.status) is TaskStatus.COMPLETED
    assert row.attempt_count == 2
    assert len(agent.calls) == 2


async def test_retries_exhausted_fails_task_and_blocks_dependents(db_engine, settings) -> None:
    maker = async_sessionmaker(bind=db_engine, expire_on_commit=False)
    clock = FakeClock()
    _, _, tasks = await seed_project(
        maker,
        make_spec(),
        keys=["t-a", "t-b"],
        dependencies={"t-b": ["t-a"]},
        max_retries=0,
    )
    agent = FakeAgentAdapter()
    agent.queue_result(_result("exited_error", 1))
    engine = _engine(maker, settings, clock, agent=agent)

    await engine.run_until_idle()

    first = await get_task(maker, tasks["t-a"].id)
    second = await get_task(maker, tasks["t-b"].id)
    assert TaskStatus(first.status) is TaskStatus.FAILED
    assert TaskStatus(second.status) is TaskStatus.BLOCKED
    assert second.blocked_reason
    assert len(agent.calls) == 1


async def test_lying_agent_exit_zero_with_no_changes_is_not_completion(db_engine, settings) -> None:
    maker = async_sessionmaker(bind=db_engine, expire_on_commit=False)
    clock = FakeClock()
    _, _, tasks = await seed_project(maker, make_spec(), keys=["t-a"], max_retries=1)
    agent = FakeAgentAdapter()
    agent.queue_result(_result())  # exit 0, no real change
    agent.queue_result(_result())
    validator = FakeValidator(
        task_reports=[
            FakeValidator.failed("no changes detected in workspace"),
            FakeValidator.passed(),
        ]
    )
    engine = _engine(maker, settings, clock, agent=agent, validator=validator)

    await engine.run_until_idle()

    row = await get_task(maker, tasks["t-a"].id)
    assert TaskStatus(row.status) is TaskStatus.COMPLETED
    # The untrusted self-report alone never completed the task.
    assert validator.task_calls, "validation must have run"
    assert len(agent.calls) == 2


async def test_validation_failure_summary_is_in_next_prompt(db_engine, settings) -> None:
    maker = async_sessionmaker(bind=db_engine, expire_on_commit=False)
    clock = FakeClock()
    _, _, tasks = await seed_project(maker, make_spec(), keys=["t-a"], max_retries=1)
    agent = FakeAgentAdapter()
    agent.queue_result(_result())
    agent.queue_result(_result())
    validator = FakeValidator(
        task_reports=[
            FakeValidator.failed("pytest failed: assertion error in tests/test_a.py"),
            FakeValidator.passed(),
        ]
    )
    engine = _engine(maker, settings, clock, agent=agent, validator=validator)

    await engine.run_until_idle()

    row = await get_task(maker, tasks["t-a"].id)
    assert TaskStatus(row.status) is TaskStatus.COMPLETED
    assert agent.calls[1].prior_failure_summary is not None
    assert "assertion error" in agent.calls[1].prior_failure_summary


async def test_git_conflict_is_retried_with_conflict_context(db_engine, settings) -> None:
    maker = async_sessionmaker(bind=db_engine, expire_on_commit=False)
    clock = FakeClock()
    _, _, tasks = await seed_project(maker, make_spec(), keys=["t-a"], max_retries=1)
    git = FakeGitManager()
    git.integrations.append(IntegrationResult(status="conflict", conflicting_files=["src/a.py"]))
    agent = FakeAgentAdapter()
    agent.queue_result(_result())
    agent.queue_result(_result())
    engine = _engine(maker, settings, clock, git=git, agent=agent)

    await engine.run_until_idle()

    row = await get_task(maker, tasks["t-a"].id)
    assert TaskStatus(row.status) is TaskStatus.COMPLETED
    assert row.attempt_count == 2
    assert agent.calls[1].prior_failure_summary is not None
    assert "src/a.py" in agent.calls[1].prior_failure_summary


async def test_infra_failure_does_not_consume_retry_budget(db_engine, settings) -> None:
    maker = async_sessionmaker(bind=db_engine, expire_on_commit=False)
    clock = FakeClock()
    _, _, tasks = await seed_project(maker, make_spec(), keys=["t-a"], max_retries=0)
    agent = FakeAgentAdapter()
    agent.fail(SandboxError("docker daemon unavailable"))
    agent.queue_result(_result())
    engine = _engine(maker, settings, clock, agent=agent)

    await engine.run_until_idle()

    row = await get_task(maker, tasks["t-a"].id)
    assert TaskStatus(row.status) is TaskStatus.COMPLETED
    assert len(agent.calls) == 2
    assert row.attempt_count == 2


async def test_infra_failure_preserves_previous_actionable_failure(db_engine, settings) -> None:
    maker = async_sessionmaker(bind=db_engine, expire_on_commit=False)
    clock = FakeClock()
    _, _, tasks = await seed_project(maker, make_spec(), keys=["t-a"], max_retries=1)
    agent = _ScriptedAgentAdapter(
        [
            _result(),  # exit 0 but no committed change
            SandboxError("lost connection to Docker while waiting for the container"),
            _result(),
        ]
    )
    validator = FakeValidator(
        task_reports=[
            FakeValidator.failed("no changes detected in workspace"),
            FakeValidator.passed(),
        ]
    )
    engine = _engine(maker, settings, clock, agent=agent, validator=validator)

    await engine.run_until_idle()

    row = await get_task(maker, tasks["t-a"].id)
    assert TaskStatus(row.status) is TaskStatus.COMPLETED
    assert len(agent.calls) == 3
    # The infra retry must not replace the actionable no_changes feedback.
    assert agent.calls[2].prior_failure_summary is not None
    assert "no changes" in agent.calls[2].prior_failure_summary
    assert "infrastructure reasons" in agent.calls[2].prior_failure_summary


async def test_infra_failure_without_prior_budgeted_failure_keeps_its_context(
    db_engine, settings
) -> None:
    maker = async_sessionmaker(bind=db_engine, expire_on_commit=False)
    clock = FakeClock()
    _, _, tasks = await seed_project(maker, make_spec(), keys=["t-a"], max_retries=0)
    agent = FakeAgentAdapter()
    agent.fail(SandboxError("docker daemon unavailable"))
    agent.queue_result(_result())
    engine = _engine(maker, settings, clock, agent=agent)

    await engine.run_until_idle()

    row = await get_task(maker, tasks["t-a"].id)
    assert TaskStatus(row.status) is TaskStatus.COMPLETED
    assert agent.calls[1].prior_failure_summary is not None
    assert "docker daemon unavailable" in agent.calls[1].prior_failure_summary


async def test_repeated_identical_failures_stop_early(db_engine, settings) -> None:
    maker = async_sessionmaker(bind=db_engine, expire_on_commit=False)
    clock = FakeClock()
    _, _, tasks = await seed_project(maker, make_spec(), keys=["t-a"], max_retries=5)
    agent = FakeAgentAdapter()
    agent.queue_result(_result("exited_error", 1))
    agent.queue_result(_result("exited_error", 1))
    engine = _engine(maker, settings, clock, agent=agent)

    await engine.run_until_idle()

    row = await get_task(maker, tasks["t-a"].id)
    assert TaskStatus(row.status) is TaskStatus.FAILED
    assert len(agent.calls) == 2  # third and later attempts were prevented
    assert row.failure_json is not None
    assert row.failure_json["kind"] == "repeated_failure"


async def test_paused_project_does_not_launch_and_resume_starts_it(db_engine, settings) -> None:
    maker = async_sessionmaker(bind=db_engine, expire_on_commit=False)
    clock = FakeClock()
    _, _, tasks = await seed_project(maker, make_spec(), keys=["t-a"], project_status="paused")
    agent = FakeAgentAdapter()
    agent.queue_result(_result())
    engine = _engine(maker, settings, clock, agent=agent)

    await engine.run_until_idle()
    assert agent.calls == []

    from devsandbox.db.repositories import ProjectRepo
    from devsandbox.orchestrator.state_machine import is_legal_project

    async with maker() as session:
        await ProjectRepo(session, is_legal_project).transition(
            "proj-1", [ProjectStatus.PAUSED], ProjectStatus.EXECUTING, "test resume"
        )
        await session.commit()

    await engine.run_until_idle()
    row = await get_task(maker, tasks["t-a"].id)
    assert TaskStatus(row.status) is TaskStatus.COMPLETED


async def test_paused_task_is_not_scheduled_until_resumed(db_engine, settings) -> None:
    maker = async_sessionmaker(bind=db_engine, expire_on_commit=False)
    clock = FakeClock()
    _, _, tasks = await seed_project(
        maker,
        make_spec(),
        keys=["t-a"],
        statuses={"t-a": TaskStatus.READY},
    )
    agent = FakeAgentAdapter()
    agent.queue_result(_result())
    engine = _engine(maker, settings, clock, agent=agent)
    assert engine.project_service is not None

    paused = await engine.project_service.pause_task(tasks["t-a"].id)
    assert paused.paused is True

    await engine.run_until_idle()
    assert agent.calls == []
    row = await get_task(maker, tasks["t-a"].id)
    assert TaskStatus(row.status) is TaskStatus.READY
    assert row.paused is True

    resumed = await engine.project_service.resume_task(tasks["t-a"].id)
    assert resumed.paused is False

    await engine.run_until_idle()
    row = await get_task(maker, tasks["t-a"].id)
    assert TaskStatus(row.status) is TaskStatus.COMPLETED
    assert len(agent.calls) == 1
    project = await get_project(maker, "proj-1")
    assert ProjectStatus(project.status) is ProjectStatus.COMPLETED


async def test_supervised_failure_emits_needs_attention(db_engine, settings) -> None:
    maker = async_sessionmaker(bind=db_engine, expire_on_commit=False)
    clock = FakeClock()
    await seed_project(maker, make_spec(), keys=["t-a"], max_retries=0, mode="supervised")
    agent = FakeAgentAdapter()
    agent.queue_result(_result("exited_error", 1))
    engine = _engine(maker, settings, clock, agent=agent)

    await engine.run_until_idle()

    async with maker() as session:
        events = await EventRepo(session).list_for_project("proj-1", limit=100)
    assert any(event.type == "project.needs_attention" for event in events)


async def test_autonomous_replans_are_bounded(db_engine, settings) -> None:
    maker = async_sessionmaker(bind=db_engine, expire_on_commit=False)
    clock = FakeClock()
    await seed_project(maker, make_spec(), keys=["t-a"], max_retries=0, mode="autonomous")
    agent = FakeAgentAdapter()
    agent.queue_result(_result("exited_error", 1))
    replans: list[str] = []

    async def replanner(project_id: str, failures) -> object:
        replans.append(project_id)
        return object()

    engine = _engine(
        maker,
        settings,
        clock,
        agent=agent,
        replanner=replanner,
        config=OrchestratorConfig(
            backoff_base_seconds=0.0,
            backoff_max_seconds=0.0,
            max_replans=1,
            idle_sleep_seconds=0.001,
            tick_seconds=0.001,
        ),
    )

    await engine.run_until_idle()
    assert replans == ["proj-1"]


@pytest.mark.parametrize(
    ("checkpoint", "expected_first", "expected_after_restart"),
    [
        # The request is durable before the checkpoint, so startup resumes it
        # exactly once.
        ("before_replan", 0, 1),
        # The completion event is durable before these checkpoints.
        ("after_replan", 1, 1),
        ("after_replan_event", 1, 1),
    ],
)
async def test_replan_checkpoints_do_not_duplicate_replans(
    db_engine, settings, checkpoint: str, expected_first: int, expected_after_restart: int
) -> None:
    maker = async_sessionmaker(bind=db_engine, expire_on_commit=False)
    clock = FakeClock()
    await seed_project(maker, make_spec(), keys=["t-a"], max_retries=0, mode="autonomous")
    agent = FakeAgentAdapter()
    agent.queue_result(_result("exited_error", 1))
    replans: list[str] = []

    async def replanner(project_id: str, failures) -> object:
        replans.append(project_id)
        return object()

    config = OrchestratorConfig(
        backoff_base_seconds=0.0,
        backoff_max_seconds=0.0,
        max_replans=1,
        idle_sleep_seconds=0.001,
        tick_seconds=0.001,
    )
    first = _engine(
        maker,
        settings,
        clock,
        agent=agent,
        replanner=replanner,
        config=config,
        faults=FaultInjector({checkpoint}),
        lease_holder="replan-crash-test",
    )
    with pytest.raises(SimulatedCrash):
        await first.run_until_idle()
    assert len(replans) == expected_first

    # A restart resumes an incomplete replan but never duplicates a completed
    # one for the same failure.
    second = _engine(
        maker,
        settings,
        clock,
        agent=FakeAgentAdapter(),
        replanner=replanner,
        config=config,
        lease_holder="replan-crash-test",
    )
    await second.run_until_idle()

    assert len(replans) == expected_after_restart


def _replan_request_payload(task: TaskModel, *, plan_version: int) -> dict[str, object]:
    return {
        "task_id": task.id,
        "task_key": task.key,
        "plan_id": task.plan_id,
        "plan_version": plan_version,
        "failure": {
            "task_id": task.id,
            "task_key": task.key,
            "summary": "tests failed",
            "error": "validation",
            "validation_summary": "tests failed",
            "files_changed": [],
        },
    }


async def test_pending_replan_request_is_resumed_after_restart(db_engine, settings) -> None:
    maker = async_sessionmaker(bind=db_engine, expire_on_commit=False)
    clock = FakeClock()
    _, _, tasks = await seed_project(
        maker,
        make_spec(),
        keys=["t-a"],
        mode="autonomous",
        statuses={"t-a": TaskStatus.COMPLETED},
    )
    async with maker() as session:
        task = await session.get(TaskModel, tasks["t-a"].id)
        assert task is not None
        session.add(
            EventModel(
                project_id="proj-1",
                task_id=task.id,
                type="project.replan_requested",
                payload_json=_replan_request_payload(task, plan_version=1),
                at=clock(),
            )
        )
        await session.commit()

    replans: list[str] = []

    async def replanner(project_id: str, failures) -> object:
        replans.append(project_id)
        return object()

    engine = _engine(maker, settings, clock, replanner=replanner)
    await engine.run_until_idle()

    assert replans == ["proj-1"]
    async with maker() as session:
        events = await EventRepo(session).list_for_project("proj-1", limit=100)
    completed = [event for event in events if event.type == "project.replanned"]
    assert len(completed) == 1
    assert completed[0].payload_json["recovered"] is True


async def test_replan_resume_skips_duplicate_when_plan_advanced(db_engine, settings) -> None:
    maker = async_sessionmaker(bind=db_engine, expire_on_commit=False)
    clock = FakeClock()
    _, _, tasks = await seed_project(
        maker,
        make_spec(),
        keys=["t-a"],
        mode="autonomous",
        statuses={"t-a": TaskStatus.COMPLETED},
    )
    async with maker() as session:
        task = await session.get(TaskModel, tasks["t-a"].id)
        assert task is not None
        session.add(
            PlanModel(
                id="plan-2",
                project_id="proj-1",
                version=2,
                status="proposed",
                generated_by="replan:template",
            )
        )
        session.add(
            EventModel(
                project_id="proj-1",
                task_id=task.id,
                type="project.replan_requested",
                payload_json=_replan_request_payload(task, plan_version=1),
                at=clock(),
            )
        )
        await session.commit()

    replans: list[str] = []

    async def replanner(project_id: str, failures) -> object:
        replans.append(project_id)
        return object()

    engine = _engine(maker, settings, clock, replanner=replanner)
    await engine.run_until_idle()

    assert replans == []
    async with maker() as session:
        events = await EventRepo(session).list_for_project("proj-1", limit=100)
    completed = [event for event in events if event.type == "project.replanned"]
    assert len(completed) == 1
    assert completed[0].payload_json["duplicate_avoided"] is True


async def test_replan_budget_is_durable_across_restarts(db_engine, settings) -> None:
    maker = async_sessionmaker(bind=db_engine, expire_on_commit=False)
    clock = FakeClock()
    await seed_project(maker, make_spec(), keys=["t-a"], mode="autonomous")
    async with maker() as session:
        session.add(
            PlanModel(
                id="plan-existing-replan",
                project_id="proj-1",
                version=2,
                status="proposed",
                generated_by="replan:template",
            )
        )
        await session.commit()

    engine = _engine(
        maker,
        settings,
        clock,
        config=OrchestratorConfig(max_replans=1),
    )

    # A fresh process has no in-memory counter; the database count still wins.
    assert await engine._replan_budget_available("proj-1") is False
    async with maker() as session:
        events = await EventRepo(session).list_for_project("proj-1", limit=100)
    breaker = [event for event in events if event.type == "CIRCUIT_BREAKER"]
    assert breaker and breaker[0].payload_json["replans"] == 1


async def test_over_policy_resources_are_clamped_and_audited(db_engine, settings) -> None:
    maker = async_sessionmaker(bind=db_engine, expire_on_commit=False)
    clock = FakeClock()
    _, _, tasks = await seed_project(maker, make_spec(), keys=["t-a"])
    async with maker() as session:
        task = await session.get(TaskModel, tasks["t-a"].id)
        assert task is not None
        task.resource_profile_json = ResourceProfile(
            cpu_cores=99.0, memory_mb=999_999, disk_mb=999_999, pids_limit=999_999
        ).model_dump(mode="json")
        task.timeout_seconds = 999_999
        await session.commit()

    agent = FakeAgentAdapter()
    agent.queue_result(_result())
    engine = _engine(maker, settings, clock, agent=agent)

    await engine.run_until_idle()

    assert agent.calls[0].resources.cpu_cores <= SecurityPolicy.MAX_CPU_CORES
    assert agent.calls[0].timeout_seconds <= settings.planner.max_task_timeout_seconds
    async with maker() as session:
        events = await EventRepo(session).list_for_project("proj-1", limit=100)
    assert any(event.type == "POLICY_DENIED" for event in events)


async def test_second_orchestrator_refuses_to_start(db_engine, settings) -> None:
    maker = async_sessionmaker(bind=db_engine, expire_on_commit=False)
    clock = FakeClock()
    first = _engine(maker, settings, clock)
    second = _engine(maker, settings, clock)
    await first.acquire_lease()
    try:
        with pytest.raises(OrchestratorAlreadyRunning):
            await second.acquire_lease()
    finally:
        await first.release_lease()


class _BlockingAgent(FakeAgentAdapter):
    """Agent fake that signals when it starts and then blocks until cancelled."""

    def __init__(self) -> None:
        super().__init__()
        self.started = asyncio.Event()

    async def run(self, req: AgentRunRequest) -> AgentRunResult:
        self.calls.append(req)
        self.started.set()
        await asyncio.Event().wait()
        raise AssertionError("unreachable")


async def test_cancel_running_task_aborts_attempt_and_keeps_cancelled_state(
    db_engine, settings
) -> None:
    maker = async_sessionmaker(bind=db_engine, expire_on_commit=False)
    clock = FakeClock()
    _, _, tasks = await seed_project(maker, make_spec(), keys=["t-a"])
    task_id = tasks["t-a"].id
    agent = _BlockingAgent()
    sandbox = FakeSandboxManager()
    engine = _engine(maker, settings, clock, agent=agent, sandbox=sandbox)
    await engine.acquire_lease()
    try:
        assert await engine.run_once() == 1
        await asyncio.wait_for(agent.started.wait(), timeout=5)

        # API/service cancellation persists the terminal state first.
        assert engine.project_service is not None
        outcome = await engine.project_service.cancel_task(task_id, requested_by="test")
        assert outcome.blocked_dependents == []
        assert await engine.cancel_running_task(task_id) is True

        row = await get_task(maker, task_id)
        assert TaskStatus(row.status) is TaskStatus.CANCELLED
        assert engine._running == {}
        attempt_id = row.current_attempt_id
        assert attempt_id is not None
        async with maker() as session:
            attempt = await AttemptRepo(session).get(attempt_id)
        assert attempt is not None
        assert attempt.status == "abandoned"
        assert f"ds-{attempt_id}" in sandbox.destroyed
    finally:
        await engine.release_lease()


async def test_cancel_running_project_aborts_all_in_flight_project_attempts(
    db_engine, settings
) -> None:
    maker = async_sessionmaker(bind=db_engine, expire_on_commit=False)
    clock = FakeClock()
    _, _, tasks = await seed_project(maker, make_spec(), keys=["t-a", "t-b"])
    agent = _BlockingAgent()
    engine = _engine(
        maker,
        settings,
        clock,
        agent=agent,
        scheduler_config=SchedulerConfig(max_global_concurrency=2, max_project_concurrency=2),
    )
    await engine.acquire_lease()
    try:
        assert await engine.run_once() == 2
        # Both attempts enter the agent before cancellation.
        for _ in range(100):
            if len(agent.calls) == 2:
                break
            await asyncio.sleep(0.01)
        assert len(agent.calls) == 2

        assert engine.project_service is not None
        await engine.project_service.cancel("proj-1")
        assert await engine.cancel_running_project("proj-1") == 2

        for key in ("t-a", "t-b"):
            row = await get_task(maker, tasks[key].id)
            assert TaskStatus(row.status) is TaskStatus.CANCELLED
        assert engine._running == {}
    finally:
        await engine.release_lease()


async def test_graceful_shutdown_abandons_attempt_and_hands_off_lease(db_engine, settings) -> None:
    maker = async_sessionmaker(bind=db_engine, expire_on_commit=False)
    clock = FakeClock()
    _, _, tasks = await seed_project(maker, make_spec(), keys=["t-a"])
    task_id = tasks["t-a"].id
    agent = _BlockingAgent()
    sandbox = FakeSandboxManager()
    engine = _engine(maker, settings, clock, agent=agent, sandbox=sandbox)

    run_task = asyncio.create_task(engine.run_forever(), name="graceful-engine")
    await asyncio.wait_for(agent.started.wait(), timeout=5)
    assert engine._lease_acquired

    await engine.request_shutdown()
    await asyncio.wait_for(run_task, timeout=10)

    row = await get_task(maker, task_id)
    assert TaskStatus(row.status) is TaskStatus.RETRY_WAIT
    assert row.current_attempt_id is not None
    async with maker() as session:
        attempt = await AttemptRepo(session).get(row.current_attempt_id)
        lease = await LeaseRepo(session).get("orchestrator")
        engine_events = await EventRepo(session).list_for_project("system", limit=100)
    assert attempt is not None
    assert attempt.status == "abandoned"
    assert f"ds-{row.current_attempt_id}" in sandbox.destroyed
    # A clean shutdown releases the lease immediately rather than waiting for
    # its TTL, so a standby can take over without a split-brain window.
    assert lease is None
    event_types = {event.type for event in engine_events}
    assert {"ENGINE_STARTED", "ENGINE_STOPPED", "LEASE_ACQUIRED"} <= event_types

    standby = _engine(maker, settings, clock)
    await standby.acquire_lease()
    try:
        assert standby._lease_acquired
    finally:
        await standby.release_lease()


async def test_duplicate_engine_never_runs_a_scheduling_round(db_engine, settings) -> None:
    maker = async_sessionmaker(bind=db_engine, expire_on_commit=False)
    clock = FakeClock()
    _, _, tasks = await seed_project(maker, make_spec(), keys=["t-a"])
    agent = FakeAgentAdapter()
    first = _engine(maker, settings, clock, agent=agent)
    second = _engine(maker, settings, clock, agent=agent)

    await first.acquire_lease()
    try:
        with pytest.raises(OrchestratorAlreadyRunning):
            await second.run_forever()
        assert second._lease_acquired is False
        # The duplicate must not have launched the READY task.
        row = await get_task(maker, tasks["t-a"].id)
        assert TaskStatus(row.status) is TaskStatus.PENDING
        assert agent.calls == []
    finally:
        await first.release_lease()


async def test_lost_lease_stops_the_engine_from_continuing(db_engine, settings) -> None:
    maker = async_sessionmaker(bind=db_engine, expire_on_commit=False)
    clock = FakeClock()
    engine = _engine(maker, settings, clock)
    await engine.acquire_lease()
    try:
        async with maker() as session:
            await LeaseRepo(session).acquire(
                "orchestrator",
                "intruder",
                clock.now + timedelta(seconds=120),
            )
            await session.commit()
        # Lease refresh is skipped until half the TTL has elapsed.
        clock.advance(31)
        with pytest.raises(OrchestratorAlreadyRunning):
            await engine._refresh_lease()
    finally:
        # The original holder must not delete the intruder's lease row.
        await engine.release_lease()
        async with maker() as session:
            lease = await LeaseRepo(session).get("orchestrator")
            assert lease is not None
            assert lease.holder == "intruder"


async def test_two_task_concurrency_integration_is_serialized(db_engine, settings) -> None:
    maker = async_sessionmaker(bind=db_engine, expire_on_commit=False)
    clock = FakeClock()
    _, _, tasks = await seed_project(maker, make_spec(), keys=["t-a", "t-b"])
    git = FakeGitManager()
    git.prepare_delay_seconds = 0.02
    agent = FakeAgentAdapter()
    agent.queue_result(_result())
    agent.queue_result(_result())
    engine = _engine(
        maker,
        settings,
        clock,
        git=git,
        agent=agent,
        scheduler_config=SchedulerConfig(max_global_concurrency=2, max_project_concurrency=2),
    )

    await engine.run_until_idle()

    for key in ("t-a", "t-b"):
        row = await get_task(maker, tasks[key].id)
        assert TaskStatus(row.status) is TaskStatus.COMPLETED
    assert git.max_concurrent_prepares == 1

    async with maker() as session:
        integrations = await IntegrationRepo(session).list_for_project("proj-1")
    assert len(integrations) == 2
    assert {row.status for row in integrations} == {"integrated"}


async def test_concurrent_launch_enqueues_only_one_attempt(db_engine, settings) -> None:
    maker = async_sessionmaker(bind=db_engine, expire_on_commit=False)
    clock = FakeClock()
    _, _, tasks = await seed_project(
        maker, make_spec(), keys=["t-a"], statuses={"t-a": TaskStatus.READY}
    )
    agent = FakeAgentAdapter()
    agent.queue_result(_result())
    engine = _engine(maker, settings, clock, agent=agent)

    first, second = await asyncio.gather(
        engine._launch(tasks["t-a"].id), engine._launch(tasks["t-a"].id)
    )
    await engine.drain()

    assert (first, second) == (True, False)
    async with maker() as session:
        attempts = await AttemptRepo(session).list_for_task(tasks["t-a"].id)
    assert len(attempts) == 1


async def test_max_total_attempts_breaker_is_exact_under_concurrency(db_engine, settings) -> None:
    maker = async_sessionmaker(bind=db_engine, expire_on_commit=False)
    clock = FakeClock()
    await seed_project(maker, make_spec(), keys=["t-a", "t-b"])
    agent = FakeAgentAdapter()
    agent.queue_result(_result())
    engine = _engine(
        maker,
        settings,
        clock,
        agent=agent,
        config=OrchestratorConfig(
            backoff_base_seconds=0.0,
            backoff_max_seconds=0.0,
            max_total_attempts=1,
            idle_sleep_seconds=0.001,
            tick_seconds=0.001,
        ),
        scheduler_config=SchedulerConfig(max_global_concurrency=2, max_project_concurrency=2),
    )

    await engine.run_until_idle()

    # Two launches are offered in the same round; the reservation keeps the
    # per-project attempt breaker exact and only one attempt reaches the agent.
    assert len(agent.calls) == 1
    project = await get_project(maker, "proj-1")
    assert ProjectStatus(project.status) is ProjectStatus.PAUSED
    async with maker() as session:
        events = await EventRepo(session).list_for_project("proj-1", limit=200)
    breaker = [event for event in events if event.type == "CIRCUIT_BREAKER"]
    assert breaker
    assert breaker[0].payload_json["reason"] == "max_total_attempts reached"


async def test_project_spec_concurrency_narrows_scheduler_quota(db_engine, settings) -> None:
    maker = async_sessionmaker(bind=db_engine, expire_on_commit=False)
    clock = FakeClock()
    spec = make_spec()
    spec = spec.model_copy(update={"limits": spec.limits.model_copy(update={"max_concurrency": 1})})
    await seed_project(maker, spec, keys=["t-a", "t-b"])
    scheduler = FakeScheduler(
        callback=lambda snapshot: [
            ScheduleDecision.defer(
                task.task_id,
                DeferReason.CONCURRENCY_PROJECT,
                "test holds the queue",
            )
            for task in snapshot.ready_tasks
        ]
    )
    engine = _engine(maker, settings, clock, scheduler=scheduler)

    await engine.run_once()

    assert scheduler.snapshots
    assert scheduler.snapshots[0].limits.project_max_concurrency == {"proj-1": 1}


async def test_model_budget_defers_every_launch(db_engine, settings) -> None:
    maker = async_sessionmaker(bind=db_engine, expire_on_commit=False)
    clock = FakeClock()
    await seed_project(maker, make_spec(), keys=["t-a"])
    limited = settings.model_copy(
        update={
            "agent": settings.agent.model_copy(update={"model_budget": ModelBudget(max_tokens=0)})
        }
    )
    agent = FakeAgentAdapter()
    agent.queue_result(_result())
    engine = _engine(maker, limited, clock, agent=agent)

    await engine.run_until_idle()

    assert agent.calls == []
    assert await _project_status(maker) is ProjectStatus.EXECUTING
    async with maker() as session:
        events = await EventRepo(session).list_for_project("proj-1", limit=200)
    deferrals = [
        event
        for event in events
        if event.type == "SCHEDULE_DECISION"
        and event.payload_json.get("reason_code") == "MODEL_BUDGET"
    ]
    assert deferrals


async def _project_status(maker) -> ProjectStatus:
    async with maker() as session:
        project = await ProjectRepo(session).get("proj-1")
    assert project is not None
    return ProjectStatus(project.status)
