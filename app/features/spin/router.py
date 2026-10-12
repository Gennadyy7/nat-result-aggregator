from datetime import datetime, timedelta, timezone
from typing import Protocol

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse

from app.adapters.informix_adapter import InformixSPINAdapter
from app.core.database import informix_manager
from app.features.auth.dependencies import get_user
from app.features.spin.schemas import RadiusSession
from app.features.spin.service import spin_service

router = APIRouter(prefix='/spin', tags=['spin'])
protected_router = APIRouter(
    prefix='/spin',
    tags=['spin'],
    dependencies=[Depends(get_user)],
)
BELARUS_TZ = timezone(timedelta(hours=3))


class _Cursor(Protocol):
    def execute(self, operation: str) -> object: ...

    def fetchall(self) -> list[tuple[object, ...]]: ...

    def close(self) -> None: ...


@router.get('/health')
def health_check() -> JSONResponse:
    try:
        conn = informix_manager.get_connection()
        cursor = conn.cursor()
        cursor.execute('SELECT 1 FROM systables WHERE tabid = 1')
        cursor.fetchone()
        cursor.close()
        return JSONResponse(
            content={'status': 'ok', 'database': 'connected'}, status_code=200
        )
    except Exception as e:
        return JSONResponse(
            content={'status': 'error', 'detail': str(e)}, status_code=503
        )


@protected_router.get('/sessions/mac_op', response_model=list[RadiusSession])
def get_sessions_mac_op(
    mac: str = Query(..., description='MAC-адрес (формат: 00:11:22:33:44:55)'),
) -> list[RadiusSession]:
    return spin_service.get_sessions_mac_op(mac)


@protected_router.get('/sessions/login_op', response_model=list[RadiusSession])
def get_sessions_login_op(
    login: str = Query(..., description='Логин пользователя'),
) -> list[RadiusSession]:
    return spin_service.get_sessions_login_op(login)


@protected_router.get('/sessions/ip_op', response_model=list[RadiusSession])
def get_sessions_ip_op(
    ip: str = Query(..., description='IPv4-адрес (формат: 192.168.1.100)'),
) -> list[RadiusSession]:
    return spin_service.get_sessions_ip_op(ip)


@protected_router.get('/sessions/login_inf', response_model=list[RadiusSession])
def get_sessions_login_inf(
    login: str = Query(..., description='Логин пользователя'),
    date_from: datetime = Query(..., description='Начало диапазона'),
    date_to: datetime = Query(..., description='Конец диапазона'),
) -> list[RadiusSession]:
    return spin_service.get_sessions_login_inf(login, date_from, date_to)


@protected_router.get('/debug/all_databases')
def debug_all_databases() -> dict[str, object]:
    try:
        conn = informix_manager.get_connection()
        cursor = conn.cursor()

        cursor.execute('SELECT name FROM sysmaster:sysdatabases ORDER BY name')
        databases = [row[0].strip() for row in cursor.fetchall()]

        spin_tables: dict[str, object] = {}

        for db_name in databases:
            if 'spin' in db_name.lower():
                try:
                    cursor.execute(f"""
                        SELECT tabname 
                        FROM {db_name}:systables 
                        WHERE tabtype='T' AND (tabname LIKE 'sb_d%' OR tabname LIKE 'sb_m%')
                        ORDER BY tabname
                    """)
                    tables = [row[0] for row in cursor.fetchall()]

                    counts: dict[str, object] = {}
                    for tabname in tables[:12]:
                        try:
                            cursor.execute(f'SELECT COUNT(*) FROM {db_name}:{tabname}')
                            counts[tabname] = cursor.fetchone()[0]
                        except Exception as e:
                            counts[tabname] = f'Error: {str(e)[:50]}'

                    spin_tables[db_name] = {
                        'tables': tables,
                        'sample_counts': counts,
                        'total_tables': len(tables),
                    }
                except Exception as e:
                    spin_tables[db_name] = f'Error: {str(e)[:100]}'

        cursor.close()
        return {'databases': databases, 'spin_tables': spin_tables}
    except Exception as e:
        return {'error': str(e)}


