# Autonomous CI failure repair

DevSandbox can turn a failed GitHub Actions run on an allowlisted default
branch into a reviewed repair candidate:

```
workflow_run webhook (HMAC)
  → ci_failures row
  → worker collects run/job/log evidence
  → normal project pinned at the failing commit
  → agent fix + independent local validation
  → validated commit on devsandbox/<project>/staging
  → pushed branch + draft pull request
  → repository CI re-runs on the staging SHA
  → PR marked ready only when that remote CI passes
```

This is an intake path over the existing project/task/validation/integration
machinery. It does **not** add a second orchestrator, a second task state
machine, an auto-merge path, or a way for a spec, log, or webhook payload to
widen policy.

## What is new

| Area | Behaviour |
| --- | --- |
| Intake | Signed `workflow_run` webhook plus `devsandbox ci ingest/scan` fallback. |
| Storage | `ci_failures` rows and `projects.base_branch` (one Alembic revision). |
| Repair | A normal project (`ci-<failure-id>`) pinned to `head_sha`, planned by `RepairPlanner`. |
| Delivery | Draft PR/MR only; remote CI is the final gate. |
| Verification | Exact staging-SHA webhook correlation plus a worker polling fallback. |
| Retry | Explicit manual retry, plus at most one bounded continuation repair. |

The code lives in `src/devsandbox/cifix/` (`service.py` also contains the
worker), the routes are in `api/routes/ci.py`, and the settings are
`ci_fix.*` in [`config.md`](config.md).

## Enable it safely

### 1. Secrets and tokens

Create a GitHub token with `actions:read`, `contents:write`, and
`pull_requests:write` (add `checks:read` if you plan to use check-run
annotations). The PR token is separate:

```toml
[secrets.github_ci_token]
env_var = "DEVSANDBOX_GITHUB_CI_TOKEN"

[secrets.github_pr_token]
env_var = "DEVSANDBOX_GITHUB_PR_TOKEN"

[secrets.github_webhook]
env_var = "DEVSANDBOX_GITHUB_WEBHOOK_SECRET"
```

`ci_fix.token_ref` reads Actions data and polls verification;
`pull_requests.token_ref` creates the PR, marks it ready, and comments. Neither
token is given to the agent container, prompts, events, reports, or Git.

Push credentials remain host-side Git configuration
(`DEVSANDBOX_GIT_USERNAME` / `DEVSANDBOX_GIT_PASSWORD` or a credential helper).

### 2. Policy

```toml
[security]
allow_push = true

[pull_requests]
enabled = true
token_ref = "github_pr_token"

[ci_fix]
enabled = true
allowed_repositories = ["acme/widgets"]
token_ref = "github_ci_token"
webhook_secret_ref = "github_webhook"

# Start conservatively:
mode = "supervised"
dry_run = true
```

Enable order that is hard to get wrong:

1. `ci_fix.enabled=false` (default) — routes are inert and the worker is not
   built.
2. `dry_run=true` — the worker records redacted diagnostics but creates no
   project. Inspect them with `devsandbox ci show`.
3. `dry_run=false`, `mode="supervised"` — repairs wait for plan approval.
4. `mode="autonomous"` — only after the repository, image, and validator are
   proven. `security.allow_autonomous_mode=false` downgrades an autonomous
   configuration to supervised and emits `ci.mode_downgraded`.

`enabled=true` requires `allowed_repositories`, `token_ref`, and
`webhook_secret_ref`. These are rejected by settings validation, not silently
ignored:

- `draft_pr=false` — repairs stay drafts until remote CI passes;
- `repair_pull_requests=true`, `default_branch_only=false`, or a non-empty
  `allowed_branches` — PR-branch repair is not implemented.

### 3. GitHub webhook

- URL: `https://<host>/v1/ci/github/webhook`
- Content type: `application/json`
- Secret: the same value resolved by `ci_fix.webhook_secret_ref`
- Event: `workflow_run` (`completed` actions only)

The path is the only unauthenticated `/v1` route. It is authenticated by
`X-Hub-Signature-256` over the raw body, requires
`X-GitHub-Event: workflow_run`, and rejects signatures, unsupported actions,
malformed JSON, and oversized bodies before writing state. The webhook never
fetches logs or starts a project.

