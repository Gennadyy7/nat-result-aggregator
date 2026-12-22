from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import JSON, DateTime, Integer, String, Text, Uuid, func, text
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
        JSONB().with_variant(JSON(), 'sqlite'),
        nullable=False,
        default=list,
        server_default=text("'[]'"),
        comment=(
            'Файлы задачи: '
            '[{index, aggregated_path, spin_matched_path}, ...]. '
            'NAT: заполняется в finalize. Manual upload: main заранее пишет '
            'aggregated_path (spin_matched_path=null), после SPIN — оба пути. '
            'Без сплита — один элемент; со сплитом — по элементу на каждый part'
        ),
    )
    total_lines: Mapped[int] = mapped_column(
        Integer,
        default=0,
        comment='R: строки агрегированного файла, поданные в SPIN (прошли _correct_line)',
    )
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    matched_count: Mapped[int | None] = mapped_column(
        Integer,
        default=0,
        comment='M_row: входные строки, для которых нашлась сессия SPIN3 (row-level, с дубликатами)',
    )
    total_to_match: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
        comment='P: строки, взятые в обработку (распарсены в ip/timestamp/region), сумма по батчу',
    )
    unique_input_count: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
        comment='U: уникальные пары (ip, timestamp) среди взятых в обработку, по батчу',
    )
    matched_unique_count: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
        comment='M_uniq: уникальные пары, для которых нашлась сессия SPIN3, по батчу',
    )
    written_count: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
        comment='W: строки, реально записанные в итоговые файлы (уникальные полные сессии), по батчу',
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
