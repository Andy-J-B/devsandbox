"""Guardrails for the manual OpenCode smoke CI job.

The live smoke test is easy to disable accidentally: it needs an explicit
live flag, a provider/model, and an agent image tag that matches the one the
pytest fixture expects.  These assertions keep the workflow wiring honest.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

_WORKFLOW = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "ci.yml"


def _workflow() -> dict[str, Any]:
    return yaml.safe_load(_WORKFLOW.read_text(encoding="utf-8"))


def _opencode_job() -> dict[str, Any]:
    return _workflow()["jobs"]["opencode-smoke"]


def test_mutation_job_is_opt_in_and_installs_the_mutation_extra() -> None:
    job = _workflow()["jobs"]["mutation"]

    assert job["if"] == "github.event_name == 'workflow_dispatch' && inputs.mutation"
    assert job["timeout-minutes"] == 30
    inputs = _workflow()[True]["workflow_dispatch"]["inputs"]
    assert inputs["mutation"]["type"] == "boolean"
    assert inputs["mutation"]["default"] is False
    install = " ".join(step.get("run", "") for step in job["steps"])
    assert ".[dev,mutation]" in install
    assert "scripts/mutation.sh" in install


def test_coverage_gate_is_enforced_in_integration() -> None:
    job = _workflow()["jobs"]["integration"]
    run_steps = " ".join(step.get("run", "") for step in job["steps"])

    assert "--cov=devsandbox" in run_steps
    assert "(unit or contract) or (integration and not docker)" in run_steps


def test_flake_hunt_runs_on_schedule_and_workflow_dispatch() -> None:
    workflow = _workflow()
    job = workflow["jobs"]["flake-hunt"]

    assert any(entry.get("cron") for entry in workflow[True]["schedule"])
    assert "github.event_name == 'schedule'" in job["if"]
    assert "github.event_name == 'workflow_dispatch'" in job["if"]
    assert "inputs.flake_hunt" in job["if"]
    assert job["env"]["REPEAT"] == "3"
    run_steps = [step.get("run", "") for step in job["steps"]]
    assert any("scripts/flaky.sh" in step for step in run_steps)


def test_opencode_smoke_job_enables_live_model_run() -> None:
    job = _opencode_job()
    env = job["env"]

    assert job["if"] == "github.event_name == 'workflow_dispatch'"
    assert env["DEVSANDBOX_RUN_OPENCODE_INTEGRATION"] == "1"
    assert "inputs.opencode_live" in env["DEVSANDBOX_OPENCODE_LIVE"]
    assert "inputs.opencode_provider" in env["DEVSANDBOX_OPENCODE_PROVIDER"]
    assert "'opencode'" in env["DEVSANDBOX_OPENCODE_PROVIDER"]
    assert "inputs.opencode_model" in env["DEVSANDBOX_OPENCODE_MODEL"]
    assert "'deepseek-v4.1-flash-free'" in env["DEVSANDBOX_OPENCODE_MODEL"]
    assert env["DEVSANDBOX_OPENCODE_NETWORK"] == "full"
    assert env["DEVSANDBOX_OPENCODE_API_KEY"] == "${{ secrets.OPENCODE_API_KEY }}"


def test_opencode_smoke_job_builds_the_image_tag_the_tests_use() -> None:
    job = _opencode_job()
    env = job["env"]

    assert env["DEVSANDBOX_AGENT_IMAGE"] == "devsandbox/agent:test"
    build_step = next(step for step in job["steps"] if step.get("name") == "build agent image")
    assert 'IMAGE="$DEVSANDBOX_AGENT_IMAGE"' in build_step["run"]
    assert "docker/agent-base/build.sh" in build_step["run"]

    test_step = next(
        step for step in job["steps"] if step.get("name") == "real OpenCode smoke test"
    )
    assert "-m opencode" in test_step["run"]
