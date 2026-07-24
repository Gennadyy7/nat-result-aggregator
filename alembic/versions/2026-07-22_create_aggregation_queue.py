"""create aggregator-owned durable queue

Revision ID: 9c6d4e2f1a70
Revises:
Create Date: 2026-07-22 09:45:00

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = '9c6d4e2f1a70'
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        'aggregation_queue',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('nat_batch_id', sa.Uuid(), nullable=False),
        sa.Column(
            'processing_type',
            sa.String(length=32),
            server_default='aggregation',
            nullable=False,
        ),
        sa.Column(
            'status',
            sa.String(length=32),
            server_default='pending',
            nullable=False,
        ),
        sa.Column(
            'attempt_count',
            sa.Integer(),
            server_default=sa.text('0'),
            nullable=False,
        ),
        sa.Column('next_attempt_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('locked_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('heartbeat_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('worker_id', sa.String(length=255), nullable=True),
        sa.Column('error_message', sa.Text(), nullable=True),
        sa.Column(
            'created_at',
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            'updated_at',
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column('completed_at', sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint('id', name='pk_aggregation_queue'),
        sa.UniqueConstraint(
            'nat_batch_id',
            name='uq_aggregation_queue_nat_batch_id',
        ),
    )
    op.create_index(
        'ix_aggregation_queue_nat_batch_id',
        'aggregation_queue',
        ['nat_batch_id'],
        unique=False,
    )
    op.create_index(
        'ix_aggregation_queue_pending',
        'aggregation_queue',
        ['next_attempt_at', 'created_at'],
        unique=False,
        postgresql_where=sa.text("status = 'pending'"),
    )


def downgrade() -> None:
    op.drop_index('ix_aggregation_queue_pending', table_name='aggregation_queue')
    op.drop_index(
        'ix_aggregation_queue_nat_batch_id',
        table_name='aggregation_queue',
    )
    op.drop_table('aggregation_queue')
