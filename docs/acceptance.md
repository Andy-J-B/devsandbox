# Acceptance matrix (plan 11)

**Last full run:** 2026-11-12 (local macOS host)
**Live free-model smoke tests:** 2026-11-11
(`opencode/deepseek-v4.1-flash-free`) and 2026-11-09 (`ollama/qwen3:8b`) —
see [Live free-model smoke tests](#live-free-model-smoke-tests).
**Scope:** DevSandbox MVP, plans 01–11, exercised through the real Docker
sandbox manager, real Git manager, real PostgreSQL, and the real orchestrator.
The agent is the deterministic `FakeScriptAdapter`/`ScriptedAgent`; no LLM is
required for the acceptance suite. Operational drills cover daemon/database
outages, disk exhaustion, and idle resource use; see [drills.md](drills.md).

The 13 criteria below are reconstructed from the E1–E15 → criteria mapping in
[`plans/11-testing-e2e-acceptance.md`](../plans/11-testing-e2e-acceptance.md)
(the original spec §13 is not checked into this repository). Each row names the
primary test(s); the E2E footer lists the run evidence.

## How to reproduce

```bash
# one command: fast gate + integration + security + E2E + soak, with a summary
scripts/check-all.sh

# individual stages (same commands the runner uses)
scripts/check.sh
python3 -m pytest -q -m "integration and not docker"
DEVSANDBOX_E2E=1 python3 -m pytest -q -m security
scripts/e2e.sh --deselect=tests/e2e/test_e2e_crash_soak.py::test_soak_random_crash_points
scripts/e2e.sh tests/e2e/test_e2e_crash_soak.py::test_soak_random_crash_points

# security + cross-module contract suites
DEVSANDBOX_E2E=1 python3 -m pytest -q tests/security tests/contract

# operational drills (Docker outage, PostgreSQL restart, disk full, idle use)
scripts/drills.sh
DEVSANDBOX_DRILL_IDLE_SECONDS=300 scripts/drills.sh -k idle
```

`scripts/check-all.sh` continues after a failed stage, prints a per-stage
pass/fail summary with durations, and exits non-zero if anything failed. Set
`CHECK_ALL_FAIL_FAST=1` to stop at the first failure or `CHECK_ALL_DRY_RUN=1`
to print the plan without executing it. The soak defaults to 50 runs; override
with `DEVSANDBOX_SOAK_RUNS`. The E2E stage deliberately deselects the soak test
so a single long function cannot hide the rest of the E2E result.

Prerequisites: Docker daemon reachable by the current user,
`devsandbox/validator:latest` available (the runners build it when missing),
and PostgreSQL 16 reachable via `DEVSANDBOX_DATABASE_URL` (the suite creates
isolated tables and drops them per test). To reuse an existing PostgreSQL
service, set `DEVSANDBOX_TEST_DATABASE_URL` to its `postgresql+asyncpg://...`
URL; CI uses this to share the job's Postgres service. Without that override,
tests start an ephemeral PostgreSQL container via testcontainers when Docker is
available.

## Test hygiene: random order, reruns, durations

Every pytest run is randomized by `pytest-randomly`; the seed is printed in the
header and in failure output, so a failure can be reproduced with
`--randomly-seed=<seed>`. This is deliberate: tests must not depend on
collection or execution order.

```bash
make flaky                                # three randomized passes (unit + contract)
REPEAT=5 make flaky                       # more passes
RERUNS=2 scripts/flaky.sh                 # also repeat failed tests within a pass
scripts/flaky.sh tests/unit/test_spec_loader.py
```

`scripts/flaky.sh` treats *any* failed pass as a failure even if a later pass
succeeds. Reruns are off by default because a retry can mask the flake; when
enabled, pytest prints each rerun. The weekly CI `flake-hunt` job runs three
passes; the per-test duration table (`--durations=15`) is printed by every run
and its top entries are a good smoke test for performance regressions.

### Property-based tests

Hypothesis exercises the parsers and pure graph code with generated inputs:

| Area | Test file |
|---|---|
| Spec YAML, canonical hash, secret literals, limits | `tests/unit/test_spec_properties.py` |
| Planner DAG ordering, readiness, cycles, normalisation | `tests/unit/test_planner_graph_properties.py` |
| Hostile git config formatting | `tests/security/test_git_config_properties.py` |
| Log/artifact workspace path containment | `tests/security/test_path_properties.py` |

Profiles are registered in `tests/conftest.py`: local runs use 50 examples and
CI (`CI=true`) uses 150. Override with `HYPOTHESIS_PROFILE=dev|ci`. A failure
prints the minimal generated input and a `.hypothesis/patches/...patch`
reproducer; keep the shrinking output in the fix commit. New property tests
belong next to the module's existing tests and must leave the suite fast.

## Coverage and mutation testing

`make coverage` runs the non-Docker suite (unit, contract, PostgreSQL
integration) with coverage and enforces the floor in
`[tool.coverage.report]` (`fail_under = 85`). The CI integration job runs the
same command; `scripts/check-all.sh` has a `coverage` stage. Measure the gate
on this suite, not on unit tests alone, because orchestration and reporting
coverage lives in the integration layer. Raise the floor as modules gain
tests; never lower it to make an unrelated change pass.

```bash
make coverage     # writes coverage.xml and prints missing lines
```

Mutation testing is opt-in and aimed at the invariant owners:

```bash
python3 -m pip install -e '.[dev,mutation]'
make mutation                 # incremental; default minimum score 80%
MUTMUT_CLEAN=1 make mutation  # rerun every mutant
MUTMUT_MIN_SCORE=85 make mutation
```

Targets and the tests allowed to kill their mutants are configured in
`[tool.mutmut]` in `pyproject.toml` (currently `config/policy.py` and
`orchestrator/state_machine.py`). A survivor means a test gap: add the missing
assertion or document why the mutant is equivalent. The current baseline is
84.4% (190/225); raising it is always welcome. Mutation results are cached in
`.mutmut/` and are not committed.

## 13-criteria matrix

| # | Criterion | Primary evidence | Result |
|---|---|---|---|
| 1 | Accept a validated project spec plus a **local or remote** repository, persist the project, and analyze the repo. | `tests/e2e/test_e2e_core.py::test_e1_submit_local_repo_and_generate_plan`, `::test_e2_submit_file_remote_and_run`; `tests/unit/test_spec_loader.py`; `tests/integration/test_api.py` | Pass |
| 2 | Produce a versioned, dependency-aware task plan that is reviewable and does not execute before approval. | `test_e1_submit_local_repo_and_generate_plan` (goal + dependent `final-verification`, all `PENDING`, `AWAITING_APPROVAL`); `tests/unit/test_validate_graph.py`; `tests/integration/test_planner_service.py` | Pass |
| 3 | In supervised mode, wait for human approval; after approval, execute the plan. | `test_e3_supervised_does_not_execute_before_approval` (no agent requests, no attempts, no containers before approval; completes after it) | Pass |
| 4 | Run agents only in isolated, resource-limited, non-root containers with no Docker socket, host mounts, or default network. | `test_e4_agent_runs_in_locked_down_container`; `tests/security/test_container_isolation.py` (5 tests: socket, host files, write-outside, config, metadata/loopback); `test_network_defaults_to_off` | Pass |
| 5 | Complete a small task end-to-end: agent edit → independent validation → validated commit on staging. | `test_e5_small_task_completes_and_lands_on_staging` (exactly one `integrated` row; staging head equals `staging_commit_after`; commit reachable from staging) | Pass |
| 6 | Never trust agent claims: validation runs independently and no task completes without a passed report. | `test_e6_lying_agent_is_rejected_by_independent_validation` (exit 0, no changes, `FAILED`, `blame=agent`); soak invariants 1–2; `tests/unit/test_validation_*`; `tests/contract/test_contract_semantics.py::test_validator_returns_typed_report` | Pass |
| 7 | Enforce restricted paths and policy non-escalation, with no unbounded retry loop. | `test_e15_restricted_path_is_rejected_without_unbounded_retries` (`attempts <= max_retries + 1`, `task.exhausted`); `tests/security/test_policy.py`; `tests/security/test_git_hostile.py` | Pass |
| 8 | Preserve validated work on the staging branch, including conflict retries on the new staging head. | `test_e5_small_task_completes_and_lands_on_staging`; `test_e7_main_ref_is_byte_for_byte_unchanged`; `test_e12_conflict_is_retried_on_new_staging_head`; soak invariant 1 | Pass |
| 9 | Never modify `main` (no push, no automatic merge). | `test_e7_main_ref_is_byte_for_byte_unchanged` (ref byte-identical, staging advanced); `tests/security/test_policy.py::test_push_is_denied_by_default`, `::test_push_never_allows_main_even_when_enabled`; soak invariant 3 | Pass |
| 10 | Recover from real process crashes mid-run, mid-validation, and mid-integration without duplicate commits or orphan containers/workspaces. | `tests/e2e/test_e2e_crash_soak.py::test_e8_sigkill_mid_run_recovers_without_duplicates`, `::test_e8_sigkill_checkpoint_recovers[after_validation_report-mid-validation]`, `::test_e8_sigkill_checkpoint_recovers[after_staging_advance_before_db-mid-integration]`; soak (50 randomized SIGKILL cycles, invariants 1–7); `tests/integration/test_orchestrator_recovery.py` | Pass |
| 11 | Retry within budget with failure context; exhausted retries fail the task, block dependents, and preserve diagnostics; conflicts retry on a fresh head. | `test_e9_flaky_agent_retries_then_succeeds_with_failure_context`; `test_e10_exhausted_retries_fail_task_and_block_dependents`; `test_e12_conflict_is_retried_on_new_staging_head`; soak invariant 5 (`attempt_count <= max_retries + 1 + infra allowance`) | Pass |
| 12 | Respect timeouts, OOM limits, host-pressure deferrals, and the concurrency cap. | `test_e11_agent_timeout_is_killed_and_fails`; `test_e11_memory_hog_is_oom_killed`; `test_e11_pressure_defers_scheduling` (`PRESSURE`); `test_e12_conflict_is_retried_on_new_staging_head` (`peak_active == 2`); `tests/security/test_resource_abuse.py` | Pass |
| 13 | Run autonomous mode across a multi-task DAG with a bounded replan, and emit a final report containing changes, tests, failures, outstanding work, and split costs. | `test_e13_autonomous_dag_with_bounded_replan` (4-task DAG, one failure, `max_replans=1`); `test_e14_report_contains_changes_failures_and_costs`; `tests/integration/test_reporting_golden.py` | Pass |

### Invariants enforced after every E2E/soak run

`tests/e2e/invariants.py` checks all seven plan-11 invariants:

1. Each `COMPLETED` task has exactly one integration and a validated commit
   reachable from staging head.
2. No task is `COMPLETED` without a passed validation report.
3. `refs/heads/main` is unchanged.
4. No managed containers remain and no orphan workspaces exist beyond the
   retention policy (diagnostics workspaces are allowed only for failed or
   abandoned attempts).
5. `attempt_count <= max_retries + 1 + infra allowance`.
6. Event transitions form legal paths per the state machine.
7. No canary secret appears in the DB, logs, prompts, reports, or Git history.

## Run evidence

| Suite | Command | Result |
|---|---|---|
| Whole repository (default env) | `python3 -m pytest -q` | **571 passed**, 39 skipped (66.6 s); Docker/PostgreSQL integration tests included, E2E/security Docker gates skipped by design |
| Unit + contract + lint/types | `scripts/check.sh` | ruff/format clean, mypy strict clean, **435 passed**, 175 deselected (29.5 s) |
| Unit + contract + lint/types (re-run 2026-11-09) | `scripts/check.sh` | ruff/format clean, mypy strict clean, **436 passed**, 175 deselected (33.4 s) |
| E2E E1–E7, E9–E15 — run 1 | `DEVSANDBOX_E2E=1 pytest -q tests/e2e/test_e2e_core.py tests/e2e/test_e2e_retries_autonomy.py tests/e2e/test_e2e_crash_soak.py -k "not soak"` | **16 passed**, 4 deselected (130.9 s) |
| E2E E1–E7, E9–E15 — run 2 | same | **16 passed**, 4 deselected (128.8 s) |
| E2E E1–E7, E9–E15 — run 3 | same | **16 passed**, 4 deselected (129.8 s) |
| E8 crash recovery — run 1 | `pytest -q tests/e2e/test_e2e_crash_soak.py::test_e8_sigkill_mid_run_recovers_without_duplicates tests/e2e/test_e2e_crash_soak.py::test_e8_sigkill_checkpoint_recovers` | **3 passed** (25.8 s) |
| E8 crash recovery — run 2 | same | **3 passed** (25.5 s) |
| E8 crash recovery — run 3 | same | **3 passed** (25.6 s) |
| Randomized soak | `DEVSANDBOX_SOAK_RUNS=50 pytest -q tests/e2e/test_e2e_crash_soak.py -k soak` | **4 passed** (3 E8 + soak test; 50 randomized crash/restart cycles, zero invariant violations; 415.2 s) |
| Security + contract | `DEVSANDBOX_E2E=1 pytest -q tests/security tests/contract` | **65 passed** (32.4 s) |
| Full check-all — 2026-11-12 | `scripts/check-all.sh` | check **465 passed** (32.3 s), integration **103 passed** (18.7 s), security **39 passed** (32.1 s), E2E **19 passed** (161.1 s), soak **1 passed** / 50 crash cycles (410.1 s); **11 m** total, all stages PASS |
| Operational drills — 2026-11-12 | `DEVSANDBOX_DRILLS=1 DEVSANDBOX_E2E=1 pytest -q -m drill` | **5 passed** (69.8 s): Docker outage, PostgreSQL restart, disk-full handling, idle resources |
| Idle drill — 300 s window | `DEVSANDBOX_DRILLS=1 DEVSANDBOX_E2E=1 DEVSANDBOX_DRILL_IDLE_SECONDS=300 pytest -q -s -m drill tests/drills/test_drill_idle_resources.py` | **1 passed** (305.1 s); RSS 95.1 → 48.7 MiB (growth −46.4 MiB), **1.5% CPU** (limits: 64 MiB growth, 50% CPU) |

Environment: macOS (Darwin), Python 3.12, Docker Desktop server 29.1.3,
`devsandbox/validator:latest` (uid 1000, Python 3.12.16, pytest 9.2.0, git
2.47.3), PostgreSQL 16 on `localhost:5432`. Soak seed `20261106`.

Notes:

- The three "non-soak" E2E runs deliberately exclude the crash/soak module
  because `-k "not soak"` matches the module node id. E8 was therefore run
  three additional consecutive times, and the soak was run once. Together this
  covers all E1–E15 for three consecutive runs.
- The E2E harness uses a real PostgreSQL database and isolated tables, real Git
  repositories under a temporary data root, and real Docker containers. The
  deterministic agent makes the runs reproducible.

### Live free-model smoke tests

#### Local Ollama — 2026-11-09

Run on **2026-11-09** through the real `OpenCodeAdapter` and Docker sandbox
manager against a local Ollama OpenAI-compatible endpoint. OpenCode Zen free
models were tried first, but the account's free quota was exhausted (HTTP 429
`FreeUsageLimitError`), so the run used a local free model instead.

