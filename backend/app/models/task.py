from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import DateTime, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base

if TYPE_CHECKING:
    from app.models.reminder import Reminder


class Task(Base):
    __tablename__ = "tasks"

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(200))
    description: Mapped[str | None] = mapped_column(Text, default=None)
    due_at: Mapped[datetime | None] = mapped_column(DateTime, default=None, index=True)
    status: Mapped[str] = mapped_column(String(20), default="todo", index=True)  # todo | done
    priority: Mapped[str] = mapped_column(String(10), default="medium")  # low | medium | high
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    reminders: Mapped[list["Reminder"]] = relationship(
        back_populates="task",
        cascade="all, delete-orphan",
        order_by="Reminder.remind_at",
    )