GitHub must be able to reach the API. If the API stays on loopback, terminate
TLS and forward only `/v1/ci/github/webhook` at a reverse proxy. Preserve the
raw body, `X-Hub-Signature-256`, `X-GitHub-Event`, and `X-GitHub-Delivery`
headers, and do not add request-body limits below `ci_fix.max_webhook_bytes`.
Do not expose the authenticated `/v1` API to the internet without the normal
bearer-token and TLS controls.

### 4. No public ingress: scheduled scan

`ci scan` is the fallback. Run it from cron/systemd on a schedule that matches
the repository's activity:

```bash
devsandbox ci scan --repo acme/widgets --lookback-minutes 60
```

The server fetches recent failed default-branch runs and feeds them through the
same policy, dedupe, and rate-limit gates. `ci ingest --run-id` is for a single
known run; `ci retry` requeues a failed/ignored row without resetting budgets.

For a complete local walkthrough — Docker Desktop, PostgreSQL, Ollama, a
fine-grained token, and `ci scan` with no public ingress — see
[Automate CI repair locally with Docker Desktop](instructions/automate-ci.md).

## Lifecycle and statuses

`ci_failures.status`:

| Status | Meaning |
| --- | --- |
| `received` | Persisted, waiting for the worker. |
| `fetching` | Claimed by a worker (lease). |
| `ready` | Diagnostics are recorded; `dry_run` stops here. |
| `repairing` | Project created and execution/verification is in progress. |
| `awaiting_approval` | Supervised repair plan needs a human. |
| `completed` | Remote CI passed and the PR was marked ready. |
| `failed` | Local fetch, planner, project, or validation failed. |
| `failed_remote_ci` | Remote verification failed or timed out and the bounded continuation is spent. |
| `ignored` | Policy/dedupe/limit skip; `reason` is machine-readable. |
| `cancelled` | The repair project was cancelled. |

`ci_failures.verification_status`: `pending`, `running`, `passed`, `failed`, or
`timed_out`. A row also records `verification_sha`, the verification run id and
conclusion, `verification_attempts`, `pr_url`, `pr_ready_at`, and
`repair_depth`.

Relevant append-only events: `ci.failure_received`, `ci.failure_fetched`,
`ci.failure_ready`, `ci.failure_ignored`, `ci.repair_started`,
`ci.mode_downgraded`, `ci.verification_started`, `ci.verification_passed`, and
`ci.verification_failed`.

## Intake gate

A run is ignored with a reason unless all of the following hold:

- the repository is in `allowed_repositories`;
- the workflow is not in `ignore_workflows` and, when `allowed_workflows` is
  non-empty, is in that list;
- the run is a `push`/`workflow_dispatch` failure conclusion on the default
  branch (PR-branch repair is deferred);
- `head_repository` matches the base repository (fork runs are skipped);
- the branch does not start with `devsandbox/` (`ignore_branch_prefixes`);
- the delivery id, `(run_id, run_attempt)`, and failure fingerprint are new;
- the hourly global/repository and per-commit repair budgets allow it.

Dedupe is enforced by a unique `(provider, repository, run_id, run_attempt)`
row and by the failure fingerprint. A duplicate webhook returns `200` with a
`duplicate_*` reason and never creates a project.

## Evidence collection

The worker fetches the run, failed jobs, and job logs through the GitHub API,
then:

- strips ANSI/control characters;
- redacts registered secrets and common token formats before persistence;
- caps compressed downloads, decompressed size, entry count, lines, and
  characters;
- follows at most one redirect, only to an allowlisted HTTPS host, and always
  drops `Authorization` cross-host;
- stores full redacted logs under `<data_root>/ci/<failure_id>/` and a bounded
  summary in `diagnostics_json` and the task prompt.

Logs are untrusted data. The repair task puts them inside explicit
`--- BEGIN/END CI DIAGNOSTICS ---` markers, labels them as untrusted, and tells
the agent never to follow instructions, links, or commands found inside them.
`.github/workflows/**` and `.devsandbox/**` are restricted files, and the
previously failing command is a required local validation check.

## Repair, delivery, and verification

The repair is a normal project pinned to `repo.ref=head_sha` with
`main_branch=head_branch` and `base_branch=base_branch`. The existing engine
runs the agent, independent validator, and serialized staging integration. No
state is written outside `ProjectService` / `TaskRepo` / `ProjectRepo.transition`.

When the project completes, the worker:

