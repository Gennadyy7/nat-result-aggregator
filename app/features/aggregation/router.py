import logging
from pathlib import Path
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, HTTPException, Response, status
from pydantic import BaseModel
from sqlalchemy import func, select

from app.core.database_main import main_db_manager
from app.models.main_service.models import NatBatch, NatIntake, NatTask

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
async def notify_batch(request: NotifyBatchRequest) -> Response:
    batch_id_str = str(request.batch_id)
    logger.info(f'Received notify request for batch {batch_id_str}')

    async with main_db_manager.get_session() as db:
        service = AggregationService(db, OUTPUT_DIR)
        try:
            result = await service.aggregate_batch(batch_id_str)
            logger.info(f'Aggregation completed successfully: {result}')

            return Response(status_code=status.HTTP_202_ACCEPTED)

        except Exception as e:
            logger.error(f'Aggregation failed for batch {batch_id_str}: {e}')
            raise HTTPException(status_code=500, detail=str(e))
