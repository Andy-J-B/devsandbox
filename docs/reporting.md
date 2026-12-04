# Reporting (plan 10)

`build_report(project_id)` returns a frozen `ProjectReport` assembled from the
database only. It is read-only (no writes, no git commands that mutate state),
deterministic for a given DB state and clock, and every free-text field passes
through the shared redaction filter before it is populated.

```python
from devsandbox.reporting.builder import build_report

report = await build_report(project_id, session_factory, settings=settings)
```

The API and CLI render it via:

- `reporting/render.py` — `render_json(report)`, `render_markdown(report)`,
  `render_html(report)` (HTML-lite)
- `GET /v1/projects/{id}/report?format=json|markdown|html`
- `GET /v1/projects/{id}/artifacts` and `.../artifacts/{artifact_id}` for
  report-linked context artifacts (content is redacted)
- `devsandbox report PROJECT [--format ...] [--out FILE]`

## Contents (spec §13 item 13)

| Section | Fields |
| --- | --- |
| Header | project id/name, spec hash, mode, overall status, repo source, main branch, base commit, staging branch and head, plan id/version, started/finished, generated-at |
| Counts | total, completed, failed, blocked, cancelled, pending, ready, running, retry-wait, other |
| Per task | title, status, attempt count/budget, duration, commits (sha + subject), files changed, diff summary/files, validation checks with pass/fail and test counts, failure (kind/summary/detail/log pointer), blocked-by chain/reason, result |
| Per attempt | outcome, status, exit status, start/finish/duration, base/head commit, commits, files, diff evidence, checks, validation status/summary, failure, token usage, peak memory, log pointer |
| Integration history | staging before → after, status, conflicting files, detail, timestamp |
| Context artifacts | id, kind, revision, generated-by, content hash, stale flag, dependency paths, created-at, and a stable API link |
| Test results | checks aggregated across attempts: passed/failed/timeout/error/skipped/total |
| Costs | infra USD, inference USD, total, token/request totals, remaining token/request budget (shown separately, 00 §8.10) |
| Resource/limit events | pressure deferrals, circuit breakers, policy denials, timeouts, OOMs |
| Outstanding work | unresolved failures, blocked tasks with reasons, suggested next actions, warnings (baseline failures, tampering signals, policy denials) |
| Staging instructions | read-only commands to review the diff, list commits, and merge manually; DevSandbox never merges to `main` |

## Diff viewing

Validation pre-checks already compute a bounded diff. Plan 38 persists that
summary in the attempt's validation report (`diff`: availability, per-file
`+`/`-` counts, status, truncation flag, and a text excerpt capped at 64 KiB)
and the report builder exposes it as `ReportAttempt.diff` and
`ReportTask.diff`. Task results may also carry `diff_stat` from the
integration step. Markdown renders a file table plus fenced `diff` text; the
JSON report carries the same structured fields. No host paths or git commands
are needed to render a report, so old attempts without diff evidence simply
show `_Diff unavailable._`.

## Artifact links

The builder lists versioned `context_artifacts` newest first. Each
`ReportArtifact.link` is a relative API path
(`/v1/projects/{project}/artifacts/{artifact}`); the artifact detail endpoint
returns the same metadata plus `content`, passed through the shared redaction
filter. Markdown renders the list as a table of links. Artifact rows are
read-only: reports never create, update, or mark artifacts stale.

## Determinism and redaction

- Ordering is stable (tasks by creation/key, attempts by number, events by
  timestamp/id), so golden tests compare exact JSON and Markdown.
- `generated_at` uses the injected clock; the golden suite pins it.
- Secrets registered with `common.redaction` and secret-looking values are
  replaced with `[REDACTED]` in every string, including failure details and
  Markdown/HTML output.
- `tests/integration/test_reporting_golden.py` covers all-success, mixed
  failures with retries, blocked chains, integration conflicts, and policy
  denial/tampering. Golden files live in `tests/golden/reports/`; regenerate
  deliberately with `UPDATE_GOLDEN=1`.

The report reflects the current DB state at call time. It does not include
unpersisted engine memory, and it does not assert that the staging branch is
currently mergeable — that is the reviewer's manual step.
