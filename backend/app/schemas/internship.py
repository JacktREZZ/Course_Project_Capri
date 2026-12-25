from datetime import datetime

from pydantic import BaseModel, ConfigDict


class InternshipSearchOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    field: str
    keywords: list[str]
    location: str | None
    active: bool
    created_at: datetime
    last_checked_at: datetime | None
    next_check_at: datetime | None
    last_error: str | None
    found_count: int = 0


class InternshipPostingOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    source: str
    title: str
    company: str
    location: str
    url: str
    posted_at: datetime | None
    first_seen_at: datetime
    announced: bool


class RunOut(BaseModel):
    new: int
    already_open: int
    errors: dict[str, str]
    notified: bool


class SourceCheckOut(BaseModel):
    ok: bool
    count: int = 0
    error: str | None = None
    sample: list[str] = []
