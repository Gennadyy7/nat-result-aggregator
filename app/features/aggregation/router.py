from datetime import datetime
import json
import logging
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel
from sqlalchemy import func, select

from app.core.database_main import main_db_manager
from app.features.auth.dependencies import (
    get_user,
    require_batch_notify_service,
)
from app.models.main_service.models import NatBatch, NatIntake, NatTask

from .models import AggregationQueueEntry, AggregationTask
from .queue_repository import AggregationQueueRepository
from .service import AggregationService

debug_router = APIRouter(
    prefix='/aggregation',
    tags=['aggregation'],
    dependencies=[Depends(get_user)],
)
service_router = APIRouter(
    prefix='/aggregation',
    tags=['aggregation'],
    dependencies=[Depends(require_batch_notify_service)],
)

logger = logging.getLogger(__name__)


class NotifyBatchRequest(BaseModel):
    batch_id: UUID


class MatchSpinRequest(BaseModel):
    batch_id: UUID


QueueStatus = Literal['pending', 'processing', 'completed', 'failed']


def _reset_task_for_force(task: AggregationTask) -> None:
    """Reset task business status and counters for a force-restart.

    spin_matched_path is cleared (index/aggregated_path are preserved) so
    downstream does not read stale SPIN files during the new run.
    total_lines is not reset (overwritten by the worker).
    """
    task.status = 'pending'
    task.error_message = None
    task.completed_at = None
    task.matched_count = None
    task.total_to_match = None
    task.unique_input_count = None
    task.matched_unique_count = None
    task.written_count = None
    task.output_files = [
        {**item, 'spin_matched_path': None} for item in task.output_files
    ]


@debug_router.get('/debug/main-db')
async def debug_main_db() -> dict[str, object]:
    """Проверка подключения к PostgreSQL основного сервиса."""
    try:
        async with main_db_manager.get_session() as db:
            intake_count = (await db.execute(select(func.count(NatIntake.id)))).scalar()
            batch_count = (await db.execute(select(func.count(NatBatch.id)))).scalar()
            task_count = (await db.execute(select(func.count(NatTask.id)))).scalar()

            completed_tasks = (
                (
                    await db.execute(
                        select(NatTask).where(NatTask.status == 30).limit(15)
                    )
                )
                .scalars()
                .all()
            )

            return {
                'status': 'ok',
                'connection': 'PostgreSQL connected',
                'counts': {
                    'nat_intakes': intake_count,
                    'nat_batches': batch_count,
                    'nat_tasks': task_count,
                },
                'completed_tasks_sample': [
                    {
                        'id': str(t.id),
                        'batch_id': str(t.batch_id),
                        'nat_request_id': t.nat_request_id,
                        'status': t.status,
                        'file_url': t.file_url,
                        'file_size': t.file_size,
                    }
                    for t in completed_tasks
                ],
            }
    except Exception as e:
        return {'status': 'error', 'error': str(e)}


@debug_router.get('/debug/batches')
async def debug_batches() -> dict[str, object]:
    """Показать все NatBatch с их задачами."""
    try:
        async with main_db_manager.get_session() as db:
            result = await db.execute(
                select(NatBatch).order_by(NatBatch.created_at.desc()).limit(10)
            )
            batches = result.scalars().all()

            return {
                'batches': [
                    {
                        'id': str(b.id),
                        'file_name': b.file_name,
                        'row_count': b.row_count,
                        'created_at': b.created_at.isoformat()
                        if b.created_at
                        else None,
                        'tasks': [
                            {
                                'id': str(t.id),
                                'status': t.status,
                                'nat_request_id': t.nat_request_id,
                                'file_url': t.file_url,
                                'file_size': t.file_size,
                            }
                            for t in b.tasks
                        ],
                    }
                    for b in batches
                ]
            }
    except Exception as e:
        return {'error': str(e)}


