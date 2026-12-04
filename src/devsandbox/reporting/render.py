"""Report renderers: stable JSON, Markdown, and optional HTML-lite (plan 10)."""

from __future__ import annotations

import html
import json
from collections.abc import Sequence

from .models import ProjectReport, ReportAttempt, ReportCostBucket, ReportDiff, ReportTask


def _fmt(value: object | None, *, empty: str = "—") -> str:
    if value is None or value == "":
        return empty
    return str(value)


def _fmt_dt(value: object | None) -> str:
    return _fmt(value.isoformat() if hasattr(value, "isoformat") else value)


def _table(headers: list[str], rows: Sequence[Sequence[object | None]]) -> str:
    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    for row in rows:
        lines.append("| " + " | ".join(_fmt(cell).replace("|", "\\|") for cell in row) + " |")
    return "\n".join(lines)


def _attempts_markdown(attempts: list[ReportAttempt]) -> str:
    if not attempts:
        return "_No attempts._"
    rows = [
        [
            attempt.number,
            attempt.status,
            attempt.outcome,
            _fmt_dt(attempt.started_at),
            f"{attempt.duration_seconds:.1f}s",
            attempt.head_commit[:12] if attempt.head_commit else None,
            attempt.validation_status,
        ]
        for attempt in attempts
    ]
    return _table(
        ["#", "Status", "Outcome", "Started", "Duration", "Head", "Validation"],
        rows,
    )


def _checks_markdown(task: ReportTask) -> str:
    if not task.checks:
        return ""
    rows = [
        [
            check.name,
            check.status,
            "yes" if check.required else "no",
            f"{check.duration_seconds:.1f}s",
            check.exit_code,
            check.summary[:120],
        ]
        for check in task.checks
    ]
    return "\n\n" + _table(["Check", "Status", "Required", "Duration", "Exit", "Summary"], rows)


def _diff_markdown(diff: ReportDiff) -> str:
    if not diff.available and not diff.files_changed and not diff.stat and not diff.text:
        return "_Diff unavailable._"
    summary = f"{len(diff.files_changed)} file(s)"
    if diff.files or diff.additions or diff.deletions:
        summary += f", +{diff.additions} / -{diff.deletions}"
    if diff.truncated:
        summary += " (truncated)"
    lines = [summary]
    if diff.error:
        lines.append(f"_{diff.error}_")
    if diff.files:
        lines.extend(
            [
                "",
                _table(
                    ["File", "Status", "Additions", "Deletions"],
                    [
                        [item.path, item.status, item.additions, item.deletions]
                        for item in diff.files
                    ],
                ),
            ]
        )
    if diff.stat:
        lines.extend(["", "```", diff.stat.rstrip("\n"), "```"])
    if diff.text:
        text = diff.text.rstrip("\n")
        text_lines = text.splitlines()
        if len(text_lines) > 200:
            text = "\n".join(text_lines[:200]) + "\n[... diff truncated ...]"
        lines.extend(["", "```diff", text, "```"])
    return "\n".join(lines)


def _task_markdown(task: ReportTask) -> str:
    lines = [
        f"### {task.key} — {task.title}",
        "",
        f"- **Status:** `{task.status}`",
        f"- **Attempts:** {task.attempt_count} / retries {task.max_retries}",
        f"- **Duration:** {task.duration_seconds:.1f}s",
    ]
    if task.blocked_by:
        lines.append(f"- **Depends on:** {', '.join(task.blocked_by)}")
    if task.blocked_reason:
        lines.append(f"- **Blocked reason:** {task.blocked_reason}")
    if task.files_changed:
        lines.append(f"- **Files changed:** {', '.join(task.files_changed)}")
    if task.commits:
        commits = ", ".join(
            f"`{commit.sha[:12]}` {commit.subject}".strip() for commit in task.commits
        )
        lines.append(f"- **Commits:** {commits}")
    if task.failure is not None:
        lines.append(f"- **Failure:** `{task.failure.kind}` — {task.failure.summary}")
        if task.failure.log_tail_pointer:
            lines.append(f"- **Log pointer:** `{task.failure.log_tail_pointer}`")
    lines.extend(["", "**Diff**", "", _diff_markdown(task.diff)])
    lines.extend(["", "**Attempts**", "", _attempts_markdown(task.attempts)])
    checks = _checks_markdown(task)
    if checks:
        lines.extend(["", "**Validation checks**", checks])
    return "\n".join(lines)


