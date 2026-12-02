"""Shared server-sent-events helpers for the API (plan 10).

Streams are deliberately small and polling-based: the database and the
on-disk log files remain the source of truth, and every connection re-reads
them.  No in-process broadcast state is required, so multiple API workers and
the orchestration engine can run independently without coordination.
"""

from __future__ import annotations

import json
from typing import Any

SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "X-Accel-Buffering": "no",
}


def sse_frame(data: Any, *, event: str | None = None, event_id: str | None = None) -> str:
    """Render one server-sent event frame.

    ``data`` is JSON-encoded with sorted keys so golden output and tests are
    stable.  Callers must pass already-redacted data; this helper never
    inspects or rewrites payloads.
    """
    lines: list[str] = []
    if event_id is not None:
        lines.append(f"id: {event_id}")
    if event is not None:
        lines.append(f"event: {event}")
    payload = json.dumps(data, sort_keys=True, default=str)
    lines.append(f"data: {payload}")
    return "\n".join(lines) + "\n\n"


__all__ = ["SSE_HEADERS", "sse_frame"]
