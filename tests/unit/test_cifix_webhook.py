"""Unit tests for GitHub workflow_run webhook parsing and intake policy."""

from __future__ import annotations

import hashlib
import hmac

import pytest

from devsandbox.cifix.webhook import (
    WebhookPayloadError,
    intake_decision,
    parse_workflow_run,
    verify_signature,
    webhook_action,
)
from devsandbox.config.settings import CIFixSettings

SHA = "a" * 40


def _payload(**run_overrides: object) -> dict[str, object]:
    run: dict[str, object] = {
        "id": 12345,
        "run_attempt": 1,
        "name": "CI",
        "path": ".github/workflows/ci.yml",
        "event": "push",
        "status": "completed",
        "conclusion": "failure",
        "head_branch": "main",
        "head_sha": SHA,
        "html_url": "https://github.com/acme/widgets/actions/runs/12345",
        "head_repository": {"full_name": "acme/widgets"},
        "pull_requests": [],
    }
    run.update(run_overrides)
    return {
        "action": "completed",
        "workflow_run": run,
        "repository": {
            "full_name": "acme/widgets",
            "default_branch": "main",
            "clone_url": "https://github.com/acme/widgets.git",
        },
    }


def _settings(**overrides: object) -> CIFixSettings:
    values: dict[str, object] = {
        "enabled": True,
        "allowed_repositories": ["acme/widgets"],
        "token_ref": "github_token",
        "webhook_secret_ref": "github_webhook",
    }
    values.update(overrides)
    return CIFixSettings(**values)  # type: ignore[arg-type]


def test_verify_signature_accepts_valid_and_rejects_other_bodies() -> None:
    body = b'{"hello": "world"}'
    secret = "webhook-secret"
    signature = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()

    assert verify_signature(secret, body, signature) is True
    assert verify_signature(secret, body + b"x", signature) is False
    assert verify_signature(secret, body, signature.replace("sha256=", "sha1=")) is False
    assert verify_signature(secret, body, None) is False
    assert verify_signature("", body, signature) is False


def test_parse_workflow_run_extracts_delivery_and_run_metadata() -> None:
    failure = parse_workflow_run(_payload(), delivery_id="delivery-1")

    assert failure.provider == "github"
    assert failure.repository == "acme/widgets"
    assert failure.head_repository == "acme/widgets"
    assert failure.repo_url == "https://github.com/acme/widgets.git"
    assert failure.run_id == 12345
    assert failure.run_attempt == 1
    assert failure.workflow_name == "CI"
    assert failure.workflow_path == ".github/workflows/ci.yml"
    assert failure.event == "push"
    assert failure.conclusion == "failure"
    assert failure.head_branch == "main"
    assert failure.head_sha == SHA
    assert failure.base_branch == "main"
    assert failure.default_branch == "main"
    assert failure.pr_number is None
    assert failure.delivery_id == "delivery-1"


def test_parse_workflow_run_uses_pull_request_base_branch() -> None:
    payload = _payload(
        event="pull_request",
        head_branch="feature/repair",
        pull_requests=[
            {"number": 17, "base": {"ref": "release/1.x"}},
        ],
    )

    failure = parse_workflow_run(payload)

    assert failure.pr_number == 17
    assert failure.base_branch == "release/1.x"


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"workflow_run": {}, "repository": {}},
        _payload(head_sha="abc"),
        _payload(head_sha="Z" * 40),
        {"action": "completed", "workflow_run": {}, "repository": {"full_name": "bad"}},
    ],
)
def test_parse_workflow_run_rejects_malformed_payloads(payload: dict[str, object]) -> None:
    with pytest.raises(WebhookPayloadError):
        parse_workflow_run(payload)


def test_webhook_action() -> None:
    assert webhook_action({"action": "completed "}) == "completed"
    assert webhook_action({"action": 1}) == ""
    assert webhook_action({}) == ""


def test_intake_accepts_allowed_default_branch_failure() -> None:
    failure = parse_workflow_run(_payload())
    decision = intake_decision(failure, _settings())

    assert decision.action == "repair"
    assert decision.reason is None


def test_intake_honours_dry_run_and_supervised_mode() -> None:
    failure = parse_workflow_run(_payload())

    assert intake_decision(failure, _settings(dry_run=True)).action == "dry_run"
    assert intake_decision(failure, _settings(mode="supervised")).action == "supervised"


@pytest.mark.parametrize(
    ("settings", "failure_overrides", "reason"),
    [
        ({"enabled": False}, {}, "intake_disabled"),
        ({"allowed_repositories": ["other/repo"]}, {}, "repository_not_allowed"),
        (
            {},
            {"head_repository": {"full_name": "someone/widgets"}},
            "fork_run",
        ),
        ({}, {"head_branch": "feature/x"}, "non_default_branch"),
        ({}, {"head_branch": "devsandbox/one/staging"}, "repair_branch"),
        ({"ignore_workflows": ["CI"]}, {}, "workflow_ignored"),
        ({"allowed_workflows": ["Deploy"]}, {}, "workflow_not_allowed"),
        ({}, {"event": "schedule"}, "event_not_supported:schedule"),
        ({}, {"conclusion": "success"}, "conclusion_not_failure:success"),
    ],
)
def test_intake_ignores_out_of_scope_events(
    settings: dict[str, object],
    failure_overrides: dict[str, object],
    reason: str,
) -> None:
    failure = parse_workflow_run(_payload(**failure_overrides))
    decision = intake_decision(failure, _settings(**settings))

    assert decision.action == "ignore"
    assert decision.reason == reason


def test_intake_matches_repository_and_workflow_case_insensitively() -> None:
    failure = parse_workflow_run(_payload(name="ci"))
    decision = intake_decision(
        failure,
        _settings(
            allowed_repositories=["ACME/widgets"],
            allowed_workflows=["CI"],
        ),
    )

    assert decision.action == "repair"
