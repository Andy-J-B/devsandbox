"""CLI tests: Typer runner against the in-process ASGI app (plan 10)."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from tests.api_helpers import make_container, make_settings, spec_yaml
from tests.orchestrator_helpers import seed_attempt, seed_project
from typer.testing import CliRunner

from devsandbox.cifix.service import CIFixService
from devsandbox.cli.app import app
from devsandbox.common.types import TaskStatus
from devsandbox.config.policy import SecurityPolicy
from devsandbox.config.settings import CIFixSettings, PullRequestSettings
from devsandbox.db.models import Base
from devsandbox.db.repositories import CiFailureRepo
from devsandbox.spec.models import load_spec

runner = CliRunner()


class _StubCIProvider:
    """Deterministic GitHub Actions data for the CLI intake tests."""

    def _run(self, run_id: int, *, conclusion: str = "failure") -> dict[str, Any]:
        return {
            "id": run_id,
            "run_attempt": 1,
            "name": "CI",
            "path": ".github/workflows/ci.yml",
            "event": "push",
            "conclusion": conclusion,
            "head_branch": "main",
            "head_sha": f"{run_id:040x}",
            "html_url": f"https://github.com/acme/widgets/actions/runs/{run_id}",
            "head_repository": {"full_name": "acme/widgets"},
            "created_at": datetime.now(UTC).isoformat(),
        }

    async def fetch_repository(self, repository: str) -> dict[str, Any]:
        return {
            "full_name": repository,
            "default_branch": "main",
            "clone_url": f"https://github.com/{repository}.git",
        }

    async def fetch_run(self, repository: str, run_id: int) -> dict[str, Any]:
        return self._run(run_id)

    async def list_runs_for_branch(
        self, repository: str, branch: str, *, per_page: int = 30
    ) -> list[dict[str, Any]]:
        return [self._run(22222), self._run(22223, conclusion="success")]

    async def list_jobs(self, repository: str, run_id: int) -> list[dict[str, Any]]:
        return []

    async def fetch_job_log(self, repository: str, job_id: int) -> str:
        return ""

    async def list_runs_for_sha(self, repository: str, sha: str) -> list[dict[str, Any]]:
        return []

    async def list_check_runs(self, repository: str, sha: str) -> list[dict[str, Any]]:
        return []


@pytest.fixture
def cli_settings(cli_db, tmp_path, monkeypatch):
    """Point the local CLI at the test database and fake external services."""
    settings = make_settings(str(tmp_path / "data"), database_url=cli_db)
    (tmp_path / "data").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr("devsandbox.cli.client.get_settings", lambda: settings)

    def _fake_build_container(local_settings):
        engine = create_async_engine(local_settings.database_url)
        maker = async_sessionmaker(bind=engine, expire_on_commit=False)
        container = make_container(settings=local_settings, session_factory=maker)
        if local_settings.ci_fix.enabled:
            container = replace(
                container,
                ci_fix=CIFixService(
                    maker,
                    projects=container.projects,
                    policy=SecurityPolicy(local_settings),
                    settings=local_settings,
                    provider=_StubCIProvider(),
                    data_root=Path(local_settings.data_root),
                ),
            )
        return container

    monkeypatch.setattr("devsandbox.api.bootstrap.build_container", _fake_build_container)
    return settings


@pytest.fixture
def cli_db(postgres_url):
    """Create a clean schema for the CLI's own event loops."""

    async def _reset() -> None:
        engine = create_async_engine(postgres_url)
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.drop_all)
            await connection.run_sync(Base.metadata.create_all)
        await engine.dispose()

    asyncio.run(_reset())
    yield postgres_url
    asyncio.run(_reset())


def _invoke(*args: str):
    return runner.invoke(app, list(args), catch_exceptions=False)


def _json(result) -> object:
    return json.loads(result.stdout)


def _write_spec(tmp_path: Path, *, name: str = "cli-demo") -> Path:
    path = tmp_path / "spec.yaml"
    path.write_text(spec_yaml(name=name), encoding="utf-8")
    return path


