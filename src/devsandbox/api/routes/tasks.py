"""Task detail, attempt detail, logs, and manual retry endpoints (plan 10)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from ...common.errors import TaskNotFoundError
from ...common.ids import TaskId
from ...common.redaction import StreamingRedactor, redact
from ...common.types import TaskStatus
from ...db.models import AttemptModel
from ...db.repositories import AttemptRepo, TaskRepo
from ..errors import ApiError
from ..queries import (
    attempt_detail,
    load_task,
    task_attempts,
    task_detail,
)
from ..schemas import (
    AttemptDetail,
    LogChunk,
    RetryRequest,
    RetryResponse,
    TaskCancelResponse,
    TaskDetail,
    TaskPauseResponse,
)
from ..streaming import SSE_HEADERS, sse_frame
from ._common import get_container

router = APIRouter(tags=["tasks"])

_LOG_STREAM_CHUNK_BYTES = 64 * 1024
_LOG_STREAM_BATCH_BYTES = 32 * 1024


async def _dependencies(session: AsyncSession, task_id: str) -> list[str]:
    return await TaskRepo(session).dependencies_for_task(task_id)


@router.get("/tasks/{task_id}", response_model=TaskDetail)
async def get_task(request: Request, task_id: str) -> TaskDetail:
    container = get_container(request)
    async with container.session_factory() as session:
        task = await load_task(session, task_id)
        attempts = await task_attempts(session, task_id)
        return task_detail(
            task,
            attempts=attempts,
            dependencies=await _dependencies(session, task_id),
        )


@router.get("/tasks/{task_id}/attempts/{attempt_number}", response_model=AttemptDetail)
async def get_attempt(request: Request, task_id: str, attempt_number: int) -> AttemptDetail:
    container = get_container(request)
    async with container.session_factory() as session:
        await load_task(session, task_id)
        attempt = await AttemptRepo(session).get_for_task(task_id, attempt_number)
        if attempt is None:
            raise TaskNotFoundError(f"attempt {attempt_number} for task {task_id} not found")
        return attempt_detail(attempt)


def _within(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def _log_path(container_settings_data_root: str, attempt: AttemptModel, stream: str) -> Path:
    data_root = Path(container_settings_data_root)
    log_root = data_root / "logs" / attempt.id
    if stream == "agent" and attempt.agent_log_path:
        candidate = Path(attempt.agent_log_path)
    else:
        candidate = log_root / ("stderr.log" if stream == "stderr" else "stdout.log")
    allowed = (data_root / "logs", data_root / "workspaces")
    if not any(_within(candidate, root) for root in allowed):
        raise ApiError(
            400,
            "unsafe_log_path",
            "log path is outside the DevSandbox data root",
        )
    return candidate


def _read_tail(path: Path, *, max_bytes: int, max_lines: int) -> tuple[str, int, bool]:
    if not path.is_file():
        raise ApiError(404, "log_not_found", f"log file not found: {path.name}")
    size = path.stat().st_size
    with path.open("rb") as handle:
        if size > max_bytes:
            handle.seek(size - max_bytes)
        raw = handle.read(max_bytes)
    text = raw.decode("utf-8", errors="replace")
    lines = text.splitlines()
    truncated = size > max_bytes
    if len(lines) > max_lines:
        lines = lines[-max_lines:]
        truncated = True
    return "\n".join(lines), len(lines), truncated


@router.get(
    "/tasks/{task_id}/attempts/{attempt_number}/logs",
    response_model=LogChunk,
)
async def get_attempt_logs(
    request: Request,
    task_id: str,
    attempt_number: int,
    stream: Literal["agent", "stdout", "stderr"] = "agent",
    tail: int | None = None,
) -> LogChunk:
    container = get_container(request)
    max_lines = container.settings.api.max_log_lines
    requested_tail = max_lines if tail is None else tail
    if requested_tail < 1 or requested_tail > max_lines:
        raise ApiError(
            422,
            "invalid_tail",
            f"tail must be between 1 and {max_lines}",
        )
    async with container.session_factory() as session:
        await load_task(session, task_id)
        attempt = await AttemptRepo(session).get_for_task(task_id, attempt_number)
        if attempt is None:
            raise TaskNotFoundError(f"attempt {attempt_number} for task {task_id} not found")
        path = _log_path(container.settings.data_root, attempt, stream)
    content, lines, truncated = _read_tail(
        path,
        max_bytes=container.settings.api.max_log_bytes,
        max_lines=requested_tail,
    )
    return LogChunk(
        attempt_id=attempt.id,
        stream=stream,
        content=redact(content),
        lines=lines,
        truncated=truncated,
        path=str(path),
    )


def _read_log_increment(
    path: Path,
    offset: int,
    max_bytes: int,
) -> tuple[bytes, int, bool, bool]:
    """Read new bytes from ``offset``.

    Returns ``(data, new_offset, reset, exists)``.  ``reset`` means the file is
    shorter than the requested offset (truncated or replaced), so the caller
    must restart at zero.  ``exists`` is false while a live attempt has not
    created its log file yet.
    """
    try:
        size = path.stat().st_size
    except FileNotFoundError:
        return b"", offset, False, False
    reset = size < offset
    if reset:
        offset = 0
    if offset >= size:
        return b"", offset, reset, True
    with path.open("rb") as handle:
        handle.seek(offset)
        data = handle.read(min(max_bytes, size - offset))
    return data, offset + len(data), reset, True


def _complete_lines(buffer: bytes) -> tuple[list[bytes], bytes]:
    """Split a byte buffer into complete lines and an unterminated remainder."""
    if b"\n" not in buffer:
        return [], buffer
    parts = buffer.split(b"\n")
    remainder = parts.pop()
    return parts, remainder


@router.get("/tasks/{task_id}/attempts/{attempt_number}/logs/stream")
async def stream_attempt_logs(
    request: Request,
    task_id: str,
    attempt_number: int,
    stream: Literal["agent", "stdout", "stderr"] = "agent",
    offset: int = 0,
    poll_seconds: float = 1.0,
    once: bool = False,
) -> StreamingResponse:
    """Tail an attempt log as server-sent events.

    Each ``log`` frame contains redacted text and the raw byte ``offset`` that
    the next frame continues from, so a client can reconnect with ``offset``
    after a dropped connection.  Complete lines are emitted; a trailing
    partial line is flushed by the final ``end`` frame when ``once=true``.
    ``once=true`` is also the test/tooling mode: it streams the current backlog
    and closes.
    """
    if offset < 0:
        raise ApiError(422, "invalid_offset", "offset must be >= 0")
    if poll_seconds <= 0 or poll_seconds > 60:
        raise ApiError(422, "invalid_poll", "poll_seconds must be in (0, 60]")
    container = get_container(request)
    async with container.session_factory() as session:
        await load_task(session, task_id)
        attempt = await AttemptRepo(session).get_for_task(task_id, attempt_number)
        if attempt is None:
            raise TaskNotFoundError(f"attempt {attempt_number} for task {task_id} not found")
        attempt_id = attempt.id
        path = _log_path(container.settings.data_root, attempt, stream)
    if path.exists() and not path.is_file():
        raise ApiError(404, "log_not_found", f"log path is not a file: {path.name}")
    if once and not path.is_file():
        raise ApiError(404, "log_not_found", f"log file not found: {path.name}")

    async def generator() -> AsyncIterator[str]:
        current = offset
        pending = b""
        batch: list[str] = []
        batch_bytes = 0
        redactor = StreamingRedactor()
        while True:
            data, current, reset, _exists = await asyncio.to_thread(
                _read_log_increment,
                path,
                current,
                _LOG_STREAM_CHUNK_BYTES,
            )
            if reset:
                pending = b""
                batch.clear()
                batch_bytes = 0
                yield sse_frame(
                    {"attempt_id": attempt_id, "stream": stream, "offset": 0},
                    event="reset",
                )
            if data:
                pending += data
                lines, pending = _complete_lines(pending)
                for line in lines:
                    cleaned = redactor.redact_line(line.decode("utf-8", errors="replace") + "\n")
                    batch.append(cleaned)
                    batch_bytes += len(cleaned)
            if batch and (batch_bytes >= _LOG_STREAM_BATCH_BYTES or once or not data):
                content = "".join(batch)
                batch.clear()
                batch_bytes = 0
                end_offset = current - len(pending)
                yield sse_frame(
                    {
                        "attempt_id": attempt_id,
                        "stream": stream,
                        "offset": end_offset,
                        "content": content,
                        "lines": content.count("\n"),
                    },
                    event="log",
                    event_id=str(end_offset),
                )
            if once:
                if pending:
                    content = redactor.redact_line(pending.decode("utf-8", errors="replace"))
                    pending = b""
                    yield sse_frame(
                        {
                            "attempt_id": attempt_id,
                            "stream": stream,
                            "offset": current,
                            "content": content,
                            "lines": 1 if content else 0,
                        },
                        event="log",
                        event_id=str(current),
                    )
                yield sse_frame(
                    {"attempt_id": attempt_id, "stream": stream, "offset": current},
                    event="end",
                )
                return
            if data:
                continue
            if await request.is_disconnected():
                return
            await asyncio.sleep(poll_seconds)

    return StreamingResponse(
        generator(),
        media_type="text/event-stream",
        headers=SSE_HEADERS,
    )


@router.post("/tasks/{task_id}/cancel", response_model=TaskCancelResponse)
async def cancel_task(request: Request, task_id: str) -> TaskCancelResponse:
    """Cancel a queued or active task.

    The durable status change happens first (CANCELLED is terminal), then the
    engine process that owns the lease aborts the in-flight attempt and
    destroys its container.  Repeated calls are idempotent.  COMPLETED,
    FAILED, and BLOCKED tasks cannot be cancelled.
    """
    container = get_container(request)
    outcome = await container.projects.cancel_task(task_id, requested_by="api")
    aborted = False
    if container.engine is not None and not outcome.already_cancelled:
        aborted = await container.engine.cancel_running_task(task_id)
    return TaskCancelResponse(
        task_id=task_id,
        project_id=outcome.project_id,
        already_cancelled=outcome.already_cancelled,
        aborted=aborted,
        blocked_dependents=outcome.blocked_dependents,
    )


@router.post("/tasks/{task_id}/pause", response_model=TaskPauseResponse)
async def pause_task(request: Request, task_id: str) -> TaskPauseResponse:
    """Pause a queued task so the scheduler will not launch it.

    Only PENDING/READY/RETRY_WAIT tasks can be paused.  Active attempts are not
    resumable; cancel the task or pause the project instead.  Idempotent.
    """
    container = get_container(request)
    outcome = await container.projects.pause_task(task_id, requested_by="api")
    return TaskPauseResponse(
        task_id=outcome.task_id,
        project_id=outcome.project_id,
        status=outcome.status,
        paused=outcome.paused,
        changed=outcome.changed,
    )


@router.post("/tasks/{task_id}/resume", response_model=TaskPauseResponse)
async def resume_task(request: Request, task_id: str) -> TaskPauseResponse:
    """Resume a paused task; the next scheduling round may promote/launch it."""
    container = get_container(request)
    outcome = await container.projects.resume_task(task_id, requested_by="api")
    return TaskPauseResponse(
        task_id=outcome.task_id,
        project_id=outcome.project_id,
        status=outcome.status,
        paused=outcome.paused,
        changed=outcome.changed,
    )


@router.post("/tasks/{task_id}/retry", response_model=RetryResponse)
async def retry_task(
    request: Request, task_id: str, body: RetryRequest | None = None
) -> RetryResponse:
    """Re-open a BLOCKED task through the audited transition function.

    ``FAILED`` is terminal in the authoritative 00 §7 state machine; the API
    refuses to bypass that gate and requires a replan instead.  ``reset_budget``
    is explicit because it changes policy-derived retry accounting.
    """
    container = get_container(request)
    reset_budget = body.reset_budget if body is not None else False
    async with container.session_factory() as session:
        task = await load_task(session, task_id)
        status = TaskStatus(task.status)
        if status is not TaskStatus.BLOCKED:
            raise ApiError(
                409,
                "task_not_retryable",
                f"task {task_id} is {status.value}; only BLOCKED tasks can be "
                "re-opened manually (FAILED tasks require a replan)",
            )
        fields: dict[str, object] = {"blocked_reason": None}
        if reset_budget:
            fields["attempt_count"] = 0
            fields["max_retries"] = container.settings.retries.default_max_retries
        updated = await TaskRepo(session).transition(
            TaskId(task_id),
            [TaskStatus.BLOCKED],
            TaskStatus.PENDING,
            "manual retry requested through API",
            **fields,
        )
        await session.commit()
        return RetryResponse(
            task_id=task_id,
            status=updated.status,
            reset_budget=reset_budget,
        )


__all__ = ["router"]
