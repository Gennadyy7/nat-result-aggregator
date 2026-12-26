from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    JSON,
    DateTime,
    Index,
    Integer,
    MetaData,
    String,
    Text,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.core.database_main import (
    POSTGRES_INDEXES_NAMING_CONVENTION,
    MainBase as Base,
    MainTimestampMixin,
)


class AggregationQueueBase(DeclarativeBase):
    """Metadata owned exclusively by nat_result_aggregator.

    Naming convention mirrors the main service SSOT so DDL declarations
    (pk_/ix_/uq_ names) stay identical across both repositories.
    """

    metadata = MetaData(naming_convention=POSTGRES_INDEXES_NAMING_CONVENTION)


class AggregationTask(Base):
    """Задача агрегации результатов NAT.

    Декларации (комментарии, server_default) выровнены под SSOT основного
    сервиса (NatResultProcessingTask); схему создаёт только основной сервис.
    """

    __tablename__ = 'aggregation_tasks'

    id: Mapped[UUID] = mapped_column(
        Uuid,
        primary_key=True,
        default=uuid4,
        index=True,
        comment='Primary key (UUID v4, generated automatically)',
    )
    nat_batch_id: Mapped[UUID] = mapped_column(
        Uuid,
        nullable=False,
        index=True,
        unique=True,
        comment=(
            'Logical reference to NatBatch.id (no DB FK; '
            'aggregator runtime bounded context)'
        ),
    )
    status: Mapped[str] = mapped_column(
        String(32),
        default='pending',
        server_default='pending',
        comment=(
            'Result processing status '
            '(pending, downloading, aggregating, matching_spin, completed, failed)'
        ),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
        comment='Timestamp when result processing was started',
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        comment='Timestamp when result processing finished',
    )
    output_files: Mapped[list[dict[str, object]]] = mapped_column(
        JSONB().with_variant(JSON(), 'sqlite'),
        nullable=False,
        default=list,
        server_default=text("'[]'"),
        comment=(
            'Result files: [{index, aggregated_path, spin_matched_path}, ...]. '
            'Contains one item without split and one item per part after split'
        ),
    )
    total_lines: Mapped[int] = mapped_column(
        Integer,
        default=0,
        server_default=text('0'),
        comment='R: lines of the aggregated file fed to SPIN (passed _correct_line)',
    )
    error_message: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
        comment='Error description when result processing failed',
    )
    matched_count: Mapped[int | None] = mapped_column(
        Integer,
        default=0,
        comment='M_row: input rows that matched a SPIN3 session (row-level, duplicates counted)',
    )
    total_to_match: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
        comment='P: rows accepted for matching (parsed to ip/timestamp/region), batch sum',
    )
    unique_input_count: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
        comment='U: unique (ip, timestamp) pairs among accepted rows, batch-wide',
    )
    matched_unique_count: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
        comment='M_uniq: unique pairs that matched a SPIN3 session, batch-wide',
    )
    written_count: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
        comment='W: rows actually written to output files (unique complete sessions), batch-wide',
    )

    __table_args__ = (
        {
            'comment': (
                'External post-processing task for aggregating NAT results '
                'and SPIN3 matching; nat_batch_id is a logical UUID without DB FK'
            ),
        },
    )


class AggregationQueueEntry(AggregationQueueBase, MainTimestampMixin):
    """Внутренняя durable-очередь сервиса агрегации.

    Декларации выровнены под SSOT основного сервиса (NatAggregationQueueEntry):
    комментарии, naming convention, partial-индекс и порядок колонок.
    """

    __tablename__ = 'aggregation_queue'

    id: Mapped[UUID] = mapped_column(
        Uuid,
        primary_key=True,
        default=uuid4,
        comment='Primary key (UUID v4, generated automatically)',
    )
    nat_batch_id: Mapped[UUID] = mapped_column(
        Uuid,
        nullable=False,
        unique=True,
        index=True,
        comment=(
            'Logical reference to NatBatch.id (no DB FK; '
            'aggregator runtime bounded context)'
        ),
    )
    processing_type: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default='aggregation',
        server_default='aggregation',
        comment='Queue processing type (aggregation or spin_match)',
    )
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default='pending',
        server_default='pending',
        comment='Queue entry status (pending, processing, completed, failed)',
    )
    attempt_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text('0'),
        comment='Number of processing attempts for this queue entry',
    )
    next_attempt_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        comment='Earliest timestamp when the entry may be claimed again',
    )
    locked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        comment='Timestamp when a worker claimed the entry',
    )
    heartbeat_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        comment='Last heartbeat timestamp from the worker holding the lease',
    )
    worker_id: Mapped[str | None] = mapped_column(
        String(255),
        nullable=True,
        comment='Identifier of the worker currently holding the lease',
    )
    error_message: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
        comment='Last error description for retry or failed status',
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        comment='Timestamp when queue processing finished',
    )

    __table_args__ = (
        Index(
            'ix_aggregation_queue_pending',
            'next_attempt_at',
            'created_at',
            postgresql_where=text("status = 'pending'"),
        ),
        {
            'comment': (
                'Durable aggregation queue schema owned by intake; '
                'runtime processing belongs to nat_result_aggregator; '
                'nat_batch_id is a logical UUID without DB FK'
            ),
        },
    )
