"""Normalize untrusted CI logs for repair prompts and persistence (plan 13).

Everything here treats logs as hostile input: ANSI/control sequences are
removed, registered secrets and common token patterns are redacted, output is
bounded by both lines and characters, and nothing is ever executed.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Sequence
from datetime import datetime

from ..common.redaction import Redactor, get_redactor
from .models import CIFailureClass

_ANSI_CSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_ANSI_OSC_RE = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_ANSI_OTHER_RE = re.compile(r"\x1b(?:[()][0-9A-B]?|[@-_])")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

_GROUP_RUN_RE = re.compile(r"^##\[group\]Run\s+(.+?)\s*$")
_PLAIN_RUN_RE = re.compile(r"^Run\s+(.+?)\s*$")
_SHELL_PROMPT_RE = re.compile(r"^\$\s+(.+?)\s*$")
_ACTION_REF_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+@[A-Za-z0-9_.-]+$")

_EXIT_CODE_RE = re.compile(
    r"(?i)(?:process completed with exit code|exited with (?:exit )?(?:code|status)"
    r"|exit code|exit status|returned)\s*[:=]?\s*(-?\d+)"
)

_TIMESTAMP_PREFIX_RE = re.compile(r"^\s*\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z\s*")
_RUNNER_PATH_RE = re.compile(r"/home/runner/work/[^/\s]+/[^/\s]+/")
_TEMP_PATH_RE = re.compile(r"/(?:tmp|private/var/folders)/[^\s:]+")
_UUID_RE = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)
_HEX_RE = re.compile(r"\b0x[0-9a-fA-F]+\b|\b[0-9a-f]{12,64}\b")
_LONG_NUMBER_RE = re.compile(r"\b\d{4,}\b")
_LOCATION_SUFFIX_RE = re.compile(r"(?<=[A-Za-z0-9_.-]):\d{1,5}(?::\d{1,5})?\b")

_ERROR_LINE_RE = re.compile(
    r"(?i)("
    r"^##\[error\]"
    r"|traceback \(most recent call last\)"
    r"|\b[a-z_]*error\b"
    r"|\bfatal\b"
    r"|\bexception\b"
    r"|\bnpm ERR!"
    r"|\bassertionerror\b"
    r"|^E\s{2,}"
    r"|\berror TS\d+"
    r"|\bcannot find module\b"
    r"|\bmodule not found\b"
    r"|\bpermission denied\b"
    r"|\bno matching distribution\b"
    r"|\bfailed tests?/"
    r"|\bprocess completed with exit code\b"
    r"|\bout of memory\b"
    r"|\bno space left\b"
    r")"
)
_GROUP_MARKER_RE = re.compile(r"^##\[(?:group|endgroup|debug|command|warning|notice|error)\]")

_CLASS_PATTERNS: tuple[tuple[CIFailureClass, re.Pattern[str]], ...] = (
    (
        CIFailureClass.TIMEOUT,
        re.compile(r"(?i)\b(timed out|timeout|deadline exceeded|took too long)\b"),
    ),
    (
        CIFailureClass.RESOURCE,
        re.compile(
            r"(?i)\b(out of memory|oomkilled|oom|no space left|disk quota"
            r"|too many open files|resource exhausted)\b"
        ),
    ),
    (
        CIFailureClass.PERMISSION,
        re.compile(
            r"(?i)\b(permission denied|eacces|resource not accessible"
            r"|unauthorized|forbidden|invalid token)\b"
        ),
    ),
    (
        CIFailureClass.DEPENDENCY,
        re.compile(
            r"(?i)\b(npm ERR!|cannot find module|module not found|modulenotfounderror"
            r"|importerror|no matching distribution|could not resolve"
            r"|lock ?file|dependency|package .* not found)\b"
        ),
    ),
    (
        CIFailureClass.LINT,
        re.compile(
            r"(?i)\b(ruff|flake8|eslint|prettier|pylint|black|mypy|pyright"
            r"|clippy|lint(?:er|ing)?)\b"
        ),
    ),
    (
        CIFailureClass.TEST,
        re.compile(
            r"(?i)(\bfailed tests?/|\bassertionerror\b|\bpytest\b|\bjest\b"
            r"|\bvitest\b|\btest_\w+|\b[0-9]+ failed\b|\bassert(?:ion)?\b)"
        ),
    ),
    (
        CIFailureClass.BUILD,
        re.compile(
            r"(?i)\b(compile|compilation|build failed|error TS\d+|cargo|webpack"
            r"|gradle|maven|make: \*\*\*)\b"
        ),
    ),
)

FAILURE_CONCLUSIONS: frozenset[str] = frozenset(
    {"failure", "timed_out", "action_required", "startup_failure"}
)


def is_failure_conclusion(conclusion: str | None) -> bool:
    """Return whether a GitHub Actions conclusion should trigger repair intake."""
    return (conclusion or "").lower() in FAILURE_CONCLUSIONS


def strip_ansi(text: str) -> str:
    """Remove ANSI escape sequences without interpreting them."""
    text = _ANSI_CSI_RE.sub("", text)
    text = _ANSI_OSC_RE.sub("", text)
    text = _ANSI_OTHER_RE.sub("", text)
    return text


def normalize_text(text: str) -> str:
    """Normalize newlines and remove non-printing control characters."""
    text = strip_ansi(text).replace("\r\n", "\n").replace("\r", "\n")
    return _CONTROL_RE.sub("", text)


def truncate_text(text: str, *, max_chars: int, max_lines: int) -> tuple[str, bool]:
    """Bound ``text`` by lines and characters, keeping head and tail context.

    Returns ``(text, truncated)``.  Callers persist the boolean so operators can
    tell a complete log from an excerpt.
    """
    if max_chars <= 0 or max_lines <= 0:
        raise ValueError("max_chars and max_lines must be > 0")

    lines = text.splitlines()
    truncated = False
    if len(lines) > max_lines:
        head_count = max(1, (max_lines * 2) // 3)
        tail_count = max(1, max_lines - head_count - 1)
        omitted = len(lines) - head_count - tail_count
        lines = [
            *lines[:head_count],
            f"[... {omitted} lines omitted ...]",
            *lines[-tail_count:],
        ]
        truncated = True

    result = "\n".join(lines)
    if len(result) > max_chars:
        marker = "\n[... characters omitted ...]\n"
        budget = max(0, max_chars - len(marker))
        if budget == 0:
            result = result[:max_chars]
        else:
            head_chars = max(1, (budget * 2) // 3)
            tail_chars = max(0, budget - head_chars)
            tail = result[-tail_chars:] if tail_chars else ""
            result = result[:head_chars] + marker + tail
        truncated = True
    return result, truncated


def redact_and_cap(
    text: str,
    *,
    max_chars: int,
    max_lines: int,
    redactor: Redactor | None = None,
) -> tuple[str, bool]:
    """Normalize, redact, and bound a log or excerpt before persistence."""
    cleaned = normalize_text(text)
    redacted = (redactor or get_redactor()).redact_text(cleaned)
    return truncate_text(redacted, max_chars=max_chars, max_lines=max_lines)


def normalize_log(
    text: str,
    *,
    max_chars: int,
    max_lines: int,
    redactor: Redactor | None = None,
) -> tuple[str, bool]:
    """Alias for :func:`redact_and_cap` used by the GitHub provider."""
    return redact_and_cap(text, max_chars=max_chars, max_lines=max_lines, redactor=redactor)


def extract_commands(text: str) -> list[str]:
    """Extract shell commands from GitHub step groups.

    Only commands the workflow actually ran are returned.  Action references
    (``actions/checkout@v4``) are skipped, and output is de-duplicated and
    bounded so a noisy log cannot grow the repair brief.
    """
    commands: list[str] = []
    for raw in normalize_text(text).splitlines():
        line = raw.strip()
        match = (
            _GROUP_RUN_RE.match(line) or _PLAIN_RUN_RE.match(line) or _SHELL_PROMPT_RE.match(line)
        )
        if match is None:
            continue
        command = " ".join(match.group(1).split())
        if not command or command in {"set -e", "set -x"}:
            continue
        if _ACTION_REF_RE.match(command):
            continue
        if command not in commands:
            commands.append(command[:500])
        if len(commands) >= 20:
            break
    return commands


def extract_exit_codes(text: str) -> list[int]:
    """Return unique exit codes mentioned by a job log."""
    codes: list[int] = []
    for match in _EXIT_CODE_RE.finditer(normalize_text(text)):
        code = int(match.group(1))
        if code not in codes:
            codes.append(code)
        if len(codes) >= 10:
            break
    return codes


def extract_error_excerpt(text: str, *, max_chars: int = 4_000) -> str:
    """Select the most useful failure lines from a log.

    Matching lines are returned with a small amount of following context.  If
    nothing matches, the tail of the log is used so the repair brief still has
    evidence.
    """
    lines = normalize_text(text).splitlines()
    if not lines:
        return ""

    indexes: list[int] = []
    for index, line in enumerate(lines):
        stripped = line.strip()
        if not stripped or _GROUP_MARKER_RE.match(stripped):
            continue
        if _ERROR_LINE_RE.search(stripped):
            indexes.append(index)

    selected: list[str] = []
    seen: set[int] = set()
    for index in indexes[:40]:
        for offset in range(0, 4):
            target = index + offset
            if target >= len(lines) or target in seen:
                continue
            candidate = lines[target].rstrip()
            if offset and not candidate.strip():
                break
            seen.add(target)
            selected.append(candidate)

    if not selected:
        tail = [line.rstrip() for line in lines if line.strip()][-20:]
        selected = tail

    excerpt = "\n".join(selected)
    excerpt, _ = truncate_text(excerpt, max_chars=max_chars, max_lines=120)
    return excerpt


def error_signature(text: str, *, max_chars: int = 2_000) -> str:
    """Reduce an excerpt to a stable signature for dedupe fingerprints."""
    normalized: list[str] = []
    for raw in normalize_text(text).splitlines():
        line = _TIMESTAMP_PREFIX_RE.sub("", raw).strip()
        if not line:
            continue
        line = _RUNNER_PATH_RE.sub("", line)
        line = _TEMP_PATH_RE.sub("<tmp>", line)
        line = _UUID_RE.sub("<uuid>", line)
        line = _HEX_RE.sub("<hex>", line)
        line = _LONG_NUMBER_RE.sub("<num>", line)
        line = _LOCATION_SUFFIX_RE.sub("", line)
        line = " ".join(line.split())
        if line:
            normalized.append(line)
        if len(normalized) >= 25:
            break
    signature = "\n".join(normalized)
    return signature[:max_chars]


def classify_failure(text: str) -> CIFailureClass:
    """Classify the dominant failure type from normalized error evidence."""
    for failure_class, pattern in _CLASS_PATTERNS:
        if pattern.search(text):
            return failure_class
    return CIFailureClass.UNKNOWN


def fingerprint_failure(
    *,
    repository: str,
    head_sha: str,
    workflow_name: str,
    failed_jobs: Sequence[str],
    error_excerpt: str,
    failure_class: CIFailureClass | None = None,
) -> str:
    """Return a stable digest for one distinct failure on one commit.

    The fingerprint includes the commit, so a repeated run of the same failing
    workflow is deduplicated while a new commit still gets a fresh attempt.
    """
    resolved_class = failure_class or classify_failure(error_excerpt)
    payload = {
        "repository": repository.lower(),
        "head_sha": head_sha.lower(),
        "workflow_name": workflow_name,
        "failed_jobs": sorted({job.strip() for job in failed_jobs if job.strip()}),
        "failure_class": resolved_class.value,
        "error_signature": error_signature(error_excerpt),
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def compact_text(values: Iterable[str], *, max_chars: int) -> str:
    """Join non-empty values into a bounded, de-duplicated block."""
    seen: set[str] = set()
    items: list[str] = []
    for value in values:
        item = " ".join(value.split())
        if item and item not in seen:
            seen.add(item)
            items.append(item)
    text = "\n".join(items)
    return text[:max_chars]


def parse_github_time(value: str | None) -> datetime | None:
    """Parse a GitHub API timestamp, returning ``None`` on unknown formats."""
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


__all__ = [
    "FAILURE_CONCLUSIONS",
    "classify_failure",
    "compact_text",
    "error_signature",
    "extract_commands",
    "extract_error_excerpt",
    "extract_exit_codes",
    "fingerprint_failure",
    "is_failure_conclusion",
    "normalize_log",
    "normalize_text",
    "parse_github_time",
    "redact_and_cap",
    "strip_ansi",
    "truncate_text",
]