def test_help_lists_commands(cli_settings) -> None:
    result = _invoke("--help")
    assert result.exit_code == 0
    for command in (
        "submit",
        "plan",
        "show-plan",
        "edit-plan",
        "reorder-plan",
        "plan-diff",
        "approve",
        "start",
        "status",
        "tasks",
        "logs",
        "events",
        "report",
        "validate-spec",
        "plan-eval",
        "cancel-task",
        "pause-task",
        "resume-task",
        "open-pr",
        "storage",
        "gc",
        "ci",
    ):
        assert command in result.stdout


def test_open_pr_is_policy_gated_and_reports_provider_result(cli_settings, tmp_path) -> None:
    spec = _write_spec(tmp_path)
    submitted = _json(_invoke("--local", "--json", "submit", str(spec)))
    project_id = submitted["id"]

    disabled = _invoke("--local", "--json", "open-pr", project_id)
    assert disabled.exit_code == 2
    assert "pull_requests_disabled" in disabled.stdout + disabled.stderr

    cli_settings.security.allow_push = True
    cli_settings.pull_requests = PullRequestSettings(
        enabled=True,
        provider="github",
        token_ref="github_token",
    )
    result = _invoke("--local", "--json", "open-pr", project_id)
    assert result.exit_code == 0, result.stdout
    payload = _json(result)
    assert payload["status"] == "created"
    assert payload["provider"] == "github"
    assert payload["url"] == "https://github.com/acme/demo/pull/12"


def test_plan_eval_runs_template_planner_on_local_fixtures(cli_settings, tmp_path) -> None:
    from tests.context_helpers import build_fixture_repo

    fixture = build_fixture_repo(tmp_path, "python-pytest")
    case_dir = tmp_path / "cases"
    case_dir.mkdir()
    (case_dir / "python.yaml").write_text(
        spec_yaml(name="eval-python", repo_path=str(fixture.source)),
        encoding="utf-8",
    )

    result = _invoke("--json", "plan-eval", str(case_dir))

    assert result.exit_code == 0, result.stdout
    report = _json(result)
    assert report["suite"] == "cases"
    assert report["summaries"][0]["planner"] == "template"
    assert report["cases"][0]["planners"]["template"]["valid"] is True

    markdown = _invoke("plan-eval", str(case_dir), "--markdown")
    assert markdown.exit_code == 0, markdown.stdout
    assert "# Planner evaluation: cases" in markdown.stdout


def test_db_commands_are_documented_and_restore_requires_confirmation(
    cli_settings, tmp_path
) -> None:
    help_result = _invoke("db", "--help")
    assert help_result.exit_code == 0
    for command in ("backup", "verify", "restore", "upgrade", "downgrade"):
        assert command in help_result.stdout

    refused = _invoke(
        "db",
        "restore",
        "--from",
        str(tmp_path / "missing.dump"),
    )
    assert refused.exit_code == 2
    assert "--yes" in refused.stdout or "--yes" in refused.stderr


def test_validate_spec_offline(cli_settings, tmp_path) -> None:
    spec = _write_spec(tmp_path)
    result = _invoke("--json", "validate-spec", str(spec))
    assert result.exit_code == 0
    payload = _json(result)
    assert payload["name"] == "cli-demo"
    assert payload["repo"]["path"]

    broken = tmp_path / "broken.yaml"
    broken.write_text("name: broken\ngoals: nope\n", encoding="utf-8")
    failed = _invoke("validate-spec", str(broken))
    assert failed.exit_code == 2
    assert "invalid project spec" in failed.stdout or "invalid project spec" in failed.stderr