def _cost_buckets_markdown(buckets: list[ReportCostBucket]) -> str:
    if not buckets:
        return "_No cost entries._"
    return _table(
        [
            "Label",
            "Infra USD",
            "Inference USD",
            "Total USD",
            "Share %",
            "Tokens",
            "Requests",
            "Entries",
        ],
        [
            [
                bucket.label,
                f"{bucket.infra_usd:.4f}",
                f"{bucket.inference_usd:.4f}",
                f"{bucket.total_usd:.4f}",
                f"{bucket.share_percent:.2f}",
                bucket.tokens,
                bucket.requests,
                bucket.entries,
            ]
            for bucket in buckets
        ],
    )


def render_markdown(report: ProjectReport) -> str:
    """Render a deterministic human-readable Markdown report."""
    header = report.header
    lines = [
        f"# DevSandbox report — {header.name}",
        "",
        _table(
            ["Field", "Value"],
            [
                ["Project id", header.project_id],
                ["Mode", header.mode],
                ["Status", header.status],
                ["Spec hash", header.spec_hash],
                ["Repository", header.repo_source],
                ["Main branch", header.main_branch],
                ["Base commit", header.base_commit],
                ["Staging branch", header.staging_branch],
                ["Staging head", header.staging_head],
                ["Plan", f"v{header.plan_version} ({header.plan_id})" if header.plan_id else None],
                ["Started", _fmt_dt(header.started_at)],
                ["Finished", _fmt_dt(header.finished_at)],
                ["Generated", _fmt_dt(header.generated_at)],
            ],
        ),
        "",
        "## Summary",
        "",
        _table(
            [
                "Total",
                "Completed",
                "Failed",
                "Blocked",
                "Cancelled",
                "Pending",
                "Ready",
                "Running",
                "Retry wait",
            ],
            [
                [
                    report.counts.total,
                    report.counts.completed,
                    report.counts.failed,
                    report.counts.blocked,
                    report.counts.cancelled,
                    report.counts.pending,
                    report.counts.ready,
                    report.counts.running,
                    report.counts.retry_wait,
                ]
            ],
        ),
        "",
        "## Tasks",
        "",
    ]
    if report.tasks:
        lines.append("\n\n".join(_task_markdown(task) for task in report.tasks))
    else:
        lines.append("_No tasks._")

    lines.extend(["", "## Integration history", ""])
    if report.integrations:
        lines.append(
            _table(
                ["Task", "Attempt", "Status", "Before", "After", "Conflicts", "Detail"],
                [
                    [
                        item.task_id,
                        item.attempt_id,
                        item.status,
                        item.staging_before,
                        item.staging_after,
                        ", ".join(item.conflicting_files),
                        item.detail,
                    ]
                    for item in report.integrations
                ],
            )
        )
    else:
        lines.append("_No integrations._")

    lines.extend(["", "## Context artifacts", ""])
    if report.artifacts:
        lines.append(
            _table(
                ["Kind", "Revision", "Generated by", "Stale", "Created", "Link"],
                [
                    [
                        item.kind,
                        item.revision,
                        item.generated_by,
                        "yes" if item.stale else "no",
                        _fmt_dt(item.created_at),
                        f"[open]({item.link})" if item.link else None,
                    ]
                    for item in report.artifacts
                ],
            )
        )
    else:
        lines.append("_No context artifacts._")

    lines.extend(["", "## Test results", ""])
    if report.test_results:
        lines.append(
            _table(
                ["Check", "Passed", "Failed", "Timeout", "Error", "Skipped", "Total"],
                [
                    [
                        item.check,
                        item.passed,
                        item.failed,
                        item.timeout,
                        item.error,
                        item.skipped,
                        item.total,
                    ]
                    for item in report.test_results
                ],
            )
        )
    else:
        lines.append("_No parsed test results._")

    costs = report.costs
    lines.extend(
        [
            "",
            "## Costs",
            "",
            _table(
                [
                    "Infra USD",
                    "Inference USD",
                    "Total USD",
                    "Tokens",
                    "Requests",
                    "Token budget left",
                    "Request budget left",
                ],
                [
                    [
                        f"{costs.infra_usd:.4f}",
                        f"{costs.inference_usd:.4f}",
                        f"{costs.total_usd:.4f}",
                        costs.tokens,
                        costs.requests,
                        costs.budget_tokens_remaining,
                        costs.budget_requests_remaining,
                    ]
                ],
            ),
        ]
    )
    dashboard = report.cost_dashboard
    for title, buckets in (
        ("By kind", dashboard.by_kind),
        ("By task", dashboard.by_task),
        ("By day", dashboard.by_day),
    ):
        lines.extend(["", f"### {title}", "", _cost_buckets_markdown(buckets)])

    lines.extend(["", "## Resource / limit events", ""])
    if report.resource_events:
        lines.append(
            _table(
                ["Type", "Task", "Attempt", "At", "Detail"],
                [
                    [
                        event.type,
                        event.task_id,
                        event.attempt_id,
                        _fmt_dt(event.at),
                        event.detail,
                    ]
                    for event in report.resource_events
                ],
            )
        )
    else:
        lines.append("_No resource or limit events._")

    outstanding = report.outstanding
    lines.extend(["", "## Outstanding work", ""])
    if outstanding.unresolved_failures:
        lines.append("**Unresolved failures**\n")
        lines.extend(f"- {item}" for item in outstanding.unresolved_failures)
    if outstanding.blocked_tasks:
        lines.append("\n**Blocked tasks**\n")
        lines.extend(f"- {item}" for item in outstanding.blocked_tasks)
    if outstanding.suggested_actions:
        lines.append("\n**Suggested actions**\n")
        lines.extend(f"- {item}" for item in outstanding.suggested_actions)
    if outstanding.warnings:
        lines.append("\n**Warnings**\n")
        lines.extend(f"- {item}" for item in outstanding.warnings)
    if not any(
        [
            outstanding.unresolved_failures,
            outstanding.blocked_tasks,
            outstanding.suggested_actions,
            outstanding.warnings,
        ]
    ):
        lines.append("_No outstanding work._")

    lines.extend(["", "## Staging branch", ""])
    lines.extend(f"- `{item}`" for item in report.staging_instructions)
    lines.append("")
    return "\n".join(lines)


