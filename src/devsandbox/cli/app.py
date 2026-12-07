"""Typer CLI for DevSandbox (plan 10).

Every command is a thin wrapper around the ``/v1`` HTTP API.  Use ``--local``
to run the same commands against an in-process ASGI app (real database and
services, no network listener).  ``serve`` runs the API and the orchestration
engine together.
"""

from __future__ import annotations

import asyncio
import json
import sys
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import typer
from rich.console import Console
from rich.table import Table

from ..agents.secrets import SecretProvider
from ..common.errors import ConfigError, DevSandboxError, SpecError
from ..config.policy import SecurityPolicy
from ..config.settings import get_settings
from ..db.backup import (
    backup_database,
    restore_database,
    sanitize_database_url,
    verify_backup,
)
from ..planner.evaluation import (
    EvaluationReport,
    load_eval_cases,
    render_evaluation_markdown,
    run_evaluation,
)
from ..planner.interfaces import Planner
from ..planner.llm import LLMPlanner, OpenAICompatibleClient
from ..planner.templates import TemplatePlanner
from ..spec.models import load_spec
from .client import ApiClient, CliError, open_client

app = typer.Typer(
    name="devsandbox",
    help="Sandboxed coding-agent orchestration: API, plans, tasks, and reports.",
    no_args_is_help=True,
    add_completion=False,
)
console = Console()
db_app = typer.Typer(
    name="db",
    help="Offline database maintenance: backup, restore, and migrations.",
    no_args_is_help=True,
)
app.add_typer(db_app, name="db")
ci_app = typer.Typer(
    name="ci",
    help="CI failure intake and inspection for autonomous repair.",
    no_args_is_help=True,
)
app.add_typer(ci_app, name="ci")


@dataclass
class CliState:
    """Global options shared by every command."""

    json_output: bool = False
    local: bool = False
    api_url: str | None = None
    token: str | None = None
    timeout: float = 30.0


def _state(ctx: typer.Context) -> CliState:
    state = ctx.obj
    if isinstance(state, CliState):
        return state
    return CliState()


def _client(state: CliState) -> AbstractAsyncContextManager[ApiClient]:
    return open_client(
        local=state.local,
        api_url=state.api_url,
        token=state.token,
        timeout=state.timeout,
    )


def _emit_json(value: Any) -> None:
    typer.echo(json.dumps(value, indent=2, sort_keys=True, default=str))


def _format_bytes(value: Any) -> str:
    """Render a byte count with binary units for human-readable tables."""
    try:
        size = float(value)
    except (TypeError, ValueError):
        return "—"
    units = ["B", "KiB", "MiB", "GiB", "TiB"]
    index = 0
    while size >= 1024.0 and index < len(units) - 1:
        size /= 1024.0
        index += 1
    if index == 0:
        return f"{int(size)} {units[index]}"
    return f"{size:.1f} {units[index]}"


def _truncate(value: Any, width: int = 60) -> str:
    text = "" if value is None else str(value)
    text = " ".join(text.split())
    return text if len(text) <= width else text[: width - 1] + "…"


def _table(title: str, columns: list[str], rows: list[list[Any]]) -> Table:
    table = Table(title=title, header_style="bold")
    for column in columns:
        table.add_column(column, overflow="fold")
    for row in rows:
        table.add_row(*[_truncate(cell) for cell in row])
    return table


def _print_task_table(tasks: list[dict[str, Any]], title: str = "Tasks") -> None:
    rows = [
        [
            task.get("key"),
            task.get("title"),
            task.get("status"),
            f"{task.get('attempt_count', 0)}/{task.get('max_retries', 0)}",
            task.get("blocked_reason") or "",
        ]
        for task in tasks
    ]
    console.print(
        _table(
            title,
            ["Key", "Title", "Status", "Attempts", "Blocked / failure"],
            rows,
        )
    )


def _print_plan(plan: dict[str, Any]) -> None:
    console.print(
        f"[bold]Plan {plan.get('id')}[/bold]  version={plan.get('version')}  "
        f"status={plan.get('status')}  generated_by={plan.get('generated_by', '')}"
    )
    if plan.get("rationale"):
        console.print(str(plan["rationale"]))
    tasks = plan.get("tasks") or []
    rows = [
        [
            task.get("key"),
            task.get("title"),
            ", ".join(task.get("depends_on") or []) or "—",
            task.get("priority", 50),
        ]
        for task in tasks
        if isinstance(task, dict)
    ]
    console.print(_table("Plan tasks", ["Key", "Title", "Depends on", "Priority"], rows))
    issues = plan.get("issues") or []
    if issues:
        console.print("\n[bold]Graph issues[/bold]")
        for issue in issues:
            if isinstance(issue, dict):
                level = "error" if issue.get("is_error") else "warning"
                console.print(f"- {level}: {issue.get('message', issue)}")


def _print_plan_diff(diff: dict[str, Any]) -> None:
    console.print(
        f"[bold]Plan diff[/bold]  v{diff.get('version_from')} → v{diff.get('version_to')}"
    )
    for label, key in (
        ("Added", "added"),
        ("Removed", "removed"),
        ("Changed", "changed"),
        ("Dependency changes", "dependency_changes"),
    ):
        values = diff.get(key) or []
        console.print(f"{label}: {', '.join(str(value) for value in values) or '—'}")
    if diff.get("rationale_changed"):
        console.print("Rationale changed")


def _print_project(project: dict[str, Any]) -> None:
    counts = project.get("counts") or {}
    console.print(
        f"[bold]{project.get('name')}[/bold]  id={project.get('id')}\n"
        f"status={project.get('status')}  mode={project.get('mode')}  "
        f"active_plan={project.get('active_plan_id')}\n"
        f"repo={project.get('repo_source')}  channel={project.get('main_branch')}  "
        f"staging={project.get('staging_branch')}"
    )
    console.print(
        "tasks: "
        f"{counts.get('total', 0)} total, {counts.get('completed', 0)} completed, "
        f"{counts.get('failed', 0)} failed, {counts.get('blocked', 0)} blocked, "
        f"{counts.get('running', 0)} running, {counts.get('pending', 0)} pending"
    )


