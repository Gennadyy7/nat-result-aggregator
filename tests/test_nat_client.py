from __future__ import annotations

import asyncio
import os

import httpx
import pytest

os.environ.setdefault('KEYCLOAK_URL', 'http://keycloak_service:8080')
os.environ.setdefault('KEYCLOAK_REALM', 'test-realm')
os.environ.setdefault('KEYCLOAK_CLIENT_ID', 'test-client')
os.environ.setdefault('KEYCLOAK_SWAGGER_CLIENT_ID', 'test-swagger-client')
os.environ.setdefault('KEYCLOAK_SWAGGER_BASE_URL', 'http://localhost:8080')
os.environ.setdefault('NAT_API_BASE_URL', 'https://nat-api.example.com')
os.environ.setdefault('NAT_API_USER', 'operator@example.com')
os.environ.setdefault('NAT_API_TIMEOUT_SEC', '15.0')

from app.features.aggregation.client import NATClient


def test_download_file_returns_response_bytes(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b'file-data', request=request)

    async def run() -> bytes:
        original_client = httpx.AsyncClient

        def fake_client(*args: object, **kwargs: object) -> httpx.AsyncClient:
            return original_client(
                transport=httpx.MockTransport(handler),
                timeout=kwargs.get('timeout', 60.0),
            )

        monkeypatch.setattr(httpx, 'AsyncClient', fake_client)
        client = NATClient()
        return await client.download_file('http://example.com/file.csv')

    result = asyncio.run(run())
    assert result == b'file-data'


def test_download_file_raises_on_404(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, request=request)

    async def run() -> None:
        original_client = httpx.AsyncClient

        def fake_client(*args: object, **kwargs: object) -> httpx.AsyncClient:
            return original_client(
                transport=httpx.MockTransport(handler),
                timeout=kwargs.get('timeout', 60.0),
            )

        monkeypatch.setattr(httpx, 'AsyncClient', fake_client)
        client = NATClient()
        with pytest.raises(httpx.HTTPStatusError):
            await client.download_file('http://example.com/missing.csv')

    asyncio.run(run())


def test_nat_client_reads_timeout_from_settings() -> None:
    client = NATClient()

    assert client.timeout == 15.0
