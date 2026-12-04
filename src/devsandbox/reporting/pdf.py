"""Minimal dependency-free PDF renderer for project reports (plan 38).

The renderer deliberately uses only the Python standard library.  It converts
the deterministic Markdown report into wrapped text lines, lays them out with
the built-in Helvetica/Courier fonts, and writes a valid PDF 1.4 document.
There are no timestamps or random identifiers, so identical reports produce
byte-identical PDFs.
"""

from __future__ import annotations

import re
import textwrap
from dataclasses import dataclass

from .models import ProjectReport
from .render import render_markdown

_PAGE_WIDTH = 612
_PAGE_HEIGHT = 792
_MARGIN_X = 48
_MARGIN_TOP = 744
_MARGIN_BOTTOM = 48
_BODY_WIDTH = 104
_CODE_WIDTH = 112

_INLINE_LINK = re.compile(r"\[([^\]]+)\]\(([^)]+)\)")
_TABLE_RULE = re.compile(r"^\|(?:\s*:?-{3,}:?\s*\|)+$")


@dataclass(frozen=True)
class _Line:
    font: str
    size: float
    text: str


def _plain(text: str) -> str:
    """Strip the small Markdown subset used by the report renderer."""
    text = _INLINE_LINK.sub(lambda match: f"{match.group(1)} ({match.group(2)})", text)
    text = text.replace("**", "").replace("__", "").replace("`", "")
    text = text.replace("\\|", "|")
    return text


def _wrap(text: str, width: int) -> list[str]:
    if not text:
        return [""]
    wrapped = textwrap.wrap(
        text,
        width=width,
        break_long_words=True,
        break_on_hyphens=False,
        replace_whitespace=False,
        drop_whitespace=True,
    )
    return wrapped or [""]


def _lines(markdown: str) -> list[_Line]:
    lines: list[_Line] = []
    in_code = False
    for raw in markdown.splitlines():
        line = raw.rstrip()
        if line.startswith("```"):
            in_code = not in_code
            continue
        if in_code:
            lines.extend(_Line("F2", 8.0, part) for part in _wrap(line, _CODE_WIDTH))
            continue
        if not line.strip():
            lines.append(_Line("F1", 9.0, ""))
            continue
        if _TABLE_RULE.match(line.strip()):
            continue
        if line.startswith("### "):
            lines.append(_Line("F3", 11.0, _plain(line[4:])))
        elif line.startswith("## "):
            lines.append(_Line("F3", 13.0, _plain(line[3:])))
        elif line.startswith("# "):
            lines.append(_Line("F3", 17.0, _plain(line[2:])))
        elif line.lstrip().startswith("|"):
            lines.extend(_Line("F2", 8.0, part) for part in _wrap(_plain(line), _CODE_WIDTH))
        else:
            lines.extend(_Line("F1", 9.0, part) for part in _wrap(_plain(line), _BODY_WIDTH))
    return lines


def _paginate(lines: list[_Line]) -> list[list[_Line]]:
    pages: list[list[_Line]] = []
    page: list[_Line] = []
    y = float(_MARGIN_TOP)
    for line in lines:
        leading = line.size + 3.0
        if y - leading < _MARGIN_BOTTOM and page:
            pages.append(page)
            page = []
            y = float(_MARGIN_TOP)
        page.append(line)
        y -= leading
    if page:
        pages.append(page)
    return pages


def _escape_pdf(text: str) -> bytes:
    safe = text.encode("latin-1", errors="replace").decode("latin-1")
    safe = safe.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    return safe.encode("latin-1")


def _content_stream(lines: list[_Line]) -> bytes:
    parts: list[bytes] = [b"BT\n", b"1 0 0 1 48 744 Tm\n"]
    for line in lines:
        leading = line.size + 3.0
        parts.append(f"/{line.font} {line.size:.1f} Tf\n".encode("ascii"))
        if line.text:
            parts.append(b"(" + _escape_pdf(line.text) + b") Tj\n")
        parts.append(f"0 -{leading:.1f} Td\n".encode("ascii"))
    parts.append(b"ET\n")
    return b"".join(parts)


def _build_pdf(pages: list[list[_Line]]) -> bytes:
    # Object 1: catalog, 2: pages, 3-5: fonts, then page/content pairs.
    objects: list[bytes] = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Courier /Encoding /WinAnsiEncoding >>",
    ]
    kids: list[str] = []
    for index, page in enumerate(pages):
        page_number = 6 + index * 2
        content_number = page_number + 1
        kids.append(f"{page_number} 0 R")
        stream = _content_stream(page)
        objects.append(
            (
                f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {_PAGE_WIDTH} {_PAGE_HEIGHT}] "
                f"/Resources << /Font << /F1 3 0 R /F2 4 0 R /F3 5 0 R >> >> "
                f"/Contents {content_number} 0 R >>"
            ).encode("ascii")
        )
        objects.append(
            f"<< /Length {len(stream)} >>\nstream\n".encode("ascii") + stream + b"endstream"
        )
    objects[1] = (f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(pages)} >>").encode(
        "ascii"
    )

    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = [0]
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode("ascii") + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode("ascii")
    out += b"0000000000 65535 f \n"
    for offset in offsets[1:]:
        out += f"{offset:010d} 00000 n \n".encode("ascii")
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n"
    ).encode("ascii")
    return bytes(out)


def render_pdf(report: ProjectReport) -> bytes:
    """Render a deterministic PDF from the report's Markdown representation."""
    return _build_pdf(_paginate(_lines(render_markdown(report))))


__all__ = ["render_pdf"]
