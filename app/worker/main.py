import asyncio
from contextlib import suppress
import os
from pathlib import Path
import socket

from app.core.config import settings
from app.core.database import informix_manager
from app.core.database_main import main_db_manager
from app.core.logging import get_logger, setup_logging
from app.features.aggregation.worker import AggregationWorker

logger = get_logger(__name__)
OUTPUT_DIR = Path('/app/data/aggregated')


async def run_worker() -> None:
    worker_id = f'{socket.gethostname()}:{os.getpid()}'
    setup_logging()
    logger.info(f'Starting aggregation worker {worker_id}')

    await main_db_manager.init()
    await asyncio.to_thread(informix_manager.init)
    worker = AggregationWorker(OUTPUT_DIR, worker_id)

    try:
        while True:
            processed = await worker.run_once()
            if not processed:
                await asyncio.sleep(settings.WORKER_POLL_INTERVAL_SECONDS)
    finally:
        logger.info(f'Shutting down aggregation worker {worker_id}')
        await asyncio.to_thread(informix_manager.close)
        await main_db_manager.close()


def main() -> None:
    with suppress(KeyboardInterrupt):
        asyncio.run(run_worker())


if __name__ == '__main__':
    main()