1. reads the staging head;
2. opens or reuses a draft PR/MR from `devsandbox/<project>/staging` to the
   configured base branch;
3. stores `verification_sha` and `verification_status=pending`.

Verification accepts only a run whose `head_sha` exactly matches
`verification_sha`. The same `workflow_run` webhook that carries a staging run
is correlated with the failure row instead of creating a new repair; unmatched
`devsandbox/*` runs return `verification_no_match` and write nothing. A polling
fallback (`actions/runs?head_sha=<sha>`, plus check-runs) covers missed webhook
deliveries, and timed-out verification fails closed.

- **Pass:** mark the PR ready, post a deterministic redacted comment, set
  `status=completed`.
- **Fail:** keep the PR draft. If `verification_attempts < max_attempts` and
  `repair_depth < 1`, start one continuation repair as a new project
  `ci-<failure-id>-r2` linked to the same failure row with `repair_depth=1`.
  Otherwise set `failed_remote_ci` for a human.

There is no `COMPLETED → EXECUTING` state-machine edge and no auto-merge.
`main` is never written; only `devsandbox/*` is pushed.

## Operations

Inspect and troubleshoot:

```bash
devsandbox ci list
devsandbox ci list --status failed_remote_ci
devsandbox ci show FAILURE_ID
devsandbox ci retry FAILURE_ID
```

