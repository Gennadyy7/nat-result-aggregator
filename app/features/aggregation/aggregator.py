from collections.abc import Awaitable, Callable
import csv
from datetime import datetime
from pathlib import Path

from app.core.logging import get_logger

logger = get_logger(__name__)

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

        stats = {
            'output_path': str(output_path),
            'total_lines': total_lines,
            'processed_lines': processed_lines,
            'file_size_bytes': file_size,
            'file_size_mb': file_size / 1024 / 1024,
        }

        logger.info(
            f'Aggregation complete: {processed_lines}/{total_lines} lines, '
            f'{stats["file_size_mb"]:.2f} MB'
        )

        return stats

    def _correct_line(self, line: str) -> list[str] | None:
        if not line:
            return None

        line = line.replace('start/', '').replace('START/', '')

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

        corrected_parts: list[str] = []
        for i, part in enumerate(parts):
            cleaned = part.strip().strip('"')

            if i in ip_indices and not cleaned:
                cleaned = '0'

            corrected_parts.append(cleaned)

        return corrected_parts
