"""Production wiring for the API/CLI (plan 10).

The container is intentionally the only place that knows about concrete
implementations.  Tests can provide the same :class:`AppContainer` with fakes,
which keeps every route unit-testable without Docker or an LLM.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import docker
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from ..agents.fake import FakeScriptAdapter
from ..agents.interfaces import AgentAdapter
from ..agents.models import UsageLimiter
from ..agents.opencode import OpenCodeAdapter
from ..agents.secrets import SecretProvider
from ..agents.usage import SqlUsageStore
from ..audit.shipper import AuditShipper
from ..audit.sinks import AuditSink, JsonlFileSink, WebhookSink
from ..cifix.github import GitHubActionsClient
from ..cifix.service import CIFixService, CIFixWorker
from ..common.types import RepoHandle
from ..config.policy import SecurityPolicy
from ..config.settings import DevSandboxSettings, get_settings
from ..context.manager import ContextManagerImpl
from ..context.store import ArtifactStore
from ..db.models import ContextArtifactModel
from ..db.repositories import ArtifactRepo
from ..gitmgr.interfaces import GitManager
from ..gitmgr.manager import GitManagerImpl
from ..orchestrator.engine import OrchestratorEngine
from ..orchestrator.models import OrchestratorConfig
from ..orchestrator.project_service import ProjectService
from ..orchestrator.recovery import RecoveryService
from ..planner.models import FailureRecord as PlannerFailureRecord
from ..planner.models import Plan
from ..planner.service import PlanService
from ..planner.templates import TemplatePlanner
from ..pullrequests.interfaces import PullRequestManager
from ..pullrequests.service import PullRequestService
from ..sandbox.interfaces import SandboxManager
from ..sandbox.manager import DockerSandboxManager
from ..scheduler.config import SchedulerConfig
from ..scheduler.monitor import PsutilResourceMonitor
from ..scheduler.scheduler import DeterministicScheduler
from ..storage.janitor import StorageJanitor
from ..validation.config import ValidationConfig
from ..validation.validator import ValidatorImpl
from .container import AppContainer


class SessionArtifactRepository:
    """Artifact repository that owns short-lived sessions.

    ``ArtifactStore`` outlives any single request, so it cannot hold a request
    session.  This adapter opens one session per operation and commits writes.
    """

    def __init__(self, factory: async_sessionmaker[AsyncSession]) -> None:
        self._factory = factory

    async def create(self, artifact: ContextArtifactModel) -> ContextArtifactModel:
        async with self._factory() as session:
            created = await ArtifactRepo(session).create(artifact)
            await session.commit()
            return created

    async def get(self, artifact_id: str) -> ContextArtifactModel | None:
        async with self._factory() as session:
            return await ArtifactRepo(session).get(artifact_id)

    async def list_for_project(
        self, project_id: str, kind: str | None = None
    ) -> list[ContextArtifactModel]:
        async with self._factory() as session:
            return await ArtifactRepo(session).list_for_project(project_id, kind)

    async def latest_for_project(self, project_id: str, kind: str) -> ContextArtifactModel | None:
        async with self._factory() as session:
            return await ArtifactRepo(session).latest_for_project(project_id, kind)

    async def mark_stale(self, artifact_id: str, stale: bool = True) -> None:
        async with self._factory() as session:
            await ArtifactRepo(session).mark_stale(artifact_id, stale)
            await session.commit()


def _repo_lookup(data_root: Path) -> Callable[[str], RepoHandle | None]:
    def lookup(project_id: str) -> RepoHandle | None:
        path = data_root / "repos" / project_id / "repo.git"
        if not path.exists():
            return None
        return RepoHandle(
            project_id=project_id,
            path=str(path),
            main_branch="main",
            staging_branch=f"devsandbox/{project_id}/staging",
        )

    return lookup


def _docker_ping() -> bool:
    client = docker.from_env()  # type: ignore[attr-defined]
    try:
        return bool(client.ping())
    finally:
        client.close()


def _build_audit_shipper(
    settings: DevSandboxSettings,
    session_factory: async_sessionmaker[AsyncSession],
    data_root: Path,
) -> AuditShipper | None:
    """Build the audit shipper when shipping is enabled.

    Paths default under ``<data_root>/audit`` so the cursor and NDJSON file
    travel with the rest of the instance state.  Disabled shipping returns
    ``None`` and leaves the DB event log as the only audit destination.
    """
    audit = settings.audit
    if not audit.enabled:
        return None
    audit_dir = data_root / "audit"
    if audit.sink == "webhook":
        if not audit.webhook_url:  # pragma: no cover - settings validator guards this
            raise ValueError("audit.webhook_url is required for the webhook sink")
        sink: AuditSink = WebhookSink(
            audit.webhook_url,
            token=audit.webhook_token,
            timeout_seconds=audit.webhook_timeout_seconds,
            max_retries=audit.max_retries,
            backoff_base_seconds=audit.retry_backoff_seconds,
        )
    else:
        sink = JsonlFileSink(Path(audit.path) if audit.path else audit_dir / "events.ndjson")
    return AuditShipper(
        session_factory,
        sink,
        state_path=Path(audit.state_path) if audit.state_path else audit_dir / "cursor.json",
        batch_size=audit.batch_size,
        interval_seconds=audit.interval_seconds,
        max_retries=audit.max_retries,
        retry_backoff_seconds=audit.retry_backoff_seconds,
        max_payload_bytes=audit.max_payload_bytes,
    )


def _build_ci_fix(
    settings: DevSandboxSettings,
    session_factory: async_sessionmaker[AsyncSession],
    projects: ProjectService,
    policy: SecurityPolicy,
    data_root: Path,
    git: GitManager,
    pull_requests: PullRequestManager,
) -> tuple[CIFixService | None, CIFixWorker | None, SecretStr | None]:
    """Build CI repair intake when explicitly enabled by operator policy.

    Disabled is the default and leaves the webhook routes returning a
    policy-ignore response without constructing any GitHub client.
    """
    config = settings.ci_fix
    if not config.enabled:
        return None, None, None
    if not config.token_ref or not config.webhook_secret_ref:  # pragma: no cover
        raise ValueError("ci_fix token and webhook secret refs are required when enabled")
    secrets = SecretProvider(settings)
    token = secrets.resolve(config.token_ref)
    webhook_secret = secrets.resolve(config.webhook_secret_ref)
    provider = GitHubActionsClient(
        api_base=config.api_base,
        token=token.get_secret_value(),
        timeout=config.api_timeout_seconds,
        max_log_bytes=config.max_log_bytes,
        max_log_lines=config.max_log_lines,
        redirect_hosts=config.log_redirect_hosts,
    )
    service = CIFixService(
        session_factory,
        projects=projects,
        policy=policy,
        settings=settings,
        provider=provider,
        data_root=data_root,
        git=git,
        pull_requests=pull_requests,
    )
    worker = CIFixWorker(service, interval_seconds=config.worker_interval_seconds)
    return service, worker, webhook_secret


def _make_agent(
    sandbox: SandboxManager,
    settings: DevSandboxSettings,
    *,
    usage_limiter: UsageLimiter | None = None,
) -> AgentAdapter:
    """Select the configured agent runtime.

    ``fake-script`` is the deterministic runtime used for drills and local
    end-to-end checks; anything unrecognized fails closed instead of silently
    falling back to a real model.
    """
    runtime = (settings.agent.default_runtime or "opencode").strip().lower()
    if runtime == "opencode":
        return OpenCodeAdapter(sandbox, settings, usage_limiter=usage_limiter)
    if runtime == "fake-script":
        return FakeScriptAdapter(sandbox, settings)
    raise ValueError(
        f"unsupported agent.default_runtime {settings.agent.default_runtime!r}; "
        "expected 'opencode' or 'fake-script'"
    )


def build_container(
    settings: DevSandboxSettings | None = None,
) -> AppContainer:
    """Wire concrete services for ``devsandbox serve`` and ``--local``."""
    resolved = settings or get_settings()
    data_root = Path(resolved.data_root)
    data_root.mkdir(parents=True, exist_ok=True)
    sql_engine = create_async_engine(resolved.database_url, pool_pre_ping=True)
    session_factory = async_sessionmaker(
        bind=sql_engine, class_=AsyncSession, expire_on_commit=False
    )
    usage_store = SqlUsageStore(session_factory)

    policy = SecurityPolicy(resolved)
    orchestrator_config = OrchestratorConfig.from_settings(resolved)
    git = GitManagerImpl(resolved, data_root)
    artifacts = ArtifactStore(
        SessionArtifactRepository(session_factory),
        repo_lookup=_repo_lookup(data_root),
    )
    context = ContextManagerImpl(
        _repo_lookup(data_root),
        artifacts,
    )
    planner = TemplatePlanner()
    sandbox = DockerSandboxManager(resolved, data_root)
    validator = ValidatorImpl(
        sandbox,
        git,
        config=ValidationConfig.from_settings(resolved),
        settings=resolved,
        data_root=data_root,
    )
    usage_limiter = UsageLimiter(
        resolved,
        read_async=usage_store.read,
        record_async=usage_store.record,
        window_seconds=orchestrator_config.usage_window_seconds,
    )
    agent = _make_agent(sandbox, resolved, usage_limiter=usage_limiter)
    scheduler = DeterministicScheduler(SchedulerConfig.from_settings(resolved))
    monitor = PsutilResourceMonitor(SchedulerConfig.from_settings(resolved), data_root=data_root)
    storage = StorageJanitor(
        data_root,
        settings=resolved.storage,
        session_factory=session_factory,
    )
    projects = ProjectService(
        session_factory,
        git=git,
        context=context,
        planner=planner,
        policy=policy,
        settings=resolved,
        baseline_runner=validator.run_baseline,
    )
    recovery = RecoveryService(
        session_factory,
        git=git,
        sandbox=sandbox,
        config=orchestrator_config,
        storage=storage,
    )
    pull_requests = PullRequestService(
        resolved,
        secret_resolver=SecretProvider(resolved),
    )

    def plan_services(session: AsyncSession) -> PlanService:
        return PlanService(
            session,
            planner,
            policy,
            context_manager=context,
            settings=resolved,
            auto_approve=True,
        )

    async def replanner(project_id: str, failures: list[PlannerFailureRecord]) -> Plan:
        async with session_factory() as session:
            plan = await plan_services(session).replan(project_id, failures)
            await session.commit()
            return plan

    engine = OrchestratorEngine(
        session_factory=session_factory,
        git=git,
        context=context,
        agent=agent,
        validator=validator,
        scheduler=scheduler,
        monitor=monitor,
        sandbox=sandbox,
        settings=resolved,
        policy=policy,
        config=orchestrator_config,
        scheduler_config=SchedulerConfig.from_settings(resolved),
        usage_limiter=usage_limiter,
        project_service=projects,
        recovery=recovery,
        storage=storage,
        pull_requests=pull_requests,
        replanner=replanner,
    )

    audit_shipper = _build_audit_shipper(resolved, session_factory, data_root)
    ci_fix, ci_worker, ci_webhook_secret = _build_ci_fix(
        resolved, session_factory, projects, policy, data_root, git, pull_requests
    )

    return AppContainer(
        settings=resolved,
        session_factory=session_factory,
        projects=projects,
        plan_services=plan_services,
        engine=engine,
        monitor=monitor,
        git=git,
        storage=storage,
        docker_ping=_docker_ping,
        audit_shipper=audit_shipper,
        ci_fix=ci_fix,
        ci_worker=ci_worker,
        ci_webhook_secret=ci_webhook_secret,
        extra={"sql_engine": sql_engine, "sandbox": sandbox, "agent": agent},
    )


__all__ = ["SessionArtifactRepository", "build_container"]