| Field | Value |
|---|---|
| Provider / model | `ollama` / `qwen3:8b` |
| Endpoint | `http://host.docker.internal:11434/v1` |
| Network policy | `full` (the container must reach host Ollama) |
| Exit status | `exited_ok`, exit code `0` |
| Token usage | input **4,094**, output **1,702**, total **5,796** |
| Cost | **$0.00** |
| Duration | **160.05 s** |
| Result | **Pass** — image built, OpenCode ran, `hello.txt` contained `hello from devsandbox\n`, and the integration assertion passed |

```bash
DEVSANDBOX_RUN_OPENCODE_INTEGRATION=1 \
DEVSANDBOX_OPENCODE_LIVE=1 \
DEVSANDBOX_OPENCODE_PROVIDER=ollama \
DEVSANDBOX_OPENCODE_MODEL=qwen3:8b \
DEVSANDBOX_OPENCODE_BASE_URL=http://host.docker.internal:11434/v1 \
DEVSANDBOX_OPENCODE_NETWORK=full \
DEVSANDBOX_AGENT_IMAGE=devsandbox/agent:test \
python3 -m pytest -q -s \
  tests/integration/test_agent_image.py::test_live_free_model_small_task
```

`qwen3:8b` completed the task in two OpenCode steps; the adapter summed both
step token counts. It created the required file, but its follow-up attempt to
commit used OpenCode's `task` tool instead of `bash`, so the temporary
workspace still had only the initial commit. This smoke test asserts the real
agent edit and exit status; independent validation and staging integration are
covered by the deterministic E2E suite.

