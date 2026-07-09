from __future__ import annotations

import os
from uuid import uuid4

os.environ.setdefault('KEYCLOAK_URL', 'http://keycloak_service:8080')
os.environ.setdefault('KEYCLOAK_REALM', 'test-realm')
os.environ.setdefault('KEYCLOAK_CLIENT_ID', 'test-client')
os.environ.setdefault('KEYCLOAK_SWAGGER_CLIENT_ID', 'test-swagger-client')
os.environ.setdefault('KEYCLOAK_SWAGGER_BASE_URL', 'http://localhost:8080')
os.environ.setdefault('NAT_API_BASE_URL', 'https://nat-api.example.com')
os.environ.setdefault('NAT_API_USER', 'operator@example.com')

from sqlalchemy import DateTime

from app.core.config import Settings
from app.features.aggregation.models import AggregationTask


def test_aggregation_task_has_worker_tracking_fields() -> None:
    batch_id = uuid4()
    task = AggregationTask(
        nat_batch_id=batch_id,
        status='pending',
    )

    column_names = {column.name for column in AggregationTask.__table__.columns}

    assert task.nat_batch_id == batch_id
    assert task.status == 'pending'
    assert task.completed_at is None
    assert {
        'nat_batch_id',
        'status',
        'created_at',
        'completed_at',
        'matched_count',
        'total_lines',
    } <= column_names


def test_aggregation_task_datetime_columns_are_timezone_aware() -> None:
    for column_name in ('created_at', 'completed_at'):
        column = AggregationTask.__table__.columns[column_name]
        assert isinstance(column.type, DateTime)
        assert column.type.timezone is True


def test_settings_has_aggregation_worker_defaults() -> None:
    settings = Settings()

    assert settings.BATCH_NOTIFY_CLIENT_ID == 'nat_batch_notify_worker_client'