def render_json(report: ProjectReport, *, indent: int = 2) -> str:
    """Render stable pretty JSON for the API/CLI."""
    return json.dumps(report.model_dump(mode="json"), indent=indent, sort_keys=True)


def _h(value: object | None) -> str:
    if value is None or value == "":
        return "—"
    return html.escape(str(value))


def _html_table(headers: list[str], rows: Sequence[Sequence[object | None]]) -> str:
    head = "".join(f"<th>{html.escape(header)}</th>" for header in headers)
    body = "".join(
        "<tr>" + "".join(f"<td>{_h(cell)}</td>" for cell in row) + "</tr>" for row in rows
    )
    return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"


def _html_list(items: Sequence[str], empty: str) -> str:
    if not items:
        return f"<p><em>{html.escape(empty)}</em></p>"
    return "<ul>" + "".join(f"<li>{html.escape(item)}</li>" for item in items) + "</ul>"


def _html_diff(diff: ReportDiff) -> str:
    if not diff.available and not diff.files_changed and not diff.stat and not diff.text:
        return "<p><em>Diff unavailable.</em></p>"
    summary = f"{len(diff.files_changed)} file(s)"
    if diff.files or diff.additions or diff.deletions:
        summary += f", +{diff.additions} / -{diff.deletions}"
    if diff.truncated:
        summary += " (truncated)"
    parts = [f"<p>{html.escape(summary)}</p>"]
    if diff.error:
        parts.append(f"<p><em>{html.escape(diff.error)}</em></p>")
    if diff.files:
        parts.append(
            _html_table(
                ["File", "Status", "Additions", "Deletions"],
                [[item.path, item.status, item.additions, item.deletions] for item in diff.files],
            )
        )
    if diff.stat:
        parts.append(f'<pre class="stat">{html.escape(diff.stat)}</pre>')
    if diff.text:
        parts.append(
            "<details><summary>Unified diff</summary>"
            f'<pre class="diff">{html.escape(diff.text)}</pre></details>'
        )
    return "".join(parts)


