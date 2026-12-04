"""Artifact link helpers shared by the report builder and API routes."""

from __future__ import annotations

from typing import Any

from ..common.redaction import redact
from ..db.models import ContextArtifactModel
from .models import ReportArtifact, ReportArtifactDetail


def artifact_link(project_id: str, artifact_id: str) -> str:
    """Return the stable relative API link for one artifact."""
    return f"/v1/projects/{project_id}/artifacts/{artifact_id}"


def artifact_record(row: ContextArtifactModel) -> ReportArtifact:
    """Convert an ORM artifact row into its report representation."""
    depends_on = row.depends_on_paths_json or []
    return ReportArtifact(
        id=row.id,
        kind=row.kind,
        revision=row.revision,
        generated_by=row.generated_by,
        content_hash=row.content_hash,
        stale=bool(row.stale),
        depends_on_paths=[str(path) for path in depends_on],
        created_at=row.created_at,
        link=artifact_link(row.project_id, row.id),
    )


def artifact_detail(row: ContextArtifactModel) -> ReportArtifactDetail:
    """Return an artifact with redacted JSON content for the API."""
    content = row.content_json if isinstance(row.content_json, dict) else {}
    safe: dict[str, Any] = redact(dict(content))
    return ReportArtifactDetail(
        **artifact_record(row).model_dump(),
        content=safe,
    )


__all__ = ["artifact_detail", "artifact_link", "artifact_record"]
