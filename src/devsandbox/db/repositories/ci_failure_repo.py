"""Repository for CI failure intake and verification rows (plan 13)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ...common.time import utcnow
from ..models import CiFailureModel


class CiFailureRepo:
    """Persist and claim CI failure records.

    The worker claims rows with a compare-and-swap on ``status`` so multiple
    server processes cannot repair the same failure.  Every method flushes but
    leaves the transaction commit to the caller.
    """

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def create(self, failure: CiFailureModel) -> CiFailureModel:
        """Persist a new failure row."""
        self.session.add(failure)
        await self.session.flush()
        return failure

    async def get(self, failure_id: str) -> CiFailureModel | None:
        """Return one failure row or ``None``."""
        result = await self.session.execute(
            select(CiFailureModel).where(CiFailureModel.id == failure_id)
        )
        return result.scalar_one_or_none()

    async def get_by_run(
        self,
        *,
        provider: str,
        repository: str,
        run_id: int,
        run_attempt: int,
    ) -> CiFailureModel | None:
        """Return the row for one provider run attempt (idempotent intake)."""
        result = await self.session.execute(
            select(CiFailureModel).where(
                CiFailureModel.provider == provider,
                CiFailureModel.repository == repository,
                CiFailureModel.run_id == run_id,
                CiFailureModel.run_attempt == run_attempt,
            )
        )
        return result.scalar_one_or_none()

    async def get_by_delivery(self, *, provider: str, delivery_id: str) -> CiFailureModel | None:
        """Return the row for a webhook delivery id (replay protection)."""
        result = await self.session.execute(
            select(CiFailureModel).where(
                CiFailureModel.provider == provider,
                CiFailureModel.delivery_id == delivery_id,
            )
        )
        return result.scalar_one_or_none()

    async def get_by_fingerprint(
        self, *, repository: str, fingerprint: str
    ) -> CiFailureModel | None:
        """Return the most recent row with this fingerprint."""
        result = await self.session.execute(
            select(CiFailureModel)
            .where(
                CiFailureModel.repository == repository,
                CiFailureModel.fingerprint == fingerprint,
            )
            .order_by(CiFailureModel.created_at.desc())
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def list_failures(
        self,
        *,
        statuses: Sequence[str] | None = None,
        repository: str | None = None,
        limit: int = 100,
    ) -> list[CiFailureModel]:
        """Return failures newest first, optionally filtered."""
        query = select(CiFailureModel)
        if statuses:
            query = query.where(CiFailureModel.status.in_(list(statuses)))
        if repository:
            query = query.where(CiFailureModel.repository == repository)
        query = query.order_by(CiFailureModel.created_at.desc()).limit(limit)
        result = await self.session.execute(query)
        return list(result.scalars().all())

    async def list_by_sha(self, *, repository: str, head_sha: str) -> list[CiFailureModel]:
        """Return failures for one commit."""
        result = await self.session.execute(
            select(CiFailureModel)
            .where(
                CiFailureModel.repository == repository,
                CiFailureModel.head_sha == head_sha,
            )
            .order_by(CiFailureModel.created_at.desc())
        )
        return list(result.scalars().all())

    async def list_awaiting_verification(self, *, limit: int = 100) -> list[CiFailureModel]:
        """Return rows whose draft PR is waiting for remote CI."""
        result = await self.session.execute(
            select(CiFailureModel)
            .where(CiFailureModel.verification_status.in_(["pending", "running"]))
            .order_by(CiFailureModel.updated_at)
            .limit(limit)
        )
        return list(result.scalars().all())

    async def list_verification_candidates(
        self, *, repository: str, sha: str
    ) -> list[CiFailureModel]:
        """Return rows that expect remote verification for ``sha``."""
        result = await self.session.execute(
            select(CiFailureModel).where(
                CiFailureModel.repository == repository,
                CiFailureModel.verification_sha == sha,
                CiFailureModel.verification_status.in_(["pending", "running"]),
            )
        )
        return list(result.scalars().all())

    async def list_created_since(
        self,
        *,
        since: datetime,
        repository: str | None = None,
        statuses: Sequence[str] | None = None,
    ) -> list[CiFailureModel]:
        """Return rows created at or after ``since``."""
        query = select(CiFailureModel).where(CiFailureModel.created_at >= since)
        if repository:
            query = query.where(CiFailureModel.repository == repository)
        if statuses:
            query = query.where(CiFailureModel.status.in_(list(statuses)))
        result = await self.session.execute(query)
        return list(result.scalars().all())

    async def count_created_since(
        self,
        *,
        since: datetime,
        repository: str | None = None,
        statuses: Sequence[str] | None = None,
    ) -> int:
        """Count rows created at or after ``since``."""
        query = (
            select(func.count())
            .select_from(CiFailureModel)
            .where(CiFailureModel.created_at >= since)
        )
        if repository:
            query = query.where(CiFailureModel.repository == repository)
        if statuses:
            query = query.where(CiFailureModel.status.in_(list(statuses)))
        result = await self.session.execute(query)
        return int(result.scalar_one())

    async def count_for_commit(
        self,
        *,
        repository: str,
        head_sha: str,
        statuses: Sequence[str] | None = None,
    ) -> int:
        """Count repairs allocated to one commit."""
        query = (
            select(func.count())
            .select_from(CiFailureModel)
            .where(
                CiFailureModel.repository == repository,
                CiFailureModel.head_sha == head_sha,
            )
        )
        if statuses:
            query = query.where(CiFailureModel.status.in_(list(statuses)))
        result = await self.session.execute(query)
        return int(result.scalar_one())

    async def claim(
        self,
        failure_id: str,
        *,
        from_statuses: Sequence[str],
        to_status: str,
        claimed_by: str,
    ) -> bool:
        """Atomically claim a row for this worker."""
        now = utcnow()
        result = await self.session.execute(
            update(CiFailureModel)
            .where(
                CiFailureModel.id == failure_id,
                CiFailureModel.status.in_(list(from_statuses)),
            )
            .values(
                status=to_status,
                claimed_by=claimed_by,
                claimed_at=now,
                updated_at=now,
            )
            .returning(CiFailureModel.id)
        )
        return result.scalar_one_or_none() is not None

    async def update_fields(
        self,
        failure_id: str,
        *,
        from_statuses: Sequence[str] | None = None,
        **fields: Any,
    ) -> bool:
        """Update one row, optionally guarding on the current status."""
        values = dict(fields)
        values["updated_at"] = utcnow()
        statement = update(CiFailureModel).where(CiFailureModel.id == failure_id)
        if from_statuses:
            statement = statement.where(CiFailureModel.status.in_(list(from_statuses)))
        result = await self.session.execute(statement.values(**values).returning(CiFailureModel.id))
        return result.scalar_one_or_none() is not None

    async def requeue_stale(
        self,
        *,
        cutoff: datetime,
        from_statuses: Sequence[str],
        to_status: str,
    ) -> list[str]:
        """Return stale claimed rows to the queue and report their ids."""
        result = await self.session.execute(
            select(CiFailureModel.id).where(
                CiFailureModel.status.in_(list(from_statuses)),
                CiFailureModel.claimed_at.is_not(None),
                CiFailureModel.claimed_at < cutoff,
            )
        )
        ids = [str(row[0]) for row in result.all()]
        if not ids:
            return []
        now = utcnow()
        await self.session.execute(
            update(CiFailureModel)
            .where(CiFailureModel.id.in_(ids))
            .values(
                status=to_status,
                claimed_by=None,
                claimed_at=None,
                updated_at=now,
            )
        )
        return ids


__all__ = ["CiFailureRepo"]