@protected_router.get('/debug/sample_logins')
def debug_sample_logins() -> dict[str, object]:
    try:
        conn = informix_manager.get_connection()
        cursor = conn.cursor()
        try:
            return _collect_sample_logins(cursor)
        finally:
            cursor.close()
    except Exception as e:
        return {'error': str(e)}


def _collect_sample_logins(cursor: _Cursor) -> dict[str, object]:
    sample_logins: list[dict[str, object]] = []
    cursor.execute(
        "SELECT name FROM sysmaster:sysdatabases WHERE name LIKE 'spin_3_%' ORDER BY name"
    )
    spin_dbs = [
        InformixSPINAdapter.safe_str(row[0]).strip() for row in cursor.fetchall()
    ]

    for db_name in spin_dbs:
        try:
            _append_samples_from_database(cursor, db_name, sample_logins)
        except Exception as e:
            sample_logins.append({'database': db_name, 'error': str(e)[:200]})

    return {
        'sample_logins': sample_logins,
        'databases_checked': spin_dbs,
    }


def _append_samples_from_database(
    cursor: _Cursor,
    db_name: str,
    sample_logins: list[dict[str, object]],
) -> None:
    cursor.execute(
        f"""
        SELECT tabname FROM {db_name}:systables
        WHERE tabtype='T' AND tabname LIKE 'sb_m%'
        ORDER BY tabname
        """
    )
    month_tables = [
        InformixSPINAdapter.safe_str(row[0]).strip() for row in cursor.fetchall()
    ]

    for table_name in month_tables:
        rows = _fetch_login_rows(cursor, f'{db_name}:{table_name}')
        if not rows:
            continue
        for row in rows:
            sample_logins.append(
                {
                    'database': db_name,
                    'table': table_name,
                    'login': InformixSPINAdapter.safe_str(row[0]).strip(),
                    'user_name': InformixSPINAdapter.safe_str(row[1]).strip(),
                }
            )
        break


def _fetch_login_rows(
    cursor: _Cursor,
    full_table: str,
) -> list[tuple[object, ...]]:
    try:
        cursor.execute(
            f"""
            SELECT FIRST 100 DISTINCT login, user_name
            FROM {full_table}
            WHERE status_type='Start'
              AND login IS NOT NULL
              AND login > 0
            """
        )
        return list(cursor.fetchall())
    except Exception:
        try:
            cursor.execute(
                f"""
                SELECT FIRST 10 login, user_name
                FROM {full_table}
                WHERE status_type='Start'
                  AND login IS NOT NULL
                  AND login > 0
                """
            )
            return list(cursor.fetchall())
        except Exception:
            return []


@protected_router.get('/debug/raw_sample')
def debug_raw_sample() -> dict[str, object]:
    try:
        conn = informix_manager.get_connection()
        cursor = conn.cursor()

        cursor.execute("""
            SELECT FIRST 100 
                login, 
                user_name,
                CASE 
                    WHEN login IS NULL THEN 'IS_NULL'
                    WHEN login = '' THEN 'IS_EMPTY_STRING'
                    ELSE 'HAS_DATA'
                END as login_status
            FROM spin_3_2025:sb_m01 
            WHERE status_type = 'Start'
        """)

        rows = cursor.fetchall()
        result: list[dict[str, object]] = []
        for row in rows:
            result.append(
                {
                    'raw_login': repr(row[0]),
                    'raw_user_name': repr(row[1]),
                    'login_status': row[2],
                }
            )

        cursor.close()
        return {'raw_data': result}
    except Exception as e:
        return {'error': str(e)}


