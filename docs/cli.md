# CLI (plan 10)

The `devsandbox` entrypoint is a thin Typer client over the `/v1` HTTP API.
Every command accepts the global options below (place them before the command,
e.g. `devsandbox --json tasks PROJECT`).

| Option | Default | Meaning |
| --- | --- | --- |
| `--json` | off | Emit machine-readable JSON instead of Rich tables. |
| `--local` | off | Use an in-process ASGI client (real DB/services, no HTTP listener). |
| `--api-url URL` | `http://$DEVSANDBOX_API__HOST:$DEVSANDBOX_API__PORT` | Remote API base URL (also `DEVSANDBOX_API_URL`). |
| `--token TOKEN` | `DEVSANDBOX_API_TOKEN` | Bearer token. |
| `--timeout SECONDS` | `30` | HTTP timeout (raised to 120 in local mode). |

Exit codes: `0` success, `1` the project is `failed`/`cancelled`, a requested
plan does not exist, or `open-pr` returned `skipped`/`error`, `2` input,
configuration, connection, or API errors. Error messages go to stderr; `--json` stdout is never polluted by
request logs (structured logging writes to stderr).

## Commands

| Command | Purpose |
| --- | --- |
| `devsandbox init-db` | Apply the packaged Alembic migrations to `database_url`. |
| `devsandbox db upgrade [REVISION]` / `db downgrade [REVISION]` | Offline migration control (defaults: `head` / `-1`). |
| `devsandbox db backup --out FILE [--overwrite]` | Write a `pg_dump` custom dump plus a checksum/Alembic manifest sidecar. |
| `devsandbox db verify --from FILE [--require-manifest]` | Check a dump's sidecar, SHA-256, and size without touching a database. |
| `devsandbox db restore --from FILE --yes [--no-clean] [--force] [--require-manifest]` | Offline restore with checksum verification. Stop `serve` first. |
| `devsandbox serve [--host H] [--port P] [--token T] [--no-engine] [--log-level L]` | Run the API and the orchestration engine until interrupted. `SIGHUP` reloads `api.token_file` for restart-free token rotation. |
| `devsandbox submit SPEC [--repo PATH\|URL]` | Submit a YAML spec; prints the project id/status. |
| `devsandbox plan PROJECT` | Generate the next plan version (analyzes a fresh project automatically). |
| `devsandbox show-plan PROJECT [--md]` | Show the newest plan as a table, or all plans as Markdown. |
| `devsandbox edit-plan PLAN --file PATCH.json` | Apply a pre-approval `PlanPatch`. |
| `devsandbox reorder-plan PLAN KEY [KEY ...]` | Set task presentation order; dependencies are unchanged. |
| `devsandbox plan-diff PLAN [--against PLAN]` | Diff against the previous version (or an explicit plan). |
| `devsandbox approve PLAN [--approver NAME] [--note TEXT] [--condition TEXT ...] [--acknowledge-warnings] [--expected-version N]` | Approve and activate a plan; warnings require `--acknowledge-warnings`, and the note/conditions are stored redacted. |
| `devsandbox reject PLAN [--reason TEXT]` | Reject a plan; the project stays awaiting approval. |
| `devsandbox start PROJECT` | Start/resume execution of an approved project. |
| `devsandbox pause PROJECT` / `resume PROJECT` / `cancel PROJECT` | Execution controls. |
| `devsandbox mode PROJECT supervised\|autonomous` | Explicit, policy-checked mode change. |
| `devsandbox open-pr PROJECT` | Push staging (if enabled) and open/return the GitHub/GitLab PR/MR; idempotent, policy-gated, never merges. |
| `devsandbox status [PROJECT] [--watch] [--interval S]` | System status when no project is given; otherwise project status, optionally polled. |
| `devsandbox tasks PROJECT [--watch] [--once] [--poll-interval S]` | Task table: key/title/status/attempts/blocked reason. `--watch` streams live changes; `--once` prints the current snapshot and exits. |
| `devsandbox logs TASK [--attempt N] [--stream agent\|stdout\|stderr] [--tail N] [--follow] [--once]` | Redacted logs (newest attempt by default). `--follow` streams appended output; with `--once` it prints the current backlog and exits. |
| `devsandbox events PROJECT [--follow] [--since ID] [--limit N]` | Audit trail; `--follow` streams SSE. |
| `devsandbox report PROJECT [--out FILE] [--format markdown\|json\|html]` | Write/print the deterministic report. `--json` forces JSON. |
| `devsandbox storage` | Data-root disk usage by category (workspaces, logs, validation, repos, …) and filesystem free space. |
| `devsandbox gc [--dry-run]` | Expire stale workspaces, logs, and validation scratch using `storage.*` retention policy. |
| `devsandbox ci ingest --repo OWNER/NAME [--run-id ID] [--lookback-minutes N]` | Ingest one failed workflow run, or scan recent default-branch failures when no run id is given. |
| `devsandbox ci scan --repo OWNER/NAME [--lookback-minutes N]` | No-public-ingress fallback: fetch recent failed default-branch runs and start normal intake. |
| `devsandbox ci list [--status S] [--repository OWNER/NAME] [--limit N]` | List CI failures with status, branch, project/PR, and verification state. |
| `devsandbox ci show FAILURE_ID` | Show one failure with bounded, redacted diagnostics and links. |
| `devsandbox ci retry FAILURE_ID` | Requeue a failed or ignored failure; rate-limit budgets are not reset. |
| `devsandbox validate-spec SPEC` | Offline validation via the plan-01 loader; no DB/Docker needed. |
| `devsandbox plan-eval DIR [--llm] [--markdown]` | Offline planner evaluation on local spec/repo cases; no DB/Docker needed. |
| `devsandbox retry TASK [--reset-budget]` | Re-open a `BLOCKED` task (audited). `FAILED` tasks require a replan. |
| `devsandbox cancel-task TASK` | Cancel one queued/running task and abort its in-flight attempt. |
| `devsandbox pause-task TASK` / `resume-task TASK` | Reversibly hold/release one queued task. Active attempts are not pausable; cancel or pause the project instead. |

