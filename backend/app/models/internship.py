from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base


class InternshipSearch(Base):
    """A standing search for internships in one field, created by chatting with Capri."""

    __tablename__ = "internship_searches"

    id: Mapped[int] = mapped_column(primary_key=True)
    field: Mapped[str] = mapped_column(String(100))
    keywords: Mapped[list[str]] = mapped_column(JSON, default=list)
    location: Mapped[str | None] = mapped_column(String(100), default=None)
    active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    # Scheduling / health (local naive time, like Task.due_at)
    next_check_at: Mapped[datetime | None] = mapped_column(DateTime, default=None, index=True)
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime, default=None)
    last_error: Mapped[str | None] = mapped_column(Text, default=None)
    # Sources whose existing postings were already recorded silently. A source that is
    # first reached later (it was down before) gets its own silent baseline, so old
    # postings are never announced as "new".
    baselined_sources: Mapped[list[str]] = mapped_column(JSON, default=list)

    postings: Mapped[list["InternshipPosting"]] = relationship(
        back_populates="search",
        cascade="all, delete-orphan",
        order_by="InternshipPosting.first_seen_at.desc()",
    )


class InternshipPosting(Base):
    __tablename__ = "internship_postings"
    __table_args__ = (UniqueConstraint("search_id", "fingerprint", name="uq_posting_per_search"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    search_id: Mapped[int] = mapped_column(
        ForeignKey("internship_searches.id", ondelete="CASCADE"), index=True
    )
    fingerprint: Mapped[str] = mapped_column(String(64))  # sha1(company|title): dedupes across sources
    source: Mapped[str] = mapped_column(String(30))
    title: Mapped[str] = mapped_column(String(300))
    company: Mapped[str] = mapped_column(String(200), default="")
    location: Mapped[str] = mapped_column(String(200), default="")
    url: Mapped[str] = mapped_column(String(1000))
    posted_at: Mapped[datetime | None] = mapped_column(DateTime, default=None)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime)
    announced: Mapped[bool] = mapped_column(Boolean, default=True)  # False = silent baseline

    search: Mapped["InternshipSearch"] = relationship(back_populates="postings")
