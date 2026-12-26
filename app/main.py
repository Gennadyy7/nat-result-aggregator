import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
import uvicorn

from app.core.config import settings
from app.core.database import informix_manager
from app.core.database_main import main_db_manager
from app.core.logging import get_logger, setup_logging
from app.features.aggregation.router import (
    debug_router as aggregation_debug_router,
    service_router as aggregation_service_router,
)
from app.features.spin.router import (
    protected_router as spin_protected_router,
    router as spin_router,
)

logger = get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    setup_logging()
    if not settings.KEYCLOAK_ENABLED:
        logger.warning(
            'KEYCLOAK_ENABLED=false: authentication is disabled, using local dev user'
        )
    logger.info('Starting SPIN Service')
    await asyncio.to_thread(informix_manager.init)
    await main_db_manager.init()
    yield
    logger.info('Shutting down SPIN Service')
    await asyncio.to_thread(informix_manager.close)
    await main_db_manager.close()


app = FastAPI(
    title='SPIN Service',
    description='Сервис для работы с SPIN3 (Informix)',
    version='0.1.0',
    lifespan=lifespan,
)

if settings.KEYCLOAK_ENABLED:
    from fastapi_keycloak_middleware import setup_keycloak_middleware

    from app.core.keycloak import get_keycloak_config, map_user

    setup_keycloak_middleware(
        app,
        keycloak_configuration=get_keycloak_config(),
        user_mapper=map_user,
        exclude_patterns=[
            '^/$',
            '/health',
            '/spin/health',
            '/docs',
            '/openapi.json',
        ],
        add_swagger_auth=True,
        swagger_openId_base_url=settings.KEYCLOAK_SWAGGER_BASE_URL,
    )

app.add_middleware(
    CORSMiddleware,
    allow_origins=['*'],
    allow_credentials=True,
    allow_methods=['*'],
    allow_headers=['*'],
)

app.include_router(spin_router)
app.include_router(spin_protected_router)
app.include_router(aggregation_debug_router)
app.include_router(aggregation_service_router)


if settings.ENABLE_TEST_FILES:
    TEST_FILES_DIR = Path('/app/data/test_files')
    TEST_FILES_DIR.mkdir(parents=True, exist_ok=True)
    app.mount(
        '/test-files', StaticFiles(directory=str(TEST_FILES_DIR)), name='test-files'
    )
    logger.info('Test files mounted at /test-files')


@app.get('/')
def root() -> dict[str, str]:
    return {
        'service': 'spin-service',
        'docs': '/docs',
        'liveness': '/health',
        'health': '/spin/health',
    }


@app.get('/health')
def health_check() -> dict[str, str]:
    """Liveness проба контейнера: процесс жив.

    Готовность Informix проверяется отдельно на /spin/health (readiness),
    чтобы недоступность внешней SPIN3 не красила контейнер как unhealthy.
    """
    return {'status': 'ok'}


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
