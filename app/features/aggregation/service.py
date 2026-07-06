import asyncio
from collections.abc import Awaitable, Callable
import csv
from datetime import datetime
from pathlib import Path
from typing import cast
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.informix_adapter import InformixSPINAdapter, SpinSessionResult
from app.core.database_main import main_db_manager
from app.core.logging import get_logger
from app.models.main_service.constants import NatTaskStatus
from app.models.main_service.models import NatBatch, NatTask

from .aggregator import ResultAggregator
from .client import NATClient
from .models import AggregationTask

logger = get_logger(__name__)

MAX_SPIN_TRANSFER_RETRIES = 3
SPIN_TRANSFER_RETRY_DELAY_SEC = 60


class AggregationService:
    """Бизнес-логика агрегации"""

    def __init__(self, db: AsyncSession | None, output_dir: Path):
        self.db = db
        self.output_dir = output_dir
        self.nat_client = NATClient()  # type: ignore[no-untyped-call]
        self.aggregator = ResultAggregator(output_dir)
        self.batch_id: str | None = None

    async def aggregate_batch(self, batch_id: str) -> dict[str, object]:
        logger.info(f'Starting aggregation for batch {batch_id}')

        async with main_db_manager.get_session() as db:
            agg_task = AggregationTask(nat_batch_id=batch_id, status='processing')
            db.add(agg_task)
            await db.commit()

            try:
                result = await db.execute(
                    select(NatBatch).where(NatBatch.id == UUID(batch_id))
                )
                batch = result.scalar_one_or_none()
                if not batch:
                    raise ValueError(f'NatBatch {batch_id} not found')

                tasks_result = await db.execute(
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

                agg_task.status = 'completed'
                agg_task.completed_at = datetime.utcnow()
                agg_task.output_file_path = cast(str, stats['output_path'])
                agg_task.total_lines = cast(int, stats['processed_lines'])
                await db.commit()

                return {
                    'status': 'success',
                    'batch_id': batch_id,
                    'files_count': len(all_file_urls),
                    'failed_downloads': failed_downloads,
                    'output_file': stats['output_path'],
                    'split_output_paths': stats.get('split_output_paths'),
                    'total_lines': stats['processed_lines'],
                }

            except Exception as e:
                logger.exception(f'Aggregation failed for batch {batch_id}: {e}')
                agg_task.status = 'failed'
                agg_task.error_message = str(e)
                await db.commit()
                raise

    async def update_task_status(self, batch_id: str, status: str) -> bool:
        """Обновляет статус задачи в БД."""
        if self.db is not None:
            result = await self.db.execute(
                update(AggregationTask)
                .where(AggregationTask.nat_batch_id == batch_id)
                .values(status=status)
            )
            return result.rowcount > 0  # type: ignore[attr-defined, no-any-return]
        else:
            async with main_db_manager.get_session() as db:
                result = await db.execute(
                    update(AggregationTask)
                    .where(AggregationTask.nat_batch_id == batch_id)
                    .values(status=status)
                )
                await db.commit()
                return result.rowcount > 0  # type: ignore[attr-defined, no-any-return]

    async def update_task_progress(
        self, batch_id: str, percent: int, matched: int | None = None, prefix: str = ''
    ) -> None:
        """Обновляет прогресс для polling."""
        update_data: dict[str, object] = {'progress_percent': percent}
        if matched is not None:
            update_data['matched_count'] = matched
        if prefix:
            logger.info(f'{prefix} Progress: {percent}%')

        if self.db is not None:
            await self.db.execute(
                update(AggregationTask)
                .where(AggregationTask.nat_batch_id == batch_id)
                .values(**update_data)
            )
        else:
            async with main_db_manager.get_session() as db:
                await db.execute(
                    update(AggregationTask)
                    .where(AggregationTask.nat_batch_id == batch_id)
                    .values(**update_data)
                )
                await db.commit()

    async def register_spin_transfer(
        self, batch_id: str, success: bool, error: str | None = None
    ) -> None:
        """Регистрирует факт передачи данных в СУБД SPIN3."""
        status = 'transferred_to_spin3' if success else 'spin3_transfer_failed'
        error_msg = error if error else None

        update_data = {'status': status}
        if error_msg:
            update_data['error_message'] = error_msg

        if self.db is not None:
            await self.db.execute(
                update(AggregationTask)
                .where(AggregationTask.nat_batch_id == batch_id)
                .values(**update_data)
            )
        else:
            async with main_db_manager.get_session() as db:
                await db.execute(
                    update(AggregationTask)
                    .where(AggregationTask.nat_batch_id == batch_id)
                    .values(**update_data)
                )
                await db.commit()

        logger.info(
            f'Registered SPIN3 transfer for batch {batch_id}: {status}'
            + (f' (error: {error})' if error else '')
        )

    async def aggregate_batch_with_progress(
        self,
        batch_id: str,
        on_progress: Callable[[int], Awaitable[None]] | None = None,
    ) -> dict[str, object]:
        """Агрегация с callback для обновления прогресса."""
        logger.info(f'Starting aggregation with progress tracking for batch {batch_id}')

        agg_task = await self._get_or_create_task(batch_id)

        try:
            await self._load_batch(batch_id)
            tasks = await self._load_completed_tasks(batch_id)
            file_urls = [t.file_url for t in tasks if t.file_url]

            if not file_urls:
                raise ValueError(f'No result files found for batch {batch_id}')

            file_contents: list[bytes] = []
            for i, url in enumerate(file_urls):
                content = await self.nat_client.download_file(url)
                file_contents.append(content)

                if on_progress:
                    percent = int((i + 1) / len(file_urls) * 30)
                    await on_progress(percent)  # type: ignore[arg-type]

            async def inner_progress_callback(p: int) -> None:
                if on_progress:
                    await on_progress(30 + int(p * 40))  # type: ignore[arg-type]

            stats = await self.aggregator.aggregate_files(
                batch_id=batch_id,
                file_contents=file_contents,
                on_progress=inner_progress_callback,
            )

            await self._save_task_result(agg_task, stats)

            if on_progress:
                await on_progress(100)  # type: ignore[arg-type]

            return {
                'status': 'success',
                'batch_id': batch_id,
                'output_file': stats['output_path'],
                'split_output_paths': stats.get('split_output_paths'),
                'total_lines': stats['processed_lines'],
            }

        except Exception:
            logger.exception(f'Aggregation failed for batch {batch_id}')
            raise

    async def match_with_spin3(
        self,
        input_file: str,
        batch_id: str,
        on_progress: Callable[[int, int | None], Awaitable[None]] | None = None,
    ) -> dict[str, object]:
        """Сопоставляет агрегированный NAT-файл с сессиями из SPIN3."""
        logger.info(f'Starting SPIN3 matching for batch {batch_id}')

        adapter = InformixSPINAdapter()
        reference_date = datetime.now()

        rows_with_region: list[tuple[str, int, str]] = []

        with open(input_file, encoding='utf-8-sig') as f:
            reader = csv.reader(f, delimiter=';')
            for row in reader:
                if len(row) >= 8:
                    try:
                        ts_str = row[0].strip()
                        ip = row[1].strip().strip('"')
                        region = row[7].strip().strip('"') if len(row) > 7 else '6'
                        dt = datetime.strptime(ts_str, '%Y-%m-%d %H:%M:%S')
                        unix_ts = int(dt.timestamp())
                        rows_with_region.append((ip, unix_ts, region))
                    except Exception as e:
                        logger.warning(f'Skipping malformed row: {row} ({e})')
                        continue

        if not rows_with_region:
            logger.warning(f'No valid rows found in {input_file}')
            return {'matched': 0, 'total': 0}

        total = len(rows_with_region)
        logger.info(f'Matching {total} records against SPIN3')

        ip_ts_region_map: dict[tuple[str, int], str] = {
            (ip, ts): region for ip, ts, region in rows_with_region
        }

        results: dict[tuple[str, int], tuple[SpinSessionResult | None, str]] = {}
        batch_size = 100

        for attempt in range(MAX_SPIN_TRANSFER_RETRIES):
            try:
                for i in range(0, len(rows_with_region), batch_size):
                    batch_pairs = [
                        (ip, ts) for ip, ts, _ in rows_with_region[i : i + batch_size]
                    ]

                    batch_results = adapter.find_sessions_by_ip_timestamp_batch(
                        ip_timestamp_pairs=batch_pairs,
                        reference_date=reference_date,
                        lookback_days=4,
                    )

                    for key, session in batch_results.items():
                        region = ip_ts_region_map.get(key, '6')
                        results[key] = (session, region)

                    if on_progress and i % (batch_size * 10) == 0:
                        percent = 70 + int((i + len(batch_pairs)) / total * 30)
                        matched = len([r for r, _ in results.values() if r])
                        await on_progress(percent, matched)

                break

            except Exception as e:
                logger.warning(
                    f'SPIN3 matching attempt {attempt + 1}/{MAX_SPIN_TRANSFER_RETRIES} failed: {e}'
                )
                if attempt < MAX_SPIN_TRANSFER_RETRIES - 1:
                    logger.info(
                        f'Retrying in {SPIN_TRANSFER_RETRY_DELAY_SEC} seconds...'
                    )
                    await asyncio.sleep(SPIN_TRANSFER_RETRY_DELAY_SEC)
                else:
                    error_msg = f'Failed to match with SPIN3 after {MAX_SPIN_TRANSFER_RETRIES} attempts: {e}'
                    logger.error(error_msg)
                    await self.register_spin_transfer(
                        batch_id, success=False, error=error_msg
                    )
                    raise

        if on_progress:
            matched_count = len([r for r, _ in results.values() if r])
            await on_progress(100, matched_count)

        output_file = input_file.replace('.csv', '_spin_matched.csv')
        with open(output_file, 'w', encoding='cp1251', newline='') as f:
            writer = csv.writer(f, delimiter=';')
            for session, region in results.values():
                if session:
                    if not all(
                        [
                            session.get('login'),
                            session.get('framed_ip'),
                            session.get('timestamp'),
                            session.get('status_type'),
                            session.get('station_id'),
                        ]
                    ):
                        logger.warning(f'Skipping incomplete session record: {session}')
                        continue

                    writer.writerow(
                        [
                            session['login'],
                            session['framed_ip'],
                            session['timestamp'],
                            session['status_type'],
                            session['station_id'],
                            region,
                            '',
                        ]
                    )

        matched_count = len([r for r, _ in results.values() if r])
        logger.info(f'SPIN3 matching completed: {matched_count}/{total} matched')

        await self.register_spin_transfer(batch_id, success=True)

        output_file_path = Path(output_file)
        if output_file_path.exists():
            with open(output_file_path, encoding='cp1251') as f:
                final_line_count = sum(1 for _ in f)
            skipped_count = matched_count - final_line_count
            logger.info(
                f'Output file written: {final_line_count} records '
                f'({skipped_count} skipped due to validation)'
            )

        return {
            'matched': matched_count,
            'total': total,
            'output_file': output_file,
            'written_count': final_line_count,
            'skipped_count': skipped_count,
        }

    async def finalize_task(self, batch_id: str, result: dict[str, object]) -> None:
        """Финализирует успешную задачу."""
        output_file = result.get('output_file')
        total_lines = result.get('total_lines')

        output_file_str: str | None = None
        if isinstance(output_file, str):
            output_file_str = output_file
        elif output_file is not None:
            output_file_str = str(output_file)

        total_lines_int: int = 0
        if isinstance(total_lines, int):
            total_lines_int = total_lines
        elif total_lines is not None:
            try:
                total_lines_int = int(str(total_lines))
            except (ValueError, TypeError):
                total_lines_int = 0

        if self.db is not None:
            await self.db.execute(
                update(AggregationTask)
                .where(AggregationTask.nat_batch_id == batch_id)
                .values(
                    status='completed',
                    completed_at=datetime.utcnow(),
                    output_file_path=output_file_str,
                    total_lines=total_lines_int,
                )
            )
        else:
            async with main_db_manager.get_session() as db:
                await db.execute(
                    update(AggregationTask)
                    .where(AggregationTask.nat_batch_id == batch_id)
                    .values(
                        status='completed',
                        completed_at=datetime.utcnow(),
                        output_file_path=output_file_str,
                        total_lines=total_lines_int,
                    )
                )
                await db.commit()

    async def fail_task(self, batch_id: str, error: str) -> None:
        """Помечает задачу как failed."""
        if self.db is not None:
            await self.db.execute(
                update(AggregationTask)
                .where(AggregationTask.nat_batch_id == batch_id)
                .values(
                    status='failed',
                    completed_at=datetime.utcnow(),
                    error_message=error,
                )
            )
        else:
            async with main_db_manager.get_session() as db:
                await db.execute(
                    update(AggregationTask)
                    .where(AggregationTask.nat_batch_id == batch_id)
                    .values(
                        status='failed',
                        completed_at=datetime.utcnow(),
                        error_message=error,
                    )
                )
                await db.commit()

    async def _get_or_create_task(self, batch_id: str) -> AggregationTask:
        async with main_db_manager.get_session() as db:
            result = await db.execute(
                select(AggregationTask).where(AggregationTask.nat_batch_id == batch_id)
            )
            task = result.scalar_one_or_none()
            if not task:
                task = AggregationTask(nat_batch_id=batch_id, status='pending')
                db.add(task)
                await db.commit()
            return task

    async def _load_batch(self, batch_id: str) -> NatBatch:
        async with main_db_manager.get_session() as db:
            result = await db.execute(
                select(NatBatch).where(NatBatch.id == UUID(batch_id))
            )
            batch = result.scalar_one_or_none()
            if not batch:
                raise ValueError(f'NatBatch {batch_id} not found')
            return batch

    async def _load_completed_tasks(self, batch_id: str) -> list[NatTask]:
        async with main_db_manager.get_session() as db:
            result = await db.execute(
                select(NatTask).where(
                    NatTask.batch_id == UUID(batch_id),
                    NatTask.status == NatTaskStatus.COMPLETED,
                )
            )
            return list(result.scalars().all())

    async def _save_task_result(
        self, task: AggregationTask, stats: dict[str, object]
    ) -> None:
        if self.db is not None:
            task.output_file_path = cast(str, stats['output_path'])
            task.total_lines = cast(int, stats['processed_lines'])
            await self.db.commit()
        else:
            async with main_db_manager.get_session() as db:
                result = await db.execute(
                    select(AggregationTask).where(
                        AggregationTask.nat_batch_id == task.nat_batch_id
                    )
                )
                existing = result.scalar_one_or_none()
                if existing:
                    existing.output_file_path = cast(str, stats['output_path'])
                    existing.total_lines = cast(int, stats['processed_lines'])
                    await db.commit()
