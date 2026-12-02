"""Unit tests for the streaming helpers used by the API (plan 10)."""

from __future__ import annotations

import json
from pathlib import Path

from devsandbox.api.routes.tasks import (
    _complete_lines,
    _read_log_increment,
)
from devsandbox.api.streaming import sse_frame


def test_sse_frame_emits_id_event_and_sorted_json() -> None:
    frame = sse_frame({"b": 2, "a": 1}, event="demo", event_id="7")
    assert frame.startswith("id: 7\nevent: demo\n")
    assert frame.endswith("\n\n")
    payload = frame.split("data: ", 1)[1].strip()
    assert payload == '{"a": 1, "b": 2}'


def test_complete_lines_keeps_unterminated_remainder() -> None:
    lines, remainder = _complete_lines(b"one\ntwo\npart")
    assert lines == [b"one", b"two"]
    assert remainder == b"part"
    assert _complete_lines(b"still partial") == ([], b"still partial")


def test_read_log_increment_reads_bounded_slices_and_detects_shrink(tmp_path: Path) -> None:
    path = tmp_path / "stdout.log"
    path.write_bytes(b"0123456789")

    data, offset, reset, exists = _read_log_increment(path, 0, 4)
    assert (data, offset, reset, exists) == (b"0123", 4, False, True)

    data, offset, reset, exists = _read_log_increment(path, offset, 100)
    assert (data, offset, reset, exists) == (b"456789", 10, False, True)

    path.write_bytes(b"new")
    data, offset, reset, exists = _read_log_increment(path, 10, 100)
    assert (data, offset, reset, exists) == (b"new", 3, True, True)


def test_read_log_increment_reports_missing_file(tmp_path: Path) -> None:
    data, offset, reset, exists = _read_log_increment(tmp_path / "missing.log", 5, 100)
    assert (data, offset, reset, exists) == (b"", 5, False, False)


def test_log_frame_content_is_json_serialisable() -> None:
    frame = sse_frame(
        {"content": "hello\n", "lines": 1, "offset": 6},
        event="log",
        event_id="6",
    )
    data = json.loads(frame.split("data: ", 1)[1])
    assert data["content"] == "hello\n"
    assert data["offset"] == 6
