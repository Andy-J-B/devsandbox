"""Project submission, lifecycle, and control endpoints (plan 10)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any, Literal

import yaml
from fastapi import APIRouter, Query, Request
from fastapi.responses import PlainTextResponse, StreamingResponse

from ...common.errors import InvalidTransition
from ...common.types import ProjectStatus, RepoSource
from ...db.repositories import ProjectRepo
from ...planner.models import Plan
from ...planner.render import render_plan_markdown
from ...spec.models import ProjectSpec, load_spec
from ..errors import ApiError
from ..queries import (
    load_project,
    project_task_summaries,
    project_view,
)
from ..schemas import (
    ModeChangeRequest,
    ProjectSummary,
    PullRequestResponse,
    SubmitProjectRequest,
    TaskSummary,
)
from ..streaming import SSE_HEADERS, sse_frame
from ._common import get_container

router = APIRouter(tags=["projects"])

_TERMINAL = {ProjectStatus.COMPLETED, ProjectStatus.FAILED, ProjectStatus.CANCELLED}


def _repo_override(spec: ProjectSpec, repo: RepoSource | str) -> RepoSource:
    if isinstance(repo, RepoSource):
        return repo
    value = repo.strip()
    if not value:
        raise ApiError(422, "invalid_repo", "repo override must not be empty")
    if "://" in value or value.startswith("git@"):
        return RepoSource(url=value, ref=spec.repo.ref)
    return RepoSource(path=value, ref=spec.repo.ref)


async def _parse_submission(request: Request, max_bytes: int) -> tuple[ProjectSpec, str]:
    raw = await request.body()
    if len(raw) > max_bytes:
        raise ApiError(
            413,
            "spec_too_large",
            f"project spec exceeds the {max_bytes} byte limit",
            details={"max_bytes": max_bytes, "received": len(raw)},
        )
    content_type = request.headers.get("content-type", "")
    repo_override: RepoSource | str | None = None
    if "application/json" in content_type:
        try:
            payload = await request.json()
        except ValueError as exc:
            raise ApiError(422, "invalid_json", f"invalid JSON body: {exc}") from exc
        if not isinstance(payload, dict) or not isinstance(payload.get("spec_yaml"), str):
            raise ApiError(
                422,
                "invalid_request",
                "JSON submissions must include a string 'spec_yaml' field",
            )
        body = SubmitProjectRequest.model_validate(payload)
        spec_yaml = body.spec_yaml
        repo_override = body.repo
    else:
        try:
            spec_yaml = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ApiError(422, "invalid_encoding", "spec must be UTF-8") from exc
    if not spec_yaml.strip():
        raise ApiError(422, "empty_spec", "project spec must not be empty")

    spec = load_spec(spec_yaml)
    effective_yaml = spec_yaml
    if repo_override is not None:
        spec = spec.model_copy(update={"repo": _repo_override(spec, repo_override)})
        effective_yaml = yaml.safe_dump(
            spec.model_dump(mode="json"), sort_keys=False, allow_unicode=True
        )
    return spec, effective_yaml


@router.post("/projects", response_model=ProjectSummary, status_code=201)
async def submit_project(request: Request) -> ProjectSummary:
    container = get_container(request)
    spec, spec_yaml = await _parse_submission(request, container.settings.api.max_spec_bytes)
    project = await container.projects.submit_project(spec, spec_yaml=spec_yaml)
    async with container.session_factory() as session:
        return await project_view(session, project)


@router.get("/projects", response_model=list[ProjectSummary])
async def list_projects(request: Request) -> list[ProjectSummary]:
    container = get_container(request)
    async with container.session_factory() as session:
        projects = await ProjectRepo(session).list()
        return [await project_view(session, project) for project in projects]


@router.get("/projects/{project_id}", response_model=ProjectSummary)
async def get_project(request: Request, project_id: str) -> ProjectSummary:
    container = get_container(request)
    async with container.session_factory() as session:
        project = await load_project(session, project_id)
        return await project_view(session, project)


@router.post("/projects/{project_id}/analyze", response_model=ProjectSummary)
async def analyze_project(request: Request, project_id: str) -> ProjectSummary:
    """Run analysis once; repeated calls on an analyzed project are no-ops."""
    container = get_container(request)
    async with container.session_factory() as session:
        project = await load_project(session, project_id)
        status = ProjectStatus(project.status)
    if status is ProjectStatus.LOADED:
        await container.projects.analyze(project_id)
    elif status in _TERMINAL:
        raise InvalidTransition(f"project {project_id} is {status.value} and cannot be analyzed")
    async with container.session_factory() as session:
        current = await load_project(session, project_id)
        return await project_view(session, current)


@router.post("/projects/{project_id}/plans", response_model=Plan)
async def create_plan(request: Request, project_id: str) -> Plan:
    """Generate the next plan version.

    Analysis is idempotent and is run automatically for a freshly submitted
    project so that the documented ``submit -> plan`` flow works without a
    separate call.  A project awaiting approval can generate a new version,
    which is how an operator replans after rejecting a proposal.
    """
    container = get_container(request)
    async with container.session_factory() as session:
        project = await load_project(session, project_id)
        status = ProjectStatus(project.status)
    if status is ProjectStatus.LOADED:
        await container.projects.analyze(project_id)
    return await container.projects.plan(project_id)


@router.get("/projects/{project_id}/plans")
async def list_plans(
    request: Request,
    project_id: str,
    response_format: Literal["json", "markdown"] = Query(default="json", alias="format"),
) -> Any:
    container = get_container(request)
    async with container.session_factory() as session:
        await load_project(session, project_id)
        service = container.plan_services(session)
        plans = await service.list_plans(project_id)
    if response_format == "markdown":
        rendered = "\n\n---\n\n".join(render_plan_markdown(plan) for plan in plans)
        return PlainTextResponse(rendered or "_No plans._\n")
    return plans


@router.post("/projects/{project_id}/start", response_model=ProjectSummary)
async def start_project(request: Request, project_id: str) -> ProjectSummary:
    container = get_container(request)
    await container.projects.start(project_id)
    async with container.session_factory() as session:
        return await project_view(session, await load_project(session, project_id))


@router.post("/projects/{project_id}/pause", response_model=ProjectSummary)
async def pause_project(request: Request, project_id: str) -> ProjectSummary:
    container = get_container(request)
    await container.projects.pause(project_id)
    async with container.session_factory() as session:
        return await project_view(session, await load_project(session, project_id))


@router.post("/projects/{project_id}/resume", response_model=ProjectSummary)
async def resume_project(request: Request, project_id: str) -> ProjectSummary:
    container = get_container(request)
    await container.projects.resume(project_id)
    async with container.session_factory() as session:
        return await project_view(session, await load_project(session, project_id))


@router.post("/projects/{project_id}/cancel", response_model=ProjectSummary)
async def cancel_project(request: Request, project_id: str) -> ProjectSummary:
    container = get_container(request)
    await container.projects.cancel(project_id)
    # The project service persists CANCELLED for every cancellable task.  The
    # engine process that owns the lease then aborts any attempts that are
    # still running so cancellation is not merely a database flag.
    if container.engine is not None:
        await container.engine.cancel_running_project(project_id)
    async with container.session_factory() as session:
        return await project_view(session, await load_project(session, project_id))


@router.post("/projects/{project_id}/mode", response_model=ProjectSummary)
async def set_mode(request: Request, project_id: str, body: ModeChangeRequest) -> ProjectSummary:
    container = get_container(request)
    await container.projects.set_mode(project_id, body.mode, requested_by="api")
    async with container.session_factory() as session:
        return await project_view(session, await load_project(session, project_id))


@router.post("/projects/{project_id}/pull-request", response_model=PullRequestResponse)
async def open_pull_request(request: Request, project_id: str) -> PullRequestResponse:
    """Push staging (if enabled) and ensure one open GitHub/GitLab PR/MR exists.

    This is the explicit recovery path for a project whose automatic PR attempt
    failed or for a push that previously failed. It is idempotent and never
    merges or changes task/project state.
    """
    container = get_container(request)
    if not container.settings.pull_requests.enabled or not container.settings.security.allow_push:
        raise ApiError(
            409,
            "pull_requests_disabled",
            "pull requests require pull_requests.enabled and security.allow_push",
        )
    if container.engine is None:
        raise ApiError(
            503,
            "service_unavailable",
            "orchestration engine is not available; start the server with devsandbox serve",
        )
    async with container.session_factory() as session:
        await load_project(session, project_id)
    result = await container.engine.ensure_pull_request(project_id)
    return PullRequestResponse(
        status=result.status,
        provider=result.provider,
        number=result.number,
        url=result.url,
        detail=result.detail,
    )


@router.get("/projects/{project_id}/tasks", response_model=list[TaskSummary])
async def list_project_tasks(request: Request, project_id: str) -> list[TaskSummary]:
    container = get_container(request)
    async with container.session_factory() as session:
        project = await load_project(session, project_id)
        return await project_task_summaries(session, project)


@router.get("/projects/{project_id}/tasks/stream")
async def stream_project_tasks(
    request: Request,
    project_id: str,
    poll_seconds: float = 1.0,
    once: bool = False,
) -> StreamingResponse:
    """Stream live task status for the project's active plan.

    The first frame is always a ``snapshot`` containing the project row and
    every task.  Later frames are ``project`` (project status/counts changed),
    ``task`` (one task changed), or ``task.removed`` (a replan replaced the
    active plan).  ``once=true`` emits the snapshot and closes, which keeps the
    endpoint easy to exercise from tests and scripts.
    """
    if poll_seconds <= 0 or poll_seconds > 60:
        raise ApiError(422, "invalid_poll", "poll_seconds must be in (0, 60]")
    container = get_container(request)
    async with container.session_factory() as session:
        await load_project(session, project_id)

    async def snapshot() -> tuple[dict[str, Any], dict[str, dict[str, Any]], list[str]]:
        async with container.session_factory() as session:
            project = await load_project(session, project_id)
            tasks = await project_task_summaries(session, project)
            project_payload = (await project_view(session, project)).model_dump(mode="json")
        task_payloads = {task.id: task.model_dump(mode="json") for task in tasks}
        return project_payload, task_payloads, list(task_payloads)

    async def generator() -> AsyncIterator[str]:
        previous_project: dict[str, Any] | None = None
        previous_tasks: dict[str, dict[str, Any]] = {}
        first = True
        while True:
            project_payload, task_payloads, order = await snapshot()
            if first:
                yield sse_frame(
                    {
                        "project": project_payload,
                        "tasks": [task_payloads[task_id] for task_id in order],
                    },
                    event="snapshot",
                )
                first = False
            else:
                if project_payload != previous_project:
                    yield sse_frame(project_payload, event="project")
                for task_id in order:
                    payload = task_payloads[task_id]
                    if previous_tasks.get(task_id) != payload:
                        yield sse_frame(payload, event="task")
                for removed in sorted(set(previous_tasks) - set(task_payloads)):
                    yield sse_frame({"id": removed}, event="task.removed")
            previous_project = project_payload
            previous_tasks = task_payloads
            if once:
                return
            if await request.is_disconnected():
                return
            await asyncio.sleep(poll_seconds)

    return StreamingResponse(
        generator(),
        media_type="text/event-stream",
        headers=SSE_HEADERS,
    )


__all__ = ["router"]