@protected_router.get('/debug/test_query')
def debug_test_query(
    login: str = Query(...),
    date_from: datetime = Query(...),
    date_to: datetime = Query(...),
) -> dict[str, object]:
    try:
        adapter = InformixSPINAdapter()

        cleaned_login = adapter._clean_login(login)
        tables = adapter._get_partition_tables(date_from, date_to)

        ts_from = int(date_from.timestamp())
        ts_to = int(date_to.timestamp())

        input_data: dict[str, object] = {
            'login': login,
            'cleaned_login': cleaned_login,
            'date_from': date_from.isoformat(),
            'date_to': date_to.isoformat(),
            'ts_from': ts_from,
            'ts_to': ts_to,
        }

        conn = informix_manager.get_connection()
        cursor = conn.cursor()

        safe_str = InformixSPINAdapter.safe_str
        safe_int = InformixSPINAdapter.safe_int

        db_check: dict[str, object] = {}

        try:
            cursor.execute("""
                SELECT FIRST 1 MIN(timestamp), MAX(timestamp)
                FROM spin_3_2025:sb_m01
                WHERE status_type = 'Start'
            """)
            row = cursor.fetchone()
            if row and row[0]:
                min_ts = safe_int(row[0])
                max_ts = safe_int(row[1])
                db_check['sb_m01_ts_range'] = {
                    'min': min_ts,
                    'max': max_ts,
                    'min_readable': datetime.fromtimestamp(
                        min_ts, tz=BELARUS_TZ
                    ).isoformat(),
                    'max_readable': datetime.fromtimestamp(
                        max_ts, tz=BELARUS_TZ
                    ).isoformat(),
                    'overlap_with_our_range': not (ts_to < min_ts or ts_from > max_ts),
                }
        except Exception as e:
            db_check['sb_m01_ts_range_error'] = str(e)[:200]

        try:
            cursor.execute(
                """
                SELECT FIRST 5 login, user_name, timestamp, status_type
                FROM spin_3_2025:sb_m01
                WHERE login = ?
                ORDER BY timestamp
            """,
                [cleaned_login],
            )
            rows = cursor.fetchall()
            db_check['login_search_str'] = [
                {
                    'login': safe_str(r[0]),
                    'user_name': safe_str(r[1]),
                    'timestamp': safe_int(r[2]),
                    'status_type': safe_str(r[3]),
                }
                for r in rows
            ]
            db_check['login_search_str_count'] = len(rows)
        except Exception as e:
            db_check['login_search_str_error'] = str(e)[:200]

        try:
            cursor.execute(
                """
                SELECT FIRST 5 login, user_name, timestamp, status_type
                FROM spin_3_2025:sb_m01
                WHERE login = ?
                ORDER BY timestamp
            """,
                [int(cleaned_login)],
            )
            rows = cursor.fetchall()
            db_check['login_search_int'] = [
                {
                    'login': safe_str(r[0]),
                    'user_name': safe_str(r[1]),
                    'timestamp': safe_int(r[2]),
                    'status_type': safe_str(r[3]),
                }
                for r in rows
            ]
            db_check['login_search_int_count'] = len(rows)
        except Exception as e:
            db_check['login_search_int_error'] = str(e)[:200]

        try:
            cursor.execute(
                """
                SELECT FIRST 5 login, timestamp, status_type
                FROM spin_3_2025:sb_m01
                WHERE login = ?
                  AND timestamp BETWEEN ? AND ?
            """,
                [cleaned_login, ts_from, ts_to],
            )
            rows = cursor.fetchall()
            db_check['login_with_ts_str'] = [
                {
                    'login': safe_str(r[0]),
                    'timestamp': safe_int(r[1]),
                    'status_type': safe_str(r[2]),
                }
                for r in rows
            ]
            db_check['login_with_ts_str_count'] = len(rows)
        except Exception as e:
            db_check['login_with_ts_str_error'] = str(e)[:200]

        try:
            cursor.execute(
                """
                SELECT FIRST 5 login, timestamp, status_type
                FROM spin_3_2025:sb_m01
                WHERE login = ?
                  AND timestamp BETWEEN ? AND ?
            """,
                [int(cleaned_login), ts_from, ts_to],
            )
            rows = cursor.fetchall()
            db_check['login_with_ts_int'] = [
                {
                    'login': safe_str(r[0]),
                    'timestamp': safe_int(r[1]),
                    'status_type': safe_str(r[2]),
                }
                for r in rows
            ]
            db_check['login_with_ts_int_count'] = len(rows)
        except Exception as e:
            db_check['login_with_ts_int_error'] = str(e)[:200]

        cursor.close()
        return {
            'input': input_data,
            'tables': tables,
            'db_check': db_check,
        }
    except Exception as e:
        return {'error': str(e)}


