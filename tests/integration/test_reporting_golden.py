"""Golden-file report tests from seeded database scenarios (plan 10)."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker
from tests.planner_helpers import make_spec
from tests.reporting_helpers import seed_report_scenario

from devsandbox.config.settings import DevSandboxSettings
from devsandbox.db.models import (
    AttemptModel,
    EventModel,
    IntegrationModel,
    ProjectModel,
    TaskModel,
)
from devsandbox.reporting.builder import build_report
from devsandbox.reporting.pdf import render_pdf
from devsandbox.reporting.render import render_html, render_json, render_markdown

SCENARIOS = [
    "all_success",
    "mixed_failures",
    "blocked_chain",
    "conflict",
    "policy_denial",
]
GOLDEN_DIR = Path(__file__).resolve().parents[1] / "golden" / "reports"


def _clock() -> datetime:
    return datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)


def _settings(tmp_path: Path) -> DevSandboxSettings:
    return DevSandboxSettings(
        data_root=str(tmp_path / "data"),
        database_url="postgresql+asyncpg://unused/unused",
        agent={"model_budget": {"max_tokens": 5000, "max_requests": 100}},
    )


async def _build(db_engine, tmp_path: Path, scenario: str):
    settings = _settings(tmp_path)
    maker = async_sessionmaker(bind=db_engine, expire_on_commit=False)
    project_id = await seed_report_scenario(maker, scenario, make_spec(name=scenario))
    report = await build_report(project_id, maker, settings=settings, clock=_clock)
    return report


@pytest.mark.parametrize("scenario", SCENARIOS)
async def test_report_matches_golden_files(db_engine, tmp_path, scenario) -> None:
    report = await _build(db_engine, tmp_path, scenario)
    payload = json.dumps(report.model_dump(mode="json"), indent=2, sort_keys=True) + "\n"
    markdown = render_markdown(report)
    if not markdown.endswith("\n"):
        markdown += "\n"

    GOLDEN_DIR.mkdir(parents=True, exist_ok=True)
    json_path = GOLDEN_DIR / f"{scenario}.json"
    markdown_path = GOLDEN_DIR / f"{scenario}.md"
    if os.environ.get("UPDATE_GOLDEN"):
        json_path.write_text(payload, encoding="utf-8")
        markdown_path.write_text(markdown, encoding="utf-8")
    assert json_path.exists(), f"missing golden file {json_path}; run UPDATE_GOLDEN=1"
    assert markdown_path.exists(), f"missing golden file {markdown_path}; run UPDATE_GOLDEN=1"
    assert payload == json_path.read_text(encoding="utf-8")
    assert markdown == markdown_path.read_text(encoding="utf-8")


async def test_html_and_pdf_exports_are_self_contained(db_engine, tmp_path) -> None:
    report = await _build(db_engine, tmp_path, "all_success")

    rendered = render_html(report)
    assert rendered.startswith("<!doctype html>")
    assert "<table>" in rendered
    assert 'class="diff"' in rendered
    assert "/v1/projects/proj-all_success/artifacts/" in rendered

    first = render_pdf(report)
    second = render_pdf(report)
    assert first == second
    assert first.startswith(b"%PDF-1.4")
    assert first.rstrip().endswith(b"%%EOF")
    assert b"DevSandbox report" in first


async def test_context_artifacts_are_linked(db_engine, tmp_path) -> None:
    report = await _build(db_engine, tmp_path, "all_success")

    assert len(report.artifacts) == 1
    artifact = report.artifacts[0]
    assert artifact.kind == "repo_profile"
    assert artifact.generated_by == "analyzer"
    assert artifact.depends_on_paths == ["pyproject.toml"]
    assert artifact.link == f"/v1/projects/{report.header.project_id}/artifacts/{artifact.id}"


async def test_staging_instructions_point_at_project_mirror(db_engine, tmp_path) -> None:
    report = await _build(db_engine, tmp_path, "all_success")
    instructions = "\n".join(report.staging_instructions)
    mirror = f'"$DEVSANDBOX_DATA_ROOT/repos/{report.header.project_id}/repo.git"'

    assert f"git fetch {mirror}" in instructions
    assert "git merge --no-ff" in instructions


async def test_costs_are_split_and_budget_remaining(db_engine, tmp_path) -> None:
    report = await _build(db_engine, tmp_path, "all_success")
    assert report.costs.infra_usd == 0.25
    assert report.costs.inference_usd == 0.10
    assert report.costs.total_usd == 0.35
    assert report.costs.tokens == 1000
    assert report.costs.requests == 10
    assert report.costs.budget_tokens_remaining == 4000
    assert report.costs.budget_requests_remaining == 90


async def test_cost_dashboard_breaks_down_the_ledger(db_engine, tmp_path) -> None:
    report = await _build(db_engine, tmp_path, "all_success")

    by_kind = {bucket.label: bucket for bucket in report.cost_dashboard.by_kind}
    assert by_kind["infra"].total_usd == 0.25
    assert by_kind["inference"].total_usd == 0.10
    assert by_kind["inference"].tokens == 1000
    assert by_kind["inference"].requests == 10
    assert by_kind["inference"].share_percent == 28.57
    assert sum(bucket.total_usd for bucket in report.cost_dashboard.by_kind) == 0.35

    by_task = {bucket.label: bucket for bucket in report.cost_dashboard.by_task}
    assert by_task["build"].inference_usd == 0.10
    assert by_task["unassigned"].infra_usd == 0.25

    assert [bucket.label for bucket in report.cost_dashboard.by_day] == ["2026-01-01"]


async def test_report_redacts_secrets_and_is_read_only(db_engine, tmp_path) -> None:
    settings = _settings(tmp_path)
    maker = async_sessionmaker(bind=db_engine, expire_on_commit=False)
    project_id = await seed_report_scenario(maker, "mixed_failures", make_spec(name="canary"))
    canary = "sk-abcdefghijklmnopqrstuvwxyz012345"
    async with maker() as session:
        project = await session.get(ProjectModel, project_id)
        assert project is not None
        project.name = f"Report {canary}"

        tasks = (await session.execute(select(TaskModel))).scalars().all()
        task = next(row for row in tasks if row.project_id == project_id)
        task.result_json = {"note": f"leaked key {canary}", "files_changed": []}
        task.failure_json = {"kind": "validation", "summary": f"failure {canary}"}

        attempts = (await session.execute(select(AttemptModel))).scalars().all()
        attempt = next(row for row in attempts if row.task_id == task.id)
        attempt.failure_json = {"kind": "agent_error", "summary": f"attempt {canary}"}
        attempt.validation_report_json = {
            "status": "failed",
            "summary": f"validation {canary}",
            "checks": [],
            "files_changed": [],
        }

        integrations = (await session.execute(select(IntegrationModel))).scalars().all()
        integration = next(row for row in integrations if row.project_id == project_id)
        integration.detail = f"integration {canary}"

        events = (await session.execute(select(EventModel))).scalars().all()
        event = next(row for row in events if row.project_id == project_id)
        event.payload_json = {"note": f"event {canary}"}
        await session.commit()

    first = await build_report(project_id, maker, settings=settings, clock=_clock)
    second = await build_report(project_id, maker, settings=settings, clock=_clock)
    assert first == second
    rendered = [
        render_json(first),
        json.dumps(first.model_dump(mode="json")),
        render_markdown(first),
        render_html(first),
    ]
    for text in rendered:
        assert canary not in text
    assert "[REDACTED]" in rendered[0]


async def test_conflict_and_policy_warnings_are_reported(db_engine, tmp_path) -> None:
    conflict = await _build(db_engine, tmp_path, "conflict")
    assert conflict.integrations[0].status == "conflict"
    assert conflict.integrations[0].conflicting_files == ["src/app.py"]
    assert any("rebase task merge" in action for action in conflict.outstanding.suggested_actions)

    policy = await _build(db_engine, tmp_path, "policy_denial")
    joined = " ".join(policy.warnings)
    assert "policy denial" in joined
    assert "tampering" in joined
    assert "baseline" in joined
    assert policy.outstanding.warnings == sorted(set(policy.warnings))
