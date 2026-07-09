from __future__ import annotations

from datetime import datetime
import os
from types import SimpleNamespace
from typing import cast
from unittest.mock import Mock

os.environ.setdefault('KEYCLOAK_URL', 'http://keycloak_service:8080')
os.environ.setdefault('KEYCLOAK_REALM', 'test-realm')
os.environ.setdefault('KEYCLOAK_CLIENT_ID', 'test-client')
os.environ.setdefault('KEYCLOAK_SWAGGER_CLIENT_ID', 'test-swagger-client')
os.environ.setdefault('KEYCLOAK_SWAGGER_BASE_URL', 'http://localhost:8080')

from app.adapters.informix_adapter import InformixSPINAdapter
from app.core.database import InformixManager


def test_get_connection_initializes_connection_when_missing() -> None:
    manager = InformixManager()
    fresh_connection = cast(object, SimpleNamespace())

    manager._conn = None
    manager.close = Mock()  # type: ignore[method-assign]
    manager.init = Mock(side_effect=lambda: setattr(manager, '_conn', fresh_connection))  # type: ignore[method-assign]

    result = manager.get_connection()

    assert result is fresh_connection
    manager.close.assert_called_once()
    manager.init.assert_called_once()


def test_adapter_returns_empty_list_when_single_table_query_fails(
    monkeypatch: object,
) -> None:
    adapter = InformixSPINAdapter()
    cursor = Mock()
    cursor.execute.side_effect = RuntimeError('stale connection')
    connection = Mock()
    connection.cursor.return_value = cursor

    monkeypatch.setattr(
        'app.adapters.informix_adapter.informix_manager.get_connection',
        Mock(return_value=connection),
    )

    result = adapter._query_sessions_single_table(
        table_name='o_spin_3:sb_d01',
        filter_field=adapter._FILTER_LOGIN,
        filter_value='user1',
        ts_from=1,
        ts_to=2,
    )

    assert result == []
    cursor.close.assert_called_once()


def test_adapter_returns_empty_list_when_multi_table_query_fails(
    monkeypatch: object,
) -> None:
    adapter = InformixSPINAdapter()
    cursor = Mock()
    cursor.execute.side_effect = RuntimeError('query failed')
    connection = Mock()
    connection.cursor.return_value = cursor

    monkeypatch.setattr(
        'app.adapters.informix_adapter.informix_manager.get_connection',
        Mock(return_value=connection),
    )

    result = adapter._query_sessions_multi_table(
        filter_field=adapter._FILTER_LOGIN,
        filter_value='user1',
        date_from=datetime(2025, 1, 1),
        date_to=datetime(2025, 1, 1, 0, 0, 2),
    )

    assert result == []
    cursor.close.assert_called_once()
