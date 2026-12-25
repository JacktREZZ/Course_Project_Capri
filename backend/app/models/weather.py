from datetime import date, datetime

from sqlalchemy import Boolean, Date, DateTime, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class WeatherReport(Base):
    """One row per day the morning report was delivered: prevents duplicates after a restart
    and gives the writer the last few messages to avoid repeating itself."""

    __tablename__ = "weather_reports"
    __table_args__ = (UniqueConstraint("report_date", name="uq_weather_report_date"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    report_date: Mapped[date] = mapped_column(Date, index=True)
    sent_at: Mapped[datetime] = mapped_column(DateTime)
    city: Mapped[str] = mapped_column(String(100))
    message: Mapped[str] = mapped_column(Text)


class WeatherPreference(Base):
    """The daily weather report's settings, changed by chatting with Capri (a single row, id=1).
    A NULL column means "use the value from .env"."""

    __tablename__ = "weather_preferences"

    id: Mapped[int] = mapped_column(primary_key=True)
    enabled: Mapped[bool | None] = mapped_column(Boolean, default=None)
    city: Mapped[str | None] = mapped_column(String(100), default=None)
    report_time: Mapped[str | None] = mapped_column(String(5), default=None)  # "HH:MM"
