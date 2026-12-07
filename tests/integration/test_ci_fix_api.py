"""API tests for the signed CI webhook and failure endpoints (plan 13)."""

from __future__ import annotations

import hashlib
import hmac
import json
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import async_sessionmaker
from tests.api_helpers import TOKEN, make_app, make_container, make_settings

from devsandbox.cifix.models import CIFailureStatus
from devsandbox.cifix.service import CIFixService
from devsandbox.config.policy import SecurityPolicy
from devsandbox.config.settings import CIFixSettings
from devsandbox.db.repositories import CiFailureRepo

HEADERS = {"Authorization": f"Bearer {TOKEN}"}
WEBHOOK_SECRET = "webhook-secret"
SHA = "a" * 40


class FakeProvider:
    def __init__(self) -> None:
        self.run = {
            "id": 12345,
            "run_attempt": 1,
            "name": "CI",
            "path": ".github/workflows/ci.yml",
            "event": "push",
            "conclusion": "failure",
            "head_branch": "main",
            "head_sha": SHA,
            "html_url": "https://github.com/acme/widgets/actions/runs/12345",
            "head_repository": {"full_name": "acme/widgets"},
            "created_at": datetime.now(UTC).isoformat(),
        }
        self.recent_runs: list[dict[str, Any]] = [self.run]
        self.logs = {
            7: "##[group]Run pytest -q\npytest -q\n##[error]exit code 1\n"
            "FAILED tests/test_app.py::test_health - AssertionError\n"
        }

    async def fetch_repository(self, repository: str) -> dict[str, Any]:
        return {
            "full_name": repository,
            "default_branch": "main",
            "clone_url": f"https://github.com/{repository}.git",
        }

    async def fetch_run(self, repository: str, run_id: int) -> dict[str, Any]:
        return dict(self.run, id=run_id)

    async def list_runs_for_branch(
        self, repository: str, branch: str, *, per_page: int = 30
    ) -> list[dict[str, Any]]:
        return list(self.recent_runs)

    async def list_jobs(self, repository: str, run_id: int) -> list[dict[str, Any]]:
        return [
            {
                "id": 7,
                "name": "test (3.12)",
                "conclusion": "failure",
                "steps": [{"name": "Run tests", "conclusion": "failure"}],
            }
        ]

    async def fetch_job_log(self, repository: str, job_id: int) -> str:
        return self.logs.get(job_id, "")

    async def list_runs_for_sha(self, repository: str, sha: str) -> list[dict[str, Any]]:
        return []

    async def list_check_runs(self, repository: str, sha: str) -> list[dict[str, Any]]:
        return []


def _settings(*, dry_run: bool = True):
    settings = make_settings("/tmp/devsandbox-ci-api")
    ci_fix = CIFixSettings(
        enabled=True,
        allowed_repositories=["acme/widgets"],
        token_ref="unused-token-ref",
        webhook_secret_ref="unused-webhook-ref",
        dry_run=dry_run,
    )
    return settings.model_copy(update={"ci_fix": ci_fix})


def _payload(*, run_id: int = 12345, sha: str = SHA) -> dict[str, Any]:
    return {
        "action": "completed",
        "repository": {
            "full_name": "acme/widgets",
            "default_branch": "main",
            "clone_url": "https://github.com/acme/widgets.git",
        },
        "workflow_run": {
            "id": run_id,
            "run_attempt": 1,
            "name": "CI",
            "path": ".github/workflows/ci.yml",
            "event": "push",
            "conclusion": "failure",
            "head_branch": "main",
            "head_sha": sha,
            "html_url": f"https://github.com/acme/widgets/actions/runs/{run_id}",
            "head_repository": {"full_name": "acme/widgets"},
        },
    }


def _signature(body: bytes, secret: str = WEBHOOK_SECRET) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def _webhook_headers(body: bytes, *, event: str = "workflow_run", delivery: str = "d1"):
    return {
        "Content-Type": "application/json",
        "X-GitHub-Event": event,
        "X-GitHub-Delivery": delivery,
        "X-Hub-Signature-256": _signature(body),
    }


@pytest.fixture
async def ci_api(db_engine, tmp_path):
    settings = _settings()
    maker = async_sessionmaker(bind=db_engine, expire_on_commit=False)
    provider = FakeProvider()
    base = make_container(settings=settings, session_factory=maker)
    service = CIFixService(
        maker,
        projects=base.projects,
        policy=SecurityPolicy(settings),
        settings=settings,
        provider=provider,
        data_root=tmp_path,
    )
    container = make_container(
        settings=settings,
        session_factory=maker,
        ci_fix=service,
        ci_webhook_secret=SecretStr(WEBHOOK_SECRET),
    )
    app = make_app(container)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client, container, maker, provider


