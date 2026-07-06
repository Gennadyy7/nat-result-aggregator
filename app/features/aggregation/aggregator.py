from collections.abc import Awaitable, Callable
import csv
from datetime import datetime
from pathlib import Path

from app.core.logging import get_logger

logger = get_logger(__name__)

MAX_FILE_SIZE_BYTES = 300 * 1024 * 1024
CHUNK_SIZE_BYTES = 250 * 1024 * 1024
MAX_CHUNKS = 10

IP_FIELD_INDICES_8 = (1, 2, 5)
IP_FIELD_INDICES_6 = (2, 3, 4)


class ResultAggregator:
    def __init__(self, output_dir: Path) -> None:
        self.output_dir = output_dir
        self.output_dir.mkdir(parents=True, exist_ok=True)

    async def aggregate_files(
        self,
        batch_id: str,
        file_contents: list[bytes],
        on_progress: Callable[[int], Awaitable[None]] | None = None,
    ) -> dict[str, object]:
        logger.info(f'Starting aggregation for batch {batch_id}')

        timestamp = datetime.utcnow().strftime('%Y%m%d_%H%M%S')
        output_filename = f'aggregated_{batch_id}_{timestamp}.csv'
        output_path = self.output_dir / output_filename

        total_lines = 0
        processed_lines = 0
        total_files = len(file_contents)

        with open(output_path, 'w', encoding='utf-8-sig', newline='') as outfile:
            writer = csv.writer(
                outfile,
                delimiter=';',
                quoting=csv.QUOTE_MINIMAL,
            )

            for i, content in enumerate(file_contents):
                logger.info(f'Processing file {i + 1}/{len(file_contents)}')

                try:
                    text_content = content.decode('utf-8')
                except UnicodeDecodeError:
                    text_content = content.decode('cp1251')

                for line in text_content.splitlines():
                    total_lines += 1
                    corrected_row = self._correct_line(line.strip())
                    if corrected_row is not None:
                        writer.writerow(corrected_row)
                        processed_lines += 1

                if on_progress:
                    percent = int((i + 1) / total_files * 100)
                    await on_progress(percent)

        file_size = output_path.stat().st_size
        split_result: dict[str, object] | None = None

        if file_size > MAX_FILE_SIZE_BYTES:
            logger.warning(
                f'FILE SIZE EXCEEDED: {output_path.name} = {file_size / 1024 / 1024:.2f} MB '
                f'(limit: {MAX_FILE_SIZE_BYTES / 1024 / 1024:.0f} MB). Splitting into parts...'
            )

            split_result = self._split_large_file(
                input_path=output_path,
                batch_id=batch_id,
                timestamp=timestamp,
            )

            if split_result and split_result.get('success'):
                chunks = split_result.get('chunks', [])
                if isinstance(chunks, list):
                    logger.info(
                        f'FILE SPLIT COMPLETE: {output_path.name} → {len(chunks)} parts:\n'
                        + '\n'.join(
                            f'   • {Path(c).name} ({Path(c).stat().st_size / 1024 / 1024:.2f} MB)'
                            for c in chunks
                        )
                    )
                    output_path.unlink(missing_ok=True)
                else:
                    logger.error('FILE SPLIT FAILED: chunks is not a list')
            else:
                logger.error(
                    f'FILE SPLIT FAILED: {split_result.get("error", "Unknown error")}'
                )

        stats: dict[str, object] = {
            'output_path': str(output_path) if not split_result else None,
            'split_output_paths': split_result.get('chunks') if split_result else None,
            'total_lines': total_lines,
            'processed_lines': processed_lines,
            'file_size_bytes': file_size,
            'file_size_mb': file_size / 1024 / 1024,
            'was_split': split_result is not None,
        }

        split_info = ''
        if split_result and split_result.get('success'):
            chunks = split_result.get('chunks')
            if isinstance(chunks, list):
                split_info = f' | Split into {len(chunks)} parts'

        logger.info(
            f'Aggregation complete: {processed_lines}/{total_lines} lines, '
            f'{stats["file_size_mb"]:.2f} MB{split_info}'
        )

        return stats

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

            if i in ip_indices and not cleaned:
                cleaned = '0'

            corrected_parts.append(cleaned)

        return corrected_parts
