"""Project reporting: read-only report builder and renderers (plan 10)."""

from __future__ import annotations

from .builder import build_report
from .models import (
    ProjectReport,
    ReportArtifact,
    ReportArtifactDetail,
    ReportAttempt,
    ReportCheckResult,
    ReportCommit,
    ReportCostBucket,
    ReportCostDashboard,
    ReportCosts,
    ReportCounts,
    ReportDiff,
    ReportDiffFile,
    ReportFailure,
    ReportHeader,
    ReportIntegration,
    ReportOutstanding,
    ReportResourceEvent,
    ReportTask,
    ReportTestAggregate,
)
from .pdf import render_pdf
from .render import render_html, render_json, render_markdown

__all__ = [
    "ProjectReport",
    "ReportArtifact",
    "ReportArtifactDetail",
    "ReportAttempt",
    "ReportCheckResult",
    "ReportCommit",
    "ReportCostBucket",
    "ReportCostDashboard",
    "ReportCosts",
    "ReportCounts",
    "ReportDiff",
    "ReportDiffFile",
    "ReportFailure",
    "ReportHeader",
    "ReportIntegration",
    "ReportOutstanding",
    "ReportResourceEvent",
    "ReportTask",
    "ReportTestAggregate",
    "build_report",
    "render_html",
    "render_json",
    "render_markdown",
    "render_pdf",
]