@debug_router.get('/queue')
async def get_aggregation_queue(
    queue_status: QueueStatus | None = Query(default=None, alias='status'),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> dict[str, object]:
    """Возвращает текущее состояние durable-очереди."""
    async with main_db_manager.get_session() as db:
        count_result = await db.execute(
            select(
                AggregationQueueEntry.status, func.count(AggregationQueueEntry.id)
            ).group_by(AggregationQueueEntry.status)
        )
        counts: dict[str, int] = dict(count_result.tuples().all())

        query = select(AggregationQueueEntry)
        if queue_status is not None:
            query = query.where(AggregationQueueEntry.status == queue_status)
        query = (
            query.order_by(AggregationQueueEntry.created_at.desc())
            .offset(offset)
            .limit(limit)
        )
        result = await db.execute(query)
        entries = result.scalars().all()

    return {
        'summary': {
            'total': sum(counts.values()),
            'pending': counts.get('pending', 0),
            'processing': counts.get('processing', 0),
            'completed': counts.get('completed', 0),
            'failed': counts.get('failed', 0),
        },
        'pagination': {
            'limit': limit,
            'offset': offset,
            'returned': len(entries),
        },
        'items': [
            {
                'id': str(entry.id),
                'batch_id': str(entry.nat_batch_id),
                'processing_type': entry.processing_type,
                'status': entry.status,
                'attempt_count': entry.attempt_count,
                'worker_id': entry.worker_id,
                'next_attempt_at': entry.next_attempt_at.isoformat()
                if entry.next_attempt_at
                else None,
                'locked_at': entry.locked_at.isoformat() if entry.locked_at else None,
                'heartbeat_at': entry.heartbeat_at.isoformat()
                if entry.heartbeat_at
                else None,
                'error': entry.error_message,
                'created_at': entry.created_at.isoformat(),
                'updated_at': entry.updated_at.isoformat(),
                'completed_at': entry.completed_at.isoformat()
                if entry.completed_at
                else None,
            }
            for entry in entries
        ],
    }


@service_router.post('/notify')
async def notify_batch(request: NotifyBatchRequest, force: bool = False) -> Response:
    """
    Принимает уведомление о готовности batch.

    Возвращает 202 ACCEPTED
    Обработка выполняется отдельным durable worker
    Клиент опрашивает GET /status/{batch_id}
    """
    batch_id = request.batch_id
    logger.info(f'Received notify request for batch {batch_id} (force={force})')

    async with main_db_manager.get_session() as db:
        if force:
            task_result = await db.execute(
                select(AggregationTask).where(AggregationTask.nat_batch_id == batch_id)
            )
            task = task_result.scalar_one_or_none()
            if task is not None:
                logger.info(
                    f'Force notify: resetting task status for batch {batch_id} '
                    f'(was {task.status})'
                )
                _reset_task_for_force(task)
        queue_entry = await AggregationQueueRepository(db).enqueue(
            batch_id,
            'aggregation',
            force=force,
        )

    return Response(
        status_code=status.HTTP_202_ACCEPTED,
        content=json.dumps(
            {
                'batch_id': str(batch_id),
                'status': queue_entry.status,
                'status_url': f'/aggregation/status/{batch_id}',
                'message': 'Task accepted by the durable processing queue.',
            }
        ),
        media_type='application/json',
    )


@service_router.post('/match-spin')
async def match_spin(
    request: MatchSpinRequest,
    force: bool = False,
) -> Response:
    """
    Запускает SPIN-сопоставление по уже готовому aggregated-файлу.

    Контракт (main service):
    - создан фиктивный NatBatch + AggregationTask;
    - файл лежит в /app/data/aggregated;
    - в AggregationTask.output_files заранее записан
      [{index, aggregated_path, spin_matched_path: null}, ...].

    Агрегация NAT не выполняется. Poll: GET /aggregation/status/{batch_id}.
    """
    batch_id = request.batch_id
    logger.info(f'Received match-spin request for batch {batch_id} (force={force})')

    async with main_db_manager.get_session() as db:
        result = await db.execute(
            select(AggregationTask).where(AggregationTask.nat_batch_id == batch_id)
        )
        task = result.scalar_one_or_none()

        if not task:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=(
                    f'No AggregationTask for batch {batch_id}. '
                    'Main service must create the task with prefilled output_files.'
                ),
            )

        source_paths = AggregationService.extract_aggregated_paths(task.output_files)
        if not source_paths:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    'AggregationTask.output_files must contain aggregated_path '
                    'before match-spin'
                ),
            )

        if force:
            logger.info(
                f'Force match-spin: resetting task status for batch {batch_id} '
                f'(was {task.status})'
            )
            task.output_files = [
                {
                    'index': i,
                    'aggregated_path': path,
                    'spin_matched_path': None,
                }
                for i, path in enumerate(source_paths, start=1)
            ]
            _reset_task_for_force(task)
        queue_entry = await AggregationQueueRepository(db).enqueue(
            batch_id,
            'spin_match',
            force=force,
        )

    return Response(
        status_code=status.HTTP_202_ACCEPTED,
        content=json.dumps(
            {
                'batch_id': str(batch_id),
                'status': queue_entry.status,
                'status_url': f'/aggregation/status/{batch_id}',
                'message': 'SPIN matching accepted by the durable processing queue.',
            }
        ),
        media_type='application/json',
    )


