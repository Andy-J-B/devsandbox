"""Property-based tests for hostile workspace git configuration.

Formatting must never hide a command-capable git key: section case, quotes,
deprecated subsection syntax, comments, blank lines, tabs, and whitespace
around ``=`` are all accepted by git and must still be rejected by DevSandbox.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from devsandbox.common.errors import GitError
from devsandbox.config.settings import DevSandboxSettings
from devsandbox.gitmgr.manager import GitManagerImpl

pytestmark = pytest.mark.security

_VALUE = st.text(
    alphabet="abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 /._-",
    min_size=0,
    max_size=40,
)
_COMMENT = st.sampled_from(["", "\n", "# generated\n", "; generated\n", "   \n"])
_INDENT = st.sampled_from(["", " ", "\t", "  \t"])
_SEPARATOR = st.sampled_from([" = ", "=", " =", "= ", " "])


def _manager(tmp_path: Path) -> GitManagerImpl:
    settings = DevSandboxSettings(data_root=str(tmp_path / "data"))
    return GitManagerImpl(settings, tmp_path / "data")


def _write_config(root: Path, text: str) -> None:
    (root / ".git").mkdir(exist_ok=True)
    (root / ".git" / "config").write_text(text, encoding="utf-8")


@st.composite
def _dangerous_configs(draw: st.DrawFn) -> str:
    lines: list[str] = []
    for _ in range(draw(st.integers(min_value=0, max_value=3))):
        lines.extend(
            [
                draw(_COMMENT),
                f"[{draw(st.sampled_from(['user', 'branch', 'color']))}]",
                f"{draw(_INDENT)}name{draw(_SEPARATOR)}{draw(_VALUE)}",
            ]
        )
    section = draw(st.sampled_from(["core", "Core", "CORE", 'core "worktree"']))
    key = draw(
        st.sampled_from(
            [
                "fsmonitor",
                "sshCommand",
                "pager",
                "editor",
                "worktree",
                "gitProxy",
                "hooksPath",
                "attributesFile",
            ]
        )
    )
    # Mix the generated case; the parser must lowercase before comparing.
    key = "".join(char.upper() if draw(st.booleans()) else char for char in key)
    lines.extend(
        [
            draw(_COMMENT),
            f"{draw(_INDENT)}[{section}]",
            f"{draw(_INDENT)}{key}{draw(_SEPARATOR)}{draw(_VALUE)}",
            draw(_COMMENT),
        ]
    )
    return "\n".join(lines) + "\n"


@given(_dangerous_configs())
def test_formatted_dangerous_git_config_is_always_rejected(text: str) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        _write_config(root, text)

        with pytest.raises(GitError, match="dangerous workspace git"):
            _manager(root)._reject_dangerous_git_config(root)


@st.composite
def _benign_configs(draw: st.DrawFn) -> str:
    lines: list[str] = []
    for _ in range(draw(st.integers(min_value=0, max_value=6))):
        section = draw(st.sampled_from(["user", "branch", "color", "commit", "tag", "help"]))
        key = draw(
            st.sampled_from(
                [
                    "name",
                    "email",
                    "description",
                    "ui",
                    "autosetuprebase",
                    "always",
                    "template",
                ]
            )
        )
        lines.extend(
            [
                draw(_COMMENT),
                f"[{section}]",
                f"{draw(_INDENT)}{key}{draw(_SEPARATOR)}{draw(_VALUE)}",
            ]
        )
    return "\n".join(lines) + "\n"


@given(_benign_configs())
def test_generated_benign_git_config_is_accepted(text: str) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        _write_config(root, text)

        _manager(root)._reject_dangerous_git_config(root)


def test_unknown_core_key_is_rejected_regardless_of_case(tmp_path: Path) -> None:
    _write_config(tmp_path, "[CoRe]\n\tSsHcOmMaNd = /tmp/evil\n")

    with pytest.raises(GitError, match=r"core\.sshcommand"):
        _manager(tmp_path)._reject_dangerous_git_config(tmp_path)
