# Planner & task graph (plan 06)

The planner turns a `ProjectSpec` plus repository analysis into a **validated
task graph**. It is deliberately split into pure functions, deterministic
planners, an optional LLM planner, and a database-backed lifecycle service.

Modules:

- `src/devsandbox/planner/models.py` — `TaskDraft`, `ProposedPlan`, `Plan`,
  `GraphIssue`, `PlanPatch`, `ValidationLimits`, LLM request/response types
- `src/devsandbox/planner/validate.py` — pure `validate_graph`, `topological_order`,
  `critical_path`, `ready_set`
- `src/devsandbox/planner/normalize.py` — project defaults and policy clamps
- `src/devsandbox/planner/templates.py` — deterministic `TemplatePlanner`
- `src/devsandbox/planner/llm.py` — optional `LLMPlanner` + OpenAI-compatible client
- `src/devsandbox/planner/service.py` — plan lifecycle (`create`, `approve`, `edit`,
  `reject`, `replan`, `plan_diff`)
- `src/devsandbox/planner/render.py` — Markdown / JSON presentation
- `src/devsandbox/planner/evaluation.py` — offline LLM-vs-template evaluation suite

`planner/types.py` and `planner/interfaces.py` keep the original plan-01 import
paths working (`TaskDraft`, `validate_graph`, `Planner`).

## Graph validation

`validate_graph(tasks, limits=...)` is pure and returns errors and warnings:

| Rule | Severity |
| --- | --- |
| unique, slug-shaped, non-empty keys | error |
| non-empty title and instructions | error |
| at least one success criterion | error |
| at least one **required** check | error |
| non-empty check name/command, positive check timeout | error |
| dependencies exist and are not self-references | error |
| no cycles (the cycle path is reported) | error |
| max task count and max dependency depth | error |
| priority in range, timeout in range, retries in range | error |
| resource values > 0 | error |
| resources above policy ceiling | warning (clamped later) |
| expected files do not overlap restricted files | error |
| baseline restricted paths are present | error |
| isolated tasks | warning |
| expected-file overlap between unrelated tasks | warning |
| duplicate dependency entries | warning |

Project-level defaults are applied by `normalize_tasks` before validation:
tasks that omit checks receive the spec's `validation.commands`, and every task
inherits the spec's baseline `restricted_paths`.

`topological_order` raises `GraphCycleError` on a cycle. `critical_path` uses
task timeouts as durations. `ready_set(tasks, completed)` returns tasks whose
dependencies are all complete.

## Template planner

`TemplatePlanner` needs no model access and is the default for the MVP and E2E
tests:

- one task per spec goal, named `goal-<n>-<slug>`
- goals run in list order (each depends on the previous one)
- optional leading `baseline` task and trailing `final-verification` task
- checks come from the spec, then from detected test/build commands, then from
  a `git diff --check` sanity fallback
- instructions include requirements, constraints, conventions, and detected
  commands; text is passed through secret redaction

```python
from devsandbox.planner import TemplatePlanner

planner = TemplatePlanner()
proposed = await planner.generate_plan(spec, profile, project_context)
```

## Optional LLM planner

`LLMPlanner` implements the same `Planner` protocol and talks to any
OpenAI-compatible `/chat/completions` endpoint through the small `LLMClient`
protocol. It:

1. sends the spec, selected repo profile, and project context (no secrets)
2. parses strict JSON into `ProposedPlan`
3. applies project defaults and policy clamps
4. runs `validate_graph`
5. reprompts at most twice with validation feedback
6. falls back to `TemplatePlanner` and records `generated_by="template-fallback"`

Hostile output (too many tasks, cycles, unknown fields such as a network
request, oversized resources) is rejected, clamped, or replaced by the
deterministic fallback. Token usage is exposed as `last_token_usage` and the
service records it in the `cost_entries` inference ledger.

## Plan lifecycle

`PlanService` is constructed with an async session, a `Planner`, a
`SecurityPolicy`, and optionally a `ContextManager` and repository lookup:

```python
service = PlanService(session, planner, policy, context_manager=contexts)
plan = await service.create_plan(project_id)
await service.approve_plan(plan.id, approver="alice")
```

- `create_plan` runs the planner, applies defaults/clamps, validates, and
  persists the plan, tasks, and dependency edges. Plans with validation errors
  are persisted with status `rejected` so the UI can show the issues; they can
  never become active.
