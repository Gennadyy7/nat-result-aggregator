from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import datetime

from sqlalchemy import DateTime, MetaData, func
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.core.config import settings
from app.core.logging import get_logger

logger = get_logger(__name__)

POSTGRES_INDEXES_NAMING_CONVENTION = {
    'ix': 'ix_%(column_0_label)s',
    'uq': 'uq_%(table_name)s_%(column_0_name)s',
    'ck': 'ck_%(table_name)s_%(constraint_name)s',
    'fk': 'fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s',
    'pk': 'pk_%(table_name)s',
}


class MainBase(DeclarativeBase):
    metadata = MetaData(naming_convention=POSTGRES_INDEXES_NAMING_CONVENTION)


class MainTimestampMixin:
    __abstract__ = True

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class MainDBManager:
    def __init__(self) -> None:
        self._engine: AsyncEngine | None = None
        self._session_factory: async_sessionmaker[AsyncSession] | None = None

    async def init(self) -> None:
        if self._engine is not None:
            return

        db_url = settings.MAIN_DB_URL
        password = settings.MAIN_DB_PASSWORD or ''
        logger.info(
            'Connecting to Main Service DB: {}',
            db_url.replace(password, '***') if password else db_url,
        )

        try:
            self._engine = create_async_engine(
                db_url,
                echo=settings.INFORMIX_ECHO,
                pool_pre_ping=True,
                pool_size=20,
                max_overflow=40,
                pool_recycle=3600,
                connect_args={
                    'timeout': 60,
                    'command_timeout': 120,
                },
            )

            self._session_factory = async_sessionmaker(
                self._engine,
                class_=AsyncSession,
                expire_on_commit=False,
                autoflush=False,
            )

            logger.info('Successfully connected to Main Service DB')
        except Exception as e:
            logger.error(f'Failed to connect to Main Service DB: {e}')
            raise

    async def close(self) -> None:
        if self._engine:
            await self._engine.dispose()
            self._engine = None
            self._session_factory = None
            logger.info('Disconnected from Main Service DB')

    @asynccontextmanager
    async def get_session(self) -> AsyncGenerator[AsyncSession, None]:
        if self._session_factory is None:
            logger.error('Main DB not initialized')
            raise RuntimeError('Main DB not initialized. Call init() first.')

        async with self._session_factory() as session:
            yield session

    @property
    def engine(self) -> AsyncEngine:
        if self._engine is None:
            raise RuntimeError('Main DB engine not initialized')
        return self._engine


main_db_manager = MainDBManager()
