from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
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
    """Владеет соединениями к Informix SPIN3.

    Два независимых канала:
    - probe-соединение для /spin/health (валидируется всегда, переподключается
      с коротким бюджетом; не зависит от нагрузки запросов);
    - bounded-пул для запросов адаптера: эксклюзивная выдача через
      ``connection()``, валидация при выдаче (для «остывших» соединений),
      пересоздание мёртвых, recycle по возрасту, закрытие на shutdown.

    Feature-flag ``INFORMIX_POOL_ENABLED=false`` переключает запросы на одно
    общее соединение под coarse-lock (консервативный режим без пула).
    """

    def __init__(self) -> None:
        self._probe: jaydebeapi.Connection | None = None
        self._probe_lock = threading.Lock()

        self._cond = threading.Condition()
        self._idle: list[jaydebeapi.Connection] = []
        self._active = 0
        self._pending = 0
        self._closed = False
        self._created: dict[int, float] = {}
        self._last_used: dict[int, float] = {}
        # Connections returned after a borrower error: force validation on next
        # borrow so query-level errors (e.g. missing table) don't churn healthy
        # connections, while dead ones are detected and recreated.
        self._suspect: set[int] = set()

        self._single: jaydebeapi.Connection | None = None
        self._single_lock = threading.Lock()

    def _get_jdbc_url(self) -> str:
        keepalive = 'true' if settings.INFORMIX_SOC_KEEPALIVE else 'false'
        return (
            f'jdbc:informix-sqli://{settings.INFORMIX_HOST}:{settings.INFORMIX_PORT}/'
            f'{settings.INFORMIX_DATABASE}:'
            f'INFORMIXSERVER={settings.INFORMIX_SERVER_NAME};'
            f'DB_LOCALE=ru_ru.CP1251;'
            f'DELIMIDENT=Y;'
            f'INFORMIXCONTIME={settings.INFORMIX_CONTIME};'
            f'INFORMIXCONRETRY={settings.INFORMIX_CONRETRY};'
            f'IFX_SOC_KEEPALIVE={keepalive};'
            f'IFX_LOCK_MODE_WAIT={settings.INFORMIX_LOCK_MODE_WAIT}'
        )

    def _create_connection(self) -> jaydebeapi.Connection:
        import jaydebeapi  # type: ignore[import-untyped]  # noqa: PLC0415  # lazy: JVM не нужен при импорте модуля

        conn = jaydebeapi.connect(
            JDBC_DRIVER_CLASS,
            self._get_jdbc_url(),
            [settings.INFORMIX_USER, settings.INFORMIX_PASSWORD],
            JDBC_DRIVER_JARS,
        )
        if conn is None:
            raise RuntimeError('jaydebeapi.connect returned None')
        conn.jconn.setAutoCommit(True)
        now = time.monotonic()
        self._created[id(conn)] = now
        self._last_used[id(conn)] = now
        return conn

    def _create_with_retry(
        self, max_retries: int, retry_delay: float
    ) -> jaydebeapi.Connection:
        for attempt in range(1, max_retries + 1):
            try:
                logger.info(
                    f'Connecting to Informix (attempt {attempt}/{max_retries})...'
                )
                return self._create_connection()
            except Exception as e:
                logger.warning(f'Attempt {attempt} failed: {e}')
                if attempt < max_retries:
                    time.sleep(retry_delay)
        raise RuntimeError('Failed to connect to Informix after multiple attempts')

    def init(self, max_retries: int = 30, retry_delay: float = 2) -> None:
        """Стартовое подключение probe (терпеливый бюджет). Пул создаётся лениво."""
        if self._probe is not None:
            return
        logger.info('JDBC URL: {}', self._get_jdbc_url())
        logger.info('JDBC JARs: {}', JDBC_DRIVER_JARS)
        self._probe = self._create_with_retry(max_retries, retry_delay)
        logger.info('Successfully connected to Informix SPIN3 database')

    def _is_connection_alive(self, conn: jaydebeapi.Connection) -> bool:
        try:
            cursor = conn.cursor()
            try:
                cursor.execute('SELECT 1 FROM systables WHERE tabid = 1')
                cursor.fetchone()
                return True
            finally:
                cursor.close()
        except Exception as e:
            logger.warning(f'Informix connection health check failed: {e}')
            return False

    def _close_quiet(self, conn: jaydebeapi.Connection) -> None:
        try:
            conn.close()
        except Exception as e:
            logger.warning(f'Error closing Informix connection: {e}')
        self._created.pop(id(conn), None)
        self._last_used.pop(id(conn), None)
        self._suspect.discard(id(conn))

    def get_connection(self) -> jaydebeapi.Connection:
        """Probe-соединение для /spin/health (не из пула запросов)."""
        with self._probe_lock:
            if self._probe is not None and not self._is_connection_alive(self._probe):
                logger.warning('Informix probe connection is dead, reconnecting...')
                self._close_quiet(self._probe)
                self._probe = None
            if self._probe is None:
                # Короткий бюджет для request-пути: healthcheck не должен
                # блокироваться на 60 с (терпеливый retry — только на старте).
                self._probe = self._create_with_retry(max_retries=2, retry_delay=1)
            return self._probe

    @contextmanager
    def connection(self) -> Iterator[jaydebeapi.Connection]:
        """Эксклюзивное соединение для запроса (пул или single-режим по флагу)."""
        if settings.INFORMIX_POOL_ENABLED:
            conn = self._borrow()
            try:
                yield conn
            except Exception:
                self._mark_suspect(conn)
                raise
            else:
                self._return(conn)
        else:
            with self._single_lock:
                yield self._get_single()

    def _get_single(self) -> jaydebeapi.Connection:
        if self._single is not None and not self._is_connection_alive(self._single):
            self._close_quiet(self._single)
            self._single = None
        if self._single is None:
            self._single = self._create_with_retry(max_retries=2, retry_delay=1)
        return self._single

    def _borrow(self) -> jaydebeapi.Connection:
        deadline = time.monotonic() + settings.INFORMIX_POOL_BORROW_TIMEOUT
        max_size = settings.INFORMIX_POOL_SIZE
        recycle = settings.INFORMIX_POOL_RECYCLE
        validate_idle = settings.INFORMIX_POOL_VALIDATE_IDLE_SECONDS
        while True:
            with self._cond:
                if self._closed:
                    raise RuntimeError('Informix manager is closed')
                while self._idle:
                    conn = self._idle.pop()
                    now = time.monotonic()
                    too_old = now - self._created[id(conn)] > recycle
                    suspect = id(conn) in self._suspect
                    cold = now - self._last_used[id(conn)] > validate_idle
                    if too_old or (
                        (suspect or cold) and not self._is_connection_alive(conn)
                    ):
                        self._close_quiet(conn)
                        continue
                    self._suspect.discard(id(conn))
                    self._active += 1
                    return conn
                if len(self._idle) + self._active + self._pending < max_size:
                    self._pending += 1
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError('Informix connection pool exhausted')
                self._cond.wait(remaining)
        # Создание вне блокировки, чтобы не задерживать других borrower на connect.
        try:
            conn = self._create_connection()
        except Exception:
            with self._cond:
                self._pending -= 1
                self._cond.notify_all()
            raise
        with self._cond:
            self._pending -= 1
            self._active += 1
        return conn

    def _return(self, conn: jaydebeapi.Connection) -> None:
        with self._cond:
            self._active -= 1
            if self._closed:
                self._close_quiet(conn)
            else:
                self._last_used[id(conn)] = time.monotonic()
                self._idle.append(conn)
            self._cond.notify()

    def _mark_suspect(self, conn: jaydebeapi.Connection) -> None:
        with self._cond:
            self._active -= 1
            if self._closed:
                self._close_quiet(conn)
            else:
                self._suspect.add(id(conn))
                self._last_used[id(conn)] = time.monotonic()
                self._idle.append(conn)
            self._cond.notify()

    def close(self) -> None:
        with self._cond:
            self._closed = True
            idle = self._idle
            self._idle = []
            self._cond.notify_all()
        for conn in idle:
            self._close_quiet(conn)
        self._suspect.clear()
        with self._probe_lock:
            if self._probe is not None:
                self._close_quiet(self._probe)
                self._probe = None
        with self._single_lock:
            if self._single is not None:
                self._close_quiet(self._single)
                self._single = None
        logger.info('Disconnected from Informix (pool and probe closed)')


informix_manager = InformixManager()