async def test_webhook_is_unauthenticated_but_signature_required(ci_api) -> None:
    client, _container, maker, _ = ci_api
    body = json.dumps(_payload()).encode()

    forged = await client.post(
        "/v1/ci/github/webhook",
        content=body,
        headers={**_webhook_headers(body), "X-Hub-Signature-256": "sha256=deadbeef"},
    )
    assert forged.status_code == 401

    response = await client.post(
        "/v1/ci/github/webhook", content=body, headers=_webhook_headers(body)
    )
    assert response.status_code == 202, response.text
    payload = response.json()
    assert payload["status"] == "accepted"

    async with maker() as session:
        row = await CiFailureRepo(session).get(payload["failure_id"])
    assert row is not None
    assert row.status == CIFailureStatus.RECEIVED.value
    assert row.delivery_id == "d1"


async def test_webhook_duplicate_delivery_is_idempotent(ci_api) -> None:
    client, _, _, _ = ci_api
    body = json.dumps(_payload()).encode()
    first = await client.post("/v1/ci/github/webhook", content=body, headers=_webhook_headers(body))
    second = await client.post(
        "/v1/ci/github/webhook", content=body, headers=_webhook_headers(body)
    )

    assert first.status_code == 202
    assert second.status_code == 200
    assert second.json()["reason"] == "duplicate_delivery"
    assert second.json()["failure_id"] == first.json()["failure_id"]


async def test_webhook_ignores_other_events_and_actions(ci_api) -> None:
    client, _, _, _ = ci_api
    body = json.dumps(_payload()).encode()

    other_event = await client.post(
        "/v1/ci/github/webhook",
        content=body,
        headers=_webhook_headers(body, event="ping"),
    )
    assert other_event.status_code == 200
    assert other_event.json()["reason"].startswith("event_not_supported")

    other_action = {**_payload(), "action": "requested"}
    action_body = json.dumps(other_action).encode()
    response = await client.post(
        "/v1/ci/github/webhook",
        content=action_body,
        headers=_webhook_headers(action_body),
    )
    assert response.status_code == 200
    assert response.json()["reason"].startswith("action_not_completed")


async def test_webhook_rejects_oversized_body(ci_api, monkeypatch) -> None:
    client, container, _, _ = ci_api
    monkeypatch.setattr(container.settings.ci_fix, "max_webhook_bytes", 8, raising=False)
    response = await client.post(
        "/v1/ci/github/webhook",
        content=b"{}",
        headers={"Content-Length": "128", "X-GitHub-Event": "workflow_run"},
    )
    assert response.status_code == 413


async def test_manual_ingest_scan_list_detail_and_retry(ci_api) -> None:
    client, container, maker, _ = ci_api

    manual = await client.post(
        "/v1/ci/failures",
        json={"repository": "acme/widgets", "run_id": 12345},
        headers=HEADERS,
    )
    assert manual.status_code == 202, manual.text
    failure_id = manual.json()["results"][0]["failure_id"]

    scanned = await client.post(
        "/v1/ci/failures",
        json={"repository": "acme/widgets", "lookback_minutes": 60},
        headers=HEADERS,
    )
    assert scanned.status_code == 202
    assert scanned.json()["results"][0]["status"] == "duplicate"

    assert await container.ci_fix.process_one(failure_id) is True

    listed = await client.get("/v1/ci/failures", headers=HEADERS)
    assert listed.status_code == 200
    rows = listed.json()
    assert any(row["id"] == failure_id and row["status"] == "ready" for row in rows)

    detail = await client.get(f"/v1/ci/failures/{failure_id}", headers=HEADERS)
    assert detail.status_code == 200
    body = detail.json()
    assert body["diagnostics"]["failing_commands"] == ["pytest -q"]
    assert body["diagnostics"]["fingerprint"]

    missing = await client.get("/v1/ci/failures/missing", headers=HEADERS)
    assert missing.status_code == 404

    async with maker() as session:
        await CiFailureRepo(session).update_fields(
            failure_id, status=CIFailureStatus.FAILED.value, reason="worker error"
        )
        await session.commit()

    retried = await client.post(f"/v1/ci/failures/{failure_id}/retry", headers=HEADERS)
    assert retried.status_code == 202, retried.text
    async with maker() as session:
        row = await CiFailureRepo(session).get(failure_id)
    assert row is not None
    assert row.status == CIFailureStatus.RECEIVED.value
    assert row.reason is None


