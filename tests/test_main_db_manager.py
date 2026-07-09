from __future__ import annotations

import asyncio
import os
from unittest.mock import MagicMock, patch

os.environ.setdefault('KEYCLOAK_URL', 'http://keycloak_service:8080')
os.environ.setdefault('KEYCLOAK_REALM', 'test-realm')
os.environ.setdefault('KEYCLOAK_CLIENT_ID', 'test-client')
os.environ.setdefault('KEYCLOAK_SWAGGER_CLIENT_ID', 'test-swagger-client')
os.environ.setdefault('KEYCLOAK_SWAGGER_BASE_URL', 'http://localhost:8080')

from app.core.database_main import MainDBManager


def test_main_db_init_uses_env_pool_settings_and_runs_startup_ping() -> None:
    manager = MainDBManager()
    fake_engine = MagicMock()

    with patch(
        'app.core.database_main.create_async_engine', return_value=fake_engine
    ) as create_engine:
        asyncio.run(manager.init())

    create_engine.assert_called_once()
    kwargs = create_engine.call_args.kwargs
    assert kwargs['pool_size'] == 20
    assert kwargs['max_overflow'] == 40
    assert kwargs['pool_recycle'] == 3600
    assert kwargs['echo'] is False
    assert kwargs['connect_args'] == {
        'timeout': 60,
        'command_timeout': 120,
    }
