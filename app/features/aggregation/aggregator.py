import asyncio
import csv
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

from app.core.logging import get_logger

logger = get_logger(__name__)
BELARUS_TZ = timezone(timedelta(hours=3))

MAX_FILE_SIZE_BYTES = 300 * 1024 * 1024
CHUNK_SIZE_BYTES = 250 * 1024 * 1024
MAX_CHUNKS = 10

IP_FIELD_INDICES_8 = (1, 2, 5)
IP_FIELD_INDICES_6 = (2, 3, 4)


class ResultAggregator:
    def __init__(self, output_dir: Path) -> None:
        self.output_dir = output_dir
        self.output_dir.mkdir(parents=True, exist_ok=True)

    def sanitize_aggregated_file(self, input_path: Path) -> Path:
        """
        Пропускает невалидные строки (как _correct_line при агрегации)
        и перезаписывает файл только валидными строками.
        """
        raw = input_path.read_bytes()
        try:
            text_content = raw.decode('utf-8')
        except UnicodeDecodeError:
            text_content = raw.decode('cp1251')

        total_lines = 0
        processed_lines = 0
        temp_path = input_path.with_name(
            f'{input_path.stem}.sanitizing{input_path.suffix}'
        )

        with open(temp_path, 'w', encoding='utf-8-sig', newline='') as outfile:
            writer = csv.writer(
                outfile,
                delimiter=';',
                quoting=csv.QUOTE_MINIMAL,
            )

            for line in text_content.splitlines():
                total_lines += 1
                corrected_row = self._correct_line(line.strip())
                if corrected_row is not None:
                    writer.writerow(corrected_row)
                    processed_lines += 1

        if processed_lines == 0 and total_lines > 0:
            temp_path.unlink(missing_ok=True)
            self._raise_if_no_valid_lines(
                processed_lines, total_lines, source=input_path.name
            )

        temp_path.replace(input_path)
        logger.info(
            f'Sanitized {input_path.name}: {processed_lines}/{total_lines} lines kept'
        )
        return input_path

    def _raise_if_no_valid_lines(
        self,
        processed_lines: int,
        total_lines: int,
        *,
        source: str,
    ) -> None:
        if processed_lines == 0:
            raise ValueError(f'No valid lines in {source} (0/{total_lines} processed)')

    async def aggregate_files(
        self,
        batch_id: str,
        file_contents: list[bytes],
    ) -> dict[str, object]:
        """Async-обёртка: синхронный I/O выполняется в отдельном потоке."""
        return await asyncio.to_thread(
            self._aggregate_files_sync, batch_id, file_contents
        )

    def _aggregate_files_sync(
        self,
        batch_id: str,
        file_contents: list[bytes],
    ) -> dict[str, object]:
        logger.info(f'Starting aggregation for batch {batch_id}')

        timestamp = datetime.now(UTC).strftime('%Y%m%d_%H%M%S')
        output_path = self.output_dir / f'aggregated_{batch_id}_{timestamp}.csv'

        total_lines, processed_lines = self._write_aggregated_csv(
            output_path, file_contents
        )

        if processed_lines == 0 and total_lines > 0:
            output_path.unlink(missing_ok=True)
            self._raise_if_no_valid_lines(
                processed_lines,
                total_lines,
                source=f'batch {batch_id}',
            )

        file_size = output_path.stat().st_size
        split_result = self._split_if_oversized(output_path, batch_id, timestamp)

        stats: dict[str, object] = {
            'output_path': str(output_path) if not split_result else None,
            'split_output_paths': split_result.get('chunks') if split_result else None,
            'total_lines': total_lines,
            'processed_lines': processed_lines,
            'file_size_bytes': file_size,
            'file_size_mb': file_size / 1024 / 1024,
            'was_split': split_result is not None,
        }

        split_info = self._format_split_info(split_result)
        logger.info(
            f'Aggregation complete: {processed_lines}/{total_lines} lines, '
            f'{stats["file_size_mb"]:.2f} MB{split_info}'
        )

        return stats

    def _write_aggregated_csv(
        self,
        output_path: Path,
        file_contents: list[bytes],
    ) -> tuple[int, int]:
        total_lines = 0
        processed_lines = 0

        with open(output_path, 'w', encoding='utf-8-sig', newline='') as outfile:
            writer = csv.writer(
                outfile,
                delimiter=';',
                quoting=csv.QUOTE_MINIMAL,
            )

            for i, content in enumerate(file_contents):
                logger.info(f'Processing file {i + 1}/{len(file_contents)}')
                text_content = self._decode_file_content(content)

                for line in text_content.splitlines():
                    total_lines += 1
                    corrected_row = self._correct_line(line.strip())
                    if corrected_row is not None:
                        writer.writerow(corrected_row)
                        processed_lines += 1

        return total_lines, processed_lines

    @staticmethod
    def _decode_file_content(content: bytes) -> str:
        try:
            return content.decode('utf-8')
        except UnicodeDecodeError:
            return content.decode('cp1251')

    def _split_if_oversized(
        self,
        output_path: Path,
        batch_id: str,
        timestamp: str,
    ) -> dict[str, object] | None:
        file_size = output_path.stat().st_size
        if file_size <= MAX_FILE_SIZE_BYTES:
            return None

        logger.warning(
            f'FILE SIZE EXCEEDED: {output_path.name} = {file_size / 1024 / 1024:.2f} MB '
            f'(limit: {MAX_FILE_SIZE_BYTES / 1024 / 1024:.0f} MB). Splitting into parts...'
        )

        split_result = self._split_large_file(
            input_path=output_path,
            batch_id=batch_id,
            timestamp=timestamp,
        )

        if not split_result.get('success'):
            logger.error(
                f'FILE SPLIT FAILED: {split_result.get("error", "Unknown error")}'
            )
            return split_result

        chunks = split_result.get('chunks', [])
        if not isinstance(chunks, list):
            logger.error('FILE SPLIT FAILED: chunks is not a list')
            return split_result

        logger.info(
            f'FILE SPLIT COMPLETE: {output_path.name} → {len(chunks)} parts:\n'
            + '\n'.join(
                f'   • {Path(c).name} ({Path(c).stat().st_size / 1024 / 1024:.2f} MB)'
                for c in chunks
            )
        )
        output_path.unlink(missing_ok=True)
        return split_result

    @staticmethod
    def _format_split_info(split_result: dict[str, object] | None) -> str:
        if not split_result or not split_result.get('success'):
            return ''
        chunks = split_result.get('chunks')
        if not isinstance(chunks, list):
            return ''
        return f' | Split into {len(chunks)} parts'

    def prepare_paths_for_matching(
        self,
        input_path: Path,
        batch_id: str,
    ) -> list[str]:
        """
        Готовит пути для SPIN: при размере > 300 MB режет файл на части
        (та же логика, что после агрегации NAT).
        """
        if not input_path.exists():
            raise FileNotFoundError(f'Input file not found: {input_path}')

        sanitized_path = self.sanitize_aggregated_file(input_path)

        file_size = sanitized_path.stat().st_size
        if file_size <= MAX_FILE_SIZE_BYTES:
            return [str(input_path)]

        logger.warning(
            f'FILE SIZE EXCEEDED: {input_path.name} = {file_size / 1024 / 1024:.2f} MB '
            f'(limit: {MAX_FILE_SIZE_BYTES / 1024 / 1024:.0f} MB). Splitting into parts...'
        )

        timestamp = datetime.now(UTC).strftime('%Y%m%d_%H%M%S')
        split_result = self._split_large_file(
            input_path=input_path,
            batch_id=batch_id,
            timestamp=timestamp,
        )

        if not split_result.get('success'):
            raise ValueError(
                f'Failed to split large file: {split_result.get("error", "unknown")}'
            )

        chunks = split_result.get('chunks', [])
        if not isinstance(chunks, list) or not chunks:
            raise ValueError('File split produced no chunks')

        chunk_paths = [str(c) for c in chunks if isinstance(c, str)]
        if not chunk_paths:
            raise ValueError('File split produced no valid chunk paths')

        logger.info(
            f'FILE SPLIT COMPLETE: {input_path.name} → {len(chunk_paths)} parts:\n'
            + '\n'.join(
                f'   • {Path(c).name} ({Path(c).stat().st_size / 1024 / 1024:.2f} MB)'
                for c in chunk_paths
            )
        )
        input_path.unlink(missing_ok=True)
        return chunk_paths

    def _split_large_file(
        self,
        input_path: Path,
        batch_id: str,
        timestamp: str,
    ) -> dict[str, object]:
        """
        Разбивает большой CSV-файл на части.
        Возвращает dict с информацией о разбиении.
        """
        try:
            chunks: list[str] = []
            chunk_index = 0
            current_chunk_size = 0
            current_chunk_lines: list[list[str]] = []

            with open(input_path, encoding='utf-8-sig') as infile:
                reader = csv.reader(infile, delimiter=';')

                for row in reader:
                    current_chunk_lines.append(row)
                    current_chunk_size += (
                        sum(len(str(field)) for field in row) * 2 + len(row) * 2
                    )

                    if current_chunk_size >= CHUNK_SIZE_BYTES:
                        chunk_path = self._save_chunk(
                            batch_id=batch_id,
                            timestamp=timestamp,
                            chunk_index=chunk_index,
                            lines=current_chunk_lines,
                        )
                        chunks.append(str(chunk_path))
                        logger.debug(
                            f'Created chunk {chunk_index + 1}: {Path(chunk_path).name}'
                        )

                        chunk_index += 1
                        if chunk_index >= MAX_CHUNKS:
                            logger.warning(f'Max chunks ({MAX_CHUNKS}) reached')
                            break

                        current_chunk_lines = []
                        current_chunk_size = 0

                if current_chunk_lines and chunk_index < MAX_CHUNKS:
                    chunk_path = self._save_chunk(
                        batch_id=batch_id,
                        timestamp=timestamp,
                        chunk_index=chunk_index,
                        lines=current_chunk_lines,
                    )
                    chunks.append(str(chunk_path))
                    logger.debug(
                        f'Created final chunk {chunk_index + 1}: {Path(chunk_path).name}'
                    )

            if not chunks:
                return {'success': False, 'error': 'No chunks created'}

            return {
                'success': True,
                'original_file': str(input_path),
                'original_size_mb': input_path.stat().st_size / 1024 / 1024,
                'chunks': chunks,
                'chunk_count': len(chunks),
            }

        except Exception as e:
            logger.error(f'Failed to split file {input_path}: {e}', exc_info=True)
            return {'success': False, 'error': str(e)}

    def _save_chunk(
        self,
        batch_id: str,
        timestamp: str,
        chunk_index: int,
        lines: list[list[str]],
    ) -> Path:
        """Сохраняет одну часть файла."""
        chunk_filename = (
            f'aggregated_{batch_id}_{timestamp}_part{chunk_index + 1:02d}.csv'
        )
        chunk_path = self.output_dir / chunk_filename

        with open(chunk_path, 'w', encoding='cp1251', newline='') as outfile:
            writer = csv.writer(outfile, delimiter=';', quoting=csv.QUOTE_MINIMAL)
            for row in lines:
                writer.writerow(row)

        return chunk_path

    @staticmethod
    def _reformat_timestamp(ts_str: str) -> str:
        """
        Преобразует дату из формата YYYY-MM-DD HH:MM:SS
        в формат DD.MM.YYYY HH:MM:SS (как в SPIN).
        Если дата уже в нужном формате — возвращает как есть.
        """
        ts_str = ts_str.strip()
        if not ts_str:
            return ts_str
        if len(ts_str) == 19 and ts_str[2] == '.' and ts_str[5] == '.':
            return ts_str
        try:
            dt = datetime.strptime(ts_str, '%Y-%m-%d %H:%M:%S')
            dt = dt.replace(tzinfo=BELARUS_TZ)
            return dt.strftime('%d.%m.%Y %H:%M:%S')
        except ValueError:
            return ts_str

    def _correct_line(self, line: str) -> list[str] | None:
        if not line:
            return None

        original_line = line
        line = line.replace('start/', '').replace('START/', '')
        if line != original_line:
            logger.debug(f'Corrected service marker in line: {original_line[:50]}...')

        parts = line.split(';')

        if len(parts) == 8:
            ip_indices = IP_FIELD_INDICES_8
            min_fields = 8
        elif len(parts) == 6:
            ip_indices = IP_FIELD_INDICES_6
            min_fields = 6
        else:
            logger.warning(f'Unknown format ({len(parts)} fields): {line[:100]}')
            return None

        if len(parts) < min_fields:
            logger.warning(
                f'Too few fields (expected {min_fields}, got {len(parts)}): {line[:100]}'
            )
            return None

        for i, part in enumerate(parts):
            if i in ip_indices and not part.strip().strip('"'):
                logger.debug(f'Empty IP field at position {i} in line: {line[:50]}...')

        corrected_parts: list[str] = []
        for i, part in enumerate(parts):
            cleaned = part.strip().strip('"')
            if i == 0:
                cleaned = self._reformat_timestamp(cleaned)

            if i in ip_indices and not cleaned:
                cleaned = '0'

            corrected_parts.append(cleaned)

        return corrected_parts