def _html_task(task: ReportTask) -> str:
    parts = [
        f'<article class="task" id="task-{html.escape(task.id)}">',
        f"<h3>{html.escape(task.key)} — {html.escape(task.title)}</h3>",
        "<dl>",
        f"<dt>Status</dt><dd><code>{html.escape(task.status)}</code></dd>",
        f"<dt>Attempts</dt><dd>{task.attempt_count} / retries {task.max_retries}</dd>",
        f"<dt>Duration</dt><dd>{task.duration_seconds:.1f}s</dd>",
    ]
    if task.blocked_by:
        parts.append(f"<dt>Depends on</dt><dd>{_h(', '.join(task.blocked_by))}</dd>")
    if task.blocked_reason:
        parts.append(f"<dt>Blocked reason</dt><dd>{_h(task.blocked_reason)}</dd>")
    if task.files_changed:
        parts.append(f"<dt>Files changed</dt><dd>{_h(', '.join(task.files_changed))}</dd>")
    if task.commits:
        commits = ", ".join(
            f"{commit.sha[:12]} {commit.subject}".strip() for commit in task.commits
        )
        parts.append(f"<dt>Commits</dt><dd>{html.escape(commits)}</dd>")
    if task.failure is not None:
        parts.append(
            f"<dt>Failure</dt><dd><code>{html.escape(task.failure.kind)}</code> "
            f"{html.escape(task.failure.summary)}</dd>"
        )
        if task.failure.log_tail_pointer:
            pointer = html.escape(task.failure.log_tail_pointer)
            parts.append(f"<dt>Log pointer</dt><dd><code>{pointer}</code></dd>")
    parts.append("</dl>")

    parts.append("<h4>Diff</h4>")
    parts.append(_html_diff(task.diff))

    parts.append("<h4>Attempts</h4>")
    if task.attempts:
        parts.append(
            _html_table(
                ["#", "Status", "Outcome", "Started", "Duration", "Head", "Validation"],
                [
                    [
                        attempt.number,
                        attempt.status,
                        attempt.outcome,
                        _fmt_dt(attempt.started_at),
                        f"{attempt.duration_seconds:.1f}s",
                        attempt.head_commit[:12] if attempt.head_commit else None,
                        attempt.validation_status,
                    ]
                    for attempt in task.attempts
                ],
            )
        )
        for attempt in task.attempts:
            if attempt.diff.text or attempt.diff.files:
                parts.append(
                    f"<details><summary>Attempt {attempt.number} diff</summary>"
                    f"{_html_diff(attempt.diff)}</details>"
                )
    else:
        parts.append("<p><em>No attempts.</em></p>")

    parts.append("<h4>Validation checks</h4>")
    if task.checks:
        parts.append(
            _html_table(
                ["Check", "Status", "Required", "Duration", "Exit", "Summary"],
                [
                    [
                        check.name,
                        check.status,
                        "yes" if check.required else "no",
                        f"{check.duration_seconds:.1f}s",
                        check.exit_code,
                        check.summary[:200],
                    ]
                    for check in task.checks
                ],
            )
        )
    else:
        parts.append("<p><em>No validation checks.</em></p>")
    parts.append("</article>")
    return "".join(parts)


