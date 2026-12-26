from __future__ import annotations

import threading
import time
from typing import TYPE_CHECKING

from app.core.config import settings
from app.core.logging import get_logger

if TYPE_CHECKING:
    import jaydebeapi  # type: ignore[import-untyped]

logger = get_logger(__name__)

JDBC_DRIVER_JARS = [
    '/opt/jdbc/jdbc-4.50.10.jar',
    '/opt/jdbc/mongo-java-driver-3.12.14.jar',
]
JDBC_DRIVER_CLASS = 'com.informix.jdbc.IfxDriver'


class InformixManager:
    def __init__(self) -> None:
        self._conn: jaydebeapi.Connection | None = None
        self._lock = threading.Lock()

    def _get_jdbc_url(self) -> str:
        return (
            f'jdbc:informix-sqli://{settings.INFORMIX_HOST}:{settings.INFORMIX_PORT}/'
            f'{settings.INFORMIX_DATABASE}:'
            f'INFORMIXSERVER={settings.INFORMIX_SERVER_NAME};'
            f'DB_LOCALE=ru_ru.CP1251;'
            f'DELIMIDENT=Y'
        )

    def init(self, max_retries: int = 30, retry_delay: float = 2) -> None:
        if self._conn is not None:
            return

        import jaydebeapi  # type: ignore[import-untyped]  # noqa: PLC0415  # lazy: JVM не нужен при импорте модуля

        jdbc_url = self._get_jdbc_url()

        logger.info('JDBC URL: {}', jdbc_url)
        logger.info('JDBC JARs: {}', JDBC_DRIVER_JARS)

        for attempt in range(1, max_retries + 1):
            try:
                logger.info(
                    f'Connecting to Informix (attempt {attempt}/{max_retries})...'
                )
                conn = jaydebeapi.connect(
                    JDBC_DRIVER_CLASS,
                    jdbc_url,
                    [settings.INFORMIX_USER, settings.INFORMIX_PASSWORD],
                    JDBC_DRIVER_JARS,
                )

                if conn is not None:
                    conn.jconn.setAutoCommit(True)
                self._conn = conn
                logger.info('Successfully connected to Informix SPIN3 database')
                return
            except Exception as e:
                logger.warning(f'Attempt {attempt} failed: {e}')
                if attempt < max_retries:
                    time.sleep(retry_delay)

        raise RuntimeError('Failed to connect to Informix after multiple attempts')

    def _is_connection_alive(self) -> bool:
        if self._conn is None:
            return False
        try:
            cursor = self._conn.cursor()
            try:
                cursor.execute('SELECT 1 FROM systables WHERE tabid = 1')
                cursor.fetchone()
                return True
            finally:
                cursor.close()
        except Exception as e:
            logger.warning(f'Informix connection health check failed: {e}')
            return False

    def close(self) -> None:
        if self._conn:
            self._conn.close()
            self._conn = None
            logger.info('Disconnected from Informix')

    def get_connection(self) -> jaydebeapi.Connection:
        with self._lock:
            if self._conn is not None and not self._is_connection_alive():
                logger.warning('Informix connection is dead, reconnecting...')
                self.close()
            if self._conn is None:
                logger.info('Informix connection is missing, reconnecting...')
                # Короткий бюджет для request-пути: healthcheck и запросы не
                # должны блокироваться на 60 с (терпеливый retry — только на старте).
                self.init(max_retries=2, retry_delay=1)
            if self._conn is None:
                raise RuntimeError('Failed to establish Informix connection')
            return self._conn


informix_manager = InformixManager()
