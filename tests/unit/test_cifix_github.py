"""Unit tests for the GitHub Actions CI failure client."""

from __future__ import annotations

import httpx
import pytest

from devsandbox.cifix.github import GitHubActionsClient, GitHubActionsError

API = "https://api.github.com"


def _client(handler, **overrides: object) -> GitHubActionsClient:
    values: dict[str, object] = {
        "api_base": API,
        "token": "test-token",
        "timeout": 5.0,
        "transport": httpx.MockTransport(handler),
        "max_log_bytes": 1_000,
        "max_log_lines": 100,
    }
    values.update(overrides)
    return GitHubActionsClient(**values)  # type: ignore[arg-type]


async def test_fetch_run_and_list_jobs_send_auth_and_filter() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        assert request.headers["authorization"] == "Bearer test-token"
        if request.url.path.endswith("/actions/runs/42"):
            return httpx.Response(200, json={"id": 42, "name": "CI"})
        if request.url.path.endswith("/actions/runs/42/jobs"):
            assert request.url.params["filter"] == "latest"
            assert request.url.params["per_page"] == "100"
            return httpx.Response(200, json={"jobs": [{"id": 7, "name": "test"}]})
        raise AssertionError(f"unexpected request: {request.url}")

    client = _client(handler)

    assert (await client.fetch_run("acme/widgets", 42))["name"] == "CI"
    jobs = await client.list_jobs("acme/widgets", 42)
    assert jobs == [{"id": 7, "name": "test"}]
    assert len(seen) == 2


async def test_job_log_follows_one_allowlisted_redirect_without_auth() -> None:
    seen: list[httpx.Request] = []
    signed = "https://objects.githubusercontent.com/signed/log?token=abc"

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.host == "api.github.com":
            assert request.headers["authorization"] == "Bearer test-token"
            return httpx.Response(302, headers={"location": signed})
        assert request.headers.get("authorization") is None
        return httpx.Response(200, text="line one\nline two\n")

    text = await _client(handler).fetch_job_log("acme/widgets", 7)

    assert text.startswith("line one")
    assert [request.url.host for request in seen] == [
        "api.github.com",
        "objects.githubusercontent.com",
    ]


async def test_job_log_rejects_untrusted_redirect_host() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "https://evil.example/log"})

    with pytest.raises(GitHubActionsError, match="not allowed"):
        await _client(handler).fetch_job_log("acme/widgets", 7)


async def test_job_log_rejects_second_redirect() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(
                302, headers={"location": "https://objects.githubusercontent.com/one"}
            )
        return httpx.Response(
            302, headers={"location": "https://objects.githubusercontent.com/two"}
        )

    # The second redirect is refused rather than followed again.
    with pytest.raises(GitHubActionsError, match="more than once"):
        await _client(handler).fetch_job_log("acme/widgets", 7)


async def test_job_log_rejects_zip_and_caps_bytes_and_lines() -> None:
    def zip_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"PK\x03\x04" + b"x" * 100)

    with pytest.raises(GitHubActionsError, match="compressed"):
        await _client(zip_handler).fetch_job_log("acme/widgets", 7)

    def text_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"x" * 500)

    text = await _client(text_handler, max_log_bytes=20).fetch_job_log("acme/widgets", 7)
    assert text == "x" * 20

    def lines_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="\n".join(str(index) for index in range(20)))

    text = await _client(lines_handler, max_log_lines=5).fetch_job_log("acme/widgets", 7)
    assert "lines omitted" in text
    assert text.startswith("0")
    assert text.endswith("19")


async def test_error_detail_is_redacted_and_bounded() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="token=super-secret " + "boom " * 200)

    with pytest.raises(GitHubActionsError) as excinfo:
        await _client(handler).fetch_run("acme/widgets", 42)

    assert "super-secret" not in str(excinfo.value)
    assert len(str(excinfo.value)) < 600


async def test_manual_scan_queries_repository_and_branch() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/repos/acme/widgets":
            return httpx.Response(200, json={"full_name": "acme/widgets", "default_branch": "main"})
        if request.url.path.endswith("/actions/runs"):
            assert request.url.params["branch"] == "main"
            assert request.url.params["per_page"] == "10"
            return httpx.Response(200, json={"workflow_runs": [{"id": 3}]})
        raise AssertionError(f"unexpected request: {request.url}")

    client = _client(handler)

    repository = await client.fetch_repository("acme/widgets")
    runs = await client.list_runs_for_branch("acme/widgets", "main", per_page=10)

    assert repository["default_branch"] == "main"
    assert runs == [{"id": 3}]
    assert len(seen) == 2


async def test_verification_queries_use_exact_sha() -> None:
    seen: list[httpx.Request] = []
    sha = "a" * 40

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path.endswith("/actions/runs"):
            assert request.url.params["head_sha"] == sha
            return httpx.Response(200, json={"workflow_runs": [{"id": 1}]})
        if request.url.path.endswith(f"/commits/{sha}/check-runs"):
            return httpx.Response(200, json={"check_runs": [{"name": "CI"}]})
        raise AssertionError(f"unexpected request: {request.url}")

    client = _client(handler)

    assert await client.list_runs_for_sha("acme/widgets", sha) == [{"id": 1}]
    assert await client.list_check_runs("acme/widgets", sha) == [{"name": "CI"}]
    assert len(seen) == 2


async def test_invalid_repository_is_rejected_before_request() -> None:
    def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover
        raise AssertionError("should not be called")

    with pytest.raises(GitHubActionsError, match="invalid repository"):
        await _client(handler).fetch_run("not-a-repo", 1)
