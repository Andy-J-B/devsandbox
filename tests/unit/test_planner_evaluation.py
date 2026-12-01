"""LLM-versus-template planner evaluation suite (plan 06, item 30)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from tests.context_helpers import build_fixture_repo
from tests.planner_helpers import make_draft, make_spec

from devsandbox.common.errors import PlannerError
from devsandbox.common.types import (
    CheckSpec,
    ProjectContext,
    RepoProfile,
    TokenUsage,
)
from devsandbox.config.policy import SecurityPolicy
from devsandbox.config.settings import DevSandboxSettings
from devsandbox.context.analyzer import analyze_repo
from devsandbox.planner.evaluation import (
    EvalCase,
    evaluate_plan,
    load_eval_cases,
    render_evaluation_markdown,
    run_evaluation,
)
from devsandbox.planner.llm import LLMPlanner
from devsandbox.planner.models import LLMRequest, LLMResponse, ProposedPlan
from devsandbox.planner.templates import TemplatePlanner


class ScriptedLLM:
    """Return one scripted response per call and record requests."""

    def __init__(self, responses: list[LLMResponse]) -> None:
        self.responses = list(responses)
        self.requests: list[LLMRequest] = []

    async def complete(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        if not self.responses:
            raise AssertionError("evaluation scripted LLM ran out of responses")
        return self.responses.pop(0)


def _checks_for(profile: RepoProfile) -> list[dict[str, object]]:
    commands = profile.effective_test_commands or profile.test_commands
    if not commands:
        return [{"name": "repo-sanity", "run": "git diff --check", "required": True}]
    return [
        {"name": "tests" if index == 1 else f"tests-{index}", "run": command, "required": True}
        for index, command in enumerate(commands, start=1)
    ]


def _llm_plan_json(case: EvalCase) -> str:
    goals = case.context.goals or case.spec.goals or ["Complete the project"]
    commands = " ".join(case.profile.effective_test_commands or case.profile.test_commands)
    languages = ", ".join(case.profile.languages) or "unknown"
    tasks: list[dict[str, object]] = []
    goal_keys: list[str] = []
    for index, goal in enumerate(goals, start=1):
        key = f"implement-{index}"
        goal_keys.append(key)
        tasks.append(
            {
                "key": key,
                "title": goal,
                "description": f"Deliver goal: {goal}",
                "instructions": (
                    f"Implement '{goal}' in the {languages} repository. "
                    f"Use the detected validation command: {commands or 'git diff --check'}. "
                    "Keep the change focused and do not modify restricted paths."
                ),
                "depends_on": [],
                "priority": 50,
                "success_criteria": [f"{goal} is implemented", "Required checks pass"],
                "checks": _checks_for(case.profile),
                "expected_files": [],
                "restricted_files": list(case.spec.constraints.restricted_paths),
                "resources": {
                    "cpu_cores": 1.0,
                    "memory_mb": 2048,
                    "disk_mb": 4096,
                    "pids_limit": 512,
                },
                "timeout_seconds": 1800,
                "max_retries": 1,
            }
        )
    tasks.append(
        {
            "key": "final-verification",
            "title": "Final verification",
            "description": "Verify the integrated result.",
            "instructions": "Run every required check and confirm the goals are met.",
            "depends_on": goal_keys,
            "priority": 10,
            "success_criteria": ["All required validation checks pass"],
            "checks": _checks_for(case.profile),
            "allow_no_changes": True,
            "restricted_files": list(case.spec.constraints.restricted_paths),
            "timeout_seconds": 1800,
            "max_retries": 0,
        }
    )
    return json.dumps(
        {
            "tasks": tasks,
            "rationale": "A parallel per-goal graph with a final verification task.",
            "assumptions": ["Detected commands are sufficient."],
            "risks": ["Goals may touch overlapping files."],
        }
    )


async def _cases(tmp_path: Path) -> list[EvalCase]:
    cases: list[EvalCase] = []
    specs = {
        "python-pytest": ["Add a subtract function", "Cover subtract with tests"],
        "node-jest": ["Add a sum helper", "Document the helper"],
        "no-tests": ["Add a health endpoint"],
    }
    for name, goals in specs.items():
        fixture = build_fixture_repo(tmp_path, name)
        profile = await analyze_repo(fixture.handle, fixture.revision)
        spec = make_spec(name=name, goals=goals, commands=[])
        cases.append(
            EvalCase(
                name=name,
                spec=spec,
                profile=profile,
                context=ProjectContext(goals=goals),
            )
        )
    return cases


def _policy() -> tuple[DevSandboxSettings, SecurityPolicy]:
    settings = DevSandboxSettings()
    return settings, SecurityPolicy(settings)


async def test_evaluation_compares_template_and_llm_on_fixture_repos(tmp_path) -> None:
    cases = await _cases(tmp_path)
    settings, policy = _policy()
    responses = [
        LLMResponse(
            content=_llm_plan_json(case),
            token_usage=TokenUsage(input_tokens=10, output_tokens=5, total_tokens=15),
        )
        for case in cases
    ]
    llm = LLMPlanner(
        ScriptedLLM(responses),
        model="eval-model",
        fallback=TemplatePlanner(),
        policy=policy,
        planner_config=settings.planner,
    )
    template = TemplatePlanner()

    report = await run_evaluation(
        cases, [template, llm], suite="fixture-repos", settings=settings, policy=policy
    )

    assert [summary.planner for summary in report.summaries] == ["llm", "template"]
    assert len(report.cases) == len(cases)
    for evaluation in report.cases:
        assert set(evaluation.planners) == {"llm", "template"}
        for metrics in evaluation.planners.values():
            assert metrics.valid is True
            assert metrics.task_count >= 2
            assert metrics.goal_coverage == 1.0
            assert metrics.required_check_coverage == 1.0
            assert metrics.has_verification is True
            assert metrics.fallback is False
    by_name = {summary.planner: summary for summary in report.summaries}
    assert by_name["llm"].total_tokens == 15 * len(cases)
    assert by_name["template"].total_tokens == 0
    assert by_name["template"].valid_rate == 1.0

    rendered = render_evaluation_markdown(report)
    assert "# Planner evaluation: fixture-repos" in rendered
    assert "| llm |" in rendered
    assert "| template |" in rendered
    assert "final-verification" not in rendered  # renderer stays at graph level


async def test_template_plan_uses_detected_commands_when_scored(tmp_path) -> None:
    cases = await _cases(tmp_path)
    settings, policy = _policy()
    python_case = next(case for case in cases if case.name == "python-pytest")
    proposed = await TemplatePlanner().generate_plan(
        python_case.spec, python_case.profile, python_case.context
    )

    metrics = evaluate_plan(python_case, proposed, settings=settings, policy=policy)

    assert metrics.valid is True
    assert metrics.detected_test_coverage == 1.0
    assert metrics.repo_grounding == 1.0
    assert metrics.score > 90


async def test_fallback_is_visible_and_invalid_plan_scores_zero(tmp_path) -> None:
    cases = await _cases(tmp_path)
    settings, policy = _policy()
    case = cases[0]
    llm = LLMPlanner(
        ScriptedLLM([LLMResponse(content="not json") for _ in range(3)]),
        model="eval-model",
        fallback=TemplatePlanner(),
        policy=policy,
        planner_config=settings.planner,
    )
    report = await run_evaluation(cases[:1], [llm], settings=settings, policy=policy)
    metrics = report.cases[0].planners["llm"]
    assert metrics.valid is True
    assert metrics.fallback is True
    assert metrics.generated_by == "template-fallback"
    assert report.summaries[0].fallback_rate == 1.0
    assert report.winner is None

    invalid = ProposedPlan(
        tasks=[
            make_draft(
                "broken",
                instructions="",
                success_criteria=[],
                checks=[],
            )
        ],
        generated_by="llm",
    )
    invalid_metrics = evaluate_plan(case, invalid, settings=settings, policy=policy)
    assert invalid_metrics.valid is False
    assert invalid_metrics.score == 0.0
    assert invalid_metrics.error_count > 0


async def test_evaluate_plan_applies_project_checks(tmp_path) -> None:
    cases = await _cases(tmp_path)
    settings, policy = _policy()
    case = cases[0]
    draft = make_draft("task-a", checks=[])
    case = case.model_copy(
        update={
            "spec": case.spec.model_copy(
                update={
                    "validation": case.spec.validation.model_copy(
                        update={
                            "commands": [
                                CheckSpec(
                                    name="tests",
                                    run="pytest -q",
                                    required=True,
                                    timeout_seconds=300,
                                )
                            ]
                        }
                    )
                }
            )
        }
    )

    metrics = evaluate_plan(
        case, ProposedPlan(tasks=[draft], generated_by="fake"), settings=settings, policy=policy
    )

    assert metrics.valid is True
    assert metrics.required_check_coverage == 1.0


async def test_load_eval_cases_analyzes_local_specs(tmp_path) -> None:
    fixture = build_fixture_repo(tmp_path, "python-pytest")
    case_dir = tmp_path / "cases"
    case_dir.mkdir()
    (case_dir / "python.yaml").write_text(
        """
