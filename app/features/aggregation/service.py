import asyncio
from collections.abc import Sequence
import csv
from datetime import UTC, datetime, timedelta, timezone
from io import StringIO
from pathlib import Path
from typing import Protocol, cast
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.informix_adapter import InformixSPINAdapter, SpinSessionResult
from app.core.config import settings
from app.core.database_main import main_db_manager
from app.core.logging import get_logger
from app.models.main_service.constants import NatTaskStatus
from app.models.main_service.models import NatBatch, NatTask

from .aggregator import ResultAggregator
from .client import NATClient
from .errors import to_user_error_message
from .models import AggregationTask

logger = get_logger(__name__)
BELARUS_TZ = timezone(timedelta(hours=3))

MAX_SPIN_TRANSFER_RETRIES = 3
SPIN_TRANSFER_RETRY_DELAY_SEC = 60


class _CsvWriterProtocol(Protocol):
    def writerow(self, row: Sequence[str]) -> None: ...


class AggregationService:
    """Бизнес-логика агрегации"""

    def __init__(self, db: AsyncSession | None, output_dir: Path):
        self.db = db
        self.output_dir = output_dir
        self.nat_client = NATClient()  # type: ignore[no-untyped-call]
        self.aggregator = ResultAggregator(output_dir)
        self.batch_id: UUID | None = None

    async def update_task_status(self, batch_id: UUID, status: str) -> bool:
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

    async def update_match_progress(
        self, batch_id: UUID, total: int, matched: int
    ) -> None:
        """Обновляет счетчики матчинга с SPIN3"""
        update_data = {
            'total_to_match': total,
            'matched_count': matched,
        }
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

    async def aggregate_batch_with_progress(self, batch_id: UUID) -> dict[str, object]:
        """Агрегация с callback для обновления прогресса."""
        logger.info(f'Starting aggregation with progress tracking for batch {batch_id}')

        agg_task = await self._get_or_create_task(batch_id)

        try:
            await self.update_task_status(batch_id, 'downloading')
            await self._load_batch(batch_id)
            tasks = await self._load_completed_tasks(batch_id)
            file_urls = [t.file_url for t in tasks if t.file_url]

            if not file_urls:
                raise ValueError(f'No result files found for batch {batch_id}')

            file_contents: list[bytes] = []
            for url in file_urls:
                content = await self.nat_client.download_file(url)
                file_contents.append(content)

            await self.update_task_status(batch_id, 'aggregating')
            stats = await self.aggregator.aggregate_files(
                batch_id=str(batch_id),
                file_contents=file_contents,
            )
            await self._save_task_result(agg_task, stats)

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
        batch_id: UUID,
    ) -> dict[str, object]:
        """Сопоставляет агрегированный NAT-файл с сессиями из SPIN3."""
        logger.info(f'Starting SPIN3 matching for batch {batch_id}')
        await self.update_task_status(batch_id, 'matching_spin')

        rows_with_region = self._parse_aggregated_rows(input_file)
        if not rows_with_region:
            logger.warning(
                f'No valid rows found in {input_file}: empty NAT result, '
                'completing with zero matches'
            )
            output_file = input_file.replace('.csv', '_spin_matched.csv')
            empty_results: dict[
                tuple[str, int], tuple[SpinSessionResult | None, str]
            ] = {}
            await asyncio.to_thread(
                self._write_spin_matched_csv,
                output_file,
                empty_results,
                rows_with_region=[],
                deduplicate=settings.SPIN_MATCH_DEDUPLICATE_OUTPUT,
            )
            return {
                'matched': 0,
                'total': 0,
                'output_file': output_file,
                'written_count': 0,
                'skipped_count': 0,
            }

        total = len(rows_with_region)
        await self.update_match_progress(batch_id, total=total, matched=0)
        logger.info(f'Matching {total} records against SPIN3')

        results = await self._match_rows_with_retries(rows_with_region)
        output_file = input_file.replace('.csv', '_spin_matched.csv')
        deduplicate = settings.SPIN_MATCH_DEDUPLICATE_OUTPUT
        written_count = await asyncio.to_thread(
            self._write_spin_matched_csv,
            output_file,
            results,
            rows_with_region=rows_with_region,
            deduplicate=deduplicate,
        )
        if deduplicate:
            matched_count = len([r for r, _ in results.values() if r])
        else:
            matched_count = sum(
                1
                for ip, ts, _region in rows_with_region
                if results.get((ip, ts), (None, ''))[0]
            )
        skipped_count = matched_count - written_count
        logger.info(f'SPIN3 matching completed: {matched_count}/{total} matched')
        logger.info(
            f'Output file written: {written_count} records '
            f'({skipped_count} skipped due to validation)'
        )

        return {
            'matched': matched_count,
            'total': total,
            'output_file': output_file,
            'written_count': written_count,
            'skipped_count': skipped_count,
        }

    @staticmethod
    def _parse_aggregated_rows(input_file: str) -> list[tuple[str, int, str]]:
        raw = Path(input_file).read_bytes()
        text: str | None = None
        used_encoding: str | None = None
        for encoding in ('utf-8-sig', 'cp1251'):
            try:
                text = raw.decode(encoding)
                used_encoding = encoding
                break
            except UnicodeDecodeError:
                continue

        if text is None:
            raise ValueError(f'Unable to decode {input_file} as utf-8-sig or cp1251')

        logger.info(
            f'Reading aggregated file {Path(input_file).name} with encoding={used_encoding}'
        )

        rows_with_region: list[tuple[str, int, str]] = []
        reader = csv.reader(StringIO(text), delimiter=';')
        for row in reader:
            parsed = AggregationService._parse_aggregated_row(row)
            if parsed is not None:
                rows_with_region.append(parsed)
        return rows_with_region

    @staticmethod
    def _parse_aggregated_row(row: list[str]) -> tuple[str, int, str] | None:
        if len(row) >= 8:
            ts_index, ip_index, region_index = 0, 1, 7
        elif len(row) == 6:
            ts_index, ip_index, region_index = 0, 2, 5
        else:
            return None
        try:
            ts_str = row[ts_index].strip().lstrip('\ufeff')
            ip = row[ip_index].strip().strip('"')
            region = row[region_index].strip().strip('"')
            dt = None
            for fmt in ('%d.%m.%Y %H:%M:%S', '%Y-%m-%d %H:%M:%S'):
                try:
                    dt = datetime.strptime(ts_str, fmt)
                    break
                except ValueError:
                    continue
            if dt is None:
                logger.warning(f'Cannot parse timestamp "{ts_str}" in row: {row}')
                return None
            dt = dt.replace(tzinfo=BELARUS_TZ)
            return ip, int(dt.timestamp()), region
        except Exception as e:
            logger.warning(f'Skipping malformed row: {row} ({e})')
            return None

    async def _match_rows_with_retries(
        self,
        rows_with_region: list[tuple[str, int, str]],
    ) -> dict[tuple[str, int], tuple[SpinSessionResult | None, str]]:
        ip_ts_region_map: dict[tuple[str, int], str] = {
            (ip, ts): region for ip, ts, region in rows_with_region
        }
        results: dict[tuple[str, int], tuple[SpinSessionResult | None, str]] = {}
        batch_size = 100

        for attempt in range(MAX_SPIN_TRANSFER_RETRIES):
            try:
                await self._match_rows_once(
                    rows_with_region, ip_ts_region_map, results, batch_size
                )
                return results
            except Exception as e:
                logger.warning(
                    f'SPIN3 matching attempt {attempt + 1}/{MAX_SPIN_TRANSFER_RETRIES} failed: {e}'
                )
                if attempt < MAX_SPIN_TRANSFER_RETRIES - 1:
                    logger.info(
                        f'Retrying in {SPIN_TRANSFER_RETRY_DELAY_SEC} seconds...'
                    )
                    await asyncio.sleep(SPIN_TRANSFER_RETRY_DELAY_SEC)
                    continue
                error_msg = (
                    f'Failed to match with SPIN3 after {MAX_SPIN_TRANSFER_RETRIES} '
                    f'attempts: {e}'
                )
                logger.error(error_msg)
                raise Exception(error_msg)

        return results

    async def _match_rows_once(
        self,
        rows_with_region: list[tuple[str, int, str]],
        ip_ts_region_map: dict[tuple[str, int], str],
        results: dict[tuple[str, int], tuple[SpinSessionResult | None, str]],
        batch_size: int,
    ) -> None:
        adapter = InformixSPINAdapter()
        for i in range(0, len(rows_with_region), batch_size):
            chunk = rows_with_region[i : i + batch_size]
            batch_pairs = [(ip, ts) for ip, ts, _ in chunk]
            batch_regions = {(ip, ts): region for ip, ts, region in chunk}
            batch_results = await asyncio.to_thread(
                adapter.find_sessions_by_ip_timestamp_batch,
                ip_timestamp_pairs=batch_pairs,
                region_by_key=batch_regions,
            )
            for key, session in batch_results.items():
                region = ip_ts_region_map.get(key, '6')
                results[key] = (session, region)

    @staticmethod
    def _write_spin_matched_csv(
        output_file: str,
        results: dict[tuple[str, int], tuple[SpinSessionResult | None, str]],
        *,
        rows_with_region: list[tuple[str, int, str]],
        deduplicate: bool,
    ) -> int:
        """Синхронная запись итогового CSV; вызывается через asyncio.to_thread."""
        written_count = 0
        with open(output_file, 'w', encoding='cp1251', newline='') as f:
            writer = csv.writer(f, delimiter=';')
            if deduplicate:
                written_count = AggregationService._write_rows_deduplicated(
                    writer, results
                )
            else:
                written_count = AggregationService._write_rows_per_input(
                    writer, results, rows_with_region
                )
        return written_count

    @staticmethod
    def _write_rows_deduplicated(
        writer: _CsvWriterProtocol,
        results: dict[tuple[str, int], tuple[SpinSessionResult | None, str]],
    ) -> int:
        """Текущее поведение: одна строка на уникальную пару (IP, timestamp)."""
        written = 0
        for session, region in results.values():
            if not session:
                continue
            if not AggregationService._is_complete_session(session):
                logger.warning(f'Skipping incomplete session record: {session}')
                continue
            AggregationService._write_session_row(writer, session, region)
            written += 1
        return written

    @staticmethod
    def _write_rows_per_input(
        writer: _CsvWriterProtocol,
        results: dict[tuple[str, int], tuple[SpinSessionResult | None, str]],
        rows_with_region: list[tuple[str, int, str]],
    ) -> int:
        """Поведение старой системы: каждая входная строка получает запись."""
        written = 0
        for ip, ts, _input_region in rows_with_region:
            entry = results.get((ip, ts))
            if entry is None:
                continue
            session, region = entry
            if not session:
                continue
            if not AggregationService._is_complete_session(session):
                logger.warning(f'Skipping incomplete session record: {session}')
                continue
            AggregationService._write_session_row(writer, session, region)
            written += 1
        return written

    @staticmethod
    def _is_complete_session(session: SpinSessionResult) -> bool:
        return bool(
            session.get('login')
            and session.get('framed_ip')
            and session.get('timestamp')
            and session.get('status_type')
            and session.get('station_id')
        )

    @staticmethod
    def _write_session_row(
        writer: _CsvWriterProtocol,
        session: SpinSessionResult,
        region: str,
    ) -> None:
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

    async def get_task(self, batch_id: UUID) -> AggregationTask | None:
        """Возвращает AggregationTask по batch_id или None."""
        async with main_db_manager.get_session() as db:
            result = await db.execute(
                select(AggregationTask).where(AggregationTask.nat_batch_id == batch_id)
            )
            return result.scalar_one_or_none()

    @staticmethod
    def extract_aggregated_paths(
        output_files: list[dict[str, object]] | None,
    ) -> list[str]:
        """Достаёт aggregated_path из prefilled / итоговых output_files."""
        if not output_files:
            return []

        paths: list[str] = []
        for item in output_files:
            path = item.get('aggregated_path')
            if isinstance(path, str) and path.strip():
                paths.append(path.strip())
        return paths

    def resolve_under_output_dir(self, path_str: str) -> Path:
        """Проверяет, что путь существует и лежит внутри output_dir."""
        path = Path(path_str).resolve()
        output_resolved = self.output_dir.resolve()
        if not path.is_relative_to(output_resolved):
            raise ValueError(
                f'Path is outside output directory: {path_str} '
                f'(expected under {output_resolved})'
            )
        if not path.is_file():
            raise FileNotFoundError(f'Aggregated file not found: {path}')
        return path

    async def prepare_spin_input_paths(
        self,
        batch_id: UUID,
        source_paths: list[str],
    ) -> list[str]:
        """
        Готовит список файлов для SPIN (включая split >300 MB).
        При нескольких source_paths (уже parts) — без повторного split каждого,
        если каждый уже ≤ лимита.
        """
        prepared: list[str] = []
        for path_str in source_paths:
            resolved = self.resolve_under_output_dir(path_str)
            prepared.extend(
                self.aggregator.prepare_paths_for_matching(resolved, str(batch_id))
            )
        return prepared

    @staticmethod
    def count_csv_lines(file_path: str) -> int:
        raw = Path(file_path).read_bytes()
        for encoding in ('utf-8-sig', 'cp1251'):
            try:
                text = raw.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
        else:
            raise ValueError(f'Unable to decode {file_path} as utf-8-sig or cp1251')
        return sum(1 for line in text.splitlines() if line.strip())

    async def run_spin_matching_on_paths(
        self,
        batch_id: UUID,
        agg_paths: list[str],
        total_lines: int,
    ) -> None:
        """Сопоставляет список aggregated-файлов с SPIN и финализирует задачу."""
        if not agg_paths:
            raise ValueError('No aggregated paths for SPIN matching')

        output_files: list[dict[str, object]] = []
        total_matched = 0

        if total_lines == 0:
            # Пустой результат NAT: фиксируем нулевой прогресс, чтобы в API
            # было 0, а не null, и завершаем задачу как успешную.
            await self.update_match_progress(batch_id, total=0, matched=0)

        for index, file_path in enumerate(agg_paths, start=1):
            logger.info(f'→ Starting SPIN matching for: {Path(file_path).name}')

            spin_result = await self.match_with_spin3(
                input_file=file_path,
                batch_id=batch_id,
            )

            output_file_raw = spin_result.get('output_file')
            if not isinstance(output_file_raw, str) or not output_file_raw:
                raise ValueError(
                    f'SPIN matching produced no output file for {Path(file_path).name}'
                )

            matched_raw = spin_result.get('matched', 0)
            if isinstance(matched_raw, int):
                total_matched += matched_raw

            output_files.append(
                {
                    'index': index,
                    'aggregated_path': file_path,
                    'spin_matched_path': output_file_raw,
                }
            )
            logger.info(f'✓ Completed SPIN matching for: {Path(file_path).name}')

        await self.finalize_task(
            batch_id=batch_id,
            output_files=output_files,
            total_lines=total_lines,
            matched_count=total_matched,
        )

    async def finalize_task(
        self,
        batch_id: UUID,
        output_files: list[dict[str, object]],
        total_lines: int,
        matched_count: int,
    ) -> None:
        """Финализирует успешную задачу, сохраняя полный список output_files."""
        if not output_files:
            raise ValueError('output_files must not be empty on finalize')

        for i, item in enumerate(output_files):
            if item.get('index') is None:
                raise ValueError(f'output_files[{i}] missing index')
            if not item.get('aggregated_path') or not item.get('spin_matched_path'):
                raise ValueError(
                    f'output_files[{i}] must have aggregated_path and spin_matched_path'
                )

        update_data = {
            'status': 'completed',
            'completed_at': datetime.now(UTC),
            'output_files': output_files,
            'total_lines': total_lines,
            'matched_count': matched_count,
        }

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

    async def fail_task(self, batch_id: UUID, error: BaseException | str) -> None:
        """Помечает задачу как failed с пользовательским сообщением."""
        user_error_message = to_user_error_message(error)
        if self.db is not None:
            await self.db.execute(
                update(AggregationTask)
                .where(AggregationTask.nat_batch_id == batch_id)
                .values(
                    status='failed',
                    completed_at=datetime.now(UTC),
                    error_message=user_error_message,
                )
            )
        else:
            async with main_db_manager.get_session() as db:
                await db.execute(
                    update(AggregationTask)
                    .where(AggregationTask.nat_batch_id == batch_id)
                    .values(
                        status='failed',
                        completed_at=datetime.now(UTC),
                        error_message=user_error_message,
                    )
                )
                await db.commit()

    async def _get_or_create_task(self, batch_id: UUID) -> AggregationTask:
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

    async def _load_batch(self, batch_id: UUID) -> NatBatch:
        async with main_db_manager.get_session() as db:
            result = await db.execute(select(NatBatch).where(NatBatch.id == batch_id))
            batch = result.scalar_one_or_none()
            if not batch:
                raise ValueError(f'NatBatch {batch_id} not found')
            return batch

    async def _load_completed_tasks(self, batch_id: UUID) -> list[NatTask]:
        async with main_db_manager.get_session() as db:
            result = await db.execute(
                select(NatTask).where(
                    NatTask.batch_id == batch_id,
                    NatTask.status == NatTaskStatus.COMPLETED,
                )
            )
            return list(result.scalars().all())

    async def _save_task_result(
        self, task: AggregationTask, stats: dict[str, object]
    ) -> None:
        """Сохраняет прогресс после агрегации. Пути файлов пишутся только в finalize_task."""
        processed_lines = cast(int, stats['processed_lines'])

        if self.db is not None:
            task.total_lines = processed_lines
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
                    existing.total_lines = processed_lines
                    await db.commit()
