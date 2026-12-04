"""Integration tests for the CI failure repository."""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy.ext.asyncio import async_sessionmaker

from devsandbox.common.time import utcnow
from devsandbox.db.models import CiFailureModel
from devsandbox.db.repositories import CiFailureRepo


def _failure(**overrides: object) -> CiFailureModel:
    values: dict[str, object] = {
        "id": "fail-1",
        "provider": "github",
        "repository": "acme/widgets",
        "repo_url": "https://github.com/acme/widgets.git",
        "run_id": 123456789,
        "run_attempt": 1,
        "workflow_name": "CI",
        "workflow_path": ".github/workflows/ci.yml",
        "event": "push",
        "conclusion": "failure",
        "head_branch": "main",
        "head_sha": "a" * 40,
        "base_branch": "main",
        "status": "received",
        "delivery_id": "delivery-1",
    }
    values.update(overrides)
    return CiFailureModel(**values)  # type: ignore[arg-type]


async def test_create_and_lookup_by_run_and_delivery(db_engine) -> None:
    maker = async_sessionmaker(bind=db_engine, expire_on_commit=False)
    async with maker() as session:
        repo = CiFailureRepo(session)
        await repo.create(_failure())
        await session.commit()

    async with maker() as session:
        repo = CiFailureRepo(session)
        assert (await repo.get("fail-1")) is not None
        by_run = await repo.get_by_run(
            provider="github",
            repository="acme/widgets",
            run_id=123456789,
            run_attempt=1,
        )
        assert by_run is not None and by_run.head_sha == "a" * 40
        by_delivery = await repo.get_by_delivery(provider="github", delivery_id="delivery-1")
        assert by_delivery is not None


async def test_claim_is_a_compare_and_swap(db_engine) -> None:
    maker = async_sessionmaker(bind=db_engine, expire_on_commit=False)
    async with maker() as session:
        await CiFailureRepo(session).create(_failure())
        await session.commit()

    async with maker() as session:
        repo = CiFailureRepo(session)
        assert await repo.claim(
            "fail-1",
            from_statuses=["received"],
            to_status="fetching",
            claimed_by="worker-a",
        )
        await session.commit()

    async with maker() as session:
        repo = CiFailureRepo(session)
        assert not await repo.claim(
            "fail-1",
            from_statuses=["received"],
            to_status="fetching",
            claimed_by="worker-b",
        )
        row = await repo.get("fail-1")
        assert row is not None and row.claimed_by == "worker-a"


async def test_counts_and_vetting_candidates(db_engine) -> None:
    maker = async_sessionmaker(bind=db_engine, expire_on_commit=False)
    async with maker() as session:
        repo = CiFailureRepo(session)
        await repo.create(_failure())
        await repo.create(
            _failure(
                id="fail-2",
                run_id=123456790,
                delivery_id="delivery-2",
                head_sha="b" * 40,
                status="completed",
                verification_sha="c" * 40,
                verification_status="pending",
            )
        )
        await session.commit()

    async with maker() as session:
        repo = CiFailureRepo(session)
        since = utcnow() - timedelta(hours=1)
        assert await repo.count_created_since(since=since) == 2
        assert await repo.count_created_since(since=since, statuses=["completed"]) == 1
        assert await repo.count_for_commit(repository="acme/widgets", head_sha="a" * 40) == 1
        assert len(await repo.list_by_sha(repository="acme/widgets", head_sha="b" * 40)) == 1
        candidates = await repo.list_verification_candidates(
            repository="acme/widgets", sha="c" * 40
        )
        assert [row.id for row in candidates] == ["fail-2"]
        assert len(await repo.list_awaiting_verification()) == 1


async def test_requeue_stale_returns_claimed_rows(db_engine) -> None:
    maker = async_sessionmaker(bind=db_engine, expire_on_commit=False)
    async with maker() as session:
        await CiFailureRepo(session).create(
            _failure(
                status="fetching",
                claimed_by="crashed-worker",
                claimed_at=utcnow() - timedelta(hours=2),
            )
        )
        await session.commit()

    async with maker() as session:
        repo = CiFailureRepo(session)
        requeued = await repo.requeue_stale(
            cutoff=utcnow() - timedelta(minutes=15),
            from_statuses=["fetching", "repairing", "verifying"],
            to_status="received",
        )
        await session.commit()
        assert requeued == ["fail-1"]

    async with maker() as session:
        row = await CiFailureRepo(session).get("fail-1")
        assert row is not None
        assert row.status == "received"
        assert row.claimed_by is None and row.claimed_at is None


async def test_update_fields_guards_on_status(db_engine) -> None:
    maker = async_sessionmaker(bind=db_engine, expire_on_commit=False)
    async with maker() as session:
        await CiFailureRepo(session).create(_failure())
        await session.commit()

    async with maker() as session:
        repo = CiFailureRepo(session)
        assert await repo.update_fields(
            "fail-1",
            from_statuses=["received"],
            status="ready",
            reason="dry_run",
        )
        assert not await repo.update_fields(
            "fail-1",
            from_statuses=["received"],
            status="failed",
        )
        await session.commit()

    async with maker() as session:
        row = await CiFailureRepo(session).get("fail-1")
        assert row is not None and row.status == "ready" and row.reason == "dry_run"
