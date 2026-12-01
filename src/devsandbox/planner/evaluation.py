"""Offline planner evaluation: compare LLM and template plans on fixture repos.

The harness is deterministic apart from the planner under test.  It normalises
each proposed plan with the same project defaults and policy clamps the real
service uses, validates it, and scores it on explainable, graph-level metrics:

- **goal coverage** — how much of every spec goal appears in the task text;
- **required-check coverage** — the share of tasks with a required check;
- **detected-test coverage** — whether the plan uses the commands the repo
  analyzer actually found;
- **repo grounding** — the share of tasks that mention repository-specific
  files, languages, frameworks, or commands;
- **verification** — whether a final verification task exists.

The composite is deliberately simple and documented so a low score points at a
concrete deficiency instead of an opaque model preference.  Invalid plans score
zero.  Warnings cost one point each (capped at five).

Use :func:`run_evaluation` to compare any two implementations of the
:class:`~devsandbox.planner.interfaces.Planner` protocol.  Tests compare
``TemplatePlanner`` with a scripted ``LLMPlanner``; operators can point the
same harness at a live OpenAI-compatible endpoint from the ``plan-eval`` CLI.
"""

from __future__ import annotations

import re
import time
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

from pydantic import BaseModel, Field

from ..common.errors import PlannerError
from ..common.time import utcnow
from ..common.types import (
    ProjectContext,
    RepoHandle,
    RepoProfile,
    TokenUsage,
)
from ..config.policy import SecurityPolicy
from ..config.settings import DevSandboxSettings, get_settings
from ..context.analyzer import RepoAnalyzer
from ..spec.models import ProjectSpec, load_spec
from .interfaces import Planner
from .models import GraphIssue, ProposedPlan, TaskDraft, ValidationLimits
from .normalize import (
    apply_baseline_restrictions,
    apply_default_checks,
    normalize_tasks,
)
from .validate import validate_graph, validation_limits_from_settings

_WORD_RE = re.compile(r"[a-z0-9][a-z0-9_.+-]*")
_STOP_WORDS = {
    "a",
    "an",
    "and",
    "as",
    "at",
    "be",
    "by",
    "for",
    "from",
    "in",
    "into",
    "is",
    "it",
    "of",
    "on",
    "or",
    "that",
    "the",
    "this",
    "to",
    "with",
}


class EvalCase(BaseModel):
    """One fixture repo plus the spec context used for planning."""

    name: str
    spec: ProjectSpec
    profile: RepoProfile
    context: ProjectContext = Field(default_factory=ProjectContext)


class PlanMetrics(BaseModel):
    """Explainable quality metrics for one proposed plan."""

    valid: bool
    error_count: int = 0
    warning_count: int = 0
    task_count: int = 0
    max_depth: int = 0
    goal_coverage: float = 0.0
    required_check_coverage: float = 0.0
    detected_test_coverage: float = 0.0
    repo_grounding: float = 0.0
    has_verification: bool = False
    score: float = 0.0
    generated_by: str = ""
    fallback: bool = False
    token_usage: TokenUsage | None = None
    duration_ms: float = 0.0
    issue_codes: list[str] = Field(default_factory=list)


class CaseEvaluation(BaseModel):
    """Comparison of every planner on one case."""

    case: str
    planners: dict[str, PlanMetrics]
    winner: str | None = None
    delta: float = 0.0


class PlannerSummary(BaseModel):
    """Aggregate metrics for one planner across the suite."""

    planner: str
    cases: int
    valid_rate: float = 0.0
    mean_score: float = 0.0
    wins: int = 0
    fallback_rate: float = 0.0
    mean_tasks: float = 0.0
    mean_goal_coverage: float = 0.0
    total_tokens: int = 0


class EvaluationReport(BaseModel):
    """Final report produced by :func:`run_evaluation`."""

    suite: str = "planner"
    generated_at: datetime
    cases: list[CaseEvaluation] = Field(default_factory=list)
    summaries: list[PlannerSummary] = Field(default_factory=list)
    winner: str | None = None


def _words(text: str) -> set[str]:
    return {word for word in _WORD_RE.findall(text.lower()) if word not in _STOP_WORDS}


def _task_text(task: TaskDraft) -> str:
    return " ".join(
        [
            task.key,
            task.title,
            task.description,
            task.instructions,
            *task.success_criteria,
            *task.expected_files,
        ]
    )


