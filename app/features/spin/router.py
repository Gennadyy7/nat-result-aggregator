from datetime import datetime

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse, Response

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
            sample_logins: list[dict[str, object]] = []
            databases_checked: list[str] = []

            cursor.execute(
                "SELECT name FROM sysmaster:sysdatabases WHERE name LIKE 'spin_3_%' ORDER BY name"
            )
            spin_dbs = [
                InformixSPINAdapter.safe_str(row[0]).strip()
                for row in cursor.fetchall()
            ]
            databases_checked.extend(spin_dbs)

            for db_name in spin_dbs:
                try:
                    cursor.execute(f"""
                        SELECT tabname FROM {db_name}:systables 
                        WHERE tabtype='T' AND tabname LIKE 'sb_m%'
                        ORDER BY tabname
                    """)
                    month_tables = [
                        InformixSPINAdapter.safe_str(row[0]).strip()
                        for row in cursor.fetchall()
                    ]

                    for table_name in month_tables:
                        full_table = f'{db_name}:{table_name}'

                        try:
                            cursor.execute(f"""
                                SELECT FIRST 100 DISTINCT login, user_name 
                                FROM {full_table} 
                                WHERE status_type='Start'
                                  AND login IS NOT NULL
                                  AND login > 0
                            """)
                            rows = cursor.fetchall()

                            if rows:
                                for row in rows:
                                    sample_logins.append(
                                        {
                                            'database': db_name,
                                            'table': table_name,
                                            'login': InformixSPINAdapter.safe_str(
                                                row[0]
                                            ).strip(),
                                            'user_name': InformixSPINAdapter.safe_str(
                                                row[1]
                                            ).strip(),
                                        }
                                    )
                                break
                        except Exception:
                            try:
                                cursor.execute(f"""
                                    SELECT FIRST 10 login, user_name 
                                    FROM {full_table} 
                                    WHERE status_type='Start'
                                      AND login IS NOT NULL
                                      AND login > 0
                                """)
                                rows = cursor.fetchall()
                                for row in rows:
                                    sample_logins.append(
                                        {
                                            'database': db_name,
                                            'table': table_name,
                                            'login': InformixSPINAdapter.safe_str(
                                                row[0]
                                            ).strip(),
                                            'user_name': InformixSPINAdapter.safe_str(
                                                row[1]
                                            ).strip(),
                                        }
                                    )
                                break
                            except Exception:
                                continue

                except Exception as e:
                    sample_logins.append({'database': db_name, 'error': str(e)[:200]})

            return {
                'sample_logins': sample_logins,
                'databases_checked': databases_checked,
            }
        finally:
            cursor.close()
    except Exception as e:
        return {'error': str(e)}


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
                    'min_readable': datetime.utcfromtimestamp(min_ts).isoformat() + 'Z',
                    'max_readable': datetime.utcfromtimestamp(max_ts).isoformat() + 'Z',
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


@protected_router.get('/debug/test_ips', response_model=None)
def debug_test_ips(
    database: str = Query(default='o_spin_3', description='Имя БД'),
    table: str = Query(
        default='sb_d04', description='Имя таблицы (например, sb_d04, sb_d05, sb_d06)'
    ),
    limit: int = Query(default=20, ge=1, le=10000, description='Количество записей'),
    format: str = Query(
        default='text',
        description='Формат вывода: text (plain CSV) или json',
    ),
) -> Response | dict[str, object]:
    """
    Возвращает тестовые данные в формате NAT-файла.

    По умолчанию возвращает plain text (CSV), который можно сразу
    сохранить в файл и использовать для тестирования агрегации.
    """
    try:
        conn = informix_manager.get_connection()
        cursor = conn.cursor()

        try:
            cursor.execute(f"""
                SELECT FIRST {limit}
                    framed_ip,
                    timestamp,
                    login,
                    user_name,
                    station_id,
                    status_type,
                    nas_ip,
                    session_id
                FROM {database}:{table}
                WHERE framed_ip > 0
                  AND timestamp > 0
                  AND status_type = 'Start'
                ORDER BY timestamp DESC
            """)

            rows = cursor.fetchall()

            safe_int = InformixSPINAdapter.safe_int
            int_to_ip = InformixSPINAdapter.int_to_ip

            csv_lines: list[str] = []
            records: list[dict[str, object]] = []

            common_resource_ip = '37.214.67.192'

            for idx, row in enumerate(rows):
                framed_ip_int = safe_int(row[0])
                timestamp_int = safe_int(row[1])

                ip_str = int_to_ip(framed_ip_int)

                try:
                    dt = datetime.fromtimestamp(timestamp_int)
                    dt_str = dt.strftime('%Y-%m-%d %H:%M:%S')
                except (ValueError, OSError, OverflowError):
                    dt_str = ''

                src_port = 1024 + ((idx * 7919 + timestamp_int) % 64511)

                dst_port = 53 if idx % 3 == 0 else 443

                nas_ip_int = safe_int(row[6])
                src_xlated = (
                    int_to_ip(nas_ip_int)
                    if nas_ip_int > 0
                    else f'86.57.{(idx % 255) + 1}.{(idx * 3 % 255) + 1}'
                )

                src_port_xlated = 5000 + (idx % 1000)

                region = '7'

                csv_line = (
                    f'{dt_str};'
                    f'"{ip_str}";'
                    f'"{common_resource_ip}";'
                    f'{src_port};'
                    f'{dst_port};'
                    f'"{src_xlated}";'
                    f'{src_port_xlated};'
                    f'"{region}"'
                )
                csv_lines.append(csv_line)

                records.append(
                    {
                        'ip_str': ip_str,
                        'timestamp_unix': timestamp_int,
                        'datetime_readable': dt_str,
                        'login': InformixSPINAdapter.safe_str(row[2]),
                        'user_name': InformixSPINAdapter.safe_str(row[3]),
                        'station_id': InformixSPINAdapter.safe_str(row[4]),
                        'nas_ip': src_xlated,
                        'csv_line': csv_line,
                    }
                )

            if format.lower() == 'text':
                content = '\n'.join(csv_lines)
                return Response(
                    content=content,
                    media_type='text/plain; charset=utf-8',
                    headers={
                        'Content-Disposition': f'inline; filename="test_nat_{table}.csv"',
                    },
                )

            return {
                'database': database,
                'table': table,
                'total_found': len(records),
                'hint': (
                    'Используйте ?format=text для получения plain text. '
                    'Формат: datetime;"framed_ip";"resource_ip";src_port;dst_port;"src_xlated";src_port_xlated;"region"'
                ),
                'csv_lines': csv_lines,
                'records': records,
            }
        finally:
            cursor.close()

    except Exception as e:
        return {'error': str(e), 'error_type': type(e).__name__}
