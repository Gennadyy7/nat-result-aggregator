import json
import logging
from pathlib import Path
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, HTTPException, Response, status
from pydantic import BaseModel
from sqlalchemy import func, select

from app.core.database_main import main_db_manager
from app.models.main_service.models import NatBatch, NatIntake, NatTask

from .models import AggregationTask
from .service import AggregationService

router = APIRouter(prefix='/aggregation', tags=['aggregation'])

logger = logging.getLogger(__name__)

OUTPUT_DIR = Path('/app/data/aggregated')


class NotifyBatchRequest(BaseModel):
    batch_id: UUID


@router.post('/trigger/{batch_id}')
async def trigger_aggregation(
    batch_id: str,
    background_tasks: BackgroundTasks,
) -> dict[str, object]:
    """
    Запустить агрегацию для NatBatch
    """

    async def run_aggregation() -> None:
        async with main_db_manager.get_session() as db:
            service = AggregationService(db, OUTPUT_DIR)
            try:
                result = await service.aggregate_batch(batch_id)
                logger.info(f'Aggregation result: {result}')
            except Exception as e:
                logger.error(f'Aggregation failed: {e}')

    background_tasks.add_task(run_aggregation)

    return {
        'status': 'accepted',
        'batch_id': batch_id,
        'message': 'Aggregation started in background',
    }


@router.get('/debug/main-db')
async def debug_main_db() -> dict[str, object]:
    """Проверка подключения к PostgreSQL основного сервиса."""
    try:
        async with main_db_manager.get_session() as db:
            intake_count = (await db.execute(select(func.count(NatIntake.id)))).scalar()
            batch_count = (await db.execute(select(func.count(NatBatch.id)))).scalar()
            task_count = (await db.execute(select(func.count(NatTask.id)))).scalar()

            completed_tasks = (
                (await db.execute(select(NatTask).where(NatTask.status == 30).limit(5)))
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


@router.get('/debug/batches')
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


@router.post('/notify')
async def notify_batch(
    request: NotifyBatchRequest, background_tasks: BackgroundTasks, force: bool = False
) -> Response:
    """
    Принимает уведомление о готовности batch.

    Возвращает 202 ACCEPTED
    Обработка идёт в фоне
    Клиент опрашивает GET /status/{batch_id}
    """
    batch_id_str = str(request.batch_id)
    logger.info(f'Received notify request for batch {batch_id_str} (force={force})')

    async with main_db_manager.get_session() as db:
        existing = await db.execute(
            select(AggregationTask).where(AggregationTask.nat_batch_id == batch_id_str)
        )

        existing_task = existing.scalar_one_or_none()

        if existing_task and not force:
            logger.warning(f'Task already exists for batch {batch_id_str}')
            return Response(
                status_code=status.HTTP_202_ACCEPTED,
                content=json.dumps(
                    {
                        'batch_id': batch_id_str,
                        'status': 'already_processing',
                        'status_url': f'/aggregation/status/{batch_id_str}',
                        'message': 'Use ?force=true to re-run aggregation',
                    }
                ),
                media_type='application/json',
            )

        if existing_task and force:
            logger.info(
                f'Force re-run: deleting existing task for batch {batch_id_str}'
            )
            await db.delete(existing_task)
            await db.commit()

    background_tasks.add_task(_run_aggregation_background, batch_id_str, OUTPUT_DIR)

    return Response(
        status_code=status.HTTP_202_ACCEPTED,
        content=json.dumps(
            {
                'batch_id': batch_id_str,
                'status': 'accepted_for_processing',
                'status_url': f'/aggregation/status/{batch_id_str}',
                'message': 'Processing started. Poll status endpoint for updates.',
            }
        ),
        media_type='application/json',
    )


async def _run_aggregation_background(batch_id: str, output_dir: Path) -> None:
    """Фоновая задача агрегации — БЕЗ долгой сессии"""
    logger.info(f'Background aggregation started for batch {batch_id}')

    service = AggregationService(None, output_dir)
    service.batch_id = batch_id

    try:
        await service.update_task_status(batch_id, 'processing')

        async def progress_callback(percent: int) -> None:
            await service.update_task_progress(batch_id, percent)

        result = await service.aggregate_batch_with_progress(
            batch_id,
            on_progress=progress_callback,
        )

        output_file = result.get('output_file')
        split_files = result.get('split_output_paths')

        if split_files and isinstance(split_files, list) and split_files:
            logger.info(
                f'Processing {len(split_files)} split file(s) for SPIN matching'
            )
            for file_path in split_files:
                logger.info(f'→ Starting SPIN matching for: {Path(file_path).name}')

                async def spin_callback(
                    percent: int, matched: int | None = None
                ) -> None:
                    await service.update_task_progress(
                        batch_id, percent, matched=matched, prefix='spin_match:'
                    )

                await service.match_with_spin3(
                    input_file=file_path,
                    batch_id=batch_id,
                    on_progress=spin_callback,
                )
                logger.info(f'✓ Completed SPIN matching for: {Path(file_path).name}')
        elif output_file and isinstance(output_file, str):

            async def spin_callback(percent: int, matched: int | None = None) -> None:
                await service.update_task_progress(
                    batch_id, percent, matched=matched, prefix='spin_match:'
                )

            await service.match_with_spin3(
                input_file=output_file,
                batch_id=batch_id,
                on_progress=spin_callback,
            )
        else:
            logger.error(f'No output file found for batch {batch_id}')
            return

        await service.finalize_task(batch_id, result)
        logger.info(f'Background aggregation completed for batch {batch_id}')

    except Exception as e:
        logger.exception(f'Background aggregation failed for batch {batch_id}: {e}')
        await service.fail_task(batch_id, str(e))


@router.get('/status/{batch_id}')
async def get_aggregation_status(batch_id: str) -> dict[str, object]:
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
            'batch_id': result.nat_batch_id,
            'status': result.status,
            'created_at': result.created_at.isoformat() if result.created_at else None,
            'completed_at': result.completed_at.isoformat()
            if result.completed_at
            else None,
        }

        if result.progress_percent is not None:
            response_data['progress_percent'] = result.progress_percent
        if result.matched_count is not None:
            response_data['matched_count'] = result.matched_count
        if result.total_to_match is not None:
            response_data['total_to_match'] = result.total_to_match
        if result.output_file_path:
            response_data['output_file'] = result.output_file_path
        if result.error_message:
            response_data['error'] = result.error_message

        return response_data