def _goal_coverage(goals: Sequence[str], tasks: Sequence[TaskDraft]) -> float:
    """Average token recall of each goal across the closest task."""
    if not goals:
        return 1.0
    if not tasks:
        return 0.0
    task_words = [_words(_task_text(task)) for task in tasks]
    scores: list[float] = []
    for goal in goals:
        wanted = _words(goal)
        if not wanted:
            scores.append(1.0)
            continue
        best = max((len(wanted & words) / len(wanted) for words in task_words), default=0.0)
        scores.append(best)
    return sum(scores) / len(scores)


def _normalise_command(command: str) -> str:
    return " ".join(command.split()).lower()


def _detected_test_coverage(profile: RepoProfile, tasks: Sequence[TaskDraft]) -> float:
    commands = profile.effective_test_commands or profile.test_commands
    if not commands:
        return 1.0
    required_runs = {
        _normalise_command(check.run)
        for task in tasks
        for check in task.checks
        if check.required and isinstance(check.run, str)
    }
    covered = sum(1 for command in commands if _normalise_command(command) in required_runs)
    return covered / len(commands)


def _required_check_coverage(tasks: Sequence[TaskDraft]) -> float:
    if not tasks:
        return 0.0
    covered = sum(1 for task in tasks if any(check.required for check in task.checks))
    return covered / len(tasks)


def _repo_signals(profile: RepoProfile) -> list[str]:
    signals: list[str] = [
        *profile.manifests,
        *profile.key_files,
        *profile.languages,
        *profile.frameworks,
        *(profile.effective_test_commands or profile.test_commands),
        *profile.build_commands,
        *profile.lint_commands,
    ]
    for entry in profile.tree_summary[:50]:
        part = entry.strip().split()[0] if entry.strip() else ""
        if part and part not in {"└──", "├──", "│"}:
            signals.append(part.rstrip("/"))
    return [signal.lower() for signal in signals if len(signal) >= 3]


def _repo_grounding(profile: RepoProfile, tasks: Sequence[TaskDraft]) -> float:
    signals = _repo_signals(profile)
    if not tasks or not signals:
        return 1.0 if tasks else 0.0
    grounded = 0
    for task in tasks:
        text = _task_text(task).lower()
        if any(signal in text for signal in signals):
            grounded += 1
    return grounded / len(tasks)


def _max_depth(tasks: Sequence[TaskDraft]) -> int:
    by_key = {task.key: task for task in tasks}
    memo: dict[str, int] = {}
    visiting: set[str] = set()

    def depth(key: str) -> int:
        if key in memo:
            return memo[key]
        if key in visiting:
            return 0
        visiting.add(key)
        best = 0
        for dependency in by_key[key].depends_on:
            if dependency in by_key and dependency != key:
                best = max(best, depth(dependency))
        visiting.discard(key)
        memo[key] = best + 1
        return memo[key]

    return max((depth(key) for key in by_key), default=0)


def _has_verification(tasks: Sequence[TaskDraft]) -> bool:
    return any(
        "verif" in f"{task.key} {task.title}".lower()
        or f"{task.key} {task.title}".lower().strip() == "final"
        for task in tasks
    )


def _limits_for(
    case: EvalCase,
    *,
    settings: DevSandboxSettings,
    policy: SecurityPolicy | None,
) -> ValidationLimits:
    return validation_limits_from_settings(
        settings,
        baseline_restricted_paths=case.spec.constraints.restricted_paths,
        policy_max_resources=policy.max_resources() if policy is not None else None,
    )


def _normalise_for_eval(
    case: EvalCase,
    tasks: list[TaskDraft],
    *,
    settings: DevSandboxSettings,
    policy: SecurityPolicy | None,
) -> tuple[list[TaskDraft], list[GraphIssue]]:
    if policy is None:
        normalised = apply_default_checks(tasks, case.spec.validation.commands)
        normalised = apply_baseline_restrictions(normalised, case.spec.constraints.restricted_paths)
        return normalised, []
    result = normalize_tasks(
        tasks,
        policy=policy,
        planner_config=settings.planner,
        project_checks=case.spec.validation.commands,
        baseline_restricted_paths=case.spec.constraints.restricted_paths,
        max_retries=case.spec.limits.max_retries,
        max_timeout_seconds=case.spec.limits.task_timeout_seconds,
    )
    return result.tasks, list(result.issues)


