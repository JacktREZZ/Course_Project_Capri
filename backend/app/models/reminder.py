from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import Boolean, DateTime, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base

if TYPE_CHECKING:
    from app.models.task import Task


class Reminder(Base):
    __tablename__ = "reminders"

    id: Mapped[int] = mapped_column(primary_key=True)
    task_id: Mapped[int] = mapped_column(ForeignKey("tasks.id", ondelete="CASCADE"), index=True)
    remind_at: Mapped[datetime] = mapped_column(DateTime, index=True)  # local time, naive
    kind: Mapped[str] = mapped_column(String(20))  # day_before | day_of
    sent: Mapped[bool] = mapped_column(Boolean, default=False, index=True)

    task: Mapped["Task"] = relationship(back_populates="reminders")