- `approve_plan` only accepts `proposed` plans, re-validates, enforces the
  security policy, supersedes the previous active plan, updates
  `projects.active_plan_id`, and emits audit events. Graph warnings require an
  explicit `acknowledge_warnings=True` (otherwise `PlanApprovalRequired`).
  Approvals can carry a redacted `note` and `conditions`; an optional
  `expected_version` rejects stale approval forms. Autonomous projects
  auto-approve and acknowledge warnings only after the same checks.
- `edit_plan` accepts a `PlanPatch` (full replacement, key-based upsert/remove,
  and an optional `order` permutation) and re-validates before approval.
  `order` is presentation-only: dependency edges still determine execution, and
  the position is persisted on each task so reloads keep the chosen order.
- `reorder_plan(plan_id, order)` is the explicit reorder entry point; it emits
  `plan.reordered` instead of `plan.edited` and rejects missing, unknown, or
  duplicate keys.
- `reject_plan` records the reason.
- `replan` preserves `COMPLETED` tasks (keys, attempt counts, and result JSON),
  regenerates the remaining work with failure context, re-applies policy, and
  is bounded by `planner.max_replans` in autonomous mode.
- `plan_diff` reports added/removed/changed tasks and dependency changes.
- `diff_plan(plan_id, against_id=None)` loads a plan and compares it with an
  explicit version or the immediately preceding version of the same project.

The service flushes but does not commit; callers own the transaction boundary
(see `db.session.unit_of_work`).

## Evaluation suite

`planner/evaluation.py` compares any two `Planner` implementations on real
fixture repos without touching the database or a sandbox. A case is a spec
(pointing at a local Git repo) plus the analyzed `RepoProfile` and
`ProjectContext`. Each plan is normalised with the same defaults and policy
clamps as the service, validated, and scored on explainable dimensions:

| Metric | Meaning |
| --- | --- |
| `valid` | no graph validation errors after normalisation |
| `goal_coverage` | average token recall of each spec goal in the closest task |
| `required_check_coverage` | share of tasks with at least one required check |
| `detected_test_coverage` | share of analyzer-detected test commands used as required checks |
| `repo_grounding` | share of tasks mentioning repo files, languages, frameworks, or commands |
| `has_verification` | a final verification task exists |
| `score` | 45/20/15/10/10 weighted composite minus up to five warning points; invalid plans score 0 |

```python
from devsandbox.planner.evaluation import EvalCase, run_evaluation

report = await run_evaluation(cases, [TemplatePlanner(), llm_planner], policy=policy)
print(report.summaries)
```

`load_eval_cases(directory)` loads `*.yaml` specs whose `repo.path` is a local
Git repository. The `plan-eval` CLI command runs the suite offline:

```bash
devsandbox plan-eval path/to/eval-cases --markdown
devsandbox plan-eval path/to/eval-cases --llm --out eval.json
```

Relative `repo.path` values resolve against the case file, so a case directory
can live next to the repos it evaluates.

`--llm` uses `agent.default_model`/`base_url`/`secret_ref` (overridable with
`--model`, `--base-url`, `--secret-ref`). LLM failures fall back to the template
planner and are reported with `fallback=true`, so a flaky model cannot hide
behind a passing graph.

## Configuration

New `planner` settings (all `DEVSANDBOX_PLANNER__*` overridable):

| Setting | Default |
| --- | --- |
| `max_tasks` | 100 |
| `max_depth` | 12 |
| `max_task_timeout_seconds` | 7200 |
| `default_task_timeout_seconds` | 1800 |
| `max_replans` | 2 |
| `min_priority` / `max_priority` | 0 / 100 |
| `max_expected_files` | 200 |
| `planner_version` | 1.0 |

Resource, timeout, and retry values can only be narrowed by the spec/planner;
`SecurityPolicy` is the ceiling.

## Presentation

`render_plan_markdown(plan)` includes rationale, assumptions, risks, approval
notes/conditions, an ASCII dependency forest, per-task success criteria, checks,
resources, and validation issues. `render_plan_json(plan)` emits stable pretty
JSON for the API/CLI.

## Testing

```bash
pytest tests/unit/test_validate_graph.py \
       tests/unit/test_planner_template.py \
       tests/unit/test_planner_llm.py \
       tests/unit/test_planner_render.py \
       tests/unit/test_planner_evaluation.py \
       tests/integration/test_planner_service.py -q
```

Coverage includes table-driven rules for every validation case, seeded random
DAGs, injected cycles, golden-file template plans, LLM repair/fallback and
hostile output, and service approval/supersession/replan/policy behaviour.

## Out of scope

Task execution, scheduling, and validation execution belong to plans 07–09.