def _html_artifacts(report: ProjectReport) -> str:
    if not report.artifacts:
        return "<p><em>No context artifacts.</em></p>"
    rows = []
    for item in report.artifacts:
        link = f'<a href="{html.escape(item.link)}">open</a>' if item.link else "—"
        rows.append(
            "<tr>"
            f"<td>{html.escape(item.kind)}</td>"
            f"<td>{html.escape(item.revision)}</td>"
            f"<td>{_h(item.generated_by)}</td>"
            f"<td>{'yes' if item.stale else 'no'}</td>"
            f"<td>{_h(_fmt_dt(item.created_at))}</td>"
            f"<td>{link}</td>"
            "</tr>"
        )
    return (
        "<table><thead><tr><th>Kind</th><th>Revision</th><th>Generated by</th>"
        "<th>Stale</th><th>Created</th><th>Link</th></tr></thead><tbody>"
        + "".join(rows)
        + "</tbody></table>"
    )


def _html_cost_buckets(buckets: list[ReportCostBucket]) -> str:
    if not buckets:
        return "<p><em>No cost entries.</em></p>"
    return _html_table(
        [
            "Label",
            "Infra USD",
            "Inference USD",
            "Total USD",
            "Share %",
            "Tokens",
            "Requests",
            "Entries",
        ],
        [
            [
                bucket.label,
                f"{bucket.infra_usd:.4f}",
                f"{bucket.inference_usd:.4f}",
                f"{bucket.total_usd:.4f}",
                f"{bucket.share_percent:.2f}",
                bucket.tokens,
                bucket.requests,
                bucket.entries,
            ]
            for bucket in buckets
        ],
    )