#### OpenCode Zen free route — 2026-11-11

Re-ran the same test through the real `OpenCodeAdapter` and Docker sandbox
manager against the hosted OpenCode Zen gateway, using the free model that is
now the default for the manual CI job.

| Field | Value |
|---|---|
| Provider / model | `opencode` / `deepseek-v4.1-flash-free` |
| Endpoint | OpenCode Zen (`https://opencode.ai/zen/v1`) |
| Network policy | `full` |
| Exit status | `exited_ok`, exit code `0` |
| Token usage | input **5,865**, output **287**, total **6,152** |
| Cost | **$0.00** (free model route) |
| Duration | **11.00 s** |
| Result | **Pass** — image built, OpenCode ran, `hello.txt` assertion passed |

```bash
DEVSANDBOX_RUN_OPENCODE_INTEGRATION=1 \
DEVSANDBOX_OPENCODE_LIVE=1 \
DEVSANDBOX_OPENCODE_PROVIDER=opencode \
DEVSANDBOX_OPENCODE_MODEL=deepseek-v4.1-flash-free \
DEVSANDBOX_OPENCODE_API_KEY=... \
DEVSANDBOX_OPENCODE_NETWORK=full \
DEVSANDBOX_AGENT_IMAGE=devsandbox/agent:test \
python3 -m pytest -q -s \
  tests/integration/test_agent_image.py::test_live_free_model_small_task
```