@service_router.get('/status/{batch_id}')
async def get_aggregation_status(batch_id: UUID) -> dict[str, object]:
    async with main_db_manager.get_session() as db:
        task_result = await db.execute(
            select(AggregationTask).where(AggregationTask.nat_batch_id == batch_id)
        )
        result = task_result.scalar_one_or_none()
        queue_result = await db.execute(
            select(AggregationQueueEntry).where(
                AggregationQueueEntry.nat_batch_id == batch_id
            )
        )
        queue_entry = queue_result.scalar_one_or_none()

        if not result and not queue_entry:
            raise HTTPException(
                status_code=404, detail=f'No task found for batch {batch_id}'
            )

        response_data = _build_aggregation_status_response(
            batch_id=batch_id,
            result=result,
            queue_entry=queue_entry,
        )
        return response_data


def _resolve_status_identity(
    result: AggregationTask | None,
    queue_entry: AggregationQueueEntry | None,
) -> tuple[str, UUID, datetime]:
    if queue_entry:
        current_status = (
            result.status
            if result and queue_entry.status == 'processing'
            else queue_entry.status
        )
        return current_status, queue_entry.id, queue_entry.created_at

    if result is None:
        raise RuntimeError('Unreachable empty aggregation status')
    return result.status, result.id, result.created_at


def _iso_or_none(value: object | None) -> str | None:
    if value is None:
        return None
    isoformat = getattr(value, 'isoformat', None)
    if callable(isoformat):
        return str(isoformat())
    return None


def _resolve_completed_at(
    result: AggregationTask | None,
    queue_entry: AggregationQueueEntry | None,
) -> str | None:
    if queue_entry and queue_entry.completed_at:
        return queue_entry.completed_at.isoformat()
    if result and result.completed_at:
        return result.completed_at.isoformat()
    return None


def _queue_fields(queue_entry: AggregationQueueEntry | None) -> dict[str, object]:
    if queue_entry is None:
        return {
            'queue_status': None,
            'processing_type': None,
            'attempt_count': 0,
            'next_attempt_at': None,
        }
    return {
        'queue_status': queue_entry.status,
        'processing_type': queue_entry.processing_type,
        'attempt_count': queue_entry.attempt_count,
        'next_attempt_at': _iso_or_none(queue_entry.next_attempt_at),
    }


def _attach_task_metrics(
    response_data: dict[str, object],
    result: AggregationTask | None,
) -> None:
    if result is None:
        return
    response_data['total_lines'] = result.total_lines
    if result.matched_count is not None:
        response_data['matched_count'] = result.matched_count
    if result.total_to_match is not None:
        response_data['total_to_match'] = result.total_to_match
    if result.unique_input_count is not None:
        response_data['unique_input_count'] = result.unique_input_count
    if result.matched_unique_count is not None:
        response_data['matched_unique_count'] = result.matched_unique_count
    if result.written_count is not None:
        response_data['written_count'] = result.written_count
    if result.total_to_match is not None:
        response_data['parse_dropped_count'] = (
            result.total_lines - result.total_to_match
        )
    if result.matched_unique_count is not None and result.written_count is not None:
        response_data['skipped_incomplete_count'] = (
            result.matched_unique_count - result.written_count
        )


def _attach_error(
    response_data: dict[str, object],
    result: AggregationTask | None,
    queue_entry: AggregationQueueEntry | None,
) -> None:
    if result and result.error_message:
        response_data['error'] = result.error_message
        return
    if queue_entry and queue_entry.error_message:
        response_data['error'] = queue_entry.error_message


def _build_aggregation_status_response(
    *,
    batch_id: UUID,
    result: AggregationTask | None,
    queue_entry: AggregationQueueEntry | None,
) -> dict[str, object]:
    current_status, response_id, created_at = _resolve_status_identity(
        result, queue_entry
    )

    response_data: dict[str, object] = {
        'id': str(response_id),
        'batch_id': batch_id,
        'status': current_status,
        **_queue_fields(queue_entry),
        'created_at': created_at.isoformat(),
        'completed_at': _resolve_completed_at(result, queue_entry),
        'output_files': result.output_files if result else [],
    }

    _attach_task_metrics(response_data, result)
    _attach_error(response_data, result, queue_entry)
    return response_data
