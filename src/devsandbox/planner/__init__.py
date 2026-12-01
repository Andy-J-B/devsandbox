"""Task planner, pure graph validation, plan lifecycle, and rendering."""

from __future__ import annotations

from .evaluation import (
    CaseEvaluation,
    EvalCase,
    EvaluationReport,
    PlanMetrics,
    PlannerSummary,
    evaluate_plan,
    load_eval_cases,
    render_evaluation_markdown,
    run_evaluation,
)
from .interfaces import LLMClient, Planner, validate_graph
from .llm import LLMPlanner, OpenAICompatibleClient
from .models import (
    FailureRecord,
    GraphIssue,
    GraphSeverity,
    LLMMessage,
    LLMRequest,
    LLMResponse,
    Plan,
    PlanDiff,
    PlanPatch,
    PlanStatus,
    ProposedPlan,
    TaskDraft,
    ValidationLimits,
)
from .normalize import NormalizationResult, normalize_tasks
from .render import render_dependency_graph, render_plan_json, render_plan_markdown
from .service import PlanService
from .templates import TemplatePlanner, slugify
from .validate import (
    GraphCycleError,
    critical_path,
    ready_set,
    topological_order,
    validation_limits_from_settings,
)

__all__ = [
    "CaseEvaluation",
    "EvalCase",
    "EvaluationReport",
    "FailureRecord",
    "GraphCycleError",
    "GraphIssue",
    "GraphSeverity",
    "LLMClient",
    "LLMMessage",
    "LLMPlanner",
    "LLMRequest",
    "LLMResponse",
    "NormalizationResult",
    "OpenAICompatibleClient",
    "Plan",
    "PlanDiff",
    "PlanMetrics",
    "PlanPatch",
    "PlanService",
    "PlanStatus",
    "Planner",
    "PlannerSummary",
    "ProposedPlan",
    "TaskDraft",
    "TemplatePlanner",
    "ValidationLimits",
    "critical_path",
    "evaluate_plan",
    "load_eval_cases",
    "normalize_tasks",
    "ready_set",
    "render_dependency_graph",
    "render_evaluation_markdown",
    "render_plan_json",
    "render_plan_markdown",
    "run_evaluation",
    "slugify",
    "topological_order",
    "validate_graph",
    "validation_limits_from_settings",
]