def _failed_status(status: str | None) -> bool:
    return status in {"failed", "cancelled"}


def _exit_if_failed(status: str | None) -> None:
    if _failed_status(status):
        raise typer.Exit(code=1)


def _alembic_config(database_url: str) -> Any:
    """Build an Alembic config that resolves the packaged migrations."""
    from ..db.migrations_runner import alembic_config

    return alembic_config(database_url)


def _alembic_upgrade(database_url: str) -> None:
    """Apply the packaged migrations to ``database_url``."""
    from ..db.migrations_runner import run_startup_migrations

    run_startup_migrations(database_url)


def _alembic_move(database_url: str, revision: str, *, upgrade: bool) -> None:
    """Upgrade or downgrade to ``revision`` using the packaged migrations."""
    from alembic import command

    config = _alembic_config(database_url)
    if upgrade:
        command.upgrade(config, revision)
    else:
        command.downgrade(config, revision)


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


@app.callback()
def root(
    ctx: typer.Context,
    json_output: bool = typer.Option(
        False, "--json", help="Emit machine-readable JSON instead of tables."
    ),
    local: bool = typer.Option(
        False,
        "--local",
        help="Use an in-process ASGI client (no HTTP server required).",
    ),
    api_url: str | None = typer.Option(
        None,
        "--api-url",
        envvar="DEVSANDBOX_API_URL",
        help="Base URL of a running DevSandbox API.",
    ),
    token: str | None = typer.Option(
        None,
        "--token",
        envvar="DEVSANDBOX_API_TOKEN",
        help="Bearer token (or set DEVSANDBOX_API_TOKEN).",
    ),
    timeout: float = typer.Option(30.0, "--timeout", help="HTTP timeout in seconds."),
) -> None:
    """Global options for every command."""
    ctx.obj = CliState(
        json_output=json_output,
        local=local,
        api_url=api_url,
        token=token,
        timeout=timeout,
    )


@db_app.command("backup")
def db_backup(
    ctx: typer.Context,
    out: Path = typer.Option(..., "--out", "-o", help="Destination custom-format dump."),
    overwrite: bool = typer.Option(False, "--overwrite", help="Replace an existing dump."),
) -> None:
    """Write a PostgreSQL custom-format dump plus a manifest sidecar."""
    state = _state(ctx)
    settings = get_settings()
    try:
        result = asyncio.run(backup_database(settings.database_url, out, overwrite=overwrite))
    except DevSandboxError as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(code=2) from exc
    if state.json_output:
        _emit_json(result.model_dump(mode="json"))
        return
    manifest = result.manifest
    console.print(
        f"[bold]Backup written[/bold] {result.path}\n"
        f"bytes={_format_bytes(manifest.bytes)}  sha256={manifest.sha256}\n"
        f"database={manifest.database}  alembic_revision={manifest.alembic_revision or 'unknown'}"
    )


@db_app.command("verify")
def db_verify(
    ctx: typer.Context,
    source: Path = typer.Option(..., "--from", help="Custom-format dump to verify."),
    require_manifest: bool = typer.Option(
        False,
        "--require-manifest",
        help="Fail when the dump has no checksum/manifest sidecar.",
    ),
) -> None:
    """Verify a dump and its sidecar manifest without restoring it."""
    state = _state(ctx)
    try:
        result = asyncio.run(verify_backup(source, require_manifest=require_manifest))
    except DevSandboxError as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(code=2) from exc
    if state.json_output:
        _emit_json(result.model_dump(mode="json"))
        return
    if result.checksum_verified:
        console.print(
            f"[bold]Backup verified[/bold] {result.path}\n"
            f"bytes={_format_bytes(result.bytes)}  sha256={result.sha256}\n"
            f"manifest={result.manifest_path}"
        )
    else:
        console.print(
            f"[yellow]Backup readable but unverified[/yellow] {result.path}\n"
            f"bytes={_format_bytes(result.bytes)}  sha256={result.sha256}\n"
            f"{result.detail}"
        )


@db_app.command("restore")
def db_restore(
    ctx: typer.Context,
    source: Path = typer.Option(..., "--from", help="Custom-format dump to restore."),
    yes: bool = typer.Option(False, "--yes", help="Confirm the destructive restore."),
    clean: bool = typer.Option(True, "--clean/--no-clean", help="Drop objects before restore."),
    force: bool = typer.Option(False, "--force", help="Restore even if the checksum mismatches."),
    require_manifest: bool = typer.Option(
        False,
        "--require-manifest",
        help="Refuse a dump without a checksum/manifest sidecar.",
    ),
) -> None:
    """Restore a dump into the configured database (stop the server first)."""
    state = _state(ctx)
    if not yes:
        typer.secho("refusing to restore without --yes", fg="red", err=True)
        raise typer.Exit(code=2)
    settings = get_settings()
    try:
        result = asyncio.run(
            restore_database(
                settings.database_url,
                source,
                clean=clean,
                force=force,
                require_manifest=require_manifest,
            )
        )
    except DevSandboxError as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(code=2) from exc
    if state.json_output:
        _emit_json(result.model_dump(mode="json"))
        return
    console.print(
        f"[bold]Restore complete[/bold] {result.source} → database={result.database} "
        f"clean={result.cleaned}"
    )


@db_app.command("upgrade")
def db_upgrade(
    ctx: typer.Context,
    revision: str = typer.Argument("head", help="Target Alembic revision."),
) -> None:
    """Apply migrations up to ``revision`` (default: head)."""
    state = _state(ctx)
    settings = get_settings()
    try:
        _alembic_move(settings.database_url, revision, upgrade=True)
    except Exception as exc:
        typer.secho(f"database upgrade failed: {exc}", fg="red", err=True)
        raise typer.Exit(code=2) from exc
    if state.json_output:
        _emit_json({"revision": revision, "direction": "upgrade"})
    else:
        console.print(f"[bold]Database upgraded[/bold] to {revision}")