def render_html(report: ProjectReport) -> str:
    """Render a deterministic, self-contained HTML report."""
    header = report.header
    counts = report.counts
    costs = report.costs
    outstanding = report.outstanding
    parts = [
        "<!doctype html>",
        '<html lang="en"><head><meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        f"<title>DevSandbox report — {html.escape(header.name)}</title>",
        "<style>",
        "body{font-family:system-ui,sans-serif;margin:2rem auto;max-width:1100px;"
        "padding:0 1rem;color:#1b1f23;line-height:1.45}",
        "table{border-collapse:collapse;width:100%;margin:.75rem 0;font-size:.92rem}",
        "th,td{border:1px solid #d0d7de;padding:.35rem .5rem;text-align:left;vertical-align:top}",
        "th{background:#f6f8fa}code{background:#f6f8fa;padding:.1rem .25rem;border-radius:3px}",
        "pre{background:#f6f8fa;border:1px solid #d0d7de;padding:.75rem;overflow-x:auto;"
        "white-space:pre-wrap;line-height:1.4}",
        "article.task{border-top:1px solid #d0d7de;padding-top:1rem;margin-top:1.5rem}",
        "dl{display:grid;grid-template-columns:max-content 1fr;gap:.2rem 1rem}",
        "dt{font-weight:600}dd{margin:0}details{margin:.5rem 0}",
        "</style></head><body>",
        f"<h1>DevSandbox report — {html.escape(header.name)}</h1>",
        "<h2>Summary</h2>",
        _html_table(
            ["Field", "Value"],
            [
                ["Project id", header.project_id],
                ["Mode", header.mode],
                ["Status", header.status],
                ["Spec hash", header.spec_hash],
                ["Repository", header.repo_source],
                ["Main branch", header.main_branch],
                ["Base commit", header.base_commit],
                ["Staging branch", header.staging_branch],
                ["Staging head", header.staging_head],
                ["Plan", f"v{header.plan_version} ({header.plan_id})" if header.plan_id else None],
                ["Started", _fmt_dt(header.started_at)],
                ["Finished", _fmt_dt(header.finished_at)],
                ["Generated", _fmt_dt(header.generated_at)],
            ],
        ),
        _html_table(
            [
                "Total",
                "Completed",
                "Failed",
                "Blocked",
                "Cancelled",
                "Pending",
                "Ready",
                "Running",
                "Retry wait",
            ],
            [
                [
                    counts.total,
                    counts.completed,
                    counts.failed,
                    counts.blocked,
                    counts.cancelled,
                    counts.pending,
                    counts.ready,
                    counts.running,
                    counts.retry_wait,
                ]
            ],
        ),
        "<h2>Tasks</h2>",
    ]
    if report.tasks:
        parts.extend(_html_task(task) for task in report.tasks)
    else:
        parts.append("<p><em>No tasks.</em></p>")

    parts.append("<h2>Integration history</h2>")
    if report.integrations:
        parts.append(
            _html_table(
                ["Task", "Attempt", "Status", "Before", "After", "Conflicts", "Detail"],
                [
                    [
                        item.task_id,
                        item.attempt_id,
                        item.status,
                        item.staging_before,
                        item.staging_after,
                        ", ".join(item.conflicting_files),
                        item.detail,
                    ]
                    for item in report.integrations
                ],
            )
        )
    else:
        parts.append("<p><em>No integrations.</em></p>")

    parts.append("<h2>Context artifacts</h2>")
    parts.append(_html_artifacts(report))

    parts.append("<h2>Test results</h2>")
    if report.test_results:
        parts.append(
            _html_table(
                ["Check", "Passed", "Failed", "Timeout", "Error", "Skipped", "Total"],
                [
                    [
                        item.check,
                        item.passed,
                        item.failed,
                        item.timeout,
                        item.error,
                        item.skipped,
                        item.total,
                    ]
                    for item in report.test_results
                ],
            )
        )
    else:
        parts.append("<p><em>No parsed test results.</em></p>")

    parts.extend(
        [
            "<h2>Costs</h2>",
            _html_table(
                [
                    "Infra USD",
                    "Inference USD",
                    "Total USD",
                    "Tokens",
                    "Requests",
                    "Token budget left",
                    "Request budget left",
                ],
                [
                    [
                        f"{costs.infra_usd:.4f}",
                        f"{costs.inference_usd:.4f}",
                        f"{costs.total_usd:.4f}",
                        costs.tokens,
                        costs.requests,
                        costs.budget_tokens_remaining,
                        costs.budget_requests_remaining,
                    ]
                ],
            ),
        ]
    )
    dashboard = report.cost_dashboard
    for title, buckets in (
        ("By kind", dashboard.by_kind),
        ("By task", dashboard.by_task),
        ("By day", dashboard.by_day),
    ):
        parts.append(f"<h3>{title}</h3>")
        parts.append(_html_cost_buckets(buckets))
    parts.append("<h2>Resource / limit events</h2>")
    if report.resource_events:
        parts.append(
            _html_table(
                ["Type", "Task", "Attempt", "At", "Detail"],
                [
                    [
                        event.type,
                        event.task_id,
                        event.attempt_id,
                        _fmt_dt(event.at),
                        event.detail,
                    ]
                    for event in report.resource_events
                ],
            )
        )
    else:
        parts.append("<p><em>No resource or limit events.</em></p>")

    parts.append("<h2>Outstanding work</h2>")
    parts.append("<h3>Unresolved failures</h3>")
    parts.append(_html_list(outstanding.unresolved_failures, "No unresolved failures."))
    parts.append("<h3>Blocked tasks</h3>")
    parts.append(_html_list(outstanding.blocked_tasks, "No blocked tasks."))
    parts.append("<h3>Suggested actions</h3>")
    parts.append(_html_list(outstanding.suggested_actions, "No suggested actions."))
    parts.append("<h3>Warnings</h3>")
    parts.append(_html_list(outstanding.warnings, "No warnings."))

    parts.append("<h2>Staging branch</h2>")
    parts.append(_html_list(report.staging_instructions, "No staging instructions."))
    parts.append("</body></html>")
    return "\n".join(parts)


__all__ = ["render_html", "render_json", "render_markdown"]