@protected_router.get('/debug/table_schema')
def debug_table_schema(
    database: str = Query(default='spin_3_2025', description='Имя БД'),
    table: str = Query(default='sb_m01', description='Имя таблицы'),
) -> dict[str, object]:
    try:
        conn = informix_manager.get_connection()
        cursor = conn.cursor()

        try:
            cursor.execute(
                f"""
                SELECT 
                    c.colno,
                    c.colname,
                    c.coltype,
                    c.collength
                FROM {database}:syscolumns c
                WHERE c.tabid = (
                    SELECT tabid FROM {database}:systables 
                    WHERE tabname = ?
                )
                ORDER BY c.colno
            """,
                [table],
            )

            rows = cursor.fetchall()

            TYPE_NAMES: dict[int, str] = {
                0: 'CHAR',
                1: 'SMALLINT',
                2: 'INTEGER',
                3: 'FLOAT',
                4: 'SMALLFLOAT',
                5: 'DECIMAL',
                6: 'SERIAL',
                7: 'DATE',
                8: 'MONEY',
                9: 'DATETIME',
                10: 'BYTE',
                11: 'TEXT',
                12: 'VARCHAR',
                13: 'INTERVAL',
                14: 'NCHAR',
                15: 'NVARCHAR',
                16: 'INT8',
                17: 'INT8SERIAL',
                40: 'LVARCHAR',
                41: 'BOOLEAN',
                42: 'FIXEDOPAQUE',
                43: 'SET',
                44: 'MULTISET',
                45: 'LIST',
                46: 'ROW',
                52: 'BIGINT',
                53: 'BIGSERIAL',
                2048: 'BIGINT',
                2065: 'BIGSERIAL',
            }

            columns: list[dict[str, object]] = []
            for row in rows:
                colno = InformixSPINAdapter.safe_int(row[0]) if len(row) > 0 else 0
                colname = InformixSPINAdapter.safe_str(row[1]) if len(row) > 1 else ''
                coltype = InformixSPINAdapter.safe_int(row[2]) if len(row) > 2 else 0
                collength = InformixSPINAdapter.safe_int(row[3]) if len(row) > 3 else 0

                type_name = TYPE_NAMES.get(coltype, f'UNKNOWN({coltype})')

                columns.append(
                    {
                        'colno': colno,
                        'name': colname,
                        'type_code': coltype,
                        'type_name': type_name,
                        'length': collength,
                    }
                )

            return {
                'database': database,
                'table': table,
                'total_columns': len(columns),
                'columns': columns,
            }
        finally:
            cursor.close()
    except Exception as e:
        return {'error': str(e), 'error_type': type(e).__name__}


@protected_router.get('/debug/raw_full_records')
def debug_raw_full_records(
    database: str = Query(default='spin_3_2025'),
    table: str = Query(default='sb_m01'),
    limit: int = Query(default=5, ge=1, le=20),
) -> dict[str, object]:
    try:
        conn = informix_manager.get_connection()
        cursor = conn.cursor()

        try:
            cursor.execute(
                f"""
                SELECT colname 
                FROM {database}:syscolumns 
                WHERE tabid = (
                    SELECT tabid FROM {database}:systables 
                    WHERE tabname = ?
                )
                ORDER BY colno
            """,
                [table],
            )

            col_rows = cursor.fetchall()
            col_names = [InformixSPINAdapter.safe_str(r[0]) for r in col_rows]

            if not col_names:
                return {'error': f'Table {database}:{table} not found'}

            columns_sql = ', '.join(col_names)
            cursor.execute(f"""
                SELECT FIRST {limit} {columns_sql}
                FROM {database}:{table}
                WHERE status_type = 'Stop'
            """)

            rows = cursor.fetchall()

            records: list[dict[str, object]] = []
            for row in rows:
                record: dict[str, object] = {}
                for i, col_name in enumerate(col_names):
                    record[col_name] = InformixSPINAdapter.safe_str(row[i])
                records.append(record)

            return {
                'database': database,
                'table': table,
                'total_columns': len(col_names),
                'total_records': len(records),
                'column_names': col_names,
                'records': records,
            }
        finally:
            cursor.close()
    except Exception as e:
        return {'error': str(e)}


