"""The dependency-free web UI: asset integrity and static serving (no browser)."""

from __future__ import annotations

import re
import shutil
import subprocess

import httpx
import pytest

from devsandbox.api.app import create_app
from devsandbox.web import CONTENT_SECURITY_POLICY, STATIC_DIR

_ASSETS = (
    "index.html",
    "styles.css",
    "favicon.svg",
    "js/app.mjs",
    "js/lib.mjs",
    "js/views/projects.mjs",
    "js/views/project.mjs",
    "js/views/plans.mjs",
    "js/views/events.mjs",
    "js/views/report.mjs",
    "js/views/system.mjs",
    "js/components/task-drawer.mjs",
)


@pytest.mark.unit
def test_ui_assets_are_present_and_self_contained() -> None:
    for asset in _ASSETS:
        assert (STATIC_DIR / asset).is_file(), asset

    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    assert 'script type="module" src="js/app.mjs"' in html
    assert 'href="styles.css"' in html
    # Strict CSP: nothing inline and no third-party origins.
    assert re.search(r"<script(?![^>]*\bsrc=)", html) is None
    assert "<style" not in html
    assert "http://" not in html
    assert "https://" not in html


@pytest.mark.unit
@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_ui_modules_parse() -> None:
    modules = sorted((STATIC_DIR / "js").rglob("*.mjs"))
    assert modules
    for module in modules:
        completed = subprocess.run(
            ["node", "--check", str(module)],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        assert completed.returncode == 0, f"{module.name}: {completed.stderr}"


@pytest.mark.unit
async def test_ui_is_served_without_authentication() -> None:
    transport = httpx.ASGITransport(app=create_app(None))
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        index = await client.get("/ui/")
        assert index.status_code == 200
        assert "DevSandbox" in index.text
        assert index.headers["content-security-policy"] == CONTENT_SECURITY_POLICY
        assert index.headers["x-frame-options"] == "DENY"
        assert index.headers["x-content-type-options"] == "nosniff"
        assert index.headers["referrer-policy"] == "no-referrer"

        script = await client.get("/ui/js/app.mjs")
        assert script.status_code == 200
        assert "javascript" in script.headers["content-type"]

        redirect = await client.get("/")
        assert redirect.status_code == 307
        assert redirect.headers["location"] == "/ui/"
        assert redirect.headers["x-frame-options"] == "DENY"
