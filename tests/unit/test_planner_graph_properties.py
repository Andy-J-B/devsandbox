"""Property-based tests for planner graph algorithms and normalisation.

The planner consumes untrusted model output.  These properties check the pure
guarantees the rest of the system relies on for *arbitrary* task graphs:
topological order respects every dependency, readiness matches the definition,
cycles are always detected, critical paths follow real edges, and normalisation
is idempotent and never widens a policy ceiling.
"""

from __future__ import annotations

import itertools

import pytest
from hypothesis import assume, given
from hypothesis import strategies as st
from tests.planner_helpers import make_draft

from devsandbox.common.types import CheckSpec, ResourceProfile
from devsandbox.config.policy import SecurityPolicy
from devsandbox.config.settings import DevSandboxSettings
from devsandbox.planner.models import TaskDraft
from devsandbox.planner.normalize import normalize_tasks
from devsandbox.planner.validate import (
    GraphCycleError,
    critical_path,
    ready_set,
    topological_order,
    validate_graph,
)

_KEYS = st.lists(
    st.from_regex(r"[a-z][a-z0-9-]{0,8}", fullmatch=True),
    unique=True,
    min_size=1,
    max_size=8,
)


@st.composite
def _dags(draw: st.DrawFn) -> list[TaskDraft]:
    keys = draw(_KEYS)
    tasks: list[TaskDraft] = []
    for index, key in enumerate(keys):
        candidates = keys[:index]
        deps = (
            draw(st.lists(st.sampled_from(candidates), unique=True, max_size=len(candidates)))
            if candidates
            else []
        )
        tasks.append(make_draft(key, depends_on=deps))
    return tasks


@given(_dags())
def test_topological_order_respects_every_dependency(tasks: list[TaskDraft]) -> None:
    order = topological_order(tasks)
    position = {key: index for index, key in enumerate(order)}

    assert sorted(order) == sorted(task.key for task in tasks)
    for task in tasks:
        for dep in task.depends_on:
            assert position[dep] < position[task.key]


@given(_dags())
def test_valid_dag_has_no_blocking_issues(tasks: list[TaskDraft]) -> None:
    assert [issue for issue in validate_graph(tasks) if issue.is_error] == []


@given(_dags(), st.sets(st.sampled_from(["a", "b", "c", "task-a", "task-b"])))
def test_ready_set_matches_dependency_definition(
    tasks: list[TaskDraft], completed: set[str]
) -> None:
    expected = [
        task.key
        for task in tasks
        if task.key not in completed and all(dep in completed for dep in task.depends_on)
    ]

    assert ready_set(tasks, completed) == expected


@given(_dags())
def test_critical_path_follows_real_edges(tasks: list[TaskDraft]) -> None:
    path = critical_path(tasks)
    by_key = {task.key: task for task in tasks}

    assert path
    assert len(path) == len(set(path))
    assert set(path) <= set(by_key)
    for earlier, later in itertools.pairwise(path):
        assert earlier in by_key[later].depends_on


@given(_dags())
def test_reversing_an_edge_is_always_a_detected_cycle(tasks: list[TaskDraft]) -> None:
    with_dependencies = [task for task in tasks if task.depends_on]
    assume(with_dependencies)
    target = with_dependencies[0]
    dependency = target.depends_on[0]

    mutated = [
        task.model_copy(update={"depends_on": [*task.depends_on, target.key]})
        if task.key == dependency
        else task
        for task in tasks
    ]

    with pytest.raises(GraphCycleError):
        topological_order(mutated)
    issues = validate_graph(mutated)
    assert any(issue.code == "graph.cycle" and issue.is_error for issue in issues)


@st.composite
def _resource_profiles(draw: st.DrawFn) -> ResourceProfile:
    return ResourceProfile(
        cpu_cores=draw(st.floats(min_value=0.1, max_value=16.0)),
        memory_mb=draw(st.integers(min_value=1, max_value=65_536)),
        disk_mb=draw(st.integers(min_value=1, max_value=131_072)),
        pids_limit=draw(st.integers(min_value=1, max_value=8192)),
    )


@given(
    _dags(),
    _resource_profiles(),
    st.integers(min_value=0, max_value=8),
    st.integers(min_value=1, max_value=100_000),
    st.integers(min_value=-100, max_value=200),
)
def test_normalisation_is_idempotent_and_never_widens_policy(
    tasks: list[TaskDraft],
    profile: ResourceProfile,
    retries: int,
    timeout: int,
    priority: int,
) -> None:
    settings = DevSandboxSettings(data_root="/tmp/devsandbox-property-tests")
    policy = SecurityPolicy(settings)
    requested = [
        task.model_copy(
            update={
                "resources": profile,
                "max_retries": retries,
                "timeout_seconds": timeout,
                "priority": priority,
            }
        )
        for task in tasks
    ]

    first = normalize_tasks(
        requested,
        policy=policy,
        planner_config=settings.planner,
        project_checks=[CheckSpec(name="tests", run="pytest -q", required=True)],
        baseline_restricted_paths=["secrets/**"],
    )
    second = normalize_tasks(
        first.tasks,
        policy=policy,
        planner_config=settings.planner,
        project_checks=[CheckSpec(name="tests", run="pytest -q", required=True)],
        baseline_restricted_paths=["secrets/**"],
    )

    assert second.tasks == first.tasks
    assert second.issues == []
    ceiling = policy.max_resources()
    for task in first.tasks:
        assert task.resources.cpu_cores <= ceiling.cpu_cores
        assert task.resources.memory_mb <= ceiling.memory_mb
        assert task.resources.disk_mb <= ceiling.disk_mb
        assert task.resources.pids_limit <= ceiling.pids_limit
        assert task.max_retries <= settings.retries.default_max_retries
        assert task.timeout_seconds <= settings.planner.max_task_timeout_seconds
        assert settings.planner.min_priority <= task.priority <= settings.planner.max_priority
        assert "secrets/**" in task.restricted_files
        assert any(check.required for check in task.checks)