def evaluate_plan(
    case: EvalCase,
    proposed: ProposedPlan,
    *,
    settings: DevSandboxSettings | None = None,
    policy: SecurityPolicy | None = None,
    duration_ms: float = 0.0,
    token_usage: TokenUsage | None = None,
) -> PlanMetrics:
    """Normalise, validate, and score one proposed plan for ``case``.

    Metrics are computed after project defaults and policy clamps, so two
    planners are compared under the same rules the plan service enforces.
    """
    resolved = settings or get_settings()
    tasks, normalisation_issues = _normalise_for_eval(
        case, list(proposed.tasks), settings=resolved, policy=policy
    )
    issues = [
        *normalisation_issues,
        *validate_graph(tasks, limits=_limits_for(case, settings=resolved, policy=policy)),
    ]
    errors = [issue for issue in issues if issue.is_error]
    warnings = [issue for issue in issues if not issue.is_error]
    goals = case.context.goals or case.spec.goals
    goal_coverage = _goal_coverage(goals, tasks)
    check_coverage = _required_check_coverage(tasks)
    test_coverage = _detected_test_coverage(case.profile, tasks)
    grounding = _repo_grounding(case.profile, tasks)
    verification = _has_verification(tasks)
    if errors:
        score = 0.0
    else:
        score = round(
            45.0 * goal_coverage
            + 20.0 * check_coverage
            + 15.0 * test_coverage
            + 10.0 * grounding
            + 10.0 * (1.0 if verification else 0.0)
            - min(len(warnings), 5),
            2,
        )
    generated_by = proposed.generated_by
    return PlanMetrics(
        valid=not errors,
        error_count=len(errors),
        warning_count=len(warnings),
        task_count=len(tasks),
        max_depth=_max_depth(tasks),
        goal_coverage=round(goal_coverage, 4),
        required_check_coverage=round(check_coverage, 4),
        detected_test_coverage=round(test_coverage, 4),
        repo_grounding=round(grounding, 4),
        has_verification=verification,
        score=max(0.0, score),
        generated_by=generated_by,
        fallback="fallback" in generated_by,
        token_usage=token_usage,
        duration_ms=round(duration_ms, 3),
        issue_codes=sorted({issue.code for issue in issues}),
    )


async def run_evaluation(
    cases: Sequence[EvalCase],
    planners: Sequence[Planner],
    *,
    suite: str = "planner",
    settings: DevSandboxSettings | None = None,
    policy: SecurityPolicy | None = None,
) -> EvaluationReport:
    """Run every planner on every case and aggregate the comparison.

    Planner names come from the ``name`` attribute.  Duplicate names are
    rejected because they would make the report ambiguous.
    """
    if not cases:
        raise PlannerError("evaluation needs at least one case")
    if not planners:
        raise PlannerError("evaluation needs at least one planner")
    names = [planner.name for planner in planners]
    if len(set(names)) != len(names):
        raise PlannerError("planner names must be unique for an evaluation run")

    resolved = settings or get_settings()
    evaluations: list[CaseEvaluation] = []
    per_planner: dict[str, list[PlanMetrics]] = {name: [] for name in names}
    wins: dict[str, int] = dict.fromkeys(names, 0)

    for case in cases:
        scores: dict[str, PlanMetrics] = {}
        for planner in planners:
            started = time.perf_counter()
            proposed = await planner.generate_plan(case.spec, case.profile, case.context)
            duration_ms = (time.perf_counter() - started) * 1000.0
            token_usage = getattr(planner, "last_token_usage", None)
            metrics = evaluate_plan(
                case,
                proposed,
                settings=resolved,
                policy=policy,
                duration_ms=duration_ms,
                token_usage=token_usage if isinstance(token_usage, TokenUsage) else None,
            )
            scores[planner.name] = metrics
            per_planner[planner.name].append(metrics)
        ordered = sorted(scores.items(), key=lambda item: item[1].score, reverse=True)
        best_name, best = ordered[0]
        winner: str | None = None
        delta = 0.0
        if len(ordered) > 1:
            delta = round(best.score - ordered[1][1].score, 2)
            if delta > 0:
                winner = best_name
                wins[best_name] += 1
        evaluations.append(
            CaseEvaluation(
                case=case.name,
                planners={name: scores[name] for name in names},
                winner=winner,
                delta=delta,
            )
        )

    summaries = [_summarise(name, per_planner[name], wins[name]) for name in sorted(names)]
    overall: str | None = None
    ranked = sorted(summaries, key=lambda item: (item.mean_score, item.valid_rate), reverse=True)
    if len(ranked) > 1 and ranked[0].mean_score > ranked[1].mean_score:
        overall = ranked[0].planner
    return EvaluationReport(
        suite=suite,
        generated_at=utcnow(),
        cases=evaluations,
        summaries=summaries,
        winner=overall,
    )