def test_ci_commands_ingest_scan_list_show_and_retry(cli_settings) -> None:
    cli_settings.ci_fix = CIFixSettings(
        enabled=True,
        allowed_repositories=["acme/widgets"],
        token_ref="unused-token-ref",
        webhook_secret_ref="unused-webhook-ref",
        dry_run=True,
    )

    ingested = _invoke(
        "--local", "--json", "ci", "ingest", "--repo", "acme/widgets", "--run-id", "12345"
    )
    assert ingested.exit_code == 0, ingested.stdout
    ingest_result = _json(ingested)["results"][0]
    assert ingest_result["status"] == "accepted"

    scanned = _invoke(
        "--local", "--json", "ci", "scan", "--repo", "acme/widgets", "--lookback-minutes", "60"
    )
    assert scanned.exit_code == 0, scanned.stdout
    scan_results = _json(scanned)["results"]
    assert len(scan_results) == 1
    assert scan_results[0]["status"] == "accepted"

    listed = _invoke("--local", "--json", "ci", "list", "--status", "received", "--limit", "10")
    assert listed.exit_code == 0, listed.stdout
    rows = _json(listed)
    assert {row["id"] for row in rows} == {
        ingest_result["failure_id"],
        scan_results[0]["failure_id"],
    }

    shown = _invoke("--local", "--json", "ci", "show", ingest_result["failure_id"])
    assert shown.exit_code == 0, shown.stdout
    detail = _json(shown)
    assert detail["id"] == ingest_result["failure_id"]
    assert detail["repository"] == "acme/widgets"
    assert detail["run_id"] == 12345
    assert detail["workflow_name"] == "CI"

    async def _mark_failed() -> None:
        engine = create_async_engine(cli_settings.database_url)
        maker = async_sessionmaker(bind=engine, expire_on_commit=False)
        async with maker() as session:
            await CiFailureRepo(session).update_fields(
                ingest_result["failure_id"],
                status="failed",
                reason="test",
                claimed_by=None,
                claimed_at=None,
            )
            await session.commit()
        await engine.dispose()

    asyncio.run(_mark_failed())
    retried = _invoke("--local", "--json", "ci", "retry", ingest_result["failure_id"])
    assert retried.exit_code == 0, retried.stdout
    assert _json(retried)["status"] == "accepted"


def test_ci_commands_require_the_feature_to_be_enabled(cli_settings) -> None:
    result = _invoke("--local", "--json", "ci", "ingest", "--repo", "acme/widgets", "--run-id", "1")

    assert result.exit_code == 2
    assert "ci_fix_disabled" in result.stdout + result.stderr


def test_full_supervised_flow(cli_settings, tmp_path) -> None:
    spec = _write_spec(tmp_path)

    submitted = _invoke("--local", "--json", "submit", str(spec))
    assert submitted.exit_code == 0, submitted.stdout
    project = _json(submitted)
    project_id = project["id"]

    planned = _invoke("--local", "--json", "plan", project_id)
    assert planned.exit_code == 0, planned.stdout
    plan = _json(planned)
    plan_id = plan["id"]
    assert plan["status"] == "proposed"

    keys = [task["key"] for task in plan["tasks"]]
    wanted = list(reversed(keys))
    reordered = _invoke("--local", "--json", "reorder-plan", plan_id, *wanted)
    assert reordered.exit_code == 0, reordered.stdout
    assert [task["key"] for task in _json(reordered)["tasks"]] == wanted

    show = _invoke("--local", "show-plan", project_id, "--md")
    assert show.exit_code == 0
    assert plan["tasks"][0]["key"] in show.stdout

    approved = _invoke("--local", "--json", "approve", plan_id)
    assert approved.exit_code == 0, approved.stdout
    assert _json(approved)["status"] == "active"

    started = _invoke("--local", "--json", "start", project_id)
    assert started.exit_code == 0, started.stdout
    assert _json(started)["status"] == "executing"

    status = _invoke("--local", "--json", "status", project_id)
    assert status.exit_code == 0
    assert _json(status)["status"] == "executing"

    tasks = _invoke("--local", "--json", "tasks", project_id)
    assert tasks.exit_code == 0
    task_rows = _json(tasks)
    assert len(task_rows) == len(plan["tasks"])

    events = _invoke("--local", "--json", "events", project_id)
    assert events.exit_code == 0
    assert any(event["type"] == "project.created" for event in _json(events))

    out = tmp_path / "report.md"
    report = _invoke("--local", "report", project_id, "--out", str(out))
    assert report.exit_code == 0, report.stdout
    assert out.exists()
    text = out.read_text(encoding="utf-8")
    assert text.startswith("# DevSandbox report")
    assert plan["tasks"][0]["key"] in text

    json_report = _invoke("--local", "--json", "report", project_id)
    assert json_report.exit_code == 0
    assert _json(json_report)["header"]["project_id"] == project_id

    pdf_out = tmp_path / "report.pdf"
    pdf_report = _invoke("--local", "report", project_id, "--format", "pdf", "--out", str(pdf_out))
    assert pdf_report.exit_code == 0, pdf_report.stdout + pdf_report.stderr
    assert pdf_out.read_bytes().startswith(b"%PDF-1.4")