@protected_router.get('/debug/check_all_sessions_for_ip')
def debug_check_all_sessions_for_ip(
    ip: str = Query(description='IP адрес'),
    record_date: str = Query(description='Дата NAT-записи YYYY-MM-DD HH:MM:SS'),
    table_name: str = Query(
        description='Таблица для проверки, например o_spin_3:sb_d10'
    ),
) -> dict[str, object]:
    """
    Показывает ВСЕ сессии для IP в конкретной таблице.
    Разделяет их на:
    - В диапазоне 6 дней (валидные)
    - Вне диапазона 6 дней (невалидные)
    """
    try:
        conn = informix_manager.get_connection()
        cursor = conn.cursor()

        belarus_tz = timezone(timedelta(hours=3))
        record_dt = datetime.strptime(record_date, '%Y-%m-%d %H:%M:%S').replace(
            tzinfo=belarus_tz
        )
        record_timestamp = int(record_dt.timestamp())

        min_valid_ts = record_timestamp - (6 * 24 * 60 * 60)
        max_valid_ts = record_timestamp + (6 * 24 * 60 * 60)

        ip_parts = ip.split('.')
        ip_int = (
            (int(ip_parts[0]) << 24)
            + (int(ip_parts[1]) << 16)
            + (int(ip_parts[2]) << 8)
            + int(ip_parts[3])
        )

        results = {
            'ip': ip,
            'ip_int': ip_int,
            'record_date': record_date,
            'record_timestamp': record_timestamp,
            'table_name': table_name,
            'valid_range': {
                'min_timestamp': min_valid_ts,
                'min_date': datetime.fromtimestamp(
                    min_valid_ts, tz=belarus_tz
                ).isoformat(),
                'max_timestamp': max_valid_ts,
                'max_date': datetime.fromtimestamp(
                    max_valid_ts, tz=belarus_tz
                ).isoformat(),
                'max_days_diff': 6,
            },
            'all_sessions': [],
            'summary': {
                'total_sessions': 0,
                'valid_sessions_count': 0,
                'invalid_sessions_count': 0,
                'oldest_session': None,
                'newest_session': None,
            },
        }

        cursor.execute(
            f"""
            SELECT user_name, framed_ip, timestamp, status_type, station_id
            FROM {table_name}
            WHERE framed_ip = ?
            ORDER BY timestamp
        """,
            [ip_int],
        )

        all_sessions = []
        valid_sessions = []
        invalid_sessions = []

        for row in cursor.fetchall():
            ts_val = int(row[2]) if row[2] else 0
            session_date = datetime.fromtimestamp(ts_val, tz=belarus_tz)
            days_diff = abs((session_date - record_dt).days)

            session_info = {
                'user_name': str(row[0]),
                'framed_ip': str(row[1]),
                'timestamp': ts_val,
                'timestamp_readable': session_date.isoformat(),
                'status_type': str(row[3]),
                'station_id': str(row[4]),
                'days_diff_from_record': days_diff,
            }

            all_sessions.append(session_info)

            if min_valid_ts <= ts_val <= max_valid_ts:
                session_info['is_valid'] = True
                session_info['reason'] = 'Within 6-day range'
                valid_sessions.append(session_info)
            else:
                session_info['is_valid'] = False
                session_info['reason'] = 'Outside 6-day range'
                invalid_sessions.append(session_info)

        results['all_sessions'] = all_sessions
        results['valid_sessions'] = valid_sessions
        results['invalid_sessions'] = invalid_sessions

        results['summary'] = {
            'total_sessions': len(all_sessions),
            'valid_sessions_count': len(valid_sessions),
            'invalid_sessions_count': len(invalid_sessions),
            'oldest_session': all_sessions[0]['timestamp_readable']
            if all_sessions
            else None,
            'newest_session': all_sessions[-1]['timestamp_readable']
            if all_sessions
            else None,
        }

        cursor.close()
        return results

    except Exception as e:
        return {'error': str(e)}
