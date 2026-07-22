from pathlib import Path
from typing import cast
from uuid import UUID

from sqlalchemy import select

from app.core.database_main import main_db_manager
from app.core.logging import get_logger

from .models import AggregationTask
from .service import AggregationService

logger = get_logger(__name__)


async def process_aggregation(batch_id: UUID, output_dir: Path) -> None:
    service = AggregationService(None, output_dir)
    service.batch_id = batch_id

    agg_result = await service.aggregate_batch_with_progress(batch_id)
    aggregated_file = cast(str | None, agg_result.get('output_file'))
    split_files = cast(list[str] | None, agg_result.get('split_output_paths'))
    total_lines_raw = agg_result.get('total_lines', 0)
    total_lines = (
        int(total_lines_raw) if isinstance(total_lines_raw, (int, float, str)) else 0
    )

    if split_files:
        agg_paths = [path for path in split_files if isinstance(path, str)]
    elif aggregated_file:
        agg_paths = [aggregated_file]
    else:
        raise ValueError(f'No aggregated output file found for batch {batch_id}')

    logger.info(f'Processing {len(agg_paths)} aggregated file(s) for SPIN matching')
    await service.run_spin_matching_on_paths(batch_id, agg_paths, total_lines)


async def process_spin_match(batch_id: UUID, output_dir: Path) -> None:
    service = AggregationService(None, output_dir)
    service.batch_id = batch_id

    task = await service.get_task(batch_id)
    if task is None:
        raise ValueError(f'AggregationTask not found for batch {batch_id}')

    source_paths = AggregationService.extract_aggregated_paths(task.output_files)
    if not source_paths:
        raise ValueError(
            'AggregationTask.output_files has no aggregated_path for spin-match'
        )

    agg_paths = await service.prepare_spin_input_paths(batch_id, source_paths)
    total_lines = sum(AggregationService.count_csv_lines(path) for path in agg_paths)

    async with main_db_manager.get_session() as db:
        result = await db.execute(
            select(AggregationTask).where(AggregationTask.nat_batch_id == batch_id)
        )
        task_row = result.scalar_one_or_none()
        if task_row:
            task_row.output_files = [
                {
                    'index': index,
                    'aggregated_path': path,
                    'spin_matched_path': None,
                }
                for index, path in enumerate(agg_paths, start=1)
            ]
            task_row.total_lines = total_lines
            await db.commit()

    await service.run_spin_matching_on_paths(batch_id, agg_paths, total_lines)