name: fixture-python
repo:
  path: ../source/python-pytest
  ref: main
goals:
  - Add a subtract function
requirements:
  - Keep the public API stable
constraints:
  languages:
    - python
""",
        encoding="utf-8",
    )

    cases = await load_eval_cases(case_dir)

    assert [case.name for case in cases] == ["python"]
    assert cases[0].spec.repo.path == str(fixture.source.resolve())
    assert cases[0].profile.languages == ["Python"]
    assert cases[0].context.goals == ["Add a subtract function"]
    assert "Keep the public API stable" in cases[0].context.requirements


async def test_load_eval_cases_rejects_empty_or_remote_cases(tmp_path) -> None:
    empty = tmp_path / "empty-cases"
    empty.mkdir()
    with pytest.raises(PlannerError, match=r"no .* evaluation cases"):
        await load_eval_cases(empty)

    remote = tmp_path / "remote-cases"
    remote.mkdir()
    (remote / "remote.yaml").write_text(
        """
name: remote
repo:
  url: https://example.test/repo.git
goals:
  - Do work
""",
        encoding="utf-8",
    )
    with pytest.raises(PlannerError, match=r"repo\.path"):
        await load_eval_cases(remote)


async def test_duplicate_planner_names_are_rejected(tmp_path) -> None:
    cases = await _cases(tmp_path)
    with pytest.raises(PlannerError, match="unique"):
        await run_evaluation(cases[:1], [TemplatePlanner(), TemplatePlanner()])