@db_app.command("downgrade")
def db_downgrade(
    ctx: typer.Context,
    revision: str = typer.Argument("-1", help="Target Alembic revision (default: one step)."),
) -> None:
    """Roll migrations back to ``revision``."""
    state = _state(ctx)
    settings = get_settings()
    try:
        _alembic_move(settings.database_url, revision, upgrade=False)
    except Exception as exc:
        typer.secho(f"database downgrade failed: {exc}", fg="red", err=True)
        raise typer.Exit(code=2) from exc
    if state.json_output:
        _emit_json({"revision": revision, "direction": "downgrade"})
    else:
        console.print(f"[bold]Database downgraded[/bold] to {revision}")


@app.command("init-db")
def init_db(ctx: typer.Context) -> None:
    """Create/upgrade the database schema using Alembic."""
    settings = get_settings()
    try:
        _alembic_upgrade(settings.database_url)
    except Exception as exc:  # alembic raises its own exception types
        typer.secho(f"database migration failed: {exc}", fg="red", err=True)
        raise typer.Exit(code=2) from exc
    typer.echo(f"database is up to date: {sanitize_database_url(settings.database_url)}")


@app.command()
def serve(
    ctx: typer.Context,
    host: str | None = typer.Option(None, "--host", help="Bind address (default 127.0.0.1)."),
    port: int | None = typer.Option(None, "--port", help="Bind port (default 8000)."),
    token: str | None = typer.Option(
        None, "--token", envvar="DEVSANDBOX_API_TOKEN", help="Override the API token."
    ),
    no_engine: bool = typer.Option(
        False, "--no-engine", help="Serve read-only HTTP without the orchestration engine."
    ),
    log_level: str = typer.Option("info", "--log-level"),
) -> None:
    """Run the API server (and orchestration engine) until interrupted."""
    from pydantic import SecretStr

    from ..api.server import run
    from ..api.tokens import tokens_from_settings
    from ..common.errors import ConfigError

    settings = get_settings()
    if token:
        settings = settings.model_copy(update={"api_token": SecretStr(token)})
    # A token file or additional_tokens is enough; the primary environment
    # variable is not required when rotation is driven by `api.token_file`.
    try:
        configured_tokens = tokens_from_settings(settings)
    except ConfigError as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(code=2) from exc
    if not configured_tokens:
        typer.secho(
            "DEVSANDBOX_API_TOKEN (or api.token / api.token_file) is required "
            "before serving the API.",
            fg="red",
            err=True,
        )
        raise typer.Exit(code=2)
    try:
        run(settings, host=host, port=port, run_engine=not no_engine, log_level=log_level)
    except KeyboardInterrupt:
        return


@app.command()
def submit(
    ctx: typer.Context,
    spec: Path = typer.Argument(
        ..., exists=True, dir_okay=False, readable=True, help="Path to a project YAML spec."
    ),
    repo: str | None = typer.Option(
        None, "--repo", help="Override the spec repository with a local path or URL."
    ),
) -> None:
    """Submit a project spec."""
    state = _state(ctx)
    text = spec.read_text(encoding="utf-8")

    async def _run() -> dict[str, Any]:
        async with _client(state) as client:
            return await client.submit_project(text, repo=repo)

    try:
        project = asyncio.run(_run())
    except CliError as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(code=2) from exc
    if state.json_output:
        _emit_json(project)
    else:
        console.print(
            f"submitted project [bold]{project.get('id')}[/bold] "
            f"({project.get('name')}) status={project.get('status')}"
        )


@app.command()
def plan(ctx: typer.Context, project: str = typer.Argument(...)) -> None:
    """Generate a new plan version for a project."""
    state = _state(ctx)

    async def _run() -> dict[str, Any]:
        async with _client(state) as client:
            return await client.create_plan(project)

    try:
        result = asyncio.run(_run())
    except CliError as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(code=2) from exc
    if state.json_output:
        _emit_json(result)
    else:
        _print_plan(result)


@app.command("show-plan")
def show_plan(
    ctx: typer.Context,
    project: str = typer.Argument(...),
    md: bool = typer.Option(False, "--md", help="Render the plan(s) as Markdown."),
) -> None:
    """Show the newest plan (or all plans as Markdown)."""
    state = _state(ctx)

    async def _run() -> Any:
        async with _client(state) as client:
            if md:
                return await client.plans_markdown(project)
            plans = await client.list_plans(project)
            return plans[0] if plans else None

    try:
        result = asyncio.run(_run())
    except CliError as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(code=2) from exc
    if result is None:
        typer.secho("no plan exists for this project", fg="yellow", err=True)
        raise typer.Exit(code=1)
    if md:
        typer.echo(result)
    elif state.json_output:
        _emit_json(result)
    else:
        _print_plan(result)


@app.command()
def approve(
    ctx: typer.Context,
    plan_id: str = typer.Argument(..., help="Plan id returned by `plan` / `show-plan`."),
    approver: str = typer.Option("user", "--approver"),
    note: str | None = typer.Option(None, "--note", help="Approval note (redacted)."),
    conditions: list[str] | None = typer.Option(
        None, "--condition", help="Repeatable approval condition (redacted)."
    ),
    acknowledge_warnings: bool = typer.Option(
        False,
        "--acknowledge-warnings",
        help="Approve despite graph warnings after reviewing them.",
    ),
    expected_version: int | None = typer.Option(
        None,
        "--expected-version",
        help="Reject approval if the plan version changed since review.",
    ),
) -> None:
    """Approve a proposed plan and activate it."""
    state = _state(ctx)

    async def _run() -> dict[str, Any]:
        async with _client(state) as client:
            return await client.approve_plan(
                plan_id,
                approver=approver,
                note=note,
                conditions=conditions,
                acknowledge_warnings=acknowledge_warnings,
                expected_version=expected_version,
            )

    try:
        result = asyncio.run(_run())
    except CliError as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(code=2) from exc
    if state.json_output:
        _emit_json(result)
    else:
        console.print(
            f"approved plan [bold]{result.get('id')}[/bold] status={result.get('status')}"
        )
        if result.get("approval_note"):
            console.print(f"note: {result['approval_note']}")
        for condition in result.get("approval_conditions") or []:
            console.print(f"condition: {condition}")
        if result.get("warnings_acknowledged"):
            console.print("warnings acknowledged")


