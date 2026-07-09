from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import DateTime, Integer, String, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database_main import MainBase as Base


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
    aggregated_file_path: Mapped[str | None] = mapped_column(
        String, nullable=True, comment='Путь к агрегированному файлу'
    )
    spin_matched_file_path: Mapped[str | None] = mapped_column(
        String,
        nullable=True,
        comment='Путь к итоговому файлу после сопоставления с SPIN3',
    )
    total_lines: Mapped[int] = mapped_column(Integer, default=0)
    error_message: Mapped[str | None] = mapped_column(String, nullable=True)
    matched_count: Mapped[int | None] = mapped_column(
        Integer, default=0, comment='Сколько записей сопоставлено с SPIN3'
    )
    total_to_match: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment='Всего записей для сопоставления'
    )