The same live test is wired into the manual `opencode-smoke` job in
[`.github/workflows/ci.yml`](../.github/workflows/ci.yml). It builds the
agent image once with the tag the test fixture uses
(`devsandbox/agent:test`), defaults to the free
`opencode/deepseek-v4.1-flash-free` model, and reads the API key from the
`OPENCODE_API_KEY` repository secret. Override the provider/model/base URL
with the job's `workflow_dispatch` inputs or repository variables.

## Security acceptance

`docs/security-review.md` records the threat model, findings F1–F16, and the
accepted residual risks. No high-severity finding remains unresolved:

- F1 (host code execution from workspace Git config) and F2 (network default
  on) are fixed with regression tests.
- F3 (Docker daemon is host-root equivalent), F6 (no disk quota), and F15 (LLM
  provider egress when `full` is enabled) are documented as accepted MVP risks
  with follow-up recommendations. F5 (env secrets visible via `docker inspect`)
  is fixed by file-based secret injection; use `security.secret_dir` on a host
  tmpfs to keep the files in memory. F13 (allowlist network mode) is implemented
  with a per-attempt internal network and egress proxy; see
  `tests/security/test_allowlist.py`.

The security suite passes with Docker enabled:
`DEVSANDBOX_E2E=1 python3 -m pytest -q tests/security` → 39 passed. The full
security + contract run → 65 passed.

