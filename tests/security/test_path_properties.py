"""Property-based tests for path containment helpers.

Path checks are the last line of defence for log reads, artifact parsing, and
workspace-relative check output.  These properties exercise arbitrary generated
names and traversal depths rather than a fixed list of fixtures.
"""

from __future__ import annotations

import re
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from hypothesis import given
from hypothesis import strategies as st

from devsandbox.api.errors import ApiError
from devsandbox.api.routes.tasks import _log_path, _within
from devsandbox.validation.runner import CheckRunner, safe_attempt_id

pytestmark = pytest.mark.security

_NAME = st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789", min_size=1, max_size=20)
_SEGMENTS = st.lists(_NAME, min_size=1, max_size=4)


@given(_SEGMENTS)
def test_children_of_the_root_are_always_within(segments: list[str]) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "data"
        root.mkdir()

        assert _within(root.joinpath(*segments), root) is True


@given(st.lists(_NAME, min_size=1, max_size=3), st.integers(min_value=1, max_value=8))
def test_traversal_outside_the_root_is_always_rejected(segments: list[str], depth: int) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "data"
        root.mkdir()
        escaped = root.joinpath(*([".."] * depth), *segments, "outside.txt")

        assert _within(escaped, root) is False


@given(_NAME)
def test_a_sibling_with_a_shared_prefix_is_not_within(name: str) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "logs"
        root.mkdir()
        sibling = Path(tmp) / f"{name}-evil" / "x.log"

        assert _within(root / "x.log", root) is True
        assert _within(sibling, root) is False


@given(st.lists(_NAME, min_size=1, max_size=4))
def test_agent_log_path_outside_the_data_root_is_rejected(segments: list[str]) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        data_root = Path(tmp) / "data"
        outside = Path(tmp) / "outside"
        candidate = outside.joinpath(*segments, "agent.log")
        attempt = SimpleNamespace(id="att-1", agent_log_path=str(candidate))

        with pytest.raises(ApiError) as excinfo:
            _log_path(str(data_root), attempt, "agent")

    assert excinfo.value.code == "unsafe_log_path"


@given(st.lists(_NAME, min_size=1, max_size=3), _NAME)
def test_agent_log_inside_workspaces_is_accepted(project_path: list[str], attempt_id: str) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        data_root = Path(tmp) / "data"
        candidate = data_root / "workspaces" / Path(*project_path) / attempt_id / "agent.log"
        attempt = SimpleNamespace(id="att-1", agent_log_path=str(candidate))

        assert _log_path(str(data_root), attempt, "agent") == candidate


@given(st.text(max_size=120))
def test_safe_attempt_id_is_docker_safe_and_idempotent(value: str) -> None:
    cleaned = safe_attempt_id(value)

    assert cleaned
    assert re.fullmatch(r"[A-Za-z0-9_.-]+", cleaned)
    assert cleaned[0] not in "-."
    assert cleaned[-1] not in "-."
    assert safe_attempt_id(cleaned) == cleaned


@given(st.text(min_size=1, max_size=120))
def test_safe_attempt_id_never_returns_an_empty_value(value: str) -> None:
    assert safe_attempt_id(value) != ""


@given(st.lists(_NAME, min_size=1, max_size=3), st.integers(min_value=1, max_value=8))
def test_workspace_relative_traversal_is_rejected(segments: list[str], depth: int) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        workspace = Path(tmp) / "workspace"
        workspace.mkdir()
        runner = object.__new__(CheckRunner)
        raw = "/".join([*([".."] * depth), *segments])

        assert runner._workspace_path(raw, workspace) is None


@given(st.lists(_NAME, min_size=1, max_size=4))
def test_workspace_absolute_paths_are_confined(segments: list[str]) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        workspace = Path(tmp) / "workspace"
        workspace.mkdir()
        runner = object.__new__(CheckRunner)

        inside = runner._workspace_path("/workspace/" + "/".join(segments), workspace)
        outside = runner._workspace_path("/etc/" + "/".join(segments), workspace)

    assert inside is not None
    assert inside.is_relative_to(workspace.resolve())
    assert outside is None