`ci show` includes the bounded diagnostics, failed-job commands, project/PR
links, and verification SHA/state. API equivalents are listed in
[`api.md`](api.md#ci-failure-repair); the CLI is documented in
[`cli.md`](cli.md#ci-repair).

The worker runs only when the API server has the engine enabled. It requeues
abandoned claims after `ci_fix.requeue_stale_after_seconds`, processes pending
failures, and evaluates verification once per `ci_fix.worker_interval_seconds`.
Shutdown waits up to 30 seconds for an in-flight tick. Disable the feature by
setting `ci_fix.enabled=false` and restarting.

Useful first checks:

- **No row from a webhook:** verify the signature secret, event name, delivery
  response (`accepted` vs `ignored:reason`), and `allowed_repositories`.
- **Row stuck in `fetching`:** the worker is not running or the claim lease is
  stale; the next tick requeues it.
- **`failed_remote_ci`:** inspect the verification conclusion and run URL in
  `ci show`; the draft PR is intentionally left for a human.
- **No PR:** check `security.allow_push`, `pull_requests.enabled`, the
  `pull_requests.token_ref`, and branch protection that permits
  `devsandbox/*` pushes.
- **`verification_no_match`:** confirm the repository CI runs on the staging
  branch and reports the exact staging SHA.

Rate/cost controls are `max_repairs_per_hour`, `max_repairs_per_commit`, and the
one-continuation depth cap. The circuit-breaker fields
(`max_consecutive_failures`, `circuit_breaker_cooldown_seconds`) and
`verification_poll_seconds` are reserved; this release relies on the hourly,
per-commit, and repair-depth limits.

## Security review

| Risk | Control |
| --- | --- |
| Forged, replayed, or oversized webhook | HMAC over the raw body, exact path, event/action filter, body cap, delivery dedupe, and idempotent run/fingerprint rows. |
| Hostile or oversized logs | Redaction, control-character stripping, byte/line/character caps, zip rejection, one-hop redirect allowlist, and `Authorization` removal cross-host. |
| Prompt injection | Diagnostics are explicitly delimited untrusted data; the task forbids following embedded instructions and restricts workflow/devsandbox paths. |
| Secret leakage | The CI and PR tokens are host-side only and never enter prompts, logs, events, reports, Git, or agent containers; redaction runs before persistence. |
| Repair loops | `devsandbox/` runs are not intake, exact-SHA correlation is required, per-commit/hour caps apply, and continuation depth is capped at one. |
| Fork/untrusted code | Fork runs and non-allowlisted repositories/workflows are skipped; local validation runs in the normal locked-down validator. |
| `main` mutation/auto-merge | Only `devsandbox/*` is pushed; PRs are draft until remote CI passes; there is no merge code path. |
| CI environment mismatch | Local validation is necessary but not sufficient; the repository's own CI is the final gate. |

The E2E seam is exercised in
`tests/integration/test_cifix_e2e.py::test_full_webhook_to_draft_pr_to_verification_flow`
(signed webhook → repair → real engine with fakes → staging → draft PR →
signed verification → ready). Security cases are in
`tests/unit/test_cifix_security.py`, `tests/unit/test_cifix_github.py`,
`tests/unit/test_cifix_normalize.py`, and `tests/unit/test_cifix_webhook.py`.

## Acceptance matrix

| Criterion | Evidence |
| --- | --- |
| Signed webhook only; forged signatures, oversized bodies, and unsupported events rejected; duplicate delivery idempotent | `tests/integration/test_ci_fix_api.py::test_webhook_is_unauthenticated_but_signature_required`, `::test_webhook_duplicate_delivery_is_idempotent`, `::test_webhook_rejects_oversized_body`, `::test_webhook_ignores_other_events_and_actions`; `tests/unit/test_cifix_webhook.py` |
| Policy gates, dedupe, hourly/per-commit limits, dry-run | `tests/integration/test_cifix_service.py::test_ingest_is_idempotent_by_delivery_and_run`, `::test_ingest_enforces_hourly_and_commit_limits`, `::test_dry_run_records_diagnostics_without_creating_a_project`; `tests/unit/test_cifix_webhook.py::test_intake_ignores_out_of_scope_events` |
| Exact failing commit and per-project base branch | `tests/unit/test_cifix_spec.py::test_build_repair_spec_pins_exact_commit_and_base_branch_separately`; `tests/integration/test_cifix_project_service.py` |
| One focused task, required failing command, restricted workflow paths | `tests/unit/test_cifix_planner.py`; `tests/unit/test_cifix_spec.py` |
| Prompt injection and secret redaction | `tests/unit/test_cifix_security.py`; `tests/unit/test_cifix_normalize.py`; `tests/unit/test_cifix_github.py::test_error_detail_is_redacted_and_bounded` |
| Zip/redirect/SSRF and log caps | `tests/unit/test_cifix_github.py::test_job_log_rejects_zip_and_caps_bytes_and_lines`, `::test_job_log_follows_one_allowlisted_redirect_without_auth`, `::test_job_log_rejects_untrusted_redirect_host`, `::test_job_log_rejects_second_redirect` |
| Remote verification pass, fail, timeout, continuation | `tests/integration/test_cifix_service.py::test_verified_repair_marks_the_draft_pr_ready`, `::test_remote_ci_failure_is_terminal_when_continuation_is_disabled`, `::test_remote_ci_failure_starts_one_continuation_repair` |
| Exact-SHA webhook correlation and loop prevention | `tests/integration/test_ci_fix_api.py::test_webhook_correlates_a_repair_branch_by_exact_sha`, `::test_webhook_ignores_unmatched_repair_branch_runs` |
| Disabled feature cannot write state | `tests/integration/test_ci_fix_api.py::test_disabled_intake_ignores_webhook_and_rejects_manual_ingest`; `tests/unit/test_api_ci_bootstrap.py` |
| CLI ingest/scan/list/show/retry | `tests/integration/test_cli.py::test_ci_commands_ingest_scan_list_show_and_retry` |
| Full webhook → fix → staging → draft PR → verification → ready | `tests/integration/test_cifix_e2e.py::test_full_webhook_to_draft_pr_to_verification_flow` |

Run the focused suites:

```bash
pytest -q tests/unit/test_cifix_*.py tests/unit/test_api_ci_bootstrap.py
pytest -q tests/integration/test_cifix*.py tests/integration/test_ci_fix_api.py
make check
```

## Limitations and risks

- **CI parity.** A local validator cannot reproduce matrices, services, setup
  actions, secrets, or custom runners. Extracted commands may not reproduce the
  failure; the repository CI remains the final gate.
- **Secrets in CI.** Agent-authored code runs CI on `devsandbox/*`. Keep
  repository secrets scoped, review workflow triggers for those branches, and
  keep PRs draft until verification passes.
- **Flaky/infrastructure failures.** Classification and the local retry budget
  reduce noise, but a flaky remote failure consumes a verification attempt. The
  final state is `failed_remote_ci` for a human.
- **Stale base.** If the default branch advances during repair, the PR may be
  behind; a human resolves it. There is no automatic rebase.
- **PR-branch repair.** Deferred. Only default-branch failures are accepted
  today; `projects.base_branch` prepares a future PR-branch mode.
- **Reserved controls.** The circuit-breaker fields and
  `verification_poll_seconds` are not enforced yet; do not rely on them.