## Non-functional checks

| Check | Status | Evidence / note |
|---|---|---|
| Cold start | **Measured** | Fresh interpreter import of `devsandbox.api.app`: **0.78 s**, ~85 MB peak RSS on this host. Not a gated benchmark. |
| Idle resource usage | **Measured by drill** | The 300 s idle drill recorded RSS 95.1 → 48.7 MiB (no growth; −46.4 MiB) and **1.5% CPU** with the engine ticking every 100 ms. The automatic gate fails above 64 MiB RSS growth or 50% CPU; tune with `DEVSANDBOX_DRILL_*`. |
| Docker daemon restart | **Automatic drill passes; real-daemon procedure manual** | The drill fails the sandbox boundary exactly like an unavailable daemon for one attempt, verifies an `infra_error` retry, and completes after recovery. The destructive real-daemon procedure is documented in [drills.md](drills.md) and should be run on a disposable host. Startup reconciliation still reaps managed containers after an orchestrator restart (`docs/recovery.md`). |
| PostgreSQL restart | **Automatic drill passes** | `tests/drills/test_drill_postgres_restart.py` stops and starts a dedicated testcontainers PostgreSQL instance; the engine retries transient disconnects with backoff, keeps its lease, and resumes. `pool_pre_ping=True` replaces stale pooled connections. Manual procedure: [drills.md](drills.md). |
| Disk-full handling | **Error path tested; no per-workspace quota** | `ENOSPC`/quota errors are translated into clear `SandboxError`s and retried as infra failures; the manual loopback-filesystem drill is in [drills.md](drills.md). There is still no per-workspace disk quota (residual risk F6), so an agent can fill the host through its bind-mounted workspace. |
| Fresh-machine quickstart | **Not reproduced on a brand-new host** | The E2E harness exercises the same real modules and commands as `docs/quickstart.md`, but the documented quickstart was not replayed verbatim on a clean machine in this run. Recommended before release sign-off. |
| Real OpenCode smoke test | **Pass (free hosted and local models)** | 2026-11-11: `opencode/deepseek-v4.1-flash-free` through `OpenCodeAdapter` + Docker, 5,865 input / 287 output / 6,152 total tokens, **$0.00**, exit 0. 2026-11-09: `ollama/qwen3:8b`, 4,094 input / 1,702 output / 5,796 total tokens, **$0.00**, exit 0. Both runs passed the `hello.txt` assertion. Command and detail: [Live free-model smoke tests](#live-free-model-smoke-tests). |

## Sign-off

The automated acceptance suite covers all 13 criteria with real Docker, real
Git, and real PostgreSQL, and the 50-run randomized crash soak found zero
invariant violations. `scripts/check-all.sh` now runs the fast gate, integration,
security, E2E, and soak with a pass/fail summary, and the automatic operational
drills cover Docker outages, PostgreSQL restarts, disk-full handling, and idle
resource use. The opt-in real-OpenCode smoke test has passed with a free hosted
model (`opencode/deepseek-v4.1-flash-free`, $0.00, 6,152 tokens) and a free
local model (`ollama/qwen3:8b`, $0.00, 5,796 tokens). Remaining sign-off items
are operational rather than code-level: replay the fresh-machine quickstart,
run the destructive real-daemon and real-disk procedures on a dedicated
pre-production host, and roll out digest-pinned images per
[images.md](images.md). Re-run the live smoke test against the intended
production provider before release.
