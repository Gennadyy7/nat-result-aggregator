from __future__ import annotations

import asyncio
import os
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import uuid4

os.environ.setdefault('KEYCLOAK_URL', 'http://keycloak_service:8080')
os.environ.setdefault('KEYCLOAK_REALM', 'test-realm')
os.environ.setdefault('KEYCLOAK_CLIENT_ID', 'test-client')
os.environ.setdefault('KEYCLOAK_SWAGGER_CLIENT_ID', 'test-swagger-client')
os.environ.setdefault('KEYCLOAK_SWAGGER_BASE_URL', 'http://localhost:8080')

from app.features.aggregation.router import _run_aggregation_background


def test_background_task_marks_failed_when_no_output_file() -> None:
    batch_id = uuid4()
    mock_service = AsyncMock()
    mock_service.aggregate_batch_with_progress = AsyncMock(
        return_value={
            'output_file': None,
            'split_output_paths': None,
            'total_lines': 0,
        }
    )
    mock_service.fail_task = AsyncMock()

    with patch(
        'app.features.aggregation.router.AggregationService',
        return_value=mock_service,
    ):
        asyncio.run(_run_aggregation_background(batch_id, Path('/tmp')))

    mock_service.fail_task.assert_not_awaited()
    mock_service.finalize_task.assert_not_awaited()