@app.command("plan-diff")
def plan_diff(
    ctx: typer.Context,
    plan_id: str = typer.Argument(...),
    against: str | None = typer.Option(
        None,
        "--against",
        help="Plan id to compare against (default: previous version).",
    ),
) -> None:
    """Diff a plan against its previous version (or an explicit plan)."""
    state = _state(ctx)

    async def _run() -> dict[str, Any]:
        async with _client(state) as client:
            return await client.plan_diff(plan_id, against=against)

    try:
        result = asyncio.run(_run())
    except CliError as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(code=2) from exc
    if state.json_output:
        _emit_json(result)
    else:
        _print_plan_diff(result)


@app.command()
def reject(
    ctx: typer.Context,
    plan_id: str = typer.Argument(...),
    reason: str = typer.Option("rejected by user", "--reason"),
) -> None:
    """Reject a proposed plan (the project stays awaiting approval)."""
    state = _state(ctx)

    async def _run() -> dict[str, Any]:
        async with _client(state) as client:
            return await client.reject_plan(plan_id, reason=reason)

    try:
        result = asyncio.run(_run())
    except CliError as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(code=2) from exc
    if state.json_output:
        _emit_json(result)
    else:
        console.print(
            f"rejected plan [bold]{result.get('id')}[/bold] reason={result.get('rejection_reason')}"
        )


