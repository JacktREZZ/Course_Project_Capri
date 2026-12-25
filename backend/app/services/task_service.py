from datetime import datetime

from sqlalchemy.orm import Session

from app.models import Task
from app.services.reminder_service import sync_reminders


def to_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value).replace(tzinfo=None)
    except ValueError:
        return None


def create_task(
    db: Session,
    title: str,
    due_at: datetime | None = None,
    priority: str = "medium",
    description: str | None = None,
) -> Task:
    """Add a task and its reminders to the session (flushed, not committed)."""
    task = Task(
        title=title[:200],
        description=description,
        due_at=due_at,
        priority=priority,
        status="todo",  # explicit: column defaults only apply at flush, sync_reminders needs it now
    )
    db.add(task)
    sync_reminders(task)
    db.flush()
    return task


def update_task(db: Session, task: Task, changes: dict) -> Task:
    """Apply field changes; reminders are rebuilt if the date or status changed."""
    for field, value in changes.items():
        setattr(task, field, value)
    if "due_at" in changes or "status" in changes:
        sync_reminders(task)
    db.flush()
    return task
