from __future__ import annotations

from datetime import datetime, timedelta, timezone
from ipaddress import IPv4Address
import os
from typing import TYPE_CHECKING, TypedDict

from app.adapters.spin_errors import SpinLookupError, SpinTableUnavailableError
from app.core.database import informix_manager
from app.core.logging import get_logger
from app.models.main_service.constants import NatRegionCode

if TYPE_CHECKING:
    import jaydebeapi  # type: ignore[import-untyped]

logger = get_logger(__name__)
BELARUS_TZ = timezone(timedelta(hours=3))


class SpinSessionResult(TypedDict, total=False):
    login: str
    framed_ip: str
    timestamp: str
    status_type: str
    station_id: str
    region: str


class InformixSPINAdapter:
    """
    Адаптер для работы с БД SPIN3 (Informix).
    Полностью заменяет query_star.java.

    Поддерживает 4 режима поиска (как в Java):
    - login_op / login_inf: поиск по логину
    - mac_op / mac_inf: поиск по MAC-адресу (station_id)
    - ip_op / ip_inf: поиск по IP-адресу (framed_ip)
    """

    _FILTER_LOGIN = 'login'
    _FILTER_MAC = 'station_id'
    _FILTER_IP = 'framed_ip'

    def _get_connection(self) -> jaydebeapi.Connection:
        # Соединением владеет только informix_manager: он валидирует живость и
        # переподключает мёртвое. Локальный кэш переживал бы переподключение.
        return informix_manager.get_connection()

    def _get_effective_now(self) -> datetime:
        now = datetime.now(tz=BELARUS_TZ)
        if os.getenv('SPIN_TEST_MODE', '').lower() == 'true':
            now = now.replace(year=2025)
        return now

    def get_sessions_mac_op(self, mac_address: str) -> list[dict[str, object]]:
        """
        Режим mac_op: поиск по MAC за текущий день.
        Не принимает диапазон дат — использует только сегодняшнюю таблицу.
        """
        normalized_mac = self._normalize_mac(mac_address)
        logger.info('mac_op: querying MAC={} for today', normalized_mac)

        today = self._get_effective_now()
        day = today.day
        table_name = f'o_spin_3:sb_d{day:02d}'

        logger.info('mac_op: using table {}', table_name)

        ts_from = int(today.replace(hour=0, minute=0, second=0).timestamp())
        ts_to = int(today.replace(hour=23, minute=59, second=59).timestamp())

        sessions = self._query_sessions_single_table(
            table_name=table_name,
            filter_field=self._FILTER_MAC,
            filter_value=normalized_mac,
            ts_from=ts_from,
            ts_to=ts_to,
        )
        logger.info('mac_op: found {} sessions', len(sessions))
        return sessions

    def get_sessions_login_op(self, login: str) -> list[dict[str, object]]:
        """
        Режим login_op: поиск по логину за текущий день.
        Не принимает диапазон дат — использует только сегодняшнюю таблицу.
        """
        cleaned_login = self._clean_login(login)
        logger.info(
            'login_op: querying login={} (cleaned={}) for today', login, cleaned_login
        )

        today = self._get_effective_now()
        day = today.day
        table_name = f'o_spin_3:sb_d{day:02d}'

        logger.info('login_op: using table {}', table_name)

        ts_from = int(today.replace(hour=0, minute=0, second=0).timestamp())
        ts_to = int(today.replace(hour=23, minute=59, second=59).timestamp())

        sessions = self._query_sessions_single_table(
            table_name=table_name,
            filter_field=self._FILTER_LOGIN,
            filter_value=cleaned_login,
            ts_from=ts_from,
            ts_to=ts_to,
        )
        logger.info('login_op: found {} sessions', len(sessions))
        return sessions

    def get_sessions_ip_op(self, ip_address: str) -> list[dict[str, object]]:
        """
        Режим ip_op: поиск по IP за текущий день.
        Не принимает диапазон дат — использует только сегодняшнюю таблицу.
        """
        ip_int = self._ip_to_int(ip_address)
        logger.info('ip_op: querying IP={} (int={}) for today', ip_address, ip_int)

        today = self._get_effective_now()
        day = today.day
        table_name = f'o_spin_3:sb_d{day:02d}'

        logger.info('ip_op: using table {}', table_name)

        ts_from = int(today.replace(hour=0, minute=0, second=0).timestamp())
        ts_to = int(today.replace(hour=23, minute=59, second=59).timestamp())

        sessions = self._query_sessions_single_table(
            table_name=table_name,
            filter_field=self._FILTER_IP,
            filter_value=str(ip_int),
            ts_from=ts_from,
            ts_to=ts_to,
        )
        logger.info('ip_op: found {} sessions', len(sessions))
        return sessions

    def get_sessions_login_inf(
        self,
        login: str,
        date_from: datetime,
        date_to: datetime,
    ) -> list[dict[str, object]]:
        """
        Режим login_inf: поиск по логину с диапазоном дат.
        Может использовать несколько таблиц (дневные + месячные).
        """
        cleaned_login = self._clean_login(login)
        logger.info(
            'login_inf: querying login={} (cleaned={}), range=[{}, {}]',
            login,
            cleaned_login,
            date_from.isoformat(),
            date_to.isoformat(),
        )
        return self._query_sessions_multi_table(
            filter_field=self._FILTER_LOGIN,
            filter_value=cleaned_login,
            date_from=date_from,
            date_to=date_to,
        )

    def _query_sessions_single_table(
        self,
        table_name: str,
        filter_field: str,
        filter_value: str,
        ts_from: int,
        ts_to: int,
    ) -> list[dict[str, object]]:
        """
        Запрос сессий из одной таблицы с SQL LEFT JOIN.
        Всё слияние Start/Stop происходит на стороне БД.
        """
        if filter_field not in (self._FILTER_LOGIN, self._FILTER_MAC, self._FILTER_IP):
            raise ValueError(f'Invalid filter field: {filter_field}')
        if not all(c.isalnum() or c in ('_', ':') for c in table_name):
            raise ValueError(f'Invalid table name: {table_name}')

        sql = f"""
            SELECT 
                s.user_name,
                s.login,
                s.session_id,
                s.nas_ip,
                s.framed_ip,
                s.station_id,
                s.timestamp AS timestamp_start,
                s.circuit_id,
                st.timestamp AS timestamp_stop,
                st.session_time,
                st.input_octets,
                st.output_octets
            FROM {table_name} s
            LEFT JOIN {table_name} st ON (
                s.session_id = st.session_id
                AND st.status_type = 'Stop'
                AND st.timestamp BETWEEN ? AND ?
            )
            WHERE s.{filter_field} = ?
              AND s.status_type = 'Start'
              AND s.timestamp BETWEEN ? AND ?
            ORDER BY s.timestamp
        """

        conn = self._get_connection()
        sessions: list[dict[str, object]] = []

        try:
            logger.info(
                'Querying sessions from {} with LEFT JOIN: {}={}, ts=[{}, {}]',
                table_name,
                filter_field,
                filter_value,
                ts_from,
                ts_to,
            )

            cursor = conn.cursor()
            try:
                cursor.execute(sql, [ts_from, ts_to, filter_value, ts_from, ts_to])
                rows = cursor.fetchall()

                logger.info('Table {} returned {} sessions', table_name, len(rows))

                for row in rows:
                    session = self._row_to_session(row)
                    sessions.append(session)
            finally:
                cursor.close()

        except Exception as e:
            logger.error(
                'CRITICAL ERROR querying table {} (field={}, value={}, ts=[{}, {}]): {}',
                table_name,
                filter_field,
                filter_value,
                ts_from,
                ts_to,
                e,
                exc_info=True,
            )

        return sessions

    def _query_sessions_multi_table(
        self,
        filter_field: str,
        filter_value: str,
        date_from: datetime,
        date_to: datetime,
    ) -> list[dict[str, object]]:
        """
        Запрос сессий из нескольких таблиц с SQL LEFT JOIN.
        Использует UNION ALL для объединения результатов из разных таблиц.
        """
        if filter_field not in (self._FILTER_LOGIN, self._FILTER_MAC, self._FILTER_IP):
            raise ValueError(f'Invalid filter field: {filter_field}')

        ts_from = int(date_from.timestamp())
        ts_to = int(date_to.timestamp())
        tables = self._get_partition_tables(date_from, date_to)
        logger.info('Partition tables to query: {}', tables)

        if not tables:
            logger.warning('No tables found for date range')
            return []

        union_parts: list[str] = []
        params: list[object] = []

        for table_name in tables:
            if not all(c.isalnum() or c in ('_', ':') for c in table_name):
                logger.warning('Skipping invalid table name: {}', table_name)
                continue

            union_parts.append(f"""
                SELECT 
                    s.user_name,
                    s.login,
                    s.session_id,
                    s.nas_ip,
                    s.framed_ip,
                    s.station_id,
                    s.timestamp AS timestamp_start,
                    s.circuit_id,
                    st.timestamp AS timestamp_stop,
                    st.session_time,
                    st.input_octets,
                    st.output_octets
                FROM {table_name} s
                LEFT JOIN {table_name} st ON (
                    s.session_id = st.session_id
                    AND st.status_type = 'Stop'
                    AND st.timestamp BETWEEN ? AND ?
                )
                WHERE s.{filter_field} = ?
                  AND s.status_type = 'Start'
                  AND s.timestamp BETWEEN ? AND ?
            """)
            params.extend([ts_from, ts_to, filter_value, ts_from, ts_to])

        if not union_parts:
            logger.warning('No valid tables to query')
            return []

        sql = ' UNION ALL '.join(union_parts) + ' ORDER BY timestamp_start'

        conn = self._get_connection()
        sessions: list[dict[str, object]] = []

        try:
            logger.info(
                'Querying sessions from {} tables with UNION ALL: {}={}',
                len(union_parts),
                filter_field,
                filter_value,
            )

            cursor = conn.cursor()
            try:
                cursor.execute(sql, params)
                rows = cursor.fetchall()

                logger.info('Found {} sessions total', len(rows))

                for row in rows:
                    session = self._row_to_session(row)
                    sessions.append(session)
            finally:
                cursor.close()

        except Exception as e:
            logger.error(
                'CRITICAL ERROR querying sessions (field={}, value={}, tables={}): {}',
                filter_field,
                filter_value,
                len(union_parts),
                e,
                exc_info=True,
            )

        return sessions

    def _get_partition_tables(
        self,
        date_from: datetime,
        date_to: datetime,
    ) -> list[str]:
        """
        Определяет список таблиц партиций для диапазона дат.

        Логика из query_star.java (раздел 4.5):
        - Текущий месяц → дневные таблицы o_spin_3:sb_d{DD}
        - Прошлые месяцы → месячные таблицы spin_3_{YEAR}:sb_m{MM}

        Формат имён (с ведущим нулём для однозначных чисел):
        - o_spin_3:sb_d0{N} для дней < 10
        - o_spin_3:sb_d{N} для дней >= 10
        - spin_3_{YEAR}:sb_m0{N} для месяцев < 10
        - spin_3_{YEAR}:sb_m{N} для месяцев >= 10
        """
        tables: list[str] = []
        current = date_from.replace(hour=0, minute=0, second=0, microsecond=0)
        now = self._get_effective_now()

        while current <= date_to:
            table, current = self._next_partition_table(current, now)
            if table not in tables:
                tables.append(table)
            if current.year > date_to.year + 1:
                break

        return tables

    @staticmethod
    def _next_partition_table(
        current: datetime,
        now: datetime,
    ) -> tuple[str, datetime]:
        """Возвращает таблицу для current и сдвигает дату к следующей партиции."""
        year = current.year
        month = current.month
        day = current.day

        if year == now.year and month == now.month:
            return f'o_spin_3:sb_d{day:02d}', current + timedelta(days=1)

        table = f'spin_3_{year}:sb_m{month:02d}'
        if month == 12:
            nxt = current.replace(year=year + 1, month=1, day=1)
        else:
            nxt = current.replace(month=month + 1, day=1)
        return table, nxt

    @staticmethod
    def _row_to_session(row: tuple[object, ...]) -> dict[str, object]:
        ts_start = InformixSPINAdapter.safe_int(row[6])
        ts_stop = InformixSPINAdapter.safe_int(row[8]) if row[8] is not None else None

        return {
            'login': InformixSPINAdapter.safe_str(row[0]),
            'user_name': InformixSPINAdapter.safe_str(row[1]),
            'timestamp_start': InformixSPINAdapter.timestamp_to_str(ts_start),
            'timestamp_stop': InformixSPINAdapter.timestamp_to_str(ts_stop)
            if ts_stop is not None
            else None,
            'session_time': InformixSPINAdapter.safe_int(row[9])
            if row[9] is not None
            else None,
            'input_octets': InformixSPINAdapter.safe_int(row[10])
            if row[10] is not None
            else 0,
            'output_octets': InformixSPINAdapter.safe_int(row[11])
            if row[11] is not None
            else 0,
            'nas_ip': InformixSPINAdapter.int_to_ip(row[3]),
            'framed_ip': InformixSPINAdapter.int_to_ip(row[4]),
            'station_id': InformixSPINAdapter.safe_str(row[5]),
            'circuit_id': InformixSPINAdapter.safe_str(row[7]),
        }

    @staticmethod
    def safe_str(val: object) -> str:
        if val is None:
            return ''
        if hasattr(val, 'longValue'):
            return str(int(val.longValue()))
        if hasattr(val, 'intValue'):
            return str(int(val.intValue()))
        if hasattr(val, 'longValueExact'):
            try:
                return str(int(val.longValueExact()))
            except Exception:
                return str(float(val.doubleValue()))  # type: ignore[attr-defined]
        if hasattr(val, 'toString') and not isinstance(val, (str, int, float)):
            return str(val.toString())
        return str(val)

    @staticmethod
    def safe_int(val: object) -> int:
        if val is None:
            return 0
        if hasattr(val, 'longValue'):
            return int(val.longValue())
        if hasattr(val, 'intValue'):
            return int(val.intValue())
        if hasattr(val, 'longValueExact'):
            try:
                return int(val.longValueExact())
            except Exception:
                return int(float(val.doubleValue()))  # type: ignore[attr-defined]
        try:
            return int(str(val))
        except (ValueError, TypeError):
            return 0

    @staticmethod
    def int_to_ip(val: object) -> str:
        if val is None:
            return ''

        str_val = InformixSPINAdapter.safe_str(val)
        if not str_val:
            return ''

        if '.' in str_val:
            return str_val

        try:
            ip_int = int(str_val)
            if 0 <= ip_int <= 4294967295:
                return f'{(ip_int >> 24) & 255}.{(ip_int >> 16) & 255}.{(ip_int >> 8) & 255}.{ip_int & 255}'
        except (ValueError, TypeError):
            pass

        return str_val

    @staticmethod
    def timestamp_to_str(val: object) -> str:
        ts = InformixSPINAdapter.safe_int(val)
        if ts == 0:
            return ''
        try:
            dt = datetime.fromtimestamp(ts, tz=BELARUS_TZ)
            return dt.strftime('%d.%m.%Y %H:%M:%S')
        except (ValueError, OSError, OverflowError):
            return ''

    @staticmethod
    def _clean_login(login: str) -> str:
        if not login:
            return ''

        parametr = []
        k = 0
        while k < len(login):
            if login[k] in ('-', '.'):
                k += 1
            if k < len(login):
                parametr.append(login[k])
            k += 1

        result = ''.join(parametr)

        if '@' in result:
            result = result.split('@')[0]

        return result

    @staticmethod
    def _normalize_mac(mac_address: str) -> str:

        if not mac_address:
            return ''

        cleaned = (
            mac_address.replace(':', '')
            .replace('-', '')
            .replace('.', '')
            .strip()
            .upper()
        )

        if len(cleaned) != 12 or not all(
            c in '0123456789ABCDEFabcdef' for c in cleaned
        ):
            logger.warning('Invalid MAC address format: {}', mac_address)

        return cleaned

    @staticmethod
    def _ip_to_int(ip_address: str) -> int:
        if not ip_address:
            return 0

        cleaned = ip_address.strip().strip('"')

        if cleaned in ('0', '0.0.0.0', ''):
            logger.debug(f"Normalized empty/zero IP '{ip_address}' to 0")
            return 0

        try:
            return int(IPv4Address(cleaned))
        except Exception as e:
            logger.warning(f'Invalid IPv4 address "{ip_address}": {e}')
            return 0

    def find_sessions_by_ip_timestamp_batch(
        self,
        ip_timestamp_pairs: list[tuple[str, int]],
        *,
        region_by_key: dict[tuple[str, int], str] | None = None,
    ) -> dict[tuple[str, int], SpinSessionResult | None]:
        """
        Пакетный поиск сессий по IP+timestamp.

        Оптимизированный один проход (приоритет Start над Stop):
        - Для каждой пары ищем Start (самый поздний <= target) и Stop (самый ранний >= target)
        - Возвращаем Start, если найден, иначе Stop
        - Всегда ровно N запросов (где N = количество таблиц для поиска)
        """
        today = self._get_effective_now()
        regions = region_by_key or {}
        pending = self._build_pending_lookup_tables(
            ip_timestamp_pairs, today=today, regions=regions
        )
        results: dict[tuple[str, int], SpinSessionResult | None] = {}
        if not pending:
            return results

        for key, tables in pending.items():
            ip_str, unix_ts = key
            ip_int = self._ip_to_int(ip_str)

            best_start = None
            best_stop = None
            any_table_queried = False

            for table_name in tables:
                try:
                    if best_start is None:
                        start = self._find_session_by_status(
                            table_name, ip_int, unix_ts, 'Start'
                        )
                        any_table_queried = True
                        if start:
                            best_start = start

                    if best_start is None and best_stop is None:
                        stop = self._find_session_by_status(
                            table_name, ip_int, unix_ts, 'Stop'
                        )
                        any_table_queried = True
                        if stop:
                            best_stop = stop
                except SpinTableUnavailableError:
                    logger.debug(f'Table {table_name} unavailable, trying next')
                    continue

            if not any_table_queried:
                raise SpinLookupError(
                    f'SPIN3 lookup failed: all tables unavailable for {key}'
                )

            results[key] = best_start or best_stop

        return results

    def _build_pending_lookup_tables(
        self,
        ip_timestamp_pairs: list[tuple[str, int]],
        *,
        today: datetime,
        regions: dict[tuple[str, int], str],
    ) -> dict[tuple[str, int], list[str]]:
        pending: dict[tuple[str, int], list[str]] = {}
        for ip_str, unix_ts in ip_timestamp_pairs:
            record_date = datetime.fromtimestamp(unix_ts, tz=BELARUS_TZ)
            pending[(ip_str, unix_ts)] = self._get_lookup_tables_for_record(
                record_date,
                today=today,
                region=regions.get((ip_str, unix_ts)),
            )
        return pending

    def _run_lookup_round(
        self,
        pending: dict[tuple[str, int], list[str]],
        results: dict[tuple[str, int], SpinSessionResult | None],
        round_idx: int,
    ) -> None:
        by_table: dict[str, list[tuple[tuple[str, int], int, int]]] = {}

        for key, tables in pending.items():
            if key in results or round_idx >= len(tables):
                continue
            table_name = tables[round_idx]
            ip_str, unix_ts = key
            by_table.setdefault(table_name, []).append(
                (key, self._ip_to_int(ip_str), unix_ts)
            )

        for table_name, items in by_table.items():
            for key, ip_int, unix_ts in items:
                if key in results:
                    continue
                result = self._find_single_session(
                    table_name=table_name,
                    ip_int=ip_int,
                    target_timestamp=unix_ts,
                )
                if result:
                    results[key] = result

    def _get_lookup_tables_for_record(
        self,
        record_date: datetime,
        today: datetime | None = None,
        region: str | None = None,
    ) -> list[str]:
        """
        Определяет таблицы SPIN3 для одной NAT-записи (порт sqlSPIN3 из Java).

        WiFi (region=8): всегда только месячная wifi_{year}:sb_m{month}.

        Ветка 1: _day >= 6 и месяц записи == текущий месяц
            → дневные o_spin_3:sb_d{_day} .. sb_d{_day-5}

        Ветка 2: _day >= 6 и месяц записи != текущий месяц
            → месячная spin_3_{year}:sb_m{month} месяца записи

        Ветка 3: сегодня 1–5-е число (day < 6)
            → дневные от _day до 1, затем месячная предыдущего месяца

        Fallback: запись в текущем месяце с _day < 6 при today >= 6
            → дневная таблица дня записи (пробел в Java, нужен на практике)
        """
        today = today or self._get_effective_now()

        if os.getenv('SPIN_TEST_MODE', '').lower() == 'true':
            record_date = record_date.replace(year=2025)

        record_day = record_date.day
        record_month = record_date.month
        record_year = record_date.year

        if region == NatRegionCode.WIFI:
            wifi_tables = [f'wifi_{record_year}:sb_m{record_month:02d}']
            logger.debug(
                'Lookup tables for WiFi record_date={} today={}: {}',
                record_date.date(),
                today.date(),
                wifi_tables,
            )
            return wifi_tables

        if record_year < today.year:
            archived_table = [f'spin_3_{record_year}:sb_m{record_month:02d}']
            logger.debug(
                'Lookup tables for PREVIOUS YEAR record_date={} today={}: {}',
                record_date.date(),
                today.date(),
                archived_table,
            )
            return archived_table

        tables = self._lookup_tables_for_spin_record(
            record_day=record_day,
            record_month=record_month,
            record_year=record_year,
            today_day=today.day,
            today_month=today.month,
        )
        logger.debug(
            'Lookup tables for record_date={} today={}: {}',
            record_date.date(),
            today.date(),
            tables,
        )
        return tables

    @staticmethod
    def _append_unique(tables: list[str], table: str) -> None:
        if table not in tables:
            tables.append(table)

    @classmethod
    def _daily_tables_backwards(
        cls, start_day: int, count: int | None = None
    ) -> list[str]:
        tables: list[str] = []
        days = (
            range(start_day, 0, -1)
            if count is None
            else range(start_day, start_day - count, -1)
        )
        for day in days:
            if day < 1:
                break
            cls._append_unique(tables, f'o_spin_3:sb_d{day:02d}')
        return tables

    @classmethod
    def _lookup_tables_for_spin_record(
        cls,
        *,
        record_day: int,
        record_month: int,
        record_year: int,
        today_day: int,
        today_month: int,
    ) -> list[str]:
        if record_day >= 6 and today_month == record_month:
            return cls._daily_tables_backwards(record_day, count=6)

        if record_day >= 6 and today_month != record_month:
            return [f'spin_3_{record_year}:sb_m{record_month:02d}']

        if today_day < 6:
            tables = cls._daily_tables_backwards(record_day)
            prev_month = record_month - 1
            prev_year = record_year
            if prev_month < 1:
                prev_month = 12
                prev_year -= 1
            tables.append(f'spin_3_{prev_year}:sb_m{prev_month:02d}')
            return tables

        if today_month == record_month:
            return [f'o_spin_3:sb_d{record_day:02d}']

        return [f'spin_3_{record_year}:sb_m{record_month:02d}']

    @staticmethod
    def _build_session_match_sql(table_name: str) -> str:
        """Один запрос: Start (max ts <= target) или Stop (min ts >= target)."""
        if not all(c.isalnum() or c in ('_', ':') for c in table_name):
            raise ValueError(f'Invalid table name: {table_name}')

        max_session_duration = 6 * 24 * 60 * 60

        return f"""
            SELECT FIRST 1 user_name, framed_ip, timestamp, status_type, station_id
            FROM {table_name}
            WHERE framed_ip = ?
            AND (
                (status_type = 'Start' AND timestamp <= ? AND timestamp >= (? - {max_session_duration}))
                OR
                (status_type = 'Stop' AND timestamp >= ? AND timestamp <= (? + {max_session_duration}))
            )
            ORDER BY
                CASE status_type WHEN 'Start' THEN 0 ELSE 1 END,
                CASE status_type WHEN 'Start' THEN -timestamp ELSE timestamp END
        """

    @staticmethod
    def _pick_best_session_row(
        rows: list[tuple[object, ...]],
    ) -> tuple[object, ...] | None:
        """
        Выбирает лучшую строку по правилу sqlSPIN3 (для тестов и верификации SQL).
        Start с max timestamp, иначе Stop с min timestamp.
        """
        starts = [
            row for row in rows if InformixSPINAdapter.safe_str(row[3]) == 'Start'
        ]
        if starts:
            return max(starts, key=lambda row: InformixSPINAdapter.safe_int(row[2]))

        stops = [row for row in rows if InformixSPINAdapter.safe_str(row[3]) == 'Stop']
        if stops:
            return min(stops, key=lambda row: InformixSPINAdapter.safe_int(row[2]))

        return None

    def _find_single_session(
        self,
        table_name: str,
        ip_int: int,
        target_timestamp: int,
    ) -> SpinSessionResult | None:
        """
        Поиск одной сессии в одной таблице по IP+timestamp.
        Start и Stop извлекаются одним запросом (приоритет Start как в Java).
        """
        conn = self._get_connection()

        try:
            sql = self._build_session_match_sql(table_name)
            cursor = conn.cursor()
            try:
                cursor.execute(
                    sql,
                    [
                        ip_int,
                        target_timestamp,
                        target_timestamp,
                        target_timestamp,
                        target_timestamp,
                    ],
                )
                row = cursor.fetchone()
                if row:
                    return self._format_session_result(row)
            finally:
                cursor.close()
            return None

        except Exception as e:
            error_msg = str(e).lower()
            if 'not found' in error_msg or 'permission' in error_msg:
                raise SpinTableUnavailableError(
                    f'Table {table_name} not accessible: {e}'
                ) from e
            raise SpinLookupError(
                f'Error querying {table_name} for IP={ip_int}, ts={target_timestamp}: {e}'
            ) from e

    def _format_session_result(self, row: tuple[object, ...]) -> SpinSessionResult:
        """Конвертирует строку из БД в формат выходного файла."""
        user_name = self.safe_str(row[0])
        framed_ip_int = self.safe_int(row[1])
        timestamp_int = self.safe_int(row[2])
        status_type = self.safe_str(row[3])
        station_id = self.safe_str(row[4])

        return {
            'login': user_name,
            'framed_ip': self.int_to_ip(framed_ip_int),
            'timestamp': self.timestamp_to_str(timestamp_int),
            'status_type': status_type,
            'station_id': station_id,
        }

    def _find_session_by_status(
        self,
        table_name: str,
        ip_int: int,
        target_timestamp: int,
        status_type: str,
    ) -> SpinSessionResult | None:
        """
        Поиск сессии в одной таблице с фильтром по status_type.
        Для Start: самая поздняя сессия с timestamp <= target.
        Для Stop: самая ранняя сессия с timestamp >= target.
        """
        conn = self._get_connection()
        max_session_duration = 6 * 24 * 60 * 60

        try:
            if status_type == 'Start':
                sql = f"""
                SELECT FIRST 1 user_name, framed_ip, timestamp, status_type, station_id
                FROM {table_name}
                WHERE framed_ip = ?
                AND status_type = 'Start'
                AND timestamp <= ?
                AND timestamp >= (? - {max_session_duration})
                ORDER BY timestamp DESC
                """
                params = [ip_int, target_timestamp, target_timestamp]
            else:
                sql = f"""
                SELECT FIRST 1 user_name, framed_ip, timestamp, status_type, station_id
                FROM {table_name}
                WHERE framed_ip = ?
                AND status_type = 'Stop'
                AND timestamp >= ?
                AND timestamp <= (? + {max_session_duration})
                ORDER BY timestamp ASC
                """
                params = [ip_int, target_timestamp, target_timestamp]

            cursor = conn.cursor()
            try:
                cursor.execute(sql, params)
                row = cursor.fetchone()
                if row:
                    return self._format_session_result(row)
            finally:
                cursor.close()
            return None
        except Exception as e:
            error_msg = str(e).lower()
            if 'not found' in error_msg or 'permission' in error_msg:
                raise SpinTableUnavailableError(
                    f'Table {table_name} not accessible: {e}'
                ) from e
            raise SpinLookupError(f'Error querying {table_name}: {e}') from e
