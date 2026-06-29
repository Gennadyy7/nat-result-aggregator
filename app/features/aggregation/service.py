from datetime import datetime
from pathlib import Path
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.models.main_service.constants import NatTaskStatus
from app.models.main_service.models import NatBatch, NatTask

from .aggregator import ResultAggregator
from .client import NATClient
from .models import AggregationTask

logger = get_logger(__name__)


class AggregationService:
    """Бизнес-логика агрегации"""

    def __init__(self, db: AsyncSession, output_dir: Path):
        self.db = db
        self.output_dir = output_dir
        self.nat_client = NATClient()  # type: ignore[no-untyped-call]
        self.aggregator = ResultAggregator(output_dir)

    async def aggregate_batch(self, batch_id: str) -> dict[str, object]:
        logger.info(f'Starting aggregation for batch {batch_id}')

        agg_task = AggregationTask(nat_batch_id=batch_id, status='processing')
        self.db.add(agg_task)
        await self.db.commit()

        try:
            result = await self.db.execute(
                select(NatBatch).where(NatBatch.id == UUID(batch_id))
            )
            batch = result.scalar_one_or_none()
            if not batch:
                raise ValueError(f'NatBatch {batch_id} not found')

            tasks_result = await self.db.execute(
                select(NatTask).where(
                    NatTask.batch_id == UUID(batch_id),
                    NatTask.status == NatTaskStatus.COMPLETED,
                )
            )
            tasks: list[NatTask] = list(tasks_result.scalars().all())

            if not tasks:
                raise ValueError(f'No completed tasks found for batch {batch_id}')

            all_file_urls: list[str] = [
                task.file_url for task in tasks if task.file_url
            ]

            if not all_file_urls:
                raise ValueError(
                    f'No result files (file_url) found for batch {batch_id}'
                )

            logger.info(f'Found {len(all_file_urls)} result files to download')

            file_contents: list[bytes] = []
            failed_downloads = 0

            for url in all_file_urls:
                try:
                    content = await self.nat_client.download_file(url)
                    file_contents.append(content)
                except Exception as e:
                    failed_downloads += 1
                    logger.error(f'Failed to download file {url}: {e}')

            if not file_contents:
                raise ValueError('No files downloaded successfully')

            stats = await self.aggregator.aggregate_files(
                batch_id=batch_id, file_contents=file_contents
            )

            agg_task.status = 'completed'  # type: ignore[assignment]
            agg_task.completed_at = datetime.utcnow()  # type: ignore[assignment]
            agg_task.output_file_path = stats['output_path']  # type: ignore[assignment]
            agg_task.total_lines = stats['processed_lines']  # type: ignore[assignment]
            await self.db.commit()

            return {
                'status': 'success',
                'batch_id': batch_id,
                'files_count': len(all_file_urls),
                'failed_downloads': failed_downloads,
                'output_file': stats['output_path'],
                'total_lines': stats['processed_lines'],
            }

        except Exception as e:
            logger.exception(f'Aggregation failed for batch {batch_id}: {e}')
            agg_task.status = 'failed'
            agg_task.error_message = str(e)
            await self.db.commit()
            raise
