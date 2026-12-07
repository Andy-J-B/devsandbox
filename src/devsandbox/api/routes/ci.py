"""Signed GitHub CI webhook and CI failure inspection endpoints (plan 13)."""

from __future__ import annotations

import json
from typing import Any, Literal

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse

from ...cifix.models import CIDiagnostics, CIFailure
from ...cifix.normalize import is_failure_conclusion
from ...cifix.service import CIFixService
from ...cifix.webhook import (
    WebhookPayloadError,
    intake_decision,
    parse_workflow_run,
    verify_signature,
    webhook_action,
)
from ...db.models import CiFailureModel
from ...db.repositories import CiFailureRepo
from ..container import AppContainer
from ..errors import ApiError
from ..schemas import (
    CIFailureDetail,
    CIFailureIngestResponse,
    CIFailureIngestResult,
    CIFailureSummary,
    ManualCIFailureRequest,
)
from ._common import get_container

router = APIRouter(tags=["ci"])

_WEBHOOK_PATH = "/ci/github/webhook"
_WEBHOOK_EVENT = "workflow_run"


def _result(
    failure_id: str,
    status: Literal["accepted", "ignored", "duplicate"],
    reason: str | None = None,
) -> CIFailureIngestResult:
    return CIFailureIngestResult(failure_id=failure_id, status=status, reason=reason)