def test_approve_records_note_conditions_and_warning_acknowledgement(
    cli_settings, tmp_path
) -> None:
    spec = _write_spec(tmp_path, name="approval-flags")
    project_id = _json(_invoke("--local", "--json", "submit", str(spec)))["id"]
    plan = _json(_invoke("--local", "--json", "plan", project_id))
    plan_id = plan["id"]

    first_task = plan["tasks"][0]
    second_task = {**first_task, "key": "second-task", "title": "Second task"}
    patch_file = tmp_path / "patch.json"
    patch_file.write_text(
        json.dumps({"tasks": [first_task, second_task]}),
        encoding="utf-8",
    )
    patched = _invoke("--local", "--json", "edit-plan", plan_id, "--file", str(patch_file))
    assert patched.exit_code == 0, patched.stdout
    assert _json(patched)["issues"]

    denied = _invoke("--local", "approve", plan_id)
    assert denied.exit_code == 2
    combined = denied.stdout + denied.stderr
    assert "acknowledge_warnings" in combined

    approved = _invoke(
        "--local",
        "--json",
        "approve",
        plan_id,
        "--note",
        "ship api_key=supersecret",
        "--condition",
        "run focused tests",
        "--condition",
        "token=abcdef123",
        "--acknowledge-warnings",
        "--expected-version",
        "1",
    )
    assert approved.exit_code == 0, approved.stdout
    payload = _json(approved)
    assert payload["warnings_acknowledged"] is True
    assert payload["approval_note"] == "ship [REDACTED]"
    assert payload["approval_conditions"] == ["run focused tests", "[REDACTED]"]


def test_plan_diff_command(cli_settings, tmp_path) -> None:
    spec = _write_spec(tmp_path, name="diff-command")
    project_id = _json(_invoke("--local", "--json", "submit", str(spec)))["id"]
    first = _json(_invoke("--local", "--json", "plan", project_id))

    async def _second_plan():
        engine = create_async_engine(cli_settings.database_url)
        maker = async_sessionmaker(bind=engine, expire_on_commit=False)
        try:
            async with maker() as session:
                container = make_container(settings=cli_settings, session_factory=maker)
                plan = await container.plan_services(session).create_plan(project_id)
                await session.commit()
                return plan.id
        finally:
            await engine.dispose()

    second_id = asyncio.run(_second_plan())

    result = _invoke("--local", "--json", "plan-diff", second_id)
    assert result.exit_code == 0, result.stdout
    diff = _json(result)
    assert diff["version_from"] == 1
    assert diff["version_to"] == 2

    explicit = _invoke("--local", "--json", "plan-diff", second_id, "--against", first["id"])
    assert explicit.exit_code == 0, explicit.stdout
    assert _json(explicit)["version_from"] == 1


def test_cancelled_project_exits_non_zero(cli_settings, tmp_path) -> None:
    spec = _write_spec(tmp_path, name="cancel-demo")
    submitted = _invoke("--local", "--json", "submit", str(spec))
    project_id = _json(submitted)["id"]

    cancelled = _invoke("--local", "--json", "cancel", project_id)
    assert cancelled.exit_code == 0
    assert _json(cancelled)["status"] == "cancelled"

    status = _invoke("--local", "--json", "status", project_id)
    assert status.exit_code == 1
    assert _json(status)["status"] == "cancelled"


