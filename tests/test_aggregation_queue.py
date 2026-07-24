from datetime import UTC, datetime, timedelta
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy.dialects import postgresql

from app.features.aggregation.models import AggregationQueueEntry
from app.features.aggregation.queue_repository import AggregationQueueRepository
from app.features.aggregation.router import (
    NotifyBatchRequest,
    get_aggregation_queue,
    notify_batch,
)
from app.features.aggregation.worker import (
    is_transient_error,
    retry_delay_seconds,
)


def _queue_entry(**overrides: object) -> AggregationQueueEntry:
    values: dict[str, object] = {
        'id': uuid4(),
        'nat_batch_id': uuid4(),
        'status': 'pending',
        'processing_type': 'aggregation',
        'attempt_count': 0,
    }
    values.update(overrides)
    return AggregationQueueEntry(**values)


@pytest.mark.asyncio
async def test_enqueue_is_idempotent_and_uses_database_conflict_guard() -> None:
    queue_entry = _queue_entry()
    insert_result = SimpleNamespace()
    select_result = SimpleNamespace(scalar_one_or_none=lambda: queue_entry)
    session = AsyncMock()
    session.execute.side_effect = [insert_result, select_result]

    result = await AggregationQueueRepository(session).enqueue(
        queue_entry.nat_batch_id,
        'aggregation',
    )

    assert result is queue_entry
    insert_statement = session.execute.await_args_list[0].args[0]
    sql = str(insert_statement.compile(dialect=postgresql.dialect()))
    assert 'ON CONFLICT' in sql
    assert 'DO NOTHING' in sql
    session.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_notify_returns_accepted_without_starting_processing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    queue_entry = _queue_entry(status='pending')

    class SessionContext:
        async def __aenter__(self) -> object:
            return object()

        async def __aexit__(self, *args: object) -> None:
            return None

    class FakeRepository:
        def __init__(self, session: object):
            self.session = session

        async def enqueue(
            self, batch_id: object, processing_type: str, *, force: bool
        ) -> AggregationQueueEntry:
            assert batch_id == queue_entry.nat_batch_id
            assert processing_type == 'aggregation'
            assert force is False
            return queue_entry

    monkeypatch.setattr(
        'app.features.aggregation.router.main_db_manager.get_session',
        SessionContext,
    )
    monkeypatch.setattr(
        'app.features.aggregation.router.AggregationQueueRepository',
        FakeRepository,
    )

    response = await notify_batch(
        NotifyBatchRequest(batch_id=queue_entry.nat_batch_id),
        force=False,
    )

    assert response.status_code == 202
    assert json.loads(response.body)['status'] == 'pending'


@pytest.mark.asyncio
async def test_queue_endpoint_returns_summary_and_filtered_entries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime.now(UTC)
    queue_entry = _queue_entry(
        status='pending',
        created_at=now,
        updated_at=now,
    )
    count_result = SimpleNamespace(
        tuples=lambda: SimpleNamespace(all=lambda: [('pending', 2), ('processing', 1)])
    )
    entries_result = SimpleNamespace(
        scalars=lambda: SimpleNamespace(all=lambda: [queue_entry])
    )
    session = AsyncMock()
    session.execute.side_effect = [count_result, entries_result]

    class SessionContext:
        async def __aenter__(self) -> AsyncMock:
            return session

        async def __aexit__(self, *args: object) -> None:
            return None

    monkeypatch.setattr(
        'app.features.aggregation.router.main_db_manager.get_session',
        SessionContext,
    )

    response = await get_aggregation_queue(
        queue_status='pending',
        limit=10,
        offset=5,
    )

    assert response['summary'] == {
        'total': 3,
        'pending': 2,
        'processing': 1,
        'completed': 0,
        'failed': 0,
    }
    assert response['pagination'] == {'limit': 10, 'offset': 5, 'returned': 1}
    assert response['items'][0]['batch_id'] == str(queue_entry.nat_batch_id)  # type: ignore[index]
    query = session.execute.await_args_list[1].args[0]
    sql = str(query.compile(dialect=postgresql.dialect()))
    assert 'aggregation_queue.status =' in sql
    assert 'LIMIT' in sql
    assert 'OFFSET' in sql


@pytest.mark.asyncio
async def test_claim_is_fifo_skip_locked_and_sets_lease() -> None:
    queue_entry = _queue_entry(created_at=datetime.now(UTC) - timedelta(minutes=1))
    select_result = SimpleNamespace(scalar_one_or_none=lambda: queue_entry)
    session = AsyncMock()
    session.execute.return_value = select_result

    claimed = await AggregationQueueRepository(session).claim_next('worker-1')

    assert claimed is queue_entry
    assert queue_entry.status == 'processing'
    assert queue_entry.worker_id == 'worker-1'
    assert queue_entry.locked_at is not None
    assert queue_entry.heartbeat_at is not None
    assert queue_entry.attempt_count == 1
    statement = session.execute.await_args.args[0]
    sql = str(statement.compile(dialect=postgresql.dialect()))
    assert 'ORDER BY aggregation_queue.created_at ASC' in sql
    assert 'FOR UPDATE SKIP LOCKED' in sql


@pytest.mark.asyncio
async def test_recover_stale_lease_requeues_entry() -> None:
    result = SimpleNamespace(rowcount=2)
    session = AsyncMock()
    session.execute.return_value = result

    recovered = await AggregationQueueRepository(session).recover_stale_leases(120)

    assert recovered == 2
    statement = session.execute.await_args.args[0]
    values = statement.compile(dialect=postgresql.dialect()).params
    assert values['status'] == 'pending'
    assert values['worker_id'] is None


def test_force_reset_requeues_entry_and_resets_attempts() -> None:
    queue_entry = _queue_entry(
        status='failed',
        processing_type='aggregation',
        attempt_count=2,
        worker_id='dead-worker',
    )

    AggregationQueueRepository._reset_for_queue(queue_entry, 'spin_match')

    assert queue_entry.status == 'pending'
    assert queue_entry.processing_type == 'spin_match'
    assert queue_entry.attempt_count == 0
    assert queue_entry.worker_id is None


@pytest.mark.parametrize(
    ('error', 'expected'),
    [
        (TimeoutError(), True),
        (ConnectionError(), True),
        (RuntimeError(), True),
        (ValueError(), False),
        (FileNotFoundError(), False),
        (PermissionError(), False),
    ],
)
def test_transient_error_policy(error: Exception, expected: bool) -> None:
    assert is_transient_error(error) is expected


def test_retry_backoff_is_exponential_and_bounded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        'app.features.aggregation.worker.settings.WORKER_MAX_BACKOFF_SECONDS',
        100.0,
    )

    assert retry_delay_seconds(1, 10) == 10
    assert retry_delay_seconds(2, 10) == 20
    assert retry_delay_seconds(10, 10) == 100
