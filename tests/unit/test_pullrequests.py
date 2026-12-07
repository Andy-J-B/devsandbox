"""Unit tests for policy-gated GitHub/GitLab pull request creation."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from devsandbox.common.redaction import get_redactor, reset_redactor
from devsandbox.config.settings import (
    DevSandboxSettings,
    PullRequestSettings,
    SecurityConfig,
)
from devsandbox.pullrequests.interfaces import PullRequestSpec
from devsandbox.pullrequests.remote import (
    default_api_base,
    detect_provider,
    parse_remote_url,
)
from devsandbox.pullrequests.service import PullRequestService

TOKEN = "ghp_thisIsASecretTokenValue1234567890"


class _Resolver:
    def __init__(self, value: str = TOKEN) -> None:
        self.value = value
        self.refs: list[str] = []

    def resolve(self, secret_ref: str) -> SecretStr:
        self.refs.append(secret_ref)
        get_redactor().register_secret(self.value)
        return SecretStr(self.value)


def _settings(*, enabled: bool = True, **overrides: Any) -> DevSandboxSettings:
    values: dict[str, Any] = {
        "enabled": enabled,
        "provider": "auto",
        "token_ref": "github_token",
        "base_branch": None,
        "draft": False,
        "title_template": "DevSandbox: {project_name}",
        "timeout_seconds": 5.0,
    }
    values.update(overrides)
    return DevSandboxSettings(
        security=SecurityConfig(allow_push=True),
        pull_requests=PullRequestSettings(**values),
    )


def _spec(**overrides: Any) -> PullRequestSpec:
    values: dict[str, Any] = {
        "project_id": "proj-1",
        "project_name": "Demo",
        "repo_url": "https://github.com/acme/demo.git",
        "head_branch": "devsandbox/proj-1/staging",
        "base_branch": "main",
        "title": "placeholder",
        "staging_commit": "abc123",
    }
    values.update(overrides)
    return PullRequestSpec(**values)


def _transport(
    handler: Any,
) -> httpx.MockTransport:
    return httpx.MockTransport(handler)


@pytest.fixture(autouse=True)
def _reset_redactor() -> Any:
    reset_redactor()
    yield
    reset_redactor()


def test_parse_remote_url_forms() -> None:
    cases = {
        "https://github.com/acme/demo.git": ("github.com", "acme/demo"),
        "git@github.com:acme/demo.git": ("github.com", "acme/demo"),
        "ssh://git@gitlab.com/group/sub/repo.git": ("gitlab.com", "group/sub/repo"),
        "git://example.com/x/y": ("example.com", "x/y"),
    }
    for url, (host, path) in cases.items():
        parsed = parse_remote_url(url)
        assert parsed is not None
        assert (parsed.host, parsed.path) == (host, path)

    for url in (
        "",
        "not a url",
        "/local/path",
        "https://github.com/../evil/repo",
        "file:///tmp/repo",
        "https://user:pass@github.com/a/b",
    ):
        assert parse_remote_url(url) is None


def test_provider_detection_and_default_api_base() -> None:
    assert detect_provider("auto", "github.com") == "github"
    assert detect_provider("auto", "gitlab.com") == "gitlab"
    assert detect_provider("auto", "gitlab.example.com") is None
    assert detect_provider("github", "anything.example") == "github"
    remote = parse_remote_url("https://github.com/acme/demo")
    assert remote is not None
    assert default_api_base("github", remote) == "https://api.github.com"
    gitlab = parse_remote_url("https://gitlab.example:8443/group/repo")
    assert gitlab is not None
    assert default_api_base("gitlab", gitlab) is None


@pytest.mark.asyncio
async def test_disabled_policy_skips_without_calling_provider() -> None:
    called = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(500)

    service = PullRequestService(
        _settings(enabled=False), secret_resolver=_Resolver(), transport=_transport(handler)
    )
    result = await service.ensure_pull_request(_spec())
    assert result.status == "skipped"
    assert called is False


@pytest.mark.asyncio
async def test_push_gate_is_enforced_at_runtime() -> None:
    settings = _settings().model_copy(update={"security": SecurityConfig(allow_push=False)})
    service = PullRequestService(settings, secret_resolver=_Resolver())
    result = await service.ensure_pull_request(_spec())
    assert result.status == "skipped"
    assert "allow_push" in result.detail


@pytest.mark.asyncio
async def test_unknown_remote_host_skips_auto_detection() -> None:
    service = PullRequestService(_settings(), secret_resolver=_Resolver())
    result = await service.ensure_pull_request(
        _spec(repo_url="https://git.example.com/acme/demo.git")
    )
    assert result.status == "skipped"
    assert "cannot detect" in result.detail


@pytest.mark.asyncio
async def test_configured_provider_host_mismatch_skips() -> None:
    service = PullRequestService(_settings(provider="github"), secret_resolver=_Resolver())
    result = await service.ensure_pull_request(_spec(repo_url="https://gitlab.com/acme/demo.git"))
    assert result.status == "skipped"
    assert "does not match" in result.detail


@pytest.mark.asyncio
async def test_self_hosted_remote_requires_explicit_api_base() -> None:
    # A spec can point repo.url anywhere; an explicit provider alone must not
    # derive an API host (and therefore send the token) from that host.
    service = PullRequestService(_settings(provider="github"), secret_resolver=_Resolver())
    result = await service.ensure_pull_request(
        _spec(repo_url="https://github.example.attacker/acme/demo.git")
    )
    assert result.status == "skipped"
    assert "api_base is required" in result.detail

    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.method == "GET":
            return httpx.Response(200, json=[])
        return httpx.Response(201, json={"number": 1, "html_url": "u"})

    configured = PullRequestService(
        _settings(provider="github", api_base="https://ghe.example/api/v3"),
        secret_resolver=_Resolver(),
        transport=_transport(handler),
    )
    result = await configured.ensure_pull_request(
        _spec(repo_url="https://github.example.attacker/acme/demo.git")
    )
    assert result.status == "created"
    assert str(requests[0].url).startswith("https://ghe.example/api/v3/")


@pytest.mark.asyncio
async def test_github_creates_pull_request_with_rendered_title() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.method == "GET":
            assert request.url.params["head"] == "acme:devsandbox/proj-1/staging"
            assert request.url.params["state"] == "open"
            return httpx.Response(200, json=[])
        body = json.loads(request.content)
        assert body["title"] == "Demo from DevSandbox"
        assert body["head"] == "devsandbox/proj-1/staging"
        assert body["base"] == "main"
        assert "abc123" in body["body"]
        assert request.headers["authorization"] == f"Bearer {TOKEN}"
        return httpx.Response(
            201, json={"number": 7, "html_url": "https://github.com/acme/demo/pull/7"}
        )

    service = PullRequestService(
        _settings(title_template="{project_name} from DevSandbox"),
        secret_resolver=_Resolver(),
        transport=_transport(handler),
    )
    result = await service.ensure_pull_request(_spec())
    assert result.status == "created"
    assert result.number == 7
    assert result.provider == "github"
    assert len([r for r in requests if r.method == "POST"]) == 1


@pytest.mark.asyncio
async def test_github_returns_existing_open_pull_request() -> None:
    posts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal posts
        if request.method == "GET":
            return httpx.Response(
                200,
                json=[
                    {
                        "number": 99,
                        "html_url": "https://github.com/acme/fork/pull/99",
                        "head": {
                            "ref": "devsandbox/proj-1/staging",
                            "repo": {"full_name": "acme/fork"},
                        },
                    },
                    {
                        "number": 3,
                        "html_url": "https://github.com/acme/demo/pull/3",
                        "head": {
                            "ref": "devsandbox/proj-1/staging",
                            "repo": {"full_name": "acme/demo"},
                        },
                    },
                ],
            )
        posts += 1
        return httpx.Response(500)

    service = PullRequestService(
        _settings(), secret_resolver=_Resolver(), transport=_transport(handler)
    )
    result = await service.ensure_pull_request(_spec())
    assert result.status == "existing"
    assert result.number == 3
    assert posts == 0


@pytest.mark.asyncio
async def test_github_rechecks_after_422() -> None:
    calls = {"get": 0, "post": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            calls["get"] += 1
            if calls["get"] == 1:
                return httpx.Response(200, json=[])
            return httpx.Response(
                200,
                json=[
                    {
                        "number": 9,
                        "html_url": "https://github.com/acme/demo/pull/9",
                        "head": {"ref": "devsandbox/proj-1/staging"},
                    }
                ],
            )
        calls["post"] += 1
        return httpx.Response(422, json={"message": "A pull request already exists"})

    service = PullRequestService(
        _settings(), secret_resolver=_Resolver(), transport=_transport(handler)
    )
    result = await service.ensure_pull_request(_spec())
    assert result.status == "existing"
    assert result.number == 9


@pytest.mark.asyncio
async def test_github_draft_payload() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json=[])
        body = json.loads(request.content)
        assert body["draft"] is True
        return httpx.Response(201, json={"number": 1, "html_url": "u"})

    service = PullRequestService(
        _settings(draft=True), secret_resolver=_Resolver(), transport=_transport(handler)
    )
    result = await service.ensure_pull_request(_spec())
    assert result.status == "created"


@pytest.mark.asyncio
async def test_github_mark_ready_clears_the_draft_flag() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        assert request.method == "PATCH"
        assert request.url.path == "/repos/acme/demo/pulls/7"
        assert json.loads(request.content) == {"draft": False}
        return httpx.Response(
            200,
            json={"number": 7, "html_url": "https://github.com/acme/demo/pull/7"},
        )

    service = PullRequestService(
        _settings(draft=True), secret_resolver=_Resolver(), transport=_transport(handler)
    )
    result = await service.mark_ready(_spec(), 7)

    assert result.status == "ready"
    assert result.number == 7
    assert len(seen) == 1


@pytest.mark.asyncio
async def test_gitlab_mark_ready_removes_the_draft_prefix() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "PUT"
        assert "/projects/acme%2Fdemo/merge_requests/4" in str(request.url)
        body = json.loads(request.content)
        assert body["title"] == "DevSandbox: Demo"
        assert request.headers["private-token"] == TOKEN
        return httpx.Response(
            200,
            json={
                "iid": 4,
                "web_url": "https://gitlab.com/acme/demo/-/merge_requests/4",
            },
        )

    service = PullRequestService(
        _settings(draft=True),
        secret_resolver=_Resolver(),
        transport=_transport(handler),
    )
    result = await service.mark_ready(_spec(repo_url="https://gitlab.com/acme/demo.git"), 4)

    assert result.status == "ready"
    assert result.provider == "gitlab"


@pytest.mark.asyncio
async def test_mark_ready_respects_disabled_policy() -> None:
    called = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(200)

    service = PullRequestService(
        _settings(enabled=False), secret_resolver=_Resolver(), transport=_transport(handler)
    )
    result = await service.mark_ready(_spec(), 7)

    assert result.status == "skipped"
    assert called is False


@pytest.mark.asyncio
async def test_mark_ready_errors_are_redacted() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(502, json={"message": f"bad gateway for {TOKEN}"})

    service = PullRequestService(
        _settings(), secret_resolver=_Resolver(), transport=_transport(handler)
    )
    result = await service.mark_ready(_spec(), 7)

    assert result.status == "error"
    assert TOKEN not in result.detail
    assert "[REDACTED]" in result.detail


@pytest.mark.asyncio
async def test_github_comment_posts_a_redacted_body() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path == "/repos/acme/demo/issues/7/comments"
        body = json.loads(request.content)
        assert body["body"].startswith("Remote CI passed for abc123")
        assert TOKEN not in body["body"]
        assert "[REDACTED]" in body["body"]
        return httpx.Response(201, json={"html_url": "https://github.com/acme/demo/pull/7#c1"})

    service = PullRequestService(
        _settings(), secret_resolver=_Resolver(), transport=_transport(handler)
    )
    result = await service.comment(_spec(), 7, f"Remote CI passed for abc123 {TOKEN}")

    assert result.status == "commented"
    assert TOKEN not in result.detail


@pytest.mark.asyncio
async def test_gitlab_comment_posts_a_note() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert "/projects/acme%2Fdemo/merge_requests/4/notes" in str(request.url)
        assert json.loads(request.content)["body"] == "Remote CI passed"
        return httpx.Response(201, json={"id": 1})

    service = PullRequestService(
        _settings(),
        secret_resolver=_Resolver(),
        transport=_transport(handler),
    )
    result = await service.comment(
        _spec(repo_url="https://gitlab.com/acme/demo.git"), 4, "Remote CI passed"
    )

    assert result.status == "commented"


@pytest.mark.asyncio
async def test_gitlab_creates_merge_request_for_nested_group() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert "/projects/group%2Fsub%2Frepo/merge_requests" in str(request.url)
        if request.method == "GET":
            assert request.url.params["source_branch"] == "devsandbox/proj-1/staging"
            assert request.url.params["state"] == "opened"
            return httpx.Response(200, json=[])
        assert request.headers["private-token"] == TOKEN
        body = json.loads(request.content)
        assert body["source_branch"] == "devsandbox/proj-1/staging"
        assert body["target_branch"] == "main"
        assert body["title"] == "Draft: DevSandbox: Demo"
        return httpx.Response(
            201, json={"iid": 4, "web_url": "https://gitlab.com/group/sub/repo/-/merge_requests/4"}
        )

    service = PullRequestService(
        _settings(draft=True),
        secret_resolver=_Resolver(),
        transport=_transport(handler),
    )
    result = await service.ensure_pull_request(
        _spec(repo_url="https://gitlab.com/group/sub/repo.git")
    )
    assert result.status == "created"
    assert result.provider == "gitlab"
    assert result.number == 4


@pytest.mark.asyncio
async def test_gitlab_returns_existing_open_merge_request() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        return httpx.Response(
            200,
            json=[
                {
                    "iid": 2,
                    "web_url": "https://gitlab.com/acme/demo/-/merge_requests/2",
                    "source_branch": "devsandbox/proj-1/staging",
                }
            ],
        )

    service = PullRequestService(
        _settings(), secret_resolver=_Resolver(), transport=_transport(handler)
    )
    result = await service.ensure_pull_request(_spec(repo_url="https://gitlab.com/acme/demo.git"))
    assert result.status == "existing"
    assert result.number == 2


@pytest.mark.asyncio
async def test_published_title_and_body_are_redacted() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json=[])
        body = json.loads(request.content)
        assert TOKEN not in body["title"]
        assert TOKEN not in body["body"]
        assert "[REDACTED]" in body["title"]
        return httpx.Response(201, json={"number": 1, "html_url": "u"})

    service = PullRequestService(
        _settings(), secret_resolver=_Resolver(), transport=_transport(handler)
    )
    result = await service.ensure_pull_request(_spec(project_name=f"Demo {TOKEN}"))
    assert result.status == "created"


@pytest.mark.asyncio
async def test_provider_error_redacts_token() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json=[])
        return httpx.Response(502, json={"message": f"bad gateway for {TOKEN}"})

    service = PullRequestService(
        _settings(), secret_resolver=_Resolver(), transport=_transport(handler)
    )
    result = await service.ensure_pull_request(_spec())
    assert result.status == "error"
    assert TOKEN not in result.detail
    assert "[REDACTED]" in result.detail


@pytest.mark.asyncio
async def test_unresolvable_token_is_a_non_fatal_error() -> None:
    class _FailingResolver:
        def resolve(self, secret_ref: str) -> SecretStr:
            raise RuntimeError(f"missing secret {secret_ref}")

    service = PullRequestService(
        _settings(),
        secret_resolver=_FailingResolver(),
        transport=_transport(lambda _: httpx.Response(500)),
    )
    result = await service.ensure_pull_request(_spec())
    assert result.status == "error"
    assert "cannot resolve" in result.detail
