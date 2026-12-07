"""CI failure intake and repair orchestration (plan 13)."""

from __future__ import annotations

import asyncio
import contextlib
import re
import socket
import uuid
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any, Literal

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ..common.redaction import get_redactor
from ..common.time import utcnow
from ..common.types import ProjectStatus
from ..config.policy import SecurityPolicy
from ..config.settings import DevSandboxSettings
from ..db.models import CiFailureModel, ProjectModel
from ..db.repositories import CiFailureRepo, ProjectRepo
from ..gitmgr.interfaces import GitManager
from ..orchestrator import events
from ..orchestrator.project_service import ProjectService
from ..orchestrator.support import repo_handle_for_project
from ..planner.models import PlanStatus
from ..pullrequests.interfaces import PullRequestManager, PullRequestSpec
from .interfaces import CIActionsProvider
from .manual import ManualIntakeError, failure_from_api_run, run_created_at, validate_repository
from .models import (
    CIDiagnostics,
    CIFailure,
    CIFailureStatus,
    CIJob,
    CIStep,
    CIVerificationStatus,
    RepairDecision,
)
from .normalize import (
    classify_failure,
    extract_commands,
    extract_error_excerpt,
    extract_exit_codes,
    fingerprint_failure,
    is_failure_conclusion,
    normalize_log,
    parse_github_time,
)
from .planner import RepairPlanner
from .spec import build_repair_spec
from .webhook import intake_decision

_MAX_FAILED_JOBS = 10
_INTAKE_LIMIT = 10

_COUNTED_STATUSES = (
    CIFailureStatus.RECEIVED.value,
    CIFailureStatus.FETCHING.value,
    CIFailureStatus.READY.value,
    CIFailureStatus.REPAIRING.value,
    CIFailureStatus.AWAITING_APPROVAL.value,
    CIFailureStatus.COMPLETED.value,
    CIFailureStatus.FAILED.value,
    CIFailureStatus.FAILED_REMOTE_CI.value,
)


@dataclass(frozen=True)
class IntakeResult:
    """Outcome of persisting one webhook/manual ingest."""

    failure_id: str
    status: Literal["accepted", "ignored", "duplicate"]
    reason: str | None = None


