import json
import logging
from pathlib import Path
from typing import cast
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Response, status
from pydantic import BaseModel
from sqlalchemy import func, select

from app.core.database_main import main_db_manager
from app.features.auth.dependencies import (
    get_user,
    require_batch_notify_service,
)
from app.models.main_service.models import NatBatch, NatIntake, NatTask

from .models import AggregationTask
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

OUTPUT_DIR = Path('/app/data/aggregated')


class NotifyBatchRequest(BaseModel):
    batch_id: UUID


class MatchSpinRequest(BaseModel):
    batch_id: UUID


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


@service_router.post('/notify')
async def notify_batch(
    request: NotifyBatchRequest, background_tasks: BackgroundTasks, force: bool = False
) -> Response:
    """
    Принимает уведомление о готовности batch.

    Возвращает 202 ACCEPTED
    Обработка идёт в фоне
    Клиент опрашивает GET /status/{batch_id}
    """
    batch_id = request.batch_id
    logger.info(f'Received notify request for batch {batch_id} (force={force})')

    async with main_db_manager.get_session() as db:
        existing = await db.execute(
            select(AggregationTask).where(AggregationTask.nat_batch_id == batch_id)
        )

        existing_task = existing.scalar_one_or_none()

        if existing_task and not force:
            logger.warning(f'Task already exists for batch {batch_id}')
            return Response(
                status_code=status.HTTP_202_ACCEPTED,
                content=json.dumps(
                    {
                        'batch_id': str(batch_id),
                        'status': 'already_processing',
                        'status_url': f'/aggregation/status/{batch_id}',
                        'message': 'Use ?force=true to re-run aggregation',
                    }
                ),
                media_type='application/json',
            )

        if existing_task and force:
            logger.info(f'Force re-run: deleting existing task for batch {batch_id}')
            await db.delete(existing_task)
            await db.commit()

    background_tasks.add_task(_run_aggregation_background, batch_id, OUTPUT_DIR)

    return Response(
        status_code=status.HTTP_202_ACCEPTED,
        content=json.dumps(
            {
                'batch_id': str(batch_id),
                'status': 'accepted_for_processing',
                'status_url': f'/aggregation/status/{batch_id}',
                'message': 'Processing started. Poll status endpoint for updates.',
            }
        ),
        media_type='application/json',
    )


