from __future__ import annotations

import os
from unittest.mock import patch

os.environ.setdefault('KEYCLOAK_URL', 'http://keycloak_service:8080')
os.environ.setdefault('KEYCLOAK_REALM', 'test-realm')
os.environ.setdefault('KEYCLOAK_CLIENT_ID', 'test-client')
os.environ.setdefault('KEYCLOAK_SWAGGER_CLIENT_ID', 'test-swagger-client')
os.environ.setdefault('KEYCLOAK_SWAGGER_BASE_URL', 'http://localhost:8080')

from app.core.database import informix_manager
from app.features.spin.router import health_check


def test_health_check_closes_informix_connection_on_failure() -> None:
    with patch.object(
        informix_manager,
        'get_connection',
        side_effect=RuntimeError('connection lost'),
    ):
        response = health_check()

    assert response.status_code == 503
    assert response.body == b'{"status":"error","detail":"connection lost"}'