class CIFixService:
    """Persist failures, fetch diagnostics, and create repair projects.

    Network work never holds a database transaction.  The worker claims a row
    with a compare-and-swap before fetching, so duplicate workers are safe.
    """

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        projects: ProjectService,
        policy: SecurityPolicy,
        settings: DevSandboxSettings,
        provider: CIActionsProvider,
        data_root: str | Path | None = None,
        worker_id: str | None = None,
        git: GitManager | None = None,
        pull_requests: PullRequestManager | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._projects = projects
        self._policy = policy
        self._settings = settings
        self._config = settings.ci_fix
        self._provider = provider
        self._data_root = Path(data_root or settings.data_root)
        self._git = git
        self._pull_requests = pull_requests
        self.worker_id = worker_id or f"{socket.gethostname()}:{uuid.uuid4().hex[:8]}"

    # ------------------------------------------------------------------ ingest
    async def ingest(self, failure: CIFailure, decision: RepairDecision) -> IntakeResult:
        """Persist a failure idempotently, applying rate limits before intake."""
        async with self._session_factory() as session:
            repo = CiFailureRepo(session)
            if failure.delivery_id:
                existing = await repo.get_by_delivery(
                    provider=failure.provider, delivery_id=failure.delivery_id
                )
                if existing is not None:
                    return IntakeResult(existing.id, "duplicate", "duplicate_delivery")
            existing = await repo.get_by_run(
                provider=failure.provider,
                repository=failure.repository,
                run_id=failure.run_id,
                run_attempt=failure.run_attempt,
            )
            if existing is not None:
                return IntakeResult(existing.id, "duplicate", "duplicate_run")

            rate_reason = await self._rate_reason(session, failure)
            reason = decision.reason if decision.action == "ignore" else rate_reason
            failure_id = uuid.uuid4().hex
            status = "ignored" if reason else "received"
            row = _failure_row(failure, failure_id, status=status, reason=reason)
            try:
                await repo.create(row)
            except IntegrityError:
                await session.rollback()
                existing = await repo.get_by_run(
                    provider=failure.provider,
                    repository=failure.repository,
                    run_id=failure.run_id,
                    run_attempt=failure.run_attempt,
                )
                if existing is not None:
                    return IntakeResult(existing.id, "duplicate", "duplicate_run")
                raise
            if reason:
                await events.emit_event(
                    session,
                    project_id=f"ci-{failure_id}",
                    event_type=events.CI_FAILURE_IGNORED,
                    payload={"reason": reason, "run_id": failure.run_id},
                )
            else:
                await events.emit_event(
                    session,
                    project_id=f"ci-{failure_id}",
                    event_type=events.CI_FAILURE_RECEIVED,
                    payload={
                        "repository": failure.repository,
                        "run_id": failure.run_id,
                        "workflow": failure.workflow_name,
                    },
                )
            await session.commit()
        if reason:
            return IntakeResult(failure_id, "ignored", reason)
        return IntakeResult(failure_id, "accepted")

    # ------------------------------------------------------------- manual/scan
    async def ingest_run(self, repository: str, run_id: int) -> IntakeResult:
        """Normalize and ingest one run by id (manual API/CLI path)."""
        try:
            repository = validate_repository(repository)
        except ManualIntakeError as exc:
            return IntakeResult("", "ignored", str(exc))
        if not self._repository_allowed(repository):
            return IntakeResult("", "ignored", "repository_not_allowed")
        repo_payload = await self._provider.fetch_repository(repository)
        run = await self._provider.fetch_run(repository, run_id)
        failure = failure_from_api_run(repository, repo_payload, run)
        return await self.ingest(failure, intake_decision(failure, self._config))

    async def scan(
        self, repository: str, *, lookback_minutes: int = 60, limit: int = 50
    ) -> list[IntakeResult]:
        """Scan recent default-branch failures (no-public-ingress fallback)."""
        try:
            repository = validate_repository(repository)
        except ManualIntakeError as exc:
            return [IntakeResult("", "ignored", str(exc))]
        if not self._repository_allowed(repository):
            return [IntakeResult("", "ignored", "repository_not_allowed")]
        repo_payload = await self._provider.fetch_repository(repository)
        default_branch = _optional_str(repo_payload.get("default_branch"))
        if not default_branch:
            return [IntakeResult("", "ignored", "default_branch_unknown")]
        runs = await self._provider.list_runs_for_branch(repository, default_branch)
        cutoff = utcnow() - timedelta(minutes=max(1, lookback_minutes))
        results: list[IntakeResult] = []
        for run in runs[: max(1, limit)]:
            if not is_failure_conclusion(_optional_str(run.get("conclusion"))):
                continue
            created = run_created_at(run)
            if created is not None and created < cutoff:
                continue
            failure = failure_from_api_run(repository, repo_payload, run)
            results.append(await self.ingest(failure, intake_decision(failure, self._config)))
        return results

    async def retry(self, failure_id: str) -> bool | None:
        """Queue a previously failed/ignored row again without resetting budgets."""
        async with self._session_factory() as session:
            repo = CiFailureRepo(session)
            row = await repo.get(failure_id)
            if row is None:
                return None
            retryable = {
                CIFailureStatus.FAILED.value,
                CIFailureStatus.FAILED_REMOTE_CI.value,
                CIFailureStatus.IGNORED.value,
            }
            if row.status not in retryable:
                return False
            updated = await repo.update_fields(
                failure_id,
                from_statuses=[row.status],
                status=CIFailureStatus.RECEIVED.value,
                reason=None,
                claimed_by=None,
                claimed_at=None,
            )
            if updated:
                await events.emit_event(
                    session,
                    project_id=f"ci-{failure_id}",
                    event_type=events.CI_FAILURE_RECEIVED,
                    payload={"manual_retry": True, "previous_status": row.status},
                )
            await session.commit()
        return updated

    def _repository_allowed(self, repository: str) -> bool:
        target = repository.casefold()
        return any(entry.casefold() == target for entry in self._config.allowed_repositories)

    # ------------------------------------------------------------- verification
    async def verify_pending(self) -> int:
        """Start verification for finished repairs and poll active checks."""
        async with self._session_factory() as session:
            rows = await CiFailureRepo(session).list_failures(
                statuses=[CIFailureStatus.REPAIRING.value], limit=100
            )
        acted = 0
        for row in rows:
            if row.verification_status is None:
                if await self._start_verification(row):
                    acted += 1
            elif await self._evaluate_verification(row):
                acted += 1
        return acted

    async def handle_verification_webhook(self, failure: CIFailure) -> IntakeResult | None:
        """Correlate a ``devsandbox/*`` workflow run with its repair row.

        Returns ``None`` for events that are not verification attempts, so the
        caller can fall through to normal intake policy.
        """
        if not failure.head_branch.startswith("devsandbox/"):
            return None
        if not self._repository_allowed(failure.repository):
            return IntakeResult("", "ignored", "repository_not_allowed")
        async with self._session_factory() as session:
            rows = await CiFailureRepo(session).list_verification_candidates(
                repository=failure.repository, sha=failure.head_sha
            )
        if not rows:
            return IntakeResult("", "ignored", "verification_no_match")
        row = rows[0]
        await self._set_fields(
            row.id,
            verification_status=CIVerificationStatus.RUNNING.value,
            verification_run_id=failure.run_id,
            verification_conclusion=failure.conclusion,
        )
        fresh = await self._get_row(row.id)
        if fresh is None:  # pragma: no cover - concurrent deletion
            return IntakeResult(row.id, "ignored", "row_deleted")
        run = {
            "id": failure.run_id,
            "name": failure.workflow_name,
            "path": failure.workflow_path,
            "event": failure.event,
            "conclusion": failure.conclusion,
            "html_url": failure.run_url,
        }
        if is_failure_conclusion(failure.conclusion):
            await self._fail_verification(fresh, run=run)
        else:
            await self._evaluate_verification(fresh)
        return IntakeResult(row.id, "accepted")

    async def _start_verification(self, row: CiFailureModel) -> bool:
        if self._git is None or self._pull_requests is None or not row.project_id:
            return False
        async with self._session_factory() as session:
            project = await ProjectRepo(session).get(row.project_id)
        if project is None:
            return False
        if project.status == ProjectStatus.FAILED.value:
            await self._set_fields(
                row.id,
                status=CIFailureStatus.FAILED.value,
                reason="repair_project_failed",
            )
            return True
        if project.status == ProjectStatus.CANCELLED.value:
            await self._set_fields(
                row.id,
                status=CIFailureStatus.CANCELLED.value,
                reason="repair_project_cancelled",
            )
            return True
        if project.status != ProjectStatus.COMPLETED.value:
            return False
        repo = repo_handle_for_project(project)
        try:
            sha = await self._git.staging_head(repo)
        except Exception:
            return False
        if not sha:
            return False
        spec = _verification_spec(row, project, sha, draft=self._config.draft_pr)
        if spec is None:
            return False
        try:
            result = await self._pull_requests.ensure_pull_request(spec)
        except Exception:
            return False
        if result.status not in {"created", "existing"} or not result.url:
            return False
        async with self._session_factory() as session:
            await CiFailureRepo(session).update_fields(
                row.id,
                verification_sha=sha,
                verification_status=CIVerificationStatus.PENDING.value,
                pr_url=result.url,
                pr_ready_at=None,
            )
            await events.emit_event(
                session,
                project_id=project.id,
                event_type=events.CI_VERIFICATION_STARTED,
                payload={
                    "failure_id": row.id,
                    "verification_sha": sha,
                    "pr_number": result.number,
                    "pr_url": result.url,
                },
            )
            await session.commit()
        fresh = await self._get_row(row.id)
        if fresh is not None:
            await self._evaluate_verification(fresh)
        return True

    async def _evaluate_verification(self, row: CiFailureModel) -> bool:
        sha = row.verification_sha
        if not sha:
            return False
        status = row.verification_status or CIVerificationStatus.PENDING.value
        if status in {
            CIVerificationStatus.PASSED.value,
            CIVerificationStatus.FAILED.value,
            CIVerificationStatus.TIMED_OUT.value,
        }:
            return False
        if _verification_timed_out(row, self._config.verification_timeout_seconds):
            await self._fail_verification(row, timed_out=True)
            return True
        try:
            runs = await self._provider.list_runs_for_sha(row.repository, sha)
        except Exception:
            return False
        runs = [run for run in runs if _run_sha_matches(run, sha)]
        completed = [run for run in runs if _optional_str(run.get("conclusion"))]
        failed = [
            run for run in completed if is_failure_conclusion(_optional_str(run.get("conclusion")))
        ]
        if failed:
            await self._fail_verification(row, run=failed[0])
            return True
        if completed and all(_is_complete(run) for run in runs):
            await self._pass_verification(row, run=completed[0])
            return True
        run_id = _optional_int(runs[0].get("id")) if runs else row.verification_run_id
        await self._set_fields(
            row.id,
            verification_status=CIVerificationStatus.RUNNING.value,
            verification_run_id=run_id,
        )
        return True

    async def _pass_verification(self, row: CiFailureModel, *, run: dict[str, Any]) -> None:
        if self._pull_requests is None:
            return
        async with self._session_factory() as session:
            project = await ProjectRepo(session).get(row.project_id or "")
        number = _pull_request_number(row.pr_url)
        if project is not None and number is not None:
            spec = _verification_spec(
                row, project, row.verification_sha or "", draft=self._config.draft_pr
            )
            if spec is not None:
                try:
                    ready = await self._pull_requests.mark_ready(spec, number)
                except Exception:
                    ready = None
                if ready is not None and ready.status == "error":
                    # Keep the PR draft and retry on the next worker tick.
                    return
                with contextlib.suppress(Exception):
                    await self._pull_requests.comment(
                        spec, number, _verification_comment(row, run, passed=True)
                    )
        async with self._session_factory() as session:
            await CiFailureRepo(session).update_fields(
                row.id,
                status=CIFailureStatus.COMPLETED.value,
                verification_status=CIVerificationStatus.PASSED.value,
                verification_run_id=_optional_int(run.get("id")),
                verification_conclusion=_optional_str(run.get("conclusion")),
                pr_ready_at=utcnow(),
                reason=None,
            )
            await events.emit_event(
                session,
                project_id=row.project_id or f"ci-{row.id}",
                event_type=events.CI_VERIFICATION_PASSED,
                payload={
                    "failure_id": row.id,
                    "verification_sha": row.verification_sha,
                    "run_id": _optional_int(run.get("id")),
                    "run_url": _optional_str(run.get("html_url")),
                },
            )
            await session.commit()

    async def _fail_verification(
        self,
        row: CiFailureModel,
        *,
        run: dict[str, Any] | None = None,
        timed_out: bool = False,
    ) -> None:
        attempts = row.verification_attempts + 1
        verification_status = (
            CIVerificationStatus.TIMED_OUT.value if timed_out else CIVerificationStatus.FAILED.value
        )
        async with self._session_factory() as session:
            await CiFailureRepo(session).update_fields(
                row.id,
                verification_status=verification_status,
                verification_attempts=attempts,
                verification_run_id=_optional_int(run.get("id")) if run else None,
                verification_conclusion=(
                    "timed_out"
                    if timed_out
                    else _optional_str(run.get("conclusion"))
                    if run
                    else None
                ),
            )
            await events.emit_event(
                session,
                project_id=row.project_id or f"ci-{row.id}",
                event_type=events.CI_VERIFICATION_FAILED,
                payload={
                    "failure_id": row.id,
                    "verification_sha": row.verification_sha,
                    "run_id": _optional_int(run.get("id")) if run else None,
                    "run_url": _optional_str(run.get("html_url")) if run else None,
                    "timed_out": timed_out,
                    "attempt": attempts,
                },
            )
            await session.commit()
        can_continue = (
            run is not None
            and not timed_out
            and attempts < self._config.max_attempts
            and row.repair_depth < 1
        )
        if run is not None and can_continue and await self._start_continuation(row, run):
            return
        await self._set_fields(
            row.id,
            status=CIFailureStatus.FAILED_REMOTE_CI.value,
            reason="remote_ci_timeout" if timed_out else "remote_ci_failed",
        )

    async def _start_continuation(self, row: CiFailureModel, run: dict[str, Any]) -> bool:
        """Start at most one follow-up repair on the same failure row."""
        if not row.project_id or not row.verification_sha:
            return False
        async with self._session_factory() as session:
            project = await ProjectRepo(session).get(row.project_id)
        if project is None:
            return False
        staging_branch = project.staging_branch or f"devsandbox/{project.id}/staging"
        run_id = _optional_int(run.get("id"))
        if run_id is None:
            return False
        try:
            diagnostics, _ = await self._collect(
                row,
                run_id=run_id,
                head_sha=row.verification_sha,
                head_branch=staging_branch,
                base_branch=row.base_branch,
                workflow_name=_optional_str(run.get("name")) or row.workflow_name,
                workflow_path=_optional_str(run.get("path")),
                event=_optional_str(run.get("event")) or "push",
                conclusion=_optional_str(run.get("conclusion")) or "failure",
                log_key=f"{row.id}-r2",
            )
        except Exception:
            return False
        failure = CIFailure(
            provider="github",
            repository=row.repository,
            repo_url=row.repo_url,
            head_repository=row.repository,
            run_id=run_id,
            run_attempt=_optional_int(run.get("run_attempt")) or 1,
            workflow_name=_optional_str(run.get("name")) or row.workflow_name,
            workflow_path=_optional_str(run.get("path")),
            event=_optional_str(run.get("event")) or "push",
            conclusion=_optional_str(run.get("conclusion")) or "failure",
            head_branch=staging_branch,
            head_sha=row.verification_sha,
            base_branch=row.base_branch,
            default_branch=row.base_branch,
            run_url=_optional_str(run.get("html_url")) or _run_url(row),
        )
        spec = build_repair_spec(
            failure,
            diagnostics,
            mode=self._policy.effective_ci_fix_mode(),
            settings=self._settings,
        )
        project_id = f"ci-{row.id}-r2"
        await self._set_fields(
            row.id,
            project_id=project_id,
            repair_depth=1,
            verification_status=None,
            verification_sha=None,
            verification_run_id=None,
            verification_conclusion=None,
            pr_ready_at=None,
        )
        launched = await self._launch_repair(
            row.id,
            project_id=project_id,
            spec=spec,
            diagnostics=diagnostics,
            mode=self._policy.effective_ci_fix_mode(),
            main_branch=staging_branch,
            base_branch=row.base_branch,
            continuation=True,
        )
        return launched

    async def _get_row(self, failure_id: str) -> CiFailureModel | None:
        async with self._session_factory() as session:
            return await CiFailureRepo(session).get(failure_id)

    # ------------------------------------------------------------------ worker
    async def process_pending(self, *, limit: int = _INTAKE_LIMIT) -> int:
        """Claim and process up to ``limit`` queued failures."""
        processed = 0
        for _ in range(limit):
            if not await self.process_one():
                break
            processed += 1
        return processed

    async def process_one(self, failure_id: str | None = None) -> bool:
        """Claim and process one failure.  Returns ``False`` when none is ready."""
        claimed = await self._claim(failure_id)
        if claimed is None:
            return False
        try:
            await self._process_claimed(claimed)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            await self._mark_failed(claimed.id, exc)
        return True

    async def requeue_stale(self) -> list[str]:
        """Return abandoned fetch claims to the queue."""
        cutoff = utcnow() - timedelta(seconds=self._config.requeue_stale_after_seconds)
        async with self._session_factory() as session:
            repo = CiFailureRepo(session)
            ids = await repo.requeue_stale(
                cutoff=cutoff,
                from_statuses=[CIFailureStatus.FETCHING.value],
                to_status=CIFailureStatus.RECEIVED.value,
            )
            await session.commit()
        return ids

    async def _claim(self, failure_id: str | None) -> CiFailureModel | None:
        async with self._session_factory() as session:
            repo = CiFailureRepo(session)
            if failure_id is not None:
                row = await repo.get(failure_id)
            else:
                rows = await repo.list_failures(statuses=[CIFailureStatus.RECEIVED.value], limit=1)
                row = rows[0] if rows else None
            if row is None:
                return None
            claimed = await repo.claim(
                row.id,
                from_statuses=[CIFailureStatus.RECEIVED.value],
                to_status=CIFailureStatus.FETCHING.value,
                claimed_by=self.worker_id,
            )
            if not claimed:
                return None
            await session.commit()
            return row

    # --------------------------------------------------------------- processing
    async def _process_claimed(self, row: CiFailureModel) -> None:
        diagnostics, log_dir = await self._collect(row)
        status = await self._record_diagnostics(row, diagnostics, log_dir)
        if status != CIFailureStatus.REPAIRING.value:
            return
        await self._start_repair(row, diagnostics)

    async def _collect(
        self,
        row: CiFailureModel,
        *,
        run_id: int | None = None,
        head_sha: str | None = None,
        head_branch: str | None = None,
        base_branch: str | None = None,
        workflow_name: str | None = None,
        workflow_path: str | None = None,
        event: str | None = None,
        conclusion: str | None = None,
        log_key: str | None = None,
    ) -> tuple[CIDiagnostics, Path | None]:
        effective_run_id = run_id if run_id is not None else int(row.run_id)
        effective_sha = head_sha or row.head_sha
        effective_branch = head_branch if head_branch is not None else row.head_branch
        effective_base = base_branch or row.base_branch
        effective_workflow = workflow_name or row.workflow_name
        effective_path = workflow_path if workflow_path is not None else row.workflow_path
        effective_event = event or row.event
        effective_conclusion = conclusion or row.conclusion
        run = await self._provider.fetch_run(row.repository, effective_run_id)
        jobs_payload = await self._provider.list_jobs(row.repository, effective_run_id)
        failed = [
            job
            for job in jobs_payload
            if is_failure_conclusion(_optional_str(job.get("conclusion")))
        ][:_MAX_FAILED_JOBS]

        log_dir = self._data_root / "ci" / (log_key or row.id)
        jobs: list[CIJob] = []
        excerpts: list[str] = []
        commands: list[str] = []
        for index, payload in enumerate(failed):
            job_id = _optional_int(payload.get("id"))
            name = _optional_str(payload.get("name")) or f"job-{index + 1}"
            log_text = ""
            if job_id is not None:
                try:
                    log_text = await self._provider.fetch_job_log(row.repository, job_id)
                except Exception as exc:
                    log_text = f"[log unavailable: {type(exc).__name__}]"
            clean, truncated = normalize_log(
                log_text,
                max_chars=self._config.max_log_bytes,
                max_lines=self._config.max_log_lines,
            )
            if job_id is not None:
                log_dir.mkdir(parents=True, exist_ok=True)
                (log_dir / f"job-{job_id}.log").write_text(clean, encoding="utf-8")
            job_excerpt = extract_error_excerpt(
                clean, max_chars=max(500, self._config.max_diagnostic_chars // 2)
            )
            if job_excerpt:
                excerpts.append(job_excerpt)
            job_commands = extract_commands(clean)
            for command in job_commands:
                if command not in commands:
                    commands.append(command)
            jobs.append(
                CIJob(
                    id=job_id,
                    name=name,
                    conclusion=_optional_str(payload.get("conclusion")),
                    html_url=_optional_str(payload.get("html_url")),
                    started_at=parse_github_time(_optional_str(payload.get("started_at"))),
                    completed_at=parse_github_time(_optional_str(payload.get("completed_at"))),
                    steps=_steps(payload.get("steps")),
                    log_excerpt=job_excerpt,
                    commands=job_commands,
                    exit_codes=extract_exit_codes(clean),
                    log_bytes=len(clean.encode("utf-8")),
                    truncated=truncated,
                )
            )

        error_excerpt = extract_error_excerpt(
            "\n\n".join(excerpts), max_chars=self._config.max_diagnostic_chars
        )
        failure_class = classify_failure(error_excerpt)
        fingerprint = fingerprint_failure(
            repository=row.repository,
            head_sha=effective_sha,
            workflow_name=effective_workflow,
            failed_jobs=[job.name for job in jobs],
            error_excerpt=error_excerpt,
            failure_class=failure_class,
        )
        diagnostics = CIDiagnostics(
            failure_id=row.id,
            repository=row.repository,
            run_url=_optional_str(run.get("html_url")) or _run_url(row),
            workflow_name=effective_workflow,
            workflow_path=effective_path,
            event=effective_event,
            conclusion=effective_conclusion,
            head_branch=effective_branch,
            head_sha=effective_sha,
            base_branch=effective_base,
            commit_message=_commit_message(run),
            jobs=jobs,
            error_excerpt=error_excerpt,
            failing_commands=commands[:20],
            fingerprint=fingerprint,
            failure_class=failure_class,
        )
        return diagnostics, log_dir if jobs else None

    async def _record_diagnostics(
        self,
        row: CiFailureModel,
        diagnostics: CIDiagnostics,
        log_dir: Path | None,
    ) -> str:
        async with self._session_factory() as session:
            repo = CiFailureRepo(session)
            duplicate = await repo.get_by_fingerprint(
                repository=row.repository, fingerprint=diagnostics.fingerprint
            )
            if (
                duplicate is not None
                and duplicate.id != row.id
                and duplicate.status not in {"ignored", "cancelled"}
            ):
                await repo.update_fields(
                    row.id,
                    from_statuses=[CIFailureStatus.FETCHING.value],
                    status=CIFailureStatus.IGNORED.value,
                    reason="duplicate_fingerprint",
                    fingerprint=diagnostics.fingerprint,
                    diagnostics_json=diagnostics.model_dump(mode="json"),
                    log_path=str(log_dir) if log_dir else None,
                )
                await events.emit_event(
                    session,
                    project_id=f"ci-{row.id}",
                    event_type=events.CI_FAILURE_IGNORED,
                    payload={"reason": "duplicate_fingerprint"},
                )
                await session.commit()
                return CIFailureStatus.IGNORED.value

            dry_run = self._config.dry_run
            status = CIFailureStatus.READY.value if dry_run else CIFailureStatus.REPAIRING.value
            await repo.update_fields(
                row.id,
                from_statuses=[CIFailureStatus.FETCHING.value],
                status=status,
                reason="dry_run" if dry_run else None,
                fingerprint=diagnostics.fingerprint,
                diagnostics_json=diagnostics.model_dump(mode="json"),
                log_path=str(log_dir) if log_dir else None,
            )
            await events.emit_event(
                session,
                project_id=f"ci-{row.id}",
                event_type=events.CI_FAILURE_FETCHED,
                payload={
                    "fingerprint": diagnostics.fingerprint,
                    "failed_jobs": len(diagnostics.jobs),
                    "failure_class": diagnostics.failure_class.value,
                },
            )
            if dry_run:
                await events.emit_event(
                    session,
                    project_id=f"ci-{row.id}",
                    event_type=events.CI_FAILURE_READY,
                    payload={"reason": "dry_run"},
                )
            await session.commit()
            return status

    async def _start_repair(self, row: CiFailureModel, diagnostics: CIDiagnostics) -> None:
        mode = self._policy.effective_ci_fix_mode()
        failure = _failure_from_row(row)
        spec = build_repair_spec(
            failure,
            diagnostics,
            mode=mode,
            settings=self._settings,
        )
        project_id = f"ci-{row.id}"
        await self._set_fields(row.id, project_id=project_id)
        await self._launch_repair(
            row.id,
            project_id=project_id,
            spec=spec,
            diagnostics=diagnostics,
            mode=mode,
            # The policy only admits default-branch failures, so the run's
            # head branch is the real main branch.  ``base_branch`` may be a
            # PR base and is kept separate from the git main ref.
            main_branch=row.head_branch,
            base_branch=row.base_branch,
            continuation=False,
        )

    async def _launch_repair(
        self,
        failure_id: str,
        *,
        project_id: str,
        spec: Any,
        diagnostics: CIDiagnostics,
        mode: Any,
        main_branch: str,
        base_branch: str,
        continuation: bool,
    ) -> bool:
        status = await self._project_status(project_id)
        if status is None:
            await self._projects.submit_project(
                spec,
                project_id=project_id,
                main_branch=main_branch,
                base_branch=base_branch,
            )
            status = ProjectStatus.LOADED
        if status is ProjectStatus.LOADED:
            await self._projects.analyze(project_id)
        elif status is not ProjectStatus.ANALYZING:
            # A previous worker already planned or started this project; leave
            # the repair queued for the engine rather than replanning it.
            await self._set_fields(failure_id, status=CIFailureStatus.REPAIRING.value)
            return True
        plan = await self._projects.plan(
            project_id,
            planner=RepairPlanner(
                diagnostics,
                max_diagnostic_chars=self._config.max_diagnostic_chars,
            ),
        )
        if plan.status is PlanStatus.REJECTED:
            await self._set_fields(
                failure_id,
                status=CIFailureStatus.FAILED.value,
                reason="planner_rejected",
            )
            return False
        if plan.status is PlanStatus.PROPOSED:
            await self._set_fields(failure_id, status=CIFailureStatus.AWAITING_APPROVAL.value)
        else:
            await self._set_fields(failure_id, status=CIFailureStatus.REPAIRING.value)
        async with self._session_factory() as session:
            await events.emit_event(
                session,
                project_id=project_id,
                event_type=events.CI_REPAIR_STARTED,
                payload={
                    "failure_id": failure_id,
                    "plan_id": plan.id,
                    "mode": mode.value,
                    "downgraded": mode.value != self._config.mode,
                    "continuation": continuation,
                },
            )
            if mode.value != self._config.mode:
                await events.emit_event(
                    session,
                    project_id=project_id,
                    event_type=events.CI_MODE_DOWNGRADED,
                    payload={"configured": self._config.mode, "effective": mode.value},
                )
            await session.commit()
        return True

    # ----------------------------------------------------------------- helpers
    async def _rate_reason(self, session: AsyncSession, failure: CIFailure) -> str | None:
        repo = CiFailureRepo(session)
        since = utcnow() - timedelta(hours=1)
        limit = self._config.max_repairs_per_hour
        if limit > 0:
            global_count = await repo.count_created_since(
                since=since, statuses=list(_COUNTED_STATUSES)
            )
            if global_count >= limit:
                return "rate_limit_hourly_global"
            repository_count = await repo.count_created_since(
                since=since,
                repository=failure.repository,
                statuses=list(_COUNTED_STATUSES),
            )
            if repository_count >= limit:
                return "rate_limit_hourly_repository"
        commit_limit = self._config.max_repairs_per_commit
        if commit_limit > 0:
            commit_count = await repo.count_for_commit(
                repository=failure.repository,
                head_sha=failure.head_sha,
                statuses=list(_COUNTED_STATUSES),
            )
            if commit_count >= commit_limit:
                return "rate_limit_commit"
        return None

    async def _set_fields(self, failure_id: str, **fields: Any) -> None:
        async with self._session_factory() as session:
            repo = CiFailureRepo(session)
            await repo.update_fields(failure_id, **fields)
            await session.commit()

    async def _project_status(self, project_id: str) -> ProjectStatus | None:
        async with self._session_factory() as session:
            project = await ProjectRepo(session).get(project_id)
        if project is None:
            return None
        try:
            return ProjectStatus(project.status)
        except ValueError:
            return None

    async def _mark_failed(self, failure_id: str, exc: Exception) -> None:
        detail = get_redactor().redact_text(f"{type(exc).__name__}: {exc}")[:1_000]
        await self._set_fields(
            failure_id,
            status=CIFailureStatus.FAILED.value,
            reason=detail,
        )


class CIFixWorker:
    """Periodic worker that claims queued CI failures."""

    def __init__(self, service: CIFixService, *, interval_seconds: float | None = None) -> None:
        self.service = service
        self.interval_seconds = interval_seconds or service._config.worker_interval_seconds
        self._stop = asyncio.Event()

    async def run_forever(self) -> None:
        """Poll until shutdown is requested."""
        while not self._stop.is_set():
            try:
                await self.service.requeue_stale()
                await self.service.process_pending()
                await self.service.verify_pending()
            except asyncio.CancelledError:
                raise
            except Exception:  # pragma: no cover - worker loop must survive transient errors
                pass
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self.interval_seconds)
            except TimeoutError:
                continue

    def request_shutdown(self) -> None:
        """Stop the loop at the next safe boundary."""
        self._stop.set()