@app.command("edit-plan")
def edit_plan(
    ctx: typer.Context,
    plan_id: str = typer.Argument(...),
    patch_file: Path = typer.Option(
        ...,
        "--file",
        exists=True,
        dir_okay=False,
        readable=True,
        help="JSON PlanPatch: tasks/upsert_tasks/remove_keys/order/metadata.",
    ),
) -> None:
    """Apply a pre-approval plan patch from a JSON file."""
    state = _state(ctx)
    try:
        patch = json.loads(patch_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        typer.secho(f"invalid patch file: {exc}", fg="red", err=True)
        raise typer.Exit(code=2) from exc
    if not isinstance(patch, dict):
        typer.secho("patch file must contain a JSON object", fg="red", err=True)
        raise typer.Exit(code=2)

    async def _run() -> dict[str, Any]:
        async with _client(state) as client:
            return await client.edit_plan(plan_id, patch)

    try:
        result = asyncio.run(_run())
    except CliError as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(code=2) from exc
    if state.json_output:
        _emit_json(result)
    else:
        _print_plan(result)


@app.command("reorder-plan")
def reorder_plan(
    ctx: typer.Context,
    plan_id: str = typer.Argument(...),
    keys: list[str] = typer.Argument(..., help="Every task key, in the desired order."),
) -> None:
    """Reorder the tasks of a pre-approval plan."""
    state = _state(ctx)

    async def _run() -> dict[str, Any]:
        async with _client(state) as client:
            return await client.reorder_plan(plan_id, keys)

    try:
        result = asyncio.run(_run())
    except CliError as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(code=2) from exc
    if state.json_output:
        _emit_json(result)
    else:
        _print_plan(result)


def _control(ctx: typer.Context, project: str, action: str) -> None:
    state = _state(ctx)
    actions = {
        "start": ApiClient.start,
        "pause": ApiClient.pause,
        "resume": ApiClient.resume,
        "cancel": ApiClient.cancel,
    }
    method = actions[action]

    async def _run() -> dict[str, Any]:
        async with _client(state) as client:
            return await method(client, project)

    try:
        result = asyncio.run(_run())
    except CliError as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(code=2) from exc
    if state.json_output:
        _emit_json(result)
    else:
        console.print(f"{action}: [bold]{result.get('id')}[/bold] status={result.get('status')}")


@app.command()
def start(ctx: typer.Context, project: str = typer.Argument(...)) -> None:
    """Start/resume execution of an approved, planned project."""
    _control(ctx, project, "start")


@app.command()
def pause(ctx: typer.Context, project: str = typer.Argument(...)) -> None:
    """Pause task scheduling for a project."""
    _control(ctx, project, "pause")


@app.command()
def resume(ctx: typer.Context, project: str = typer.Argument(...)) -> None:
    """Resume a paused project."""
    _control(ctx, project, "resume")


@app.command()
def cancel(ctx: typer.Context, project: str = typer.Argument(...)) -> None:
    """Cancel all outstanding work for a project."""
    _control(ctx, project, "cancel")


@app.command("open-pr")
def open_pr(ctx: typer.Context, project: str = typer.Argument(...)) -> None:
    """Push staging and open/return the GitHub or GitLab PR/MR (policy-gated)."""
    state = _state(ctx)

    async def _run() -> dict[str, Any]:
        async with _client(state) as client:
            return await client.open_pull_request(project)

    try:
        result = asyncio.run(_run())
    except CliError as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(code=2) from exc
    if state.json_output:
        _emit_json(result)
    else:
        status = result.get("status")
        detail = f" {result.get('url')}" if result.get("url") else ""
        console.print(f"pull request: [bold]{status}[/bold]{detail}")
        if result.get("detail"):
            console.print(str(result["detail"]))
    if result.get("status") not in {"created", "existing"}:
        raise typer.Exit(code=1)


@app.command()
def mode(
    ctx: typer.Context,
    project: str = typer.Argument(...),
    new_mode: str = typer.Argument(..., metavar="MODE", help="supervised|autonomous"),
) -> None:
    """Explicitly change the project mode (policy-checked)."""
    state = _state(ctx)
    if new_mode not in {"supervised", "autonomous"}:
        typer.secho("mode must be 'supervised' or 'autonomous'", fg="red", err=True)
        raise typer.Exit(code=2)

    async def _run() -> dict[str, Any]:
        async with _client(state) as client:
            return await client.set_mode(project, new_mode)

    try:
        result = asyncio.run(_run())
    except CliError as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(code=2) from exc
    if state.json_output:
        _emit_json(result)
    else:
        console.print(f"mode: [bold]{result.get('mode')}[/bold] status={result.get('status')}")


@app.command()
def status(
    ctx: typer.Context,
    project: str | None = typer.Argument(None),
    watch: bool = typer.Option(False, "--watch", help="Keep polling the project status."),
    interval: float = typer.Option(2.0, "--interval"),
) -> None:
    """Show system status, or one project's status."""
    state = _state(ctx)

    async def _run() -> Any:
        async with _client(state) as client:
            if project is None:
                return await client.system_status()
            return await client.get_project(project)

    try:
        result = asyncio.run(_run())
    except CliError as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(code=2) from exc

    if project is None:
        if state.json_output:
            _emit_json(result)
        else:
            engine = (result or {}).get("engine") or {}
            console.print(
                f"[bold]DevSandbox[/bold] version={result.get('version')}  "
                f"pressure={result.get('pressure')}  projects={result.get('projects')}\n"
                f"engine: running={len(engine.get('running') or [])} "
                f"ready={len(engine.get('ready_queue') or [])} "
                f"paused={engine.get('paused')} lease={engine.get('lease_holder')}"
            )
        return

    if state.json_output:
        _emit_json(result)
    else:
        _print_project(result)
    if watch:
        import time

        last_status = result.get("status")
        while not _failed_status(last_status) and last_status not in {"completed"}:
            time.sleep(max(0.2, interval))
            result = asyncio.run(_run())
            last_status = result.get("status")
            if not state.json_output:
                console.print(f"status={last_status}")
        _exit_if_failed(last_status)
    _exit_if_failed(result.get("status"))


@app.command()
def storage(ctx: typer.Context) -> None:
    """Report data-root disk usage by category."""
    state = _state(ctx)

    async def _run() -> Any:
        async with _client(state) as client:
            return await client.storage()

    try:
        result = asyncio.run(_run())
    except CliError as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(code=2) from exc

    if state.json_output:
        _emit_json(result)
        return
    categories = result.get("categories") or {}
    rows = [
        [
            name,
            _format_bytes(usage.get("bytes", 0)),
            usage.get("files", 0),
            usage.get("directories", 0),
            usage.get("newest_mtime") or "—",
        ]
        for name, usage in sorted(categories.items())
        if isinstance(usage, dict)
    ]
    console.print(
        f"[bold]Data root[/bold] {result.get('data_root')}  "
        f"total={_format_bytes(result.get('total_bytes', 0))}  "
        f"free={_format_bytes(result.get('filesystem_free_bytes', 0))} / "
        f"{_format_bytes(result.get('filesystem_total_bytes', 0))}"
    )
    console.print(
        _table("Storage by category", ["Category", "Size", "Files", "Dirs", "Newest"], rows)
    )


@app.command()
def gc(
    ctx: typer.Context,
    dry_run: bool = typer.Option(False, "--dry-run", help="Preview removals only."),
) -> None:
    """Expire stale workspaces, logs, and validation scratch trees."""
    state = _state(ctx)

    async def _run() -> Any:
        async with _client(state) as client:
            return await client.gc(dry_run=dry_run)

    try:
        result = asyncio.run(_run())
    except CliError as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(code=2) from exc

    if state.json_output:
        _emit_json(result)
        return
    mode = "would remove" if result.get("dry_run") else "removed"
    console.print(
        f"[bold]Storage GC[/bold] {mode} {len(result.get('removed_paths') or [])} path(s), "
        f"reclaimed={_format_bytes(result.get('bytes_reclaimed', 0))}, "
        f"skipped active={result.get('skipped_active', 0)}"
    )
    for path in result.get("removed_paths") or []:
        console.print(f"- {path}")
    for error in result.get("errors") or []:
        console.print(f"[red]- {error}[/red]")


@app.command()
def tasks(
    ctx: typer.Context,
    project: str = typer.Argument(...),
    watch: bool = typer.Option(False, "--watch", "-w", help="Stream live task status."),
    once: bool = typer.Option(
        False,
        "--once",
        help="With --watch, print the current snapshot and exit.",
    ),
    poll_seconds: float = typer.Option(1.0, "--poll-interval", help="Stream poll interval."),
) -> None:
    """List tasks (status, attempts, blocked/failure info)."""
    state = _state(ctx)

    async def _run() -> list[dict[str, Any]]:
        async with _client(state) as client:
            return await client.list_tasks(project)

    async def _watch() -> None:
        async with _client(state) as client:
            async for frame in client.stream_task_status(
                project,
                poll_seconds=poll_seconds,
                once=once,
            ):
                if state.json_output:
                    _emit_json(frame)
                elif "tasks" in frame and "project" in frame:
                    summary = frame["project"]
                    console.print(
                        f"[bold]{summary.get('name')}[/bold]  "
                        f"status={summary.get('status')}  "
                        f"attempts={summary.get('counts', {}).get('running', 0)} running"
                    )
                    _print_task_table(frame.get("tasks") or [])
                elif "key" in frame:
                    console.print(
                        f"{frame.get('key')}  [bold]{frame.get('status')}[/bold]  "
                        f"{frame.get('title', '')}"
                    )
                elif set(frame) == {"id"}:
                    console.print(f"removed task {frame.get('id')}")

    try:
        if watch:
            asyncio.run(_watch())
            return
        result = asyncio.run(_run())
    except KeyboardInterrupt:
        return
    except CliError as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(code=2) from exc
    if state.json_output:
        _emit_json(result)
    else:
        _print_task_table(result)


@app.command()
def logs(
    ctx: typer.Context,
    task: str = typer.Argument(...),
    attempt: int | None = typer.Option(None, "--attempt", "-a", help="Attempt number."),
    stream: str = typer.Option("agent", "--stream", help="agent|stdout|stderr"),
    tail: int | None = typer.Option(None, "--tail", help="Maximum lines to show."),
    follow: bool = typer.Option(False, "--follow", "-f", help="Stream appended output."),
    once: bool = typer.Option(
        False,
        "--once",
        help="With --follow, stop after the current backlog (script/test mode).",
    ),
) -> None:
    """Show redacted logs for a task attempt."""
    state = _state(ctx)
    if follow and tail is not None:
        typer.secho("--tail cannot be combined with --follow", fg="red", err=True)
        raise typer.Exit(code=2)

    async def _resolve(client: ApiClient) -> int:
        detail = await client.get_task(task)
        attempts = detail.get("attempts") or []
        if attempt is not None:
            return attempt
        if not attempts:
            raise CliError("task has no attempts yet")
        return max(int(item.get("number", 0)) for item in attempts)

    async def _run() -> dict[str, Any]:
        async with _client(state) as client:
            number = await _resolve(client)
            return await client.logs(task, number, stream=stream, tail=tail)

    async def _follow() -> None:
        async with _client(state) as client:
            number = await _resolve(client)
            async for frame in client.stream_logs(
                task,
                number,
                stream=stream,
                once=once,
            ):
                if state.json_output:
                    _emit_json(frame)
                elif "content" in frame:
                    typer.echo(frame.get("content", ""), nl=False)

    try:
        if follow:
            asyncio.run(_follow())
            return
        chunk = asyncio.run(_run())
    except KeyboardInterrupt:
        return
    except CliError as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(code=2) from exc
    if state.json_output:
        _emit_json(chunk)
    else:
        typer.echo(chunk.get("content", ""))
        if chunk.get("truncated"):
            typer.secho(
                f"(truncated to {chunk.get('lines')} lines; file={chunk.get('path')})",
                fg="yellow",
                err=True,
            )


def _print_event(event: dict[str, Any]) -> None:
    console.print(
        f"{event.get('at')}  [bold]{event.get('type')}[/bold]  "
        f"project={event.get('project_id')} task={event.get('task_id') or '—'}"
    )
    payload = event.get("payload") or {}
    if payload:
        console.print(f"  {json.dumps(payload, sort_keys=True, default=str)}")


@app.command()
def events(
    ctx: typer.Context,
    project: str = typer.Argument(...),
    follow: bool = typer.Option(False, "--follow", "-f", help="Stream new events."),
    since: str | None = typer.Option(None, "--since", help="Event id to resume after."),
    limit: int = typer.Option(200, "--limit"),
) -> None:
    """Show the append-only audit trail."""
    state = _state(ctx)

    async def _run() -> None:
        async with _client(state) as client:
            if follow:
                async for event in client.stream_events(project, since=since):
                    if state.json_output:
                        _emit_json(event)
                    else:
                        _print_event(event)
                return
            rows = await client.events(project, since=since, limit=limit)
            if state.json_output:
                _emit_json(rows)
                return
            for event in rows:
                _print_event(event)

    try:
        asyncio.run(_run())
    except KeyboardInterrupt:
        return
    except CliError as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(code=2) from exc


@app.command()
def report(
    ctx: typer.Context,
    project: str = typer.Argument(...),
    out: Path | None = typer.Option(None, "--out", "-o", help="Write the report to a file."),
    fmt: str = typer.Option("markdown", "--format", help="markdown|json|html|pdf"),
) -> None:
    """Render the current project report (read-only and deterministic)."""
    state = _state(ctx)
    if fmt not in {"markdown", "json", "html", "pdf"}:
        typer.secho("format must be markdown, json, html, or pdf", fg="red", err=True)
        raise typer.Exit(code=2)
    selected = "json" if state.json_output else fmt

    async def _run() -> Any:
        async with _client(state) as client:
            detail = await client.get_project(project)
            payload = (
                await client.report_pdf(project)
                if selected == "pdf"
                else await client.report(project, fmt=selected)
            )
            return detail, payload

    try:
        detail, payload = asyncio.run(_run())
    except CliError as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(code=2) from exc

    if isinstance(payload, bytes):
        if out is None:
            sys.stdout.buffer.write(payload)
            sys.stdout.buffer.flush()
        else:
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(payload)
            typer.secho(f"wrote report to {out}", fg="green", err=True)
    else:
        text = payload if isinstance(payload, str) else json.dumps(payload, indent=2, default=str)
        if out is None:
            typer.echo(text)
        else:
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(text + ("\n" if not text.endswith("\n") else ""), encoding="utf-8")
            typer.secho(f"wrote report to {out}", fg="green", err=True)
    _exit_if_failed((detail or {}).get("status"))


@app.command("validate-spec")
def validate_spec(
    ctx: typer.Context,
    spec: Path = typer.Argument(..., exists=True, dir_okay=False, readable=True),
) -> None:
    """Validate a project spec offline (no database or network needed)."""
    state = _state(ctx)
    try:
        parsed = load_spec(spec)
    except SpecError as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(code=2) from exc
    if state.json_output:
        _emit_json(parsed.model_dump(mode="json"))
        return
    console.print(
        _table(
            f"Spec: {spec}",
            ["Field", "Value"],
            [
                ["name", parsed.name],
                ["repo", parsed.repo.path or parsed.repo.url],
                ["ref", parsed.repo.ref],
                ["goals", len(parsed.goals)],
                ["requirements", len(parsed.requirements)],
                ["checks", len(parsed.validation.commands)],
            ],
        )
    )


@app.command("plan-eval")
def plan_eval(
    ctx: typer.Context,
    cases: Path = typer.Argument(
        ...,
        exists=True,
        file_okay=False,
        readable=True,
        help="Directory of local-repo spec YAML files used as evaluation cases.",
    ),
    include_llm: bool = typer.Option(
        False, "--llm", help="Also run the configured LLM planner and compare it."
    ),
    model: str | None = typer.Option(None, "--model", help="Override agent.default_model."),
    base_url: str | None = typer.Option(
        None, "--base-url", help="Override agent.base_url for the LLM planner."
    ),
    secret_ref: str | None = typer.Option(
        None, "--secret-ref", help="Secret name, file, or env var holding the provider key."
    ),
    max_repairs: int = typer.Option(2, "--max-repairs", min=0, max=10),
    markdown: bool = typer.Option(False, "--markdown", help="Print a Markdown report."),
    out: Path | None = typer.Option(None, "--out", help="Write the report to this file."),
) -> None:
    """Compare template and LLM plans on local fixture repos (offline harness)."""
    state = _state(ctx)
    settings = get_settings()
    policy = SecurityPolicy(settings)

    async def _run() -> EvaluationReport:
        eval_cases = await load_eval_cases(cases)
        planners: list[Planner] = [TemplatePlanner()]
        client: OpenAICompatibleClient | None = None
        if include_llm:
            resolved_model = model or settings.agent.default_model
            resolved_url = base_url or settings.agent.base_url
            if not resolved_model or not resolved_url:
                raise ConfigError(
                    "--llm needs a model and base URL: set DEVSANDBOX_AGENT__DEFAULT_MODEL "
                    "and DEVSANDBOX_AGENT__BASE_URL, or pass --model/--base-url"
                )
            resolved_secret = secret_ref or settings.agent.secret_ref
            api_key = (
                SecretProvider(settings).resolve(resolved_secret)
                if resolved_secret is not None
                else None
            )
            client = OpenAICompatibleClient(
                base_url=resolved_url,
                model=resolved_model,
                api_key=api_key,
            )
            planners.append(
                LLMPlanner(
                    client,
                    model=resolved_model,
                    fallback=TemplatePlanner(),
                    policy=policy,
                    planner_config=settings.planner,
                    max_repairs=max_repairs,
                )
            )
        try:
            return await run_evaluation(
                eval_cases,
                planners,
                suite=cases.name,
                settings=settings,
                policy=policy,
            )
        finally:
            if client is not None:
                await client.aclose()

    try:
        report = asyncio.run(_run())
    except (CliError, ConfigError, DevSandboxError, ValueError) as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(code=2) from exc

    rendered = (
        render_evaluation_markdown(report)
        if markdown
        else json.dumps(report.model_dump(mode="json"), indent=2, sort_keys=True, default=str)
    )
    if out is not None:
        out.write_text(rendered, encoding="utf-8")
        if not state.json_output:
            typer.echo(f"wrote evaluation report to {out}")
        return
    if state.json_output and not markdown:
        _emit_json(report.model_dump(mode="json"))
    else:
        typer.echo(rendered)


@app.command()
def retry(
    ctx: typer.Context,
    task: str = typer.Argument(...),
    reset_budget: bool = typer.Option(
        False, "--reset-budget", help="Reset attempt counters (audited, explicit)."
    ),
) -> None:
    """Manually re-open a BLOCKED task (FAILED tasks require a replan)."""
    state = _state(ctx)

    async def _run() -> dict[str, Any]:
        async with _client(state) as client:
            return await client.retry(task, reset_budget=reset_budget)

    try:
        result = asyncio.run(_run())
    except CliError as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(code=2) from exc
    if state.json_output:
        _emit_json(result)
    else:
        console.print(
            f"retry: task={result.get('task_id')} status={result.get('status')} "
            f"reset_budget={result.get('reset_budget')}"
        )


@app.command("cancel-task")
def cancel_task(ctx: typer.Context, task: str = typer.Argument(...)) -> None:
    """Cancel one queued or running task (idempotent)."""
    state = _state(ctx)

    async def _run() -> dict[str, Any]:
        async with _client(state) as client:
            return await client.cancel_task(task)

    try:
        result = asyncio.run(_run())
    except CliError as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(code=2) from exc
    if state.json_output:
        _emit_json(result)
    else:
        console.print(
            f"cancel-task: task={result.get('task_id')} status={result.get('status')} "
            f"aborted={result.get('aborted')}"
        )


def _task_hold(ctx: typer.Context, task: str, action: str) -> None:
    state = _state(ctx)
    methods = {"pause-task": ApiClient.pause_task, "resume-task": ApiClient.resume_task}
    method = methods[action]

    async def _run() -> dict[str, Any]:
        async with _client(state) as client:
            return await method(client, task)

    try:
        result = asyncio.run(_run())
    except CliError as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(code=2) from exc
    if state.json_output:
        _emit_json(result)
    else:
        console.print(
            f"{action}: task={result.get('task_id')} status={result.get('status')} "
            f"paused={result.get('paused')}"
        )


@app.command("pause-task")
def pause_task(ctx: typer.Context, task: str = typer.Argument(...)) -> None:
    """Pause a queued task (not an active attempt)."""
    _task_hold(ctx, task, "pause-task")


@app.command("resume-task")
def resume_task(ctx: typer.Context, task: str = typer.Argument(...)) -> None:
    """Resume a paused task."""
    _task_hold(ctx, task, "resume-task")


def _print_ci_results(payload: dict[str, Any], state: CliState) -> None:
    if state.json_output:
        _emit_json(payload)
        return
    results = payload.get("results") or []
    if not results:
        console.print("no CI failures found")
        return
    console.print(
        _table(
            "CI failures",
            ["Failure", "Status", "Reason"],
            [
                [item.get("failure_id"), item.get("status"), item.get("reason") or ""]
                for item in results
            ],
        )
    )


@ci_app.command("ingest")
def ci_ingest(
    ctx: typer.Context,
    repo: str = typer.Option(..., "--repo", help="Repository, e.g. owner/name."),
    run_id: int | None = typer.Option(None, "--run-id", help="Workflow run id to ingest."),
    lookback_minutes: int = typer.Option(
        60, "--lookback-minutes", min=1, help="Scan window when --run-id is omitted."
    ),
) -> None:
    """Ingest one workflow run, or scan recent default-branch failures."""
    state = _state(ctx)

    async def _run() -> dict[str, Any]:
        async with _client(state) as client:
            return await client.ingest_ci_failure(
                repo, run_id=run_id, lookback_minutes=lookback_minutes
            )

    try:
        payload = asyncio.run(_run())
    except CliError as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(code=2) from exc
    _print_ci_results(payload, state)


@ci_app.command("scan")
def ci_scan(
    ctx: typer.Context,
    repo: str = typer.Option(..., "--repo", help="Repository, e.g. owner/name."),
    lookback_minutes: int = typer.Option(
        60, "--lookback-minutes", min=1, help="How far back to scan for failures."
    ),
) -> None:
    """Scan recent failed default-branch runs (no-public-ingress fallback)."""
    state = _state(ctx)

    async def _run() -> dict[str, Any]:
        async with _client(state) as client:
            return await client.ingest_ci_failure(repo, lookback_minutes=lookback_minutes)

    try:
        payload = asyncio.run(_run())
    except CliError as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(code=2) from exc
    _print_ci_results(payload, state)


@ci_app.command("list")
def ci_list(
    ctx: typer.Context,
    status: str | None = typer.Option(None, "--status", help="Filter by failure status."),
    repository: str | None = typer.Option(
        None, "--repository", "--repo", help="Filter by repository."
    ),
    limit: int = typer.Option(100, "--limit", min=1, max=500),
) -> None:
    """List CI failures newest first."""
    state = _state(ctx)

    async def _run() -> list[dict[str, Any]]:
        async with _client(state) as client:
            return await client.list_ci_failures(status=status, repository=repository, limit=limit)

    try:
        rows = asyncio.run(_run())
    except CliError as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(code=2) from exc
    if state.json_output:
        _emit_json(rows)
        return
    if not rows:
        console.print("no CI failures recorded")
        return
    console.print(
        _table(
            "CI failures",
            ["Id", "Repository", "Run", "Workflow", "Status", "Branch", "Verification"],
            [
                [
                    row.get("id"),
                    row.get("repository"),
                    row.get("run_id"),
                    row.get("workflow_name"),
                    row.get("status"),
                    row.get("head_branch"),
                    row.get("verification_status") or "",
                ]
                for row in rows
            ],
        )
    )


@ci_app.command("show")
def ci_show(ctx: typer.Context, failure_id: str = typer.Argument(...)) -> None:
    """Show one failure and its bounded, redacted diagnostics."""
    state = _state(ctx)

    async def _run() -> dict[str, Any]:
        async with _client(state) as client:
            return await client.get_ci_failure(failure_id)

    try:
        detail = asyncio.run(_run())
    except CliError as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(code=2) from exc
    if state.json_output:
        _emit_json(detail)
        return

    fields: list[list[Any]] = [
        ["id", detail.get("id")],
        ["repository", detail.get("repository")],
        ["run", f"{detail.get('run_id')} (attempt {detail.get('run_attempt')})"],
        ["workflow", detail.get("workflow_name")],
        ["event", detail.get("event")],
        ["conclusion", detail.get("conclusion")],
        ["branch", detail.get("head_branch")],
        ["sha", detail.get("head_sha")],
        ["status", detail.get("status")],
        ["reason", detail.get("reason") or ""],
        ["project", detail.get("project_id") or ""],
        ["pull request", detail.get("pr_url") or ""],
        [
            "verification",
            " ".join(
                value
                for value in (
                    detail.get("verification_status"),
                    detail.get("verification_sha"),
                )
                if value
            ),
        ],
        ["updated", detail.get("updated_at")],
    ]
    console.print(_table(f"CI failure {failure_id}", ["Field", "Value"], fields))

    diagnostics = detail.get("diagnostics") or {}
    jobs = diagnostics.get("jobs") or []
    if jobs:
        console.print(
            _table(
                "Failed jobs",
                ["Job", "Conclusion", "Commands", "Log bytes"],
                [
                    [
                        job.get("name"),
                        job.get("conclusion") or "",
                        ", ".join(job.get("commands") or []),
                        job.get("log_bytes") or 0,
                    ]
                    for job in jobs
                ],
            )
        )
    commands = diagnostics.get("failing_commands") or []
    if commands:
        console.print("[bold]Failing commands[/bold]")
        for command in commands:
            console.print(f"- {command}")
    excerpt = diagnostics.get("error_excerpt")
    if excerpt:
        console.print("[bold]Error excerpt[/bold]")
        typer.echo(excerpt)


@ci_app.command("retry")
def ci_retry(ctx: typer.Context, failure_id: str = typer.Argument(...)) -> None:
    """Requeue a failed or ignored failure (rate-limit budgets are not reset)."""
    state = _state(ctx)

    async def _run() -> dict[str, Any]:
        async with _client(state) as client:
            return await client.retry_ci_failure(failure_id)

    try:
        result = asyncio.run(_run())
    except CliError as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(code=2) from exc
    if state.json_output:
        _emit_json(result)
        return
    console.print(f"CI failure {result.get('failure_id')}: [bold]{result.get('status')}[/bold]")


def main() -> None:
    """Console-script entrypoint."""
    try:
        app()
    except DevSandboxError as exc:  # pragma: no cover - defensive
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(code=2) from exc


__all__ = ["app", "main"]