def test_api_errors_are_reported(cli_settings) -> None:
    result = _invoke("--local", "status", "missing-project")
    assert result.exit_code == 2
    combined = result.stdout + result.stderr
    assert "not found" in combined.lower()


def test_logs_show_redacted_attempt_output(cli_settings, cli_db, tmp_path) -> None:
    async def _seed() -> str:
        engine = create_async_engine(cli_db)
        maker = async_sessionmaker(bind=engine, expire_on_commit=False)
        spec = load_spec(spec_yaml(name="log-demo"))
        _, _, tasks = await seed_project(
            maker,
            spec,
            keys=["t-a"],
            statuses={"t-a": TaskStatus.RUNNING},
            project_status="executing",
        )
        task = tasks["t-a"]
        await seed_attempt(maker, task.id, attempt_id="att-cli")
        await engine.dispose()
        return task.id

    task_id = asyncio.run(_seed())
    log_dir = Path(cli_settings.data_root) / "logs" / "att-cli"
    log_dir.mkdir(parents=True, exist_ok=True)
    (log_dir / "stdout.log").write_text("agent output\napi_key=clisecretvalue\n", encoding="utf-8")

    result = _invoke("--local", "logs", task_id, "--attempt", "1", "--stream", "stdout")
    assert result.exit_code == 0, result.stdout
    assert "agent output" in result.stdout
    assert "clisecretvalue" not in result.stdout
    assert "[REDACTED]" in result.stdout


def test_logs_follow_once_streams_redacted_backlog(cli_settings, cli_db) -> None:
    async def _seed() -> str:
        engine = create_async_engine(cli_db)
        maker = async_sessionmaker(bind=engine, expire_on_commit=False)
        spec = load_spec(spec_yaml(name="log-follow-cli"))
        _, _, tasks = await seed_project(
            maker,
            spec,
            keys=["t-a"],
            statuses={"t-a": TaskStatus.RUNNING},
            project_status="executing",
        )
        task = tasks["t-a"]
        await seed_attempt(maker, task.id, attempt_id="att-follow-cli")
        await engine.dispose()
        return task.id

    task_id = asyncio.run(_seed())
    log_dir = Path(cli_settings.data_root) / "logs" / "att-follow-cli"
    log_dir.mkdir(parents=True, exist_ok=True)
    (log_dir / "stdout.log").write_text(
        "streamed output\napi_key=clifollowsecret\n",
        encoding="utf-8",
    )

    result = _invoke(
        "--local",
        "logs",
        task_id,
        "--attempt",
        "1",
        "--stream",
        "stdout",
        "--follow",
        "--once",
    )
    assert result.exit_code == 0, result.stdout
    assert "streamed output" in result.stdout
    assert "clifollowsecret" not in result.stdout
    assert "[REDACTED]" in result.stdout

    refused = _invoke(
        "--local",
        "logs",
        task_id,
        "--attempt",
        "1",
        "--tail",
        "5",
        "--follow",
    )
    assert refused.exit_code == 2
    assert "--tail" in (refused.stdout + refused.stderr)


def test_tasks_watch_once_emits_live_snapshot(cli_settings, cli_db) -> None:
    async def _seed() -> str:
        engine = create_async_engine(cli_db)
        maker = async_sessionmaker(bind=engine, expire_on_commit=False)
        spec = load_spec(spec_yaml(name="task-watch-cli"))
        project, _, _ = await seed_project(
            maker,
            spec,
            keys=["t-a"],
            statuses={"t-a": TaskStatus.RUNNING},
            project_status="executing",
        )
        await engine.dispose()
        return project.id

    project_id = asyncio.run(_seed())
    result = _invoke("--local", "--json", "tasks", project_id, "--watch", "--once")
    assert result.exit_code == 0, result.stdout
    snapshot = _json(result)
    assert snapshot["project"]["id"] == project_id
    assert snapshot["tasks"][0]["key"] == "t-a"
    assert snapshot["tasks"][0]["status"] == "running"