def _verification_spec(
    row: CiFailureModel, project: ProjectModel, sha: str, *, draft: bool = False
) -> PullRequestSpec | None:
    repo = repo_handle_for_project(project)
    if not repo.url:
        return None
    branch = repo.staging_branch or project.staging_branch or f"devsandbox/{project.id}/staging"
    return PullRequestSpec(
        project_id=project.id,
        project_name=project.name,
        repo_url=repo.url,
        head_branch=branch,
        base_branch=project.base_branch or row.base_branch,
        title="",
        staging_commit=sha,
        draft=draft,
    )


def _run_sha_matches(run: dict[str, Any], sha: str) -> bool:
    value = _optional_str(run.get("head_sha"))
    return value is None or value.casefold() == sha.casefold()


def _is_complete(run: dict[str, Any]) -> bool:
    return bool(_optional_str(run.get("conclusion")))


def _verification_timed_out(row: CiFailureModel, timeout_seconds: int) -> bool:
    updated = row.updated_at
    if updated is None:
        return False
    if updated.tzinfo is None:
        updated = updated.replace(tzinfo=utcnow().tzinfo)
    return (utcnow() - updated).total_seconds() >= timeout_seconds


def _pull_request_number(url: str | None) -> int | None:
    if not url:
        return None
    match = re.search(r"/(?:pull|merge_requests)/(\d+)(?:\D|$)", url)
    return int(match.group(1)) if match else None


