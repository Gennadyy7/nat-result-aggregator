import asyncio
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
import uvicorn

from app.core.config import settings
from app.core.database import informix_manager
from app.core.database_main import main_db_manager
from app.core.logging import get_logger, setup_logging
from app.features.aggregation.router import router as aggregation_router
from app.features.spin.router import router

logger = get_logger(__name__)

app = FastAPI(
    title='SPIN Service',
    description='Сервис для работы с SPIN3 (Informix)',
    version='0.1.0',
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=['*'],
    allow_methods=['*'],
    allow_headers=['*'],
)

app.include_router(router)
app.include_router(aggregation_router)


TEST_FILES_DIR = Path('/app/data/test_files')
TEST_FILES_DIR.mkdir(parents=True, exist_ok=True)
app.mount('/test-files', StaticFiles(directory=str(TEST_FILES_DIR)), name='test-files')


@app.on_event('startup')
async def startup_event() -> None:
    setup_logging()
    logger.info('Starting SPIN Service')
    await asyncio.to_thread(informix_manager.init)
    await main_db_manager.init()


@app.on_event('shutdown')
async def shutdown_event() -> None:
    logger.info('Shutting down SPIN Service')
    await asyncio.to_thread(informix_manager.close)
    await main_db_manager.close()


@app.get('/')
def root() -> dict[str, str]:
    return {
        'service': 'spin-service',
        'docs': '/docs',
        'health': '/spin/health',
    }


def main() -> None:
    logger.info(f'Starting on {settings.APP_HOST}:{settings.APP_PORT}')
    uvicorn.run(
        'app.main:app',
        host=settings.APP_HOST,
        port=settings.APP_PORT,
        reload=False,
        log_level=settings.LOG_LEVEL.lower(),
    )


if __name__ == '__main__':
    main()
