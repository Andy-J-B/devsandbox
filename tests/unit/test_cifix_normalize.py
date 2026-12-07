"""Unit tests for CI failure normalization and redaction."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from devsandbox.cifix import (
    CIFailureClass,
    classify_failure,
    error_signature,
    extract_commands,
    extract_error_excerpt,
    extract_exit_codes,
    fingerprint_failure,
    is_failure_conclusion,
    normalize_log,
    normalize_text,
    parse_github_time,
    redact_and_cap,
    strip_ansi,
    truncate_text,
)
from devsandbox.common.redaction import Redactor


def test_strip_ansi_removes_csi_and_osc_sequences() -> None:
    text = "\x1b[31mFAILED\x1b[0m \x1b]0;title\x07ok\x1b(B"
    assert strip_ansi(text) == "FAILED ok"


def test_normalize_text_removes_control_characters_and_normalizes_newlines() -> None:
    text = "a\r\nb\rc\x00d\x08e\tf"
    assert normalize_text(text) == "a\nb\ncde\tf"


def test_redact_and_cap_redacts_registered_secrets_and_token_patterns() -> None:
    redactor = Redactor()
    redactor.register_secret("super-secret-value")
    text = (
        "token=super-secret-value\n"
        "Authorization: Bearer abcdefghijklmnop\n"
        "leaked ghp_" + "a" * 36 + "\n"
    )

    cleaned, truncated = redact_and_cap(text, max_chars=1_000, max_lines=50, redactor=redactor)

    assert truncated is False
    assert "super-secret-value" not in cleaned
    assert "abcdefghijklmnop" not in cleaned
    assert "ghp_" not in cleaned
    assert cleaned.count("[REDACTED]") >= 3


def test_truncate_text_bounds_lines_and_characters() -> None:
    lines = "\n".join(f"line {index}" for index in range(20))
    capped, truncated = truncate_text(lines, max_chars=1_000, max_lines=6)

    assert truncated is True
    assert "lines omitted" in capped
    assert capped.startswith("line 0")
    assert capped.endswith("line 19")

    long_line = "x" * 500
    capped, truncated = truncate_text(long_line, max_chars=100, max_lines=10)
    assert truncated is True
    assert len(capped) <= 100
    assert "characters omitted" in capped


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("##[group]Run pytest -q\noutput\n##[endgroup]", ["pytest -q"]),
        ("Run npm test -- --coverage", ["npm test -- --coverage"]),
        ("$ make check", ["make check"]),
        (
            "##[group]Run actions/checkout@v4\n##[endgroup]\n"
            "##[group]Run ruff check .\n##[endgroup]",
            ["ruff check ."],
        ),
        (
            "##[group]Run pytest -q\n##[endgroup]\n##[group]Run pytest -q\n##[endgroup]",
            ["pytest -q"],
        ),
    ],
)
def test_extract_commands(text: str, expected: list[str]) -> None:
    assert extract_commands(text) == expected


def test_extract_commands_is_bounded() -> None:
    text = "\n".join(f"Run command-{index}" for index in range(50))
    commands = extract_commands(text)
    assert len(commands) == 20
    assert commands[0] == "command-0"


def test_extract_exit_codes_is_unique_and_ordered() -> None:
    text = (
        "Process completed with exit code 1.\n"
        "process completed with exit code 1.\n"
        "bash exited with status 2\n"
    )
    assert extract_exit_codes(text) == [1, 2]


def test_extract_error_excerpt_keeps_error_lines_and_context() -> None:
    text = "\n".join(
        [
            "##[group]Run pytest -q",
            "collected 10 items",
            "FAILED tests/test_app.py::test_health - AssertionError: 500 != 200",
            "E       assert 500 == 200",
            "E        +  where 500 = client.get('/health').status_code",
            "##[endgroup]",
        ]
    )
    excerpt = extract_error_excerpt(text)

    assert "FAILED tests/test_app.py" in excerpt
    assert "assert 500 == 200" in excerpt
    assert "##[group]" not in excerpt


def test_extract_error_excerpt_falls_back_to_tail() -> None:
    text = "\n".join(f"line {index}" for index in range(30))
    excerpt = extract_error_excerpt(text)
    assert "line 29" in excerpt
    assert "line 0\n" not in excerpt


def test_error_signature_ignores_timestamps_and_volatile_values() -> None:
    first = (
        "2026-12-03T10:00:00.123Z Error: request 123456 failed at 0xdeadbeef\n"
        "  /home/runner/work/acme/widgets/src/app.py:42: AssertionError"
    )
    second = (
        "2027-01-01T01:02:03Z Error: request 999999 failed at 0xcafebabe\n"
        "  /home/runner/work/acme/widgets/src/app.py:99: AssertionError"
    )

    assert error_signature(first) == error_signature(second)
    assert "2026" not in error_signature(first)
    assert "0xdeadbeef" not in error_signature(first)


def test_fingerprint_is_stable_and_deduplicates_same_failure() -> None:
    kwargs = {
        "repository": "Acme/Widgets",
        "head_sha": "a" * 40,
        "workflow_name": "CI",
        "failed_jobs": ["test (3.12)", "lint"],
        "error_excerpt": "FAILED tests/test_app.py::test_health - AssertionError",
    }

    first = fingerprint_failure(**kwargs)
    second = fingerprint_failure(**{**kwargs, "failed_jobs": ["lint", "test (3.12)"]})

    assert first == second
    assert len(first) == 64
    assert first != fingerprint_failure(**{**kwargs, "head_sha": "b" * 40})
    assert first != fingerprint_failure(**{**kwargs, "workflow_name": "Deploy"})


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("The job timed out after 60 minutes", CIFailureClass.TIMEOUT),
        ("npm ERR! code ENOSPC no space left on device", CIFailureClass.RESOURCE),
        ("fatal: could not read Username: permission denied", CIFailureClass.PERMISSION),
        ("ModuleNotFoundError: No module named 'requests'", CIFailureClass.DEPENDENCY),
        ("ruff check failed with 3 errors", CIFailureClass.LINT),
        ("FAILED tests/test_math.py::test_add - AssertionError", CIFailureClass.TEST),
        ("error TS2304: Cannot find name 'foo'", CIFailureClass.BUILD),
        ("something unusual happened", CIFailureClass.UNKNOWN),
    ],
)
def test_classify_failure(text: str, expected: CIFailureClass) -> None:
    assert classify_failure(text) is expected


def test_normalize_log_caps_both_dimensions() -> None:
    text = "\x1b[31m" + "\n".join(f"line {index} " + "x" * 80 for index in range(100))
    capped, truncated = normalize_log(text, max_chars=500, max_lines=10)

    assert truncated is True
    assert len(capped) <= 500
    assert "\x1b" not in capped


@pytest.mark.parametrize(
    ("conclusion", "expected"),
    [
        ("failure", True),
        ("timed_out", True),
        ("action_required", True),
        ("startup_failure", True),
        ("success", False),
        ("cancelled", False),
        (None, False),
    ],
)
def test_is_failure_conclusion(conclusion: str | None, expected: bool) -> None:
    assert is_failure_conclusion(conclusion) is expected


def test_parse_github_time() -> None:
    assert parse_github_time("2026-12-03T10:11:12Z") == datetime(
        2026, 12, 3, 10, 11, 12, tzinfo=UTC
    )
    assert parse_github_time(None) is None
    assert parse_github_time("not-a-time") is None