def _verification_comment(row: CiFailureModel, run: dict[str, Any], *, passed: bool) -> str:
    outcome = "passed" if passed else "failed"
    run_url = _optional_str(run.get("html_url")) or "unknown run"
    return get_redactor().redact_text(
        f"DevSandbox remote CI {outcome} for `{row.verification_sha}`.\n\n"
        f"- Original failure: {_run_url(row)}\n"
        f"- Verification run: {run_url}\n"
        f"- Independent local validation passed before the draft PR was opened.\n"
    )[:4_000]


def _failure_row(
    failure: CIFailure,
    failure_id: str,
    *,
    status: str,
    reason: str | None,
) -> CiFailureModel:
    return CiFailureModel(
        id=failure_id,
        provider=failure.provider,
        repository=failure.repository,
        repo_url=failure.repo_url,
        run_id=failure.run_id,
        run_attempt=failure.run_attempt,
        workflow_name=failure.workflow_name,
        workflow_path=failure.workflow_path,
        event=failure.event,
        conclusion=failure.conclusion,
        head_branch=failure.head_branch,
        head_sha=failure.head_sha,
        base_branch=failure.base_branch,
        pr_number=failure.pr_number,
        status=status,
        reason=reason,
        delivery_id=failure.delivery_id,
    )


def _failure_from_row(row: CiFailureModel) -> CIFailure:
    return CIFailure(
        provider="github",
        repository=row.repository,
        repo_url=row.repo_url,
        head_repository=row.repository,
        run_id=int(row.run_id),
        run_attempt=row.run_attempt,
        workflow_name=row.workflow_name,
        workflow_path=row.workflow_path,
        event=row.event,
        conclusion=row.conclusion,
        head_branch=row.head_branch,
        head_sha=row.head_sha,
        base_branch=row.base_branch,
        default_branch=row.base_branch,
        pr_number=row.pr_number,
        run_url=_run_url(row),
    )


def _run_url(row: CiFailureModel) -> str:
    return f"https://github.com/{row.repository}/actions/runs/{row.run_id}"


def _steps(value: object) -> list[CIStep]:
    if not isinstance(value, list):
        return []
    steps: list[CIStep] = []
    for item in value:
        if not isinstance(item, dict):
            continue
        name = _optional_str(item.get("name"))
        if not name:
            continue
        steps.append(
            CIStep(
                name=name,
                number=_optional_int(item.get("number")),
                status=_optional_str(item.get("status")),
                conclusion=_optional_str(item.get("conclusion")),
                started_at=parse_github_time(_optional_str(item.get("started_at"))),
                completed_at=parse_github_time(_optional_str(item.get("completed_at"))),
            )
        )
    return steps


def _commit_message(run: dict[str, Any]) -> str | None:
    commit = run.get("head_commit")
    if not isinstance(commit, dict):
        return None
    message = _optional_str(commit.get("message"))
    if message is None:
        return None
    return get_redactor().redact_text(message)[:1_000]


def _optional_str(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _optional_int(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


__all__ = ["CIFixService", "CIFixWorker", "IntakeResult"]