async def test_retry_rejects_a_running_failure(ci_api) -> None:
    client, _, _maker, _ = ci_api
    manual = await client.post(
        "/v1/ci/failures",
        json={"repository": "acme/widgets", "run_id": 12345},
        headers=HEADERS,
    )
    failure_id = manual.json()["results"][0]["failure_id"]

    response = await client.post(f"/v1/ci/failures/{failure_id}/retry", headers=HEADERS)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "ci_failure_not_retryable"


async def test_ci_endpoints_require_bearer_auth(ci_api) -> None:
    client, _, _, _ = ci_api

    anonymous = await client.get("/v1/ci/failures")
    assert anonymous.status_code == 401
    detail = await client.get("/v1/ci/failures/missing")
    assert detail.status_code == 401


async def test_openapi_marks_the_webhook_unauthenticated(ci_api) -> None:
    client, _, _, _ = ci_api
    schema = (await client.get("/openapi.json")).json()

    webhook = schema["paths"]["/v1/ci/github/webhook"]["post"]
    assert webhook["security"] == []
    failures = schema["paths"]["/v1/ci/failures"]["get"]
    assert failures.get("security", [{"BearerAuth": []}]) == [{"BearerAuth": []}]


async def test_disabled_intake_ignores_webhook_and_rejects_manual_ingest(db_engine) -> None:
    settings = make_settings("/tmp/devsandbox-ci-disabled")
    maker = async_sessionmaker(bind=db_engine, expire_on_commit=False)
    app = make_app(make_container(settings=settings, session_factory=maker))
    transport = httpx.ASGITransport(app=app)
    body = json.dumps(_payload()).encode()

    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        webhook = await client.post(
            "/v1/ci/github/webhook",
            content=body,
            headers={"X-GitHub-Event": "workflow_run"},
        )
        assert webhook.status_code == 200
        assert webhook.json()["reason"] == "intake_disabled"

        manual = await client.post(
            "/v1/ci/failures",
            json={"repository": "acme/widgets", "run_id": 12345},
            headers=HEADERS,
        )
        assert manual.status_code == 503
        assert manual.json()["error"]["code"] == "ci_fix_disabled"


def _verification_payload(*, sha: str, run_id: int = 777) -> dict[str, Any]:
    return {
        "action": "completed",
        "repository": {
            "full_name": "acme/widgets",
            "default_branch": "main",
            "clone_url": "https://github.com/acme/widgets.git",
        },
        "workflow_run": {
            "id": run_id,
            "run_attempt": 1,
            "name": "CI",
            "path": ".github/workflows/ci.yml",
            "event": "push",
            "conclusion": "success",
            "head_branch": "devsandbox/ci-proj/staging",
            "head_sha": sha,
            "html_url": f"https://github.com/acme/widgets/actions/runs/{run_id}",
            "head_repository": {"full_name": "acme/widgets"},
        },
    }


async def test_webhook_correlates_a_repair_branch_by_exact_sha(ci_api) -> None:
    client, _, maker, _ = ci_api
    manual = await client.post(
        "/v1/ci/failures",
        json={"repository": "acme/widgets", "run_id": 12345},
        headers=HEADERS,
    )
    failure_id = manual.json()["results"][0]["failure_id"]
    verify_sha = "c" * 40
    async with maker() as session:
        await CiFailureRepo(session).update_fields(
            failure_id,
            verification_sha=verify_sha,
            verification_status="pending",
        )
        await session.commit()

    body = json.dumps(_verification_payload(sha=verify_sha)).encode()
    response = await client.post(
        "/v1/ci/github/webhook", content=body, headers=_webhook_headers(body)
    )

    assert response.status_code == 202, response.text
    assert response.json()["failure_id"] == failure_id
    async with maker() as session:
        row = await CiFailureRepo(session).get(failure_id)
        unrelated = await CiFailureRepo(session).get_by_run(
            provider="github", repository="acme/widgets", run_id=777, run_attempt=1
        )
    assert row is not None
    assert row.verification_status == "running"
    assert row.verification_run_id == 777
    assert unrelated is None


async def test_webhook_ignores_unmatched_repair_branch_runs(ci_api) -> None:
    client, _, maker, _ = ci_api
    body = json.dumps(_verification_payload(sha="d" * 40)).encode()

    response = await client.post(
        "/v1/ci/github/webhook", content=body, headers=_webhook_headers(body)
    )

    assert response.status_code == 200
    assert response.json()["reason"] == "verification_no_match"
    async with maker() as session:
        rows = await CiFailureRepo(session).list_failures()
    assert rows == []
