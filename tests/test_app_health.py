from __future__ import annotations

import os

os.environ.setdefault('KEYCLOAK_URL', 'http://keycloak_service:8080')
os.environ.setdefault('KEYCLOAK_REALM', 'test-realm')
os.environ.setdefault('KEYCLOAK_CLIENT_ID', 'test-client')
os.environ.setdefault('KEYCLOAK_SWAGGER_CLIENT_ID', 'test-swagger-client')
os.environ.setdefault('KEYCLOAK_SWAGGER_BASE_URL', 'http://localhost:8080')

from app.main import app, root


def test_root_returns_service_metadata() -> None:
    assert root() == {
        'service': 'spin-service',
        'docs': '/docs',
        'health': '/spin/health',
    }


def test_app_registers_expected_public_routes() -> None:
    route_paths = {route.path for route in app.routes}

    assert '/' in route_paths
    assert '/spin/health' in route_paths
    assert '/test-files' in route_paths
