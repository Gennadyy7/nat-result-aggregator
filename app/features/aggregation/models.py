from datetime import datetime

from sqlalchemy import DateTime, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database_main import MainBase as Base


class AggregationTask(Base):
    """Задача агрегации результатов NAT"""

    __tablename__ = 'aggregation_tasks'

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    nat_batch_id: Mapped[str] = mapped_column(
        String, nullable=False, index=True, comment='ID NatBatch из основного сервиса'
    )
    status: Mapped[str] = mapped_column(
        String, default='pending', comment='pending, processing, completed, failed'
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    output_file_path: Mapped[str | None] = mapped_column(
        String, nullable=True, comment='Путь к агрегированному файлу'
    )
    total_lines: Mapped[int] = mapped_column(Integer, default=0)
    error_message: Mapped[str | None] = mapped_column(String, nullable=True)
