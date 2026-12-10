"""Dependency-free browser UI served by the HTTP API.

The UI is a static single-page application (plain ES modules and CSS) mounted
at ``/ui``.  It is intentionally *not* a second server: every read and write
goes through the authenticated ``/v1`` API on the same origin, so there is no
CORS surface and no duplicated business logic.  Static assets contain no
project data and are safe to serve without a token; the API keeps enforcing
bearer authentication for every data call.

See ``docs/web.md`` for the operator and contributor guide.
"""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

STATIC_DIR = Path(__file__).resolve().parent / "static"

# The UI ships no inline script or style, so a strict same-origin policy is
# enough.  ``frame-ancestors``/``X-Frame-Options`` stop clickjacking and
# ``connect-src 'self'`` keeps the bearer token on this origin.
CONTENT_SECURITY_POLICY = "; ".join(
    (
        "default-src 'self'",
        "base-uri 'none'",
        "object-src 'none'",
        "frame-ancestors 'none'",
        "form-action 'self'",
        "img-src 'self' data:",
        "style-src 'self'",
        "script-src 'self'",
        "connect-src 'self'",
    )
)

UI_SECURITY_HEADERS = {
    "Content-Security-Policy": CONTENT_SECURITY_POLICY,
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Cross-Origin-Opener-Policy": "same-origin",
}


def mount_web_ui(app: FastAPI) -> None:
    """Mount the static UI under ``/ui`` (``/`` redirects here)."""
    app.mount(
        "/ui",
        StaticFiles(directory=str(STATIC_DIR), html=True),
        name="web-ui",
    )


__all__ = ["CONTENT_SECURITY_POLICY", "STATIC_DIR", "UI_SECURITY_HEADERS", "mount_web_ui"]