@service_router.post('/match-spin')
async def match_spin(
    request: MatchSpinRequest,
    background_tasks: BackgroundTasks,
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

        if task.status in ('matching_spin', 'downloading', 'aggregating') and not force:
            return Response(
                status_code=status.HTTP_202_ACCEPTED,
                content=json.dumps(
                    {
                        'batch_id': str(batch_id),
                        'status': 'already_processing',
                        'current_status': task.status,
                        'status_url': f'/aggregation/status/{batch_id}',
                        'message': 'Use ?force=true to re-run SPIN matching',
                    }
                ),
                media_type='application/json',
            )

        if task.status == 'completed' and not force:
            return Response(
                status_code=status.HTTP_202_ACCEPTED,
                content=json.dumps(
                    {
                        'batch_id': str(batch_id),
                        'status': 'already_processing',
                        'current_status': task.status,
                        'status_url': f'/aggregation/status/{batch_id}',
                        'message': 'Use ?force=true to re-run SPIN matching',
                    }
                ),
                media_type='application/json',
            )

        if force and task.status in ('completed', 'failed', 'matching_spin'):
            logger.info(
                f'Force match-spin: resetting task status for batch {batch_id} '
                f'(was {task.status})'
            )
            task.status = 'pending'
            task.error_message = None
            task.completed_at = None
            task.matched_count = 0
            task.total_to_match = None
            # Сохраняем только aggregated_path как вход для повторного прогона
            task.output_files = [
                {
                    'index': i,
                    'aggregated_path': path,
                    'spin_matched_path': None,
                }
                for i, path in enumerate(source_paths, start=1)
            ]
            await db.commit()

    background_tasks.add_task(_run_spin_match_background, batch_id, OUTPUT_DIR)

    return Response(
        status_code=status.HTTP_202_ACCEPTED,
        content=json.dumps(
            {
                'batch_id': str(batch_id),
                'status': 'accepted_for_spin_matching',
                'status_url': f'/aggregation/status/{batch_id}',
                'message': 'SPIN matching started. Poll status endpoint for updates.',
            }
        ),
        media_type='application/json',
    )


async def _run_aggregation_background(batch_id: UUID, output_dir: Path) -> None:
    """Фоновая задача агрегации — БЕЗ долгой сессии"""
    logger.info(f'Background aggregation started for batch {batch_id}')

    service = AggregationService(None, output_dir)
    service.batch_id = batch_id

    try:
        agg_result = await service.aggregate_batch_with_progress(batch_id)
        aggregated_file = cast(str | None, agg_result.get('output_file'))
        split_files = cast(list[str] | None, agg_result.get('split_output_paths'))
        total_lines_raw = agg_result.get('total_lines', 0)
        total_lines = (
            int(total_lines_raw)
            if isinstance(total_lines_raw, (int, float, str))
            else 0
        )

        if split_files and isinstance(split_files, list) and split_files:
            agg_paths = [p for p in split_files if isinstance(p, str)]
        elif aggregated_file and isinstance(aggregated_file, str):
            agg_paths = [aggregated_file]
        else:
            logger.error(f'No output file found for batch {batch_id}')
            await service.fail_task(batch_id, 'No aggregated output file found')
            return

        logger.info(f'Processing {len(agg_paths)} aggregated file(s) for SPIN matching')
        await service.run_spin_matching_on_paths(batch_id, agg_paths, total_lines)
        logger.info(f'Background aggregation completed for batch {batch_id}')

    except Exception as e:
        logger.exception(f'Background aggregation failed for batch {batch_id}: {e}')
        await service.fail_task(batch_id, str(e))


async def _run_spin_match_background(batch_id: UUID, output_dir: Path) -> None:
    """Фон: SPIN по уже готовому файлу (без download/aggregate)."""
    logger.info(f'Background spin-match started for batch {batch_id}')

    service = AggregationService(None, output_dir)
    service.batch_id = batch_id

    try:
        task = await service.get_task(batch_id)
        if not task:
            raise ValueError(f'AggregationTask not found for batch {batch_id}')

        source_paths = AggregationService.extract_aggregated_paths(task.output_files)
        if not source_paths:
            raise ValueError(
                'AggregationTask.output_files has no aggregated_path for spin-match'
            )

        agg_paths = await service.prepare_spin_input_paths(batch_id, source_paths)
        total_lines = sum(AggregationService.count_csv_lines(p) for p in agg_paths)

        # Если был split — сразу фиксируем part-пути (исходник уже удалён)
        async with main_db_manager.get_session() as db:
            result = await db.execute(
                select(AggregationTask).where(AggregationTask.nat_batch_id == batch_id)
            )
            task_row = result.scalar_one_or_none()
            if task_row:
                task_row.output_files = [
                    {
                        'index': i,
                        'aggregated_path': path,
                        'spin_matched_path': None,
                    }
                    for i, path in enumerate(agg_paths, start=1)
                ]
                task_row.total_lines = total_lines
                await db.commit()

        logger.info(
            f'Processing {len(agg_paths)} file(s) for SPIN matching '
            f'(total_lines={total_lines})'
        )
        await service.run_spin_matching_on_paths(batch_id, agg_paths, total_lines)
        logger.info(f'Background spin-match completed for batch {batch_id}')

    except Exception as e:
        logger.exception(f'Background spin-match failed for batch {batch_id}: {e}')
        await service.fail_task(batch_id, str(e))


@service_router.get('/status/{batch_id}')
async def get_aggregation_status(batch_id: UUID) -> dict[str, object]:
    async with main_db_manager.get_session() as db:
        task = await db.execute(
            select(AggregationTask).where(AggregationTask.nat_batch_id == batch_id)
        )
        result = task.scalar_one_or_none()

        if not result:
            raise HTTPException(
                status_code=404, detail=f'No task found for batch {batch_id}'
            )

        response_data: dict[str, object] = {
            'id': str(result.id),
            'batch_id': result.nat_batch_id,
            'status': result.status,
            'created_at': result.created_at.isoformat() if result.created_at else None,
            'completed_at': result.completed_at.isoformat()
            if result.completed_at
            else None,
            'output_files': result.output_files or [],
        }

        if result.matched_count is not None:
            response_data['matched_count'] = result.matched_count
        if result.total_to_match is not None:
            response_data['total_to_match'] = result.total_to_match
        if result.error_message:
            response_data['error'] = result.error_message

        return response_data