## Full supervised flow

```bash
export DEVSANDBOX_API_TOKEN=...            # same token as the server

devsandbox submit todo.yaml                # → project id
devsandbox plan PROJECT_ID                 # → plan id (prints tasks/issues)
devsandbox show-plan PROJECT_ID --md
devsandbox approve PLAN_ID
devsandbox start PROJECT_ID
devsandbox status PROJECT_ID --watch
devsandbox tasks PROJECT_ID
devsandbox report PROJECT_ID --out report.md
```

For scripting:

```bash
PROJECT=$(devsandbox --json submit todo.yaml | jq -r .id)
PLAN=$(devsandbox --json plan "$PROJECT" | jq -r .id)
devsandbox --json approve "$PLAN"
devsandbox --json status "$PROJECT"
```

## CI repair

```bash
devsandbox ci ingest --repo owner/name --run-id 123456789
devsandbox ci scan --repo owner/name --lookback-minutes 60
devsandbox ci list --status repairing
devsandbox ci show FAILURE_ID
devsandbox ci retry FAILURE_ID
```

`ci ingest`/`ci scan` are the manual fallback when the signed GitHub webhook has
no public ingress; `ci scan` is safe to run from a cron or systemd timer. Both
respect `ci_fix.enabled`, `allowed_repositories`, and the normal intake limits.

## Local mode

`--local` builds the real application container in-process and talks to it over
`httpx.ASGITransport`, so no server or token setup is required (an ephemeral
token is generated unless one is configured). It still needs the database and
Docker for services that use them. Local mode does **not** start the
orchestration engine loop, so task execution requires `devsandbox serve`.

```bash
devsandbox --local submit todo.yaml
devsandbox --local plan PROJECT_ID
devsandbox --local show-plan PROJECT_ID
```

## Output conventions

- Tables are Rich-rendered for humans; `--json` emits stable, sorted JSON.
- `report` writes to stdout unless `--out` is given, in which case content goes
  to the file and a confirmation to stderr.
- `status --watch`, `logs`, and `events --follow` exit non-zero when the project
  ends in `failed`/`cancelled` (watch) or the request fails.
