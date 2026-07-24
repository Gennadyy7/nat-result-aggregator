from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from .models import AggregationQueueEntry


class AggregationQueueRepository:
    """Atomic PostgreSQL operations for the durable aggregation queue."""

    def __init__(self, session: AsyncSession):
        self._session = session

    async def enqueue(
        self,
        batch_id: UUID,
        processing_type: str,
        *,
        force: bool = False,
    ) -> AggregationQueueEntry:
        await self._session.execute(
            insert(AggregationQueueEntry)
            .values(
                nat_batch_id=batch_id,
                status='pending',
                processing_type=processing_type,
            )
            .on_conflict_do_nothing(index_elements=[AggregationQueueEntry.nat_batch_id])
        )

        queue_entry = await self._get_for_update(batch_id)
        if queue_entry is None:
            raise RuntimeError(f'Failed to enqueue aggregation for {batch_id}')

        if force:
            self._reset_for_queue(queue_entry, processing_type)

        await self._session.commit()
        return queue_entry

    async def claim_next(self, worker_id: str) -> AggregationQueueEntry | None:
        now = datetime.now(UTC)
        result = await self._session.execute(
            select(AggregationQueueEntry)
            .where(
                AggregationQueueEntry.status == 'pending',
                AggregationQueueEntry.worker_id.is_(None),
                or_(
                    AggregationQueueEntry.next_attempt_at.is_(None),
                    AggregationQueueEntry.next_attempt_at <= now,
                ),
            )
            .order_by(AggregationQueueEntry.created_at.asc())
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        queue_entry = result.scalar_one_or_none()
        if queue_entry is None:
            await self._session.rollback()
            return None

        queue_entry.status = 'processing'
        queue_entry.worker_id = worker_id
        queue_entry.locked_at = now
        queue_entry.heartbeat_at = now
        queue_entry.attempt_count += 1
        await self._session.commit()
        return queue_entry

    async def heartbeat(self, task_id: UUID, worker_id: str) -> bool:
        result = await self._session.execute(
            update(AggregationQueueEntry)
            .where(
                AggregationQueueEntry.id == task_id,
                AggregationQueueEntry.worker_id == worker_id,
                AggregationQueueEntry.status == 'processing',
            )
            .values(heartbeat_at=datetime.now(UTC))
        )
        await self._session.commit()
        return result.rowcount > 0  # type: ignore[attr-defined, no-any-return]

    async def mark_completed(self, task_id: UUID, worker_id: str) -> None:
        await self._session.execute(
            update(AggregationQueueEntry)
            .where(
                AggregationQueueEntry.id == task_id,
                AggregationQueueEntry.worker_id == worker_id,
            )
            .values(
                status='completed',
                completed_at=datetime.now(UTC),
                next_attempt_at=None,
                worker_id=None,
                locked_at=None,
                heartbeat_at=None,
            )
        )
        await self._session.commit()

    async def schedule_retry(
        self,
        task_id: UUID,
        worker_id: str,
        error_message: str,
        delay_seconds: float,
    ) -> None:
        await self._session.execute(
            update(AggregationQueueEntry)
            .where(
                AggregationQueueEntry.id == task_id,
                AggregationQueueEntry.worker_id == worker_id,
            )
            .values(
                status='pending',
                error_message=error_message,
                completed_at=None,
                next_attempt_at=datetime.now(UTC) + timedelta(seconds=delay_seconds),
                worker_id=None,
                locked_at=None,
                heartbeat_at=None,
            )
        )
        await self._session.commit()

    async def mark_failed(
        self,
        task_id: UUID,
        worker_id: str,
        error_message: str,
    ) -> None:
        await self._session.execute(
            update(AggregationQueueEntry)
            .where(
                AggregationQueueEntry.id == task_id,
                AggregationQueueEntry.worker_id == worker_id,
            )
            .values(
                status='failed',
                error_message=error_message,
                completed_at=datetime.now(UTC),
                worker_id=None,
                locked_at=None,
                heartbeat_at=None,
            )
        )
        await self._session.commit()

    async def recover_stale_leases(self, lease_seconds: float) -> int:
        stale_before = datetime.now(UTC) - timedelta(seconds=lease_seconds)
        result = await self._session.execute(
            update(AggregationQueueEntry)
            .where(
                AggregationQueueEntry.status == 'processing',
                AggregationQueueEntry.worker_id.is_not(None),
                or_(
                    AggregationQueueEntry.heartbeat_at.is_(None),
                    AggregationQueueEntry.heartbeat_at < stale_before,
                ),
            )
            .values(
                status='pending',
                worker_id=None,
                locked_at=None,
                heartbeat_at=None,
                next_attempt_at=datetime.now(UTC),
            )
        )
        await self._session.commit()
        return result.rowcount  # type: ignore[attr-defined, no-any-return]

    async def _get_for_update(self, batch_id: UUID) -> AggregationQueueEntry | None:
        result = await self._session.execute(
            select(AggregationQueueEntry)
            .where(AggregationQueueEntry.nat_batch_id == batch_id)
            .with_for_update()
        )
        return result.scalar_one_or_none()

    @staticmethod
    def _reset_for_queue(
        queue_entry: AggregationQueueEntry,
        processing_type: str,
    ) -> None:
        queue_entry.status = 'pending'
        queue_entry.processing_type = processing_type
        queue_entry.attempt_count = 0
        queue_entry.error_message = None
        queue_entry.completed_at = None
        queue_entry.next_attempt_at = None
        queue_entry.worker_id = None
        queue_entry.locked_at = None
        queue_entry.heartbeat_at = None
