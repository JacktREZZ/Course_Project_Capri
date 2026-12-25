from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

import logging

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models import Reminder, Task
from app.services.notifier import Notifier


logger = logging.getLogger("capri.reminders")


def now_local() -> datetime:
    """Current wall-clock time in APP_TIMEZONE, as a naive datetime (matches Task.due_at)."""
    return datetime.now(ZoneInfo(get_settings().app_timezone)).replace(tzinfo=None)


def plan_reminders(due_at: datetime, now: datetime) -> list[tuple[str, datetime]]:
    """Two reminders: 24h before, and the morning of the day. Past moments are dropped."""
    day_before = due_at - timedelta(days=1)
    day_of = datetime.combine(due_at.date(), time(get_settings().day_of_reminder_hour))
    if day_of >= due_at:  # very early event: fall back to one hour before
        day_of = due_at - timedelta(hours=1)
    return [(k, at) for k, at in (("day_before", day_before), ("day_of", day_of)) if at > now]


def sync_reminders(task: Task) -> None:
    """Rebuild a task's reminders from its current due date/status."""
    task.reminders.clear()
    if task.status != "todo" or task.due_at is None:
        return
    for kind, at in plan_reminders(task.due_at, now_local()):
        task.reminders.append(Reminder(remind_at=at, kind=kind))


def describe_due(due: datetime, now: datetime) -> str:
    days = (due.date() - now.date()).days
    clock = due.strftime("%H:%M")
    if days == 0:
        return f"Today at {clock}"
    if days == 1:
        return f"Tomorrow at {clock}"
    return due.strftime("%a %d %b") + f" at {clock}"


async def process_due(db: Session, notifier: Notifier, now: datetime) -> int:
    """Send every reminder whose time has come. Returns how many notifications were sent.

    Reminders for finished tasks, or for events that already passed (e.g. the PC was off),
    are marked sent silently instead of nagging about the past.

    A reminder is marked sent only after Telegram accepted it and is committed immediately,
    so a failure (no internet, Telegram down) raises, leaves it pending and gets retried on the
    next pass, and never re-sends the ones already delivered.
    """
    due = db.scalars(
        select(Reminder).where(Reminder.sent.is_(False), Reminder.remind_at <= now)
    ).all()
    sent = 0
    for r in due:
        task = r.task
        if task.status != "todo" or task.due_at is None or task.due_at < now:
            r.sent = True
            continue
        await notifier.send(f"Reminder: {task.title}", describe_due(task.due_at, now))
        r.sent = True
        db.commit()
        sent += 1
        logger.info("Reminder sent: %s (%s)", task.title, r.kind)
    db.commit()
    return sent
