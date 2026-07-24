import asyncio
from contextlib import suppress
from pathlib import Path
from uuid import UUID

from app.core.config import settings
from app.core.database_main import main_db_manager
from app.core.logging import get_logger

from .errors import to_user_error_message
from .models import AggregationQueueEntry
from .processing import process_aggregation, process_spin_match
from .queue_repository import AggregationQueueRepository
from .service import AggregationService

logger = get_logger(__name__)


def retry_delay_seconds(attempt_count: int, base_seconds: float) -> float:
    """Bounded exponential delay; attempt_count starts at one."""
    exponent = max(attempt_count - 1, 0)
    max_backoff = float(settings.WORKER_MAX_BACKOFF_SECONDS)
    delay: float = base_seconds * (2.0**exponent)
    return min(delay, max_backoff)


def is_transient_error(error: Exception) -> bool:
    """Errors caused by invalid input cannot succeed on a later attempt."""
    return not isinstance(error, (FileNotFoundError, PermissionError, ValueError))


class AggregationWorker:
    def __init__(self, output_dir: Path, worker_id: str):
        self._output_dir = output_dir
        self._worker_id = worker_id

    async def run_once(self) -> bool:
        async with main_db_manager.get_session() as db:
            repository = AggregationQueueRepository(db)
            recovered = await repository.recover_stale_leases(
                settings.WORKER_LEASE_SECONDS
            )
            if recovered:
                logger.warning(f'Recovered {recovered} stale aggregation lease(s)')
            queue_entry = await repository.claim_next(self._worker_id)

        if queue_entry is None:
            return False

        logger.info(
            f'Claimed {queue_entry.processing_type} queue entry {queue_entry.id} '
            f'for batch {queue_entry.nat_batch_id}, '
            f'attempt {queue_entry.attempt_count}'
        )
        heartbeat_task = asyncio.create_task(self._heartbeat_loop(queue_entry.id))
        try:
            await self._execute(queue_entry)
        except Exception as error:
            await self._handle_failure(queue_entry, error)
        else:
            async with main_db_manager.get_session() as db:
                await AggregationQueueRepository(db).mark_completed(
                    queue_entry.id,
                    self._worker_id,
                )
            logger.info(f'Completed aggregation queue entry {queue_entry.id}')
        finally:
            heartbeat_task.cancel()
            with suppress(asyncio.CancelledError):
                await heartbeat_task

        return True

    async def _execute(self, queue_entry: AggregationQueueEntry) -> None:
        if queue_entry.processing_type == 'aggregation':
            await process_aggregation(queue_entry.nat_batch_id, self._output_dir)
            return
        if queue_entry.processing_type == 'spin_match':
            await process_spin_match(queue_entry.nat_batch_id, self._output_dir)
            return
        raise ValueError(f'Unsupported processing type: {queue_entry.processing_type}')

    async def _handle_failure(
        self,
        queue_entry: AggregationQueueEntry,
        error: Exception,
    ) -> None:
        logger.exception(f'Aggregation queue entry {queue_entry.id} failed: {error}')
        user_message = to_user_error_message(error)
        can_retry = (
            is_transient_error(error)
            and queue_entry.attempt_count < settings.WORKER_MAX_ATTEMPTS
        )

        async with main_db_manager.get_session() as db:
            repository = AggregationQueueRepository(db)
            if can_retry:
                delay = retry_delay_seconds(
                    queue_entry.attempt_count,
                    settings.WORKER_BACKOFF_BASE_SECONDS,
                )
                await repository.schedule_retry(
                    queue_entry.id,
                    self._worker_id,
                    user_message,
                    delay,
                )
                logger.warning(
                    f'Requeued aggregation entry {queue_entry.id} after {delay:.0f}s'
                )
            else:
                await AggregationService(None, self._output_dir).fail_task(
                    queue_entry.nat_batch_id,
                    error,
                )
                await repository.mark_failed(
                    queue_entry.id,
                    self._worker_id,
                    user_message,
                )

    async def _heartbeat_loop(self, task_id: UUID) -> None:
        while True:
            await asyncio.sleep(settings.WORKER_HEARTBEAT_INTERVAL_SECONDS)
            async with main_db_manager.get_session() as db:
                alive = await AggregationQueueRepository(db).heartbeat(
                    task_id,
                    self._worker_id,
                )
            if not alive:
                return