def _summary(row: CiFailureModel) -> CIFailureSummary:
    return CIFailureSummary(
        id=row.id,
        repository=row.repository,
        run_id=int(row.run_id),
        run_attempt=row.run_attempt,
        workflow_name=row.workflow_name,
        workflow_path=row.workflow_path,
        event=row.event,
        conclusion=row.conclusion,
        head_branch=row.head_branch,
        head_sha=row.head_sha,
        base_branch=row.base_branch,
        status=row.status,
        reason=row.reason,
        project_id=row.project_id,
        pr_url=row.pr_url,
        verification_sha=row.verification_sha,
        verification_status=row.verification_status,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _detail(row: CiFailureModel) -> CIFailureDetail:
    diagnostics = None
    if row.diagnostics_json:
        try:
            diagnostics = CIDiagnostics.model_validate(row.diagnostics_json)
        except ValueError:
            diagnostics = None
    return CIFailureDetail(
        **_summary(row).model_dump(),
        diagnostics=diagnostics,
        log_path=row.log_path,
    )


def _service(request: Request) -> tuple[AppContainer, CIFixService]:
    container = get_container(request)
    if not container.settings.ci_fix.enabled or container.ci_fix is None:
        raise ApiError(503, "ci_fix_disabled", "CI failure repair is disabled by policy")
    return container, container.ci_fix


@router.post(f"{_WEBHOOK_PATH}", response_model=CIFailureIngestResult)
async def github_webhook(request: Request) -> JSONResponse:
    """Verify GitHub's HMAC signature and persist the failure for the worker.

    This is the only unauthenticated ``/v1`` route.  It never fetches logs or
    starts a project; the background worker owns all network work.
    """
    container = get_container(request)
    settings = container.settings
    if not settings.ci_fix.enabled or container.ci_fix is None:
        return JSONResponse(
            status_code=200,
            content=_result("", "ignored", "intake_disabled").model_dump(),
        )

    max_bytes = settings.ci_fix.max_webhook_bytes
    declared = request.headers.get("content-length")
    if declared is not None:
        try:
            if int(declared) > max_bytes:
                raise ApiError(413, "payload_too_large", "webhook body exceeds the limit")
        except ValueError as exc:
            raise ApiError(400, "invalid_content_length", "invalid Content-Length") from exc
    body = await request.body()
    if len(body) > max_bytes:
        raise ApiError(413, "payload_too_large", "webhook body exceeds the limit")

    secret = container.ci_webhook_secret
    signature = request.headers.get("x-hub-signature-256")
    if secret is None or not verify_signature(secret.get_secret_value(), body, signature):
        raise ApiError(401, "unauthorized", "missing or invalid webhook signature")

    event = request.headers.get("x-github-event")
    if event != _WEBHOOK_EVENT:
        return JSONResponse(
            status_code=200,
            content=_result("", "ignored", f"event_not_supported:{event or 'none'}").model_dump(),
        )

    try:
        payload: Any = json.loads(body)
    except json.JSONDecodeError as exc:
        raise ApiError(422, "invalid_json", "webhook body is not valid JSON") from exc
    if not isinstance(payload, dict):
        raise ApiError(422, "invalid_payload", "webhook body must be a JSON object")
    if webhook_action(payload) != "completed":
        return JSONResponse(
            status_code=200,
            content=_result(
                "",
                "ignored",
                f"action_not_completed:{webhook_action(payload) or 'none'}",
            ).model_dump(),
        )

    try:
        failure: CIFailure = parse_workflow_run(
            payload, delivery_id=request.headers.get("x-github-delivery")
        )
    except WebhookPayloadError as exc:
        raise ApiError(422, "invalid_payload", str(exc)) from exc

    verification = await container.ci_fix.handle_verification_webhook(failure)
    if verification is not None:
        status_code = 202 if verification.status == "accepted" else 200
        return JSONResponse(
            status_code=status_code,
            content=_result(
                verification.failure_id, verification.status, verification.reason
            ).model_dump(),
        )

    if not is_failure_conclusion(failure.conclusion):
        return JSONResponse(
            status_code=200,
            content=_result(
                "",
                "ignored",
                f"conclusion_not_failure:{failure.conclusion or 'none'}",
            ).model_dump(),
        )

    decision = intake_decision(failure, settings.ci_fix)
    result = await container.ci_fix.ingest(failure, decision)
    status_code = 202 if result.status == "accepted" else 200
    return JSONResponse(
        status_code=status_code,
        content=_result(result.failure_id, result.status, result.reason).model_dump(),
    )


@router.post(
    "/ci/failures",
    response_model=CIFailureIngestResponse,
    status_code=202,
)
async def ingest_failure(request: Request, body: ManualCIFailureRequest) -> CIFailureIngestResponse:
    """Manually ingest one run, or scan recent default-branch failures."""
    _, service = _service(request)
    if body.run_id is not None:
        result = await service.ingest_run(body.repository, body.run_id)
        return CIFailureIngestResponse(
            results=[_result(result.failure_id, result.status, result.reason)]
        )
    results = await service.scan(body.repository, lookback_minutes=body.lookback_minutes)
    return CIFailureIngestResponse(
        results=[_result(item.failure_id, item.status, item.reason) for item in results]
    )


@router.get("/ci/failures", response_model=list[CIFailureSummary])
async def list_failures(
    request: Request,
    status: str | None = Query(default=None),
    repository: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
) -> list[CIFailureSummary]:
    """List CI failures newest first."""
    container = get_container(request)
    statuses = [status] if status else None
    async with container.session_factory() as session:
        rows = await CiFailureRepo(session).list_failures(
            statuses=statuses, repository=repository, limit=limit
        )
        return [_summary(row) for row in rows]


@router.get("/ci/failures/{failure_id}", response_model=CIFailureDetail)
async def get_failure(request: Request, failure_id: str) -> CIFailureDetail:
    """Return one failure with its bounded, redacted diagnostics."""
    container = get_container(request)
    async with container.session_factory() as session:
        row = await CiFailureRepo(session).get(failure_id)
    if row is None:
        raise ApiError(404, "ci_failure_not_found", f"CI failure {failure_id} was not found")
    return _detail(row)


@router.post(
    "/ci/failures/{failure_id}/retry",
    response_model=CIFailureIngestResult,
    status_code=202,
)
async def retry_failure(request: Request, failure_id: str) -> CIFailureIngestResult:
    """Requeue a failed/ignored row; rate-limit budgets are not reset."""
    _, service = _service(request)
    retried = await service.retry(failure_id)
    if retried is None:
        raise ApiError(404, "ci_failure_not_found", f"CI failure {failure_id} was not found")
    if retried is False:
        raise ApiError(
            409,
            "ci_failure_not_retryable",
            "only failed, failed_remote_ci, or ignored failures can be retried",
        )
    return _result(failure_id, "accepted")


__all__ = ["router"]
