"""Read-only context artifact endpoints linked from reports (plan 38)."""

from __future__ import annotations

from fastapi import APIRouter, Request

from ...db.repositories import ArtifactRepo
from ...reporting.artifacts import artifact_detail, artifact_record
from ...reporting.models import ReportArtifact, ReportArtifactDetail
from ..errors import ApiError
from ..queries import load_project
from ._common import get_container

router = APIRouter(tags=["artifacts"])


@router.get("/projects/{project_id}/artifacts", response_model=list[ReportArtifact])
async def list_artifacts(request: Request, project_id: str) -> list[ReportArtifact]:
    """List versioned context artifacts for a project, newest first."""
    container = get_container(request)
    async with container.session_factory() as session:
        await load_project(session, project_id)
        rows = await ArtifactRepo(session).list_for_project(project_id)
        return [artifact_record(row) for row in rows]


@router.get(
    "/projects/{project_id}/artifacts/{artifact_id}",
    response_model=ReportArtifactDetail,
)
async def get_artifact(
    request: Request,
    project_id: str,
    artifact_id: str,
) -> ReportArtifactDetail:
    """Return one artifact with redacted JSON content."""
    container = get_container(request)
    async with container.session_factory() as session:
        await load_project(session, project_id)
        row = await ArtifactRepo(session).get(artifact_id)
        if row is None or row.project_id != project_id:
            raise ApiError(
                404,
                "artifact_not_found",
                f"artifact {artifact_id} was not found for project {project_id}",
            )
        return artifact_detail(row)


__all__ = ["router"]
