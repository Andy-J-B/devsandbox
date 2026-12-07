# HTTP API (plan 10)

The FastAPI app is created by `devsandbox.api.create_app(container)` and served
by `devsandbox serve` (or `python -m devsandbox.api` / `devsandbox-api`). The
committed schema is [`openapi.json`](openapi.json) and is kept current by
`python3 scripts/export_openapi.py`; a test fails if it is stale.

## Security

| Concern | Behaviour |
| --- | --- |
| Binding | `DEVSANDBOX_API__HOST` defaults to `127.0.0.1` |
| Authentication | required static bearer token (`DEVSANDBOX_API_TOKEN` or `DEVSANDBOX_API__TOKEN`), constant-time comparison; `api.additional_tokens` keeps old tokens valid during rotation |
| Transport | loopback by default; expose remotely only behind TLS termination (see [deployment.md](deployment.md#6-api-exposure-tls-and-token-rotation)). The app does not terminate TLS itself |
| CORS | no CORS middleware is installed |
| Policy mutation | no route can change network/resource/push/main-merge policy; those come only from settings files/env |
| Mode escalation | `POST /v1/projects/{id}/mode` is the only mode change; supervised → autonomous is rejected unless `security.allow_autonomous_mode` is true and the caller is explicit |
| Spec size | rejected with `413` above `api.max_spec_bytes` (default 1 MB) |
| Logs | redacted, size-capped, and restricted to paths under `<data_root>/logs` or `<data_root>/workspaces` |
| Rate limit | an in-memory sliding window per token (default 60/minute) covers expensive `POST`/`PATCH` operations; `429` carries `Retry-After: 60` and auth failures do not consume the bucket |

Every `/v1` request requires:

```http
Authorization: Bearer $DEVSANDBOX_API_TOKEN
```

The single exception is `POST /v1/ci/github/webhook`, which is exempt from
bearer auth on that exact path and authenticates GitHub with
`X-Hub-Signature-256` (HMAC-SHA256 over the raw body). It is also exempt from
the expensive-endpoint rate limiter; a signature failure returns `401` before
any row is written. Other CI routes still require the bearer token.

During a deliberate rotation, tokens listed in
`DEVSANDBOX_API__ADDITIONAL_TOKENS` (a JSON list) are also accepted. The
scheme name is case-insensitive; malformed or non-ASCII credentials return
`401` rather than an internal error. See [deployment.md](deployment.md) for
the TLS/ingress recipe and the rotation procedure.

`GET /healthz` and `GET /readyz` are unauthenticated. `/readyz` checks the
database and Docker daemon and returns `503` when either is unavailable.
`GET /metrics` is also unauthenticated and exposes Prometheus text format. It
contains only aggregate process, HTTP, project/task status, and engine gauges:
route *templates* (for example `/v1/tasks/{task_id}`) are used as labels, never
raw paths or ids, and no token or secret is included. Set
`DEVSANDBOX_API__METRICS_ENABLED=false` to remove the endpoint. Keep the API on
loopback (its default) or restrict `/metrics` at the ingress.

## Errors

Failures always use the envelope:

```json
{
  "error": {
    "code": "invalid_spec",
    "message": "validation failed",
    "details": {"...": "field errors"}
  },
  "request_id": "…"
}
```

`request_id` is echoed in the `X-Request-ID` response header (configurable via
`api.request_id_header`). Common statuses: `400` typed service errors, `401`
missing/invalid token, `403` policy violation, `404` unknown resource, `409`
invalid state transition or retry conflict, `413` spec too large, `422` invalid
spec/request/log tail, `429` rate limited, `500` internal error.

## Endpoints

All paths are prefixed with `/v1` except the two health probes.

### Projects

| Method | Path | Notes |
| --- | --- | --- |
| `POST` | `/projects` | Body: raw YAML (`text/yaml`, `application/yaml`, …) or JSON `{spec_yaml, repo?}`. Returns `201` with the project. `repo` accepts a path or URL and overrides `spec.repo`. |
| `GET` | `/projects` | List projects with status, mode, repo/branch info, and task counts. |
| `GET` | `/projects/{id}` | Project detail; same shape as the list row. |
| `POST` | `/projects/{id}/analyze` | Idempotent analyze + baseline. Terminal projects return `409`. |
| `POST` | `/projects/{id}/plans` | Generate the next plan version. Automatically analyzes a `LOADED` project, so `submit → plan` works directly. |
| `GET` | `/projects/{id}/plans` | Plan versions; `?format=markdown` renders all plans as text. |
| `POST` | `/projects/{id}/start` | Start/resume execution; idempotent for an approved plan. |
| `POST` | `/projects/{id}/pause` | Stop scheduling new tasks (in-flight attempts finish normally). Idempotent. |
| `POST` | `/projects/{id}/resume` | Resume a paused project. Idempotent. |
| `POST` | `/projects/{id}/cancel` | Cancel every cancellable task and abort in-flight attempts in the engine process. Idempotent for an already-cancelled project. |
| `POST` | `/projects/{id}/mode` | Body `{"mode": "supervised"|"autonomous"}`; policy-checked and audited. |
| `POST` | `/projects/{id}/pull-request` | Push staging (if enabled) and ensure one open GitHub/GitLab PR/MR. Requires `pull_requests.enabled` and `security.allow_push`; idempotent and non-fatal. Returns `409` when disabled. |
| `GET` | `/projects/{id}/tasks` | Task rows with attempts, dependencies, and failure info. |
| `GET` | `/projects/{id}/tasks/stream` | SSE live task status: initial `snapshot`, then `project`, `task`, and `task.removed` frames. `?poll_seconds=1&once=false`. |

### Plans

| Method | Path | Notes |
| --- | --- | --- |
| `GET` | `/plans/{plan_id}` | Full plan with tasks/dependencies/issues; `?format=markdown` renders it. |
| `PATCH` | `/plans/{plan_id}` | `PlanPatch` edit of task fields/order; the graph is revalidated. |
| `POST` | `/plans/{plan_id}/reorder` | `{"order": ["task-key", ...]}`; presentation order only, dependencies are unchanged. |
| `GET` | `/plans/{plan_id}/diff` | Diff against the previous version; `?against=PLAN_ID` selects an explicit plan. |
| `POST` | `/plans/{plan_id}/approve` | Optional `{"approver", "note", "conditions", "acknowledge_warnings", "expected_version"}`. Warnings require acknowledgement (`409 plan_approval_required`); `expected_version` rejects stale approvals. |
| `POST` | `/plans/{plan_id}/reject` | Optional `{"reason": "..."}`; the project stays `AWAITING_APPROVAL` so a new plan can be requested. |

### Tasks, attempts, and logs

| Method | Path | Notes |
| --- | --- | --- |
| `GET` | `/tasks/{task_id}` | Full task detail plus attempts and dependencies. |
| `GET` | `/tasks/{task_id}/attempts/{n}` | Attempt detail with the independent validation report. |
| `GET` | `/tasks/{task_id}/attempts/{n}/logs` | `?stream=agent|stdout|stderr&tail=N` (1..`api.max_log_lines`). Output is redacted. |
| `GET` | `/tasks/{task_id}/attempts/{n}/logs/stream` | SSE tail of one log. `?stream=…&offset=BYTES&poll_seconds=1&once=false`; `offset` resumes after a dropped connection. |
| `POST` | `/tasks/{task_id}/cancel` | Cancel a queued or active task, block its dependents, and abort its in-flight attempt in the engine process. Idempotent; COMPLETED/FAILED/BLOCKED return `409`. |
| `POST` | `/tasks/{task_id}/pause` | Reversibly hold a queued task (`PENDING`, `READY`, `RETRY_WAIT`) so the scheduler will not launch it. Idempotent; active/terminal tasks return `409`. |
| `POST` | `/tasks/{task_id}/resume` | Clear a task hold; the next round may promote/launch it. Idempotent. |
| `POST` | `/tasks/{task_id}/retry` | Re-opens only `BLOCKED` tasks as `PENDING`. `FAILED` is terminal (00 §7) and returns `409`; replan instead. `{"reset_budget": true}` resets attempt counters and is explicit/audited. |

The log reader resolves the attempt's configured path, rejects anything outside
the data root (`400 unsafe_log_path`), tails at most `api.max_log_bytes`, and
returns `{attempt_id, stream, content, lines, truncated, path}`.

`/logs/stream` emits `event: log` frames with
`{attempt_id, stream, offset, content, lines}`. `offset` is the raw byte
position after the emitted content, so a reconnect can pass it back. If the
file shrinks (for example after in-place sanitisation) the server emits
`event: reset` and starts from zero. `once=true` flushes the current backlog,
emits a final `event: end`, and closes; without it the connection follows
appended lines. Output is redacted line by line, including multi-line private
key blocks.

### Events

| Method | Path | Notes |
| --- | --- | --- |
| `GET` | `/projects/{id}/events` | Ordered audit trail. `since=<event_id>` resumes strictly after that row; `limit` is 1..5000 (default 500). |
| `GET` | `/projects/{id}/events/stream` | Server-sent events with the same `since`, plus `poll_seconds` (0, 60] and `once=true` for tests/tooling. |

Each SSE frame is `id: <event_id>`, `event: <type>`, `data: <json>`.

### Live task status

`GET /projects/{id}/tasks/stream` polls the active plan and emits:

- `snapshot` first, with `{project, tasks}` and every current task row;
- `project` when the project status or counts change;
- `task` when one task row changes (including a new attempt or failure); and
- `task.removed` when a replan replaces the active plan.

All streams use `Cache-Control: no-cache` and `X-Accel-Buffering: no`, and the
bundled nginx config disables proxy buffering for every `/stream` path.

### Reports and system

| Method | Path | Notes |
| --- | --- | --- |
| `GET` | `/projects/{id}/report` | `?format=json|markdown|html` (default JSON). Read-only and deterministic for a given DB state; see [reporting.md](reporting.md). |
| `GET` | `/system/status` | Engine state, host resources/pressure, budget usage, project count, API info, and audit-shipper status when enabled. |
| `GET` | `/system/storage` | Data-root usage by category plus filesystem total/free/used bytes. |
| `POST` | `/system/gc` | Run retention GC; `?dry_run=true` previews removals. Emits `STORAGE_GC_COMPLETED`. |
| `GET` | `/healthz` | Liveness; always `200` while the process is up. |
| `GET` | `/readyz` | Readiness (`200`/`503`) with `database` and `docker` checks. |
| `GET` | `/metrics` | Prometheus exposition of HTTP/engine/project/task gauges (aggregate, id-free). |

### CI failure repair

These routes are present only when `ci_fix.enabled=true`; manual ingest and
inspection return `503 ci_fix_disabled` otherwise. The webhook stays available
and returns `200 {"status":"ignored","reason":"intake_disabled"}` without
writing state, so a disabled instance never accepts a forged repair.

| Method | Path | Notes |
| --- | --- | --- |
| `POST` | `/ci/github/webhook` | Unauthenticated exact path; HMAC-authenticated `workflow_run` completed events. Returns `202 accepted`, `200 ignored` (policy/dedupe), `401` bad signature, `413` oversized body, or `422` malformed payload. Never fetches logs or creates a project. |
| `POST` | `/ci/failures` | Bearer-auth manual ingest. Body `{repository, run_id?, lookback_minutes?}`. With `run_id` normalizes one run; without it scans recent default-branch failures. Returns `202` with `{results:[{failure_id,status,reason}]}`. |
| `GET` | `/ci/failures` | List newest first; optional `status`, `repository`, `limit` (1–500). |
| `GET` | `/ci/failures/{id}` | Bounded, redacted `diagnostics` plus project/PR/verification links. |
| `POST` | `/ci/failures/{id}/retry` | Requeue a `failed`, `failed_remote_ci`, or `ignored` row. The hourly/commit budget is not reset; other states return `409`. |

The worker runs in the server lifespan only when the engine is enabled. Disable
the feature with `ci_fix.enabled=false`; see [ci-fix.md](ci-fix.md).

### Remote CI verification

When a repair project completes, the worker reads the staging head, ensures the
draft PR exists, and records `verification_sha` + `verification_status=pending`.
Only a `workflow_run` whose `head_sha` exactly matches `verification_sha` is
correlated with the failure row; repair-branch runs never create new repair
projects. The same check also polls `actions/runs?head_sha=<sha>` as a
fallback (for example when webhook ingress is unavailable).

- Pass: the PR is marked ready for review and a deterministic comment records
  the original and verification run URLs. Status becomes `completed`.
- Fail: the PR stays draft, the verification failure is recorded, and at most
  one bounded continuation repair (`ci-<failure>-r2`, `repair_depth=1`) is
  started while `max_attempts` allows it. After that the row becomes
  `failed_remote_ci` for a human.

## Dependency injection

Routes only use `AppContainer` (`api/container.py`): settings, a session
factory, `ProjectService`, a plan-service factory, and optional
engine/monitor/git/docker/report hooks. `api/bootstrap.py` wires the concrete
implementations for `serve`; tests inject fake services and still exercise the
real repositories. The engine is started in the server lifespan and stopped
gracefully on shutdown (`api/server.py`). When audit shipping is enabled, the
same lifespan starts the shipper independently of the engine; see
[audit.md](audit.md). When `ci_fix.enabled=true`, bootstrap also resolves the
GitHub token and webhook secret, builds the intake service/worker, and the
lifespan starts the worker alongside the engine.
