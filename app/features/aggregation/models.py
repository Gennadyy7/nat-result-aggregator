from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import DateTime, Integer, String, Text, Uuid, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.core.database_main import MainBase as Base


class AggregationQueueBase(DeclarativeBase):
    """Metadata owned exclusively by nat_result_aggregator."""


class AggregationTask(Base):
    """Задача агрегации результатов NAT"""

    __tablename__ = 'aggregation_tasks'

    id: Mapped[UUID] = mapped_column(
        Uuid,
        primary_key=True,
        default=uuid4,
        index=True,
    )
    nat_batch_id: Mapped[UUID] = mapped_column(
        Uuid,
        nullable=False,
        index=True,
        unique=True,
        comment='ID NatBatch из основного сервиса',
    )
    status: Mapped[str] = mapped_column(
        String,
        default='pending',
        comment='pending | downloading | aggregating | matching_spin | completed | failed',
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    output_files: Mapped[list[dict[str, object]]] = mapped_column(
        JSONB,
        nullable=False,
        default=list,
        server_default=text("'[]'::jsonb"),
        comment=(
            'Файлы задачи: '
            '[{index, aggregated_path, spin_matched_path}, ...]. '
            'NAT: заполняется в finalize. Manual upload: main заранее пишет '
            'aggregated_path (spin_matched_path=null), после SPIN — оба пути. '
            'Без сплита — один элемент; со сплитом — по элементу на каждый part'
        ),
    )
    total_lines: Mapped[int] = mapped_column(Integer, default=0)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    matched_count: Mapped[int | None] = mapped_column(
        Integer, default=0, comment='Сколько записей сопоставлено с SPIN3'
    )
    total_to_match: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment='Всего записей для сопоставления'
    )


class AggregationQueueEntry(AggregationQueueBase):
    """Внутренняя durable-очередь сервиса агрегации."""

    __tablename__ = 'aggregation_queue'

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    nat_batch_id: Mapped[UUID] = mapped_column(
        Uuid,
        nullable=False,
        unique=True,
        index=True,
    )
    processing_type: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default='aggregation',
        server_default='aggregation',
    )
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default='pending',
        server_default='pending',
    )
    attempt_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text('0'),
    )
    next_attempt_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    locked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    heartbeat_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    worker_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