def test_cancel_task_command(cli_settings, cli_db) -> None:
    async def _seed() -> str:
        engine = create_async_engine(cli_db)
        maker = async_sessionmaker(bind=engine, expire_on_commit=False)
        spec = load_spec(spec_yaml(name="cancel-task-cli"))
        _, _, tasks = await seed_project(
            maker,
            spec,
            keys=["t-a"],
            statuses={"t-a": TaskStatus.READY},
            project_status="executing",
        )
        task_id = tasks["t-a"].id
        await engine.dispose()
        return task_id

    task_id = asyncio.run(_seed())
    result = _invoke("--local", "--json", "cancel-task", task_id)
    assert result.exit_code == 0, result.stdout + result.stderr
    payload = _json(result)
    assert payload["task_id"] == task_id
    assert payload["status"] == "cancelled"


def test_pause_resume_task_commands(cli_settings, cli_db) -> None:
    async def _seed() -> str:
        engine = create_async_engine(cli_db)
        maker = async_sessionmaker(bind=engine, expire_on_commit=False)
        spec = load_spec(spec_yaml(name="pause-task-cli"))
        _, _, tasks = await seed_project(
            maker,
            spec,
            keys=["t-a"],
            statuses={"t-a": TaskStatus.READY},
            project_status="executing",
        )
        task_id = tasks["t-a"].id
        await engine.dispose()
        return task_id

    task_id = asyncio.run(_seed())
    paused = _invoke("--local", "--json", "pause-task", task_id)
    assert paused.exit_code == 0, paused.stdout + paused.stderr
    payload = _json(paused)
    assert payload["task_id"] == task_id
    assert payload["paused"] is True
    assert payload["status"] == "ready"

    resumed = _invoke("--local", "--json", "resume-task", task_id)
    assert resumed.exit_code == 0, resumed.stdout + resumed.stderr
    assert _json(resumed)["paused"] is False


def test_storage_report_and_gc_commands(cli_settings) -> None:
    import os
    import time

    from devsandbox.config.settings import StorageSettings

    cli_settings.storage = StorageSettings(
        workspace_retention_hours=1,
        log_retention_hours=1,
        validation_retention_hours=1,
        keep_latest_log_directories=0,
    )
    data_root = Path(cli_settings.data_root)
    old_log = data_root / "logs" / "old-attempt" / "stdout.log"
    old_log.parent.mkdir(parents=True, exist_ok=True)
    old_log.write_text("old output\n", encoding="utf-8")
    old_workspace = data_root / "workspaces" / "p1" / "old-attempt" / "file.txt"
    old_workspace.parent.mkdir(parents=True, exist_ok=True)
    old_workspace.write_text("old\n", encoding="utf-8")
    stale = time.time() - 10 * 3600
    for path in (old_log, old_log.parent, old_workspace, old_workspace.parent):
        os.utime(path, (stale, stale))

    usage = _invoke("--local", "--json", "storage")
    assert usage.exit_code == 0, usage.stdout + usage.stderr
    usage_payload = _json(usage)
    assert usage_payload["data_root"] == str(data_root)
    assert usage_payload["categories"]["logs"]["files"] == 1
    assert usage_payload["categories"]["workspaces"]["files"] == 1

    preview = _invoke("--local", "--json", "gc", "--dry-run")
    assert preview.exit_code == 0, preview.stdout + preview.stderr
    preview_payload = _json(preview)
    assert preview_payload["dry_run"] is True
    assert len(preview_payload["removed_paths"]) == 2
    assert old_log.exists()

    collected = _invoke("--local", "--json", "gc")
    assert collected.exit_code == 0, collected.stdout + collected.stderr
    collected_payload = _json(collected)
    assert collected_payload["dry_run"] is False
    assert len(collected_payload["removed_paths"]) == 2
    assert not old_log.parent.exists()
    assert not old_workspace.parent.exists()
