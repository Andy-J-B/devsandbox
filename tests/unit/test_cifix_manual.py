"""Unit tests for manual/API GitHub run normalization."""

from __future__ import annotations

import pytest

from devsandbox.cifix.manual import (
    ManualIntakeError,
    failure_from_api_run,
    validate_repository,
)

SHA = "a" * 40


def _repo() -> dict:
    return {
        "full_name": "acme/widgets",
        "default_branch": "main",
        "clone_url": "https://github.com/acme/widgets.git",
    }


def _run(**overrides: object) -> dict:
    values: dict = {
        "id": 42,
        "run_attempt": 2,
        "name": "CI",
        "path": ".github/workflows/ci.yml",
        "event": "push",
        "conclusion": "failure",
        "head_branch": "main",
        "head_sha": SHA,
        "html_url": "https://github.com/acme/widgets/actions/runs/42",
        "head_repository": {"full_name": "acme/widgets"},
    }
    values.update(overrides)
    return values


def test_failure_from_api_run_normalizes_the_rest_shape() -> None:
    failure = failure_from_api_run("acme/widgets", _repo(), _run())

    assert failure.run_id == 42
    assert failure.run_attempt == 2
    assert failure.workflow_name == "CI"
    assert failure.head_sha == SHA
    assert failure.default_branch == "main"
    assert failure.base_branch == "main"
    assert failure.repo_url == "https://github.com/acme/widgets.git"
    assert failure.delivery_id is None


def test_failure_from_api_run_uses_pr_base_when_present() -> None:
    failure = failure_from_api_run(
        "acme/widgets",
        _repo(),
        _run(pull_requests=[{"number": 9, "base": {"ref": "release/1.x"}}]),
    )

    assert failure.pr_number == 9
    assert failure.base_branch == "release/1.x"


@pytest.mark.parametrize("repository", ["", "owner", "owner/name/extra", "../name", "own er/name"])
def test_validate_repository_rejects_hostile_values(repository: str) -> None:
    with pytest.raises(ManualIntakeError):
        validate_repository(repository)


def test_failure_from_api_run_requires_a_full_sha() -> None:
    with pytest.raises(ManualIntakeError, match="40-character SHA"):
        failure_from_api_run("acme/widgets", _repo(), _run(head_sha="abc"))