def _summarise(name: str, metrics: list[PlanMetrics], wins: int) -> PlannerSummary:
    count = len(metrics)
    if count == 0:
        return PlannerSummary(planner=name, cases=0)
    total_tokens = sum(
        (item.token_usage.total_tokens if item.token_usage is not None else 0) for item in metrics
    )
    return PlannerSummary(
        planner=name,
        cases=count,
        valid_rate=round(sum(1 for item in metrics if item.valid) / count, 4),
        mean_score=round(sum(item.score for item in metrics) / count, 2),
        wins=wins,
        fallback_rate=round(sum(1 for item in metrics if item.fallback) / count, 4),
        mean_tasks=round(sum(item.task_count for item in metrics) / count, 2),
        mean_goal_coverage=round(sum(item.goal_coverage for item in metrics) / count, 4),
        total_tokens=total_tokens,
    )


def render_evaluation_markdown(report: EvaluationReport) -> str:
    """Render an evaluation report for humans."""
    lines = [
        f"# Planner evaluation: {report.suite}",
        "",
        f"Generated: {report.generated_at.isoformat()}",
        "",
        "## Summary",
        "",
        "| Planner | Cases | Valid | Mean score | Wins | Fallback | Mean tasks | "
        "Goal coverage | Tokens |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for summary in report.summaries:
        lines.append(
            f"| {summary.planner} | {summary.cases} | {summary.valid_rate:.0%} | "
            f"{summary.mean_score:.2f} | {summary.wins} | {summary.fallback_rate:.0%} | "
            f"{summary.mean_tasks:.2f} | {summary.mean_goal_coverage:.0%} | "
            f"{summary.total_tokens} |"
        )
    if report.winner:
        lines.extend(["", f"**Winner:** `{report.winner}`"])
    lines.extend(["", "## Cases", ""])
    for case in report.cases:
        lines.append(f"### {case.case}")
        lines.append("")
        lines.append(
            "| Planner | Valid | Score | Tasks | Goal | Checks | Test cmds | Grounded | Issues |"
        )
        lines.append("| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |")
        for name, metrics in case.planners.items():
            issues = ", ".join(metrics.issue_codes) or "—"
            lines.append(
                f"| {name} | {'yes' if metrics.valid else 'no'} | {metrics.score:.2f} | "
                f"{metrics.task_count} | {metrics.goal_coverage:.0%} | "
                f"{metrics.required_check_coverage:.0%} | "
                f"{metrics.detected_test_coverage:.0%} | "
                f"{metrics.repo_grounding:.0%} | {issues} |"
            )
        if case.winner:
            lines.append("")
            lines.append(f"Winner: `{case.winner}` (+{case.delta:.2f})")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


async def load_eval_cases(
    directory: Path | str,
    *,
    analyzer: RepoAnalyzer | None = None,
) -> list[EvalCase]:
    """Load ``*.yaml`` specs from ``directory`` and analyze their repo paths.

    Every spec must point at an existing local repository because the case
    needs a real :class:`RepoProfile`.  Remote-only specs belong in the normal
    API flow, not the offline evaluation harness.
    """
    root = Path(directory)
    if not root.is_dir():
        raise PlannerError(f"evaluation case directory does not exist: {root}")
    paths = sorted([*root.glob("*.yaml"), *root.glob("*.yml")])
    if not paths:
        raise PlannerError(f"no *.yaml evaluation cases found in {root}")
    repo_analyzer = analyzer or RepoAnalyzer()
    cases: list[EvalCase] = []
    for path in paths:
        spec = load_spec(path)
        if not spec.repo.path:
            raise PlannerError(f"evaluation case {path} must use repo.path, not repo.url")
        repo_path = Path(spec.repo.path)
        if not repo_path.is_absolute():
            repo_path = (path.parent / repo_path).resolve()
        if not repo_path.is_dir():
            raise PlannerError(f"evaluation case {path} repo.path is not a directory: {repo_path}")
        spec = spec.model_copy(
            update={"repo": spec.repo.model_copy(update={"path": str(repo_path)})}
        )
        handle = RepoHandle(
            project_id=spec.name,
            path=str(repo_path),
            ref=spec.repo.ref,
            main_branch=spec.repo.ref,
            staging_branch=f"devsandbox/{spec.name}/staging",
        )
        profile = await repo_analyzer.analyze_repo(handle, spec.repo.ref)
        context = ProjectContext(
            goals=list(spec.goals),
            requirements=list(spec.requirements),
            constraints=[
                *spec.constraints.languages,
                *spec.constraints.restricted_paths,
            ],
        )
        cases.append(EvalCase(name=path.stem, spec=spec, profile=profile, context=context))
    return cases


__all__ = [
    "CaseEvaluation",
    "EvalCase",
    "EvaluationReport",
    "PlanMetrics",
    "PlannerSummary",
    "evaluate_plan",
    "load_eval_cases",
    "render_evaluation_markdown",
    "run_evaluation",
]
