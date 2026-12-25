import asyncio
import json

import pytest
from datetime import datetime, timedelta

from app.models import Reminder, Task
from app.services import reminder_service as rs


def _iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%S")


def _chat_tool(client, name: str, **kwargs):
    r = client.post("/api/chat", json={"message": f"call:{name}:{json.dumps(kwargs)}"})
    assert r.status_code == 200, r.text
    return r.json()


# ---- planning rules -------------------------------------------------------------------

def test_plan_three_days_out_gives_day_before_and_day_of():
    now = datetime(2026, 11, 4, 10, 0)
    due = datetime(2026, 11, 7, 17, 0)  # "in 3 days at 5 PM"
    plan = dict(rs.plan_reminders(due, now))
    assert plan["day_before"] == datetime(2026, 11, 6, 17, 0)
    assert plan["day_of"] == datetime(2026, 11, 7, 8, 0)


def test_plan_drops_past_reminders_and_handles_early_events():
    now = datetime(2026, 11, 4, 10, 0)
    # event tomorrow 09:00: the 24h-before moment already passed; day-of 08:00 still ahead
    plan = dict(rs.plan_reminders(datetime(2026, 11, 5, 9, 0), now))
    assert set(plan) == {"day_of"}
    # event at 07:00 (before the 08:00 day-of hour): falls back to 1h before
    plan = dict(rs.plan_reminders(datetime(2026, 11, 8, 7, 0), now))
    assert plan["day_of"] == datetime(2026, 11, 8, 6, 0)
    # event already past: nothing
    assert rs.plan_reminders(datetime(2026, 11, 1, 9, 0), now) == []


# ---- chat does the work ---------------------------------------------------------------

def test_chat_creates_task_with_reminders(client):
    due = rs.now_local() + timedelta(days=3)
    _chat_tool(client, "create_task", title="Team meeting", due_at=_iso(due), priority="high")
    tasks = client.get("/api/tasks").json()
    assert len(tasks) == 1 and tasks[0]["title"] == "Team meeting"
    kinds = sorted(r["kind"] for r in tasks[0]["reminders"])
    assert kinds == ["day_before", "day_of"]
    assert not any(r["sent"] for r in tasks[0]["reminders"])


def test_chat_update_reschedules_and_complete_clears_reminders(client):
    due = rs.now_local() + timedelta(days=3)
    _chat_tool(client, "create_task", title="Exam", due_at=_iso(due))
    tid = client.get("/api/tasks").json()[0]["id"]

    new_due = rs.now_local() + timedelta(days=10)
    _chat_tool(client, "update_task", task_id=tid, due_at=_iso(new_due))
    t = client.get(f"/api/tasks/{tid}").json()
    assert t["due_at"].startswith(new_due.strftime("%Y-%m-%d"))
    assert any(r["remind_at"].startswith((new_due - timedelta(days=1)).strftime("%Y-%m-%d")) for r in t["reminders"])

    _chat_tool(client, "update_task", task_id=tid, status="done")
    assert client.get(f"/api/tasks/{tid}").json()["reminders"] == []


def test_chat_delete_removes_task_and_reminders(client):
    due = rs.now_local() + timedelta(days=3)
    _chat_tool(client, "create_task", title="Dentist", due_at=_iso(due))
    tid = client.get("/api/tasks").json()[0]["id"]
    _chat_tool(client, "delete_task", task_id=tid)
    assert client.get("/api/tasks").json() == []


def test_tool_errors_are_returned_not_raised(client):
    out = _chat_tool(client, "create_task", title="x", due_at="next friday")
    assert "error" in out["reply"]
    assert client.get("/api/tasks").json() == []
    out = _chat_tool(client, "update_task", task_id=999, title="y")
    assert "no task" in out["reply"]


# ---- firing notifications -------------------------------------------------------------

def _db_with_task(client, due):
    from app.core.database import get_db
    from app.main import app

    gen = app.dependency_overrides[get_db]()
    db = next(gen)
    from app.services import task_service

    task = task_service.create_task(db, "Meeting", due_at=due)
    db.commit()
    db._gen = gen  # keep the generator alive, or its finally-block closes the session
    return db, task


def test_due_reminders_fire_once_and_only_once(client, notifier):
    now = rs.now_local()
    db, task = _db_with_task(client, now + timedelta(days=3))
    day_before = next(r for r in task.reminders if r.kind == "day_before")

    # nothing due yet
    assert asyncio.run(rs.process_due(db, notifier, now)) == 0
    # time passes the day-before reminder
    later = day_before.remind_at + timedelta(minutes=1)
    assert asyncio.run(rs.process_due(db, notifier, later)) == 1
    assert notifier.sent[0][0] == "Reminder: Meeting"
    assert "Tomorrow" in notifier.sent[0][1]
    # a second pass must not repeat it
    assert asyncio.run(rs.process_due(db, notifier, later)) == 0
    # the day-of reminder fires later
    day_of = next(r for r in task.reminders if r.kind == "day_of")
    assert asyncio.run(rs.process_due(db, notifier, day_of.remind_at + timedelta(minutes=1))) == 1
    assert "Today" in notifier.sent[1][1]


def test_no_notification_for_done_tasks_or_past_events(client, notifier):
    now = rs.now_local()
    db, task = _db_with_task(client, now + timedelta(days=3))
    task.status = "done"  # finished without going through sync (worst case)
    db.commit()
    assert asyncio.run(rs.process_due(db, notifier, now + timedelta(days=5))) == 0

    db2, task2 = _db_with_task(client, now + timedelta(days=3))
    # PC was off past the event itself: stale reminders are swallowed silently
    assert asyncio.run(rs.process_due(db2, notifier, now + timedelta(days=9))) == 0
    assert all(r.sent for r in db2.query(Reminder).filter(Reminder.task_id == task2.id))
    assert db2.query(Task).count() == 2


def test_notification_test_endpoint(client, notifier):
    assert client.post("/api/reminders/test").json() == {"sent": True}
    assert notifier.sent == [("Capri", "Notifications are working.")]


# ---- Telegram is the only channel: a failed send must never lose a reminder ---------------

class Flaky:
    """Notifier that fails on the given 1-based call numbers."""

    def __init__(self, fail_on=()):
        self.fail_on, self.calls, self.sent = set(fail_on), 0, []

    async def send(self, title, message):
        self.calls += 1
        if self.calls in self.fail_on:
            raise RuntimeError("telegram unreachable")
        self.sent.append(title)


def _task_with_reminders(client, title, due):
    from app.core.database import get_db
    from app.main import app
    from app.services import task_service

    gen = app.dependency_overrides[get_db]()
    db = next(gen)
    task = task_service.create_task(db, title, due_at=due)
    db.commit()
    db._gen = gen
    return db, task


def test_failed_send_leaves_the_reminder_pending_and_retries_it(client):
    now = rs.now_local()
    db, task = _task_with_reminders(client, "Exam", now + timedelta(days=3))
    when = min(r.remind_at for r in task.reminders) + timedelta(minutes=1)
    notifier = Flaky(fail_on={1})

    with pytest.raises(RuntimeError, match="unreachable"):
        asyncio.run(rs.process_due(db, notifier, when))
    db.expire_all()
    assert [r.sent for r in task.reminders if r.remind_at <= when] == [False]  # still pending

    assert asyncio.run(rs.process_due(db, notifier, when)) == 1  # Telegram is back: delivered
    assert notifier.sent == ["Reminder: Exam"]
    assert asyncio.run(rs.process_due(db, notifier, when)) == 0  # and not repeated


def test_a_failure_does_not_resend_reminders_that_already_went_out(client):
    now = rs.now_local()
    db, task_a = _task_with_reminders(client, "A", now + timedelta(days=3))
    _, task_b = _task_with_reminders(client, "B", now + timedelta(days=3))
    # the moment just after both "day before" reminders (never the later "day of" ones)
    when = max(r.remind_at for t in (task_a, task_b) for r in t.reminders if r.kind == "day_before") + timedelta(minutes=1)
    notifier = Flaky(fail_on={2})  # first delivery works, second fails

    with pytest.raises(RuntimeError):
        asyncio.run(rs.process_due(db, notifier, when))
    assert notifier.sent == ["Reminder: A"]

    assert asyncio.run(rs.process_due(db, notifier, when)) == 1  # only B is retried
    assert notifier.sent == ["Reminder: A", "Reminder: B"]


def test_reminders_for_events_that_passed_while_telegram_was_down_are_dropped_quietly(client):
    now = rs.now_local()
    db, task = _task_with_reminders(client, "Old", now + timedelta(days=3))
    long_after = now + timedelta(days=9)
    notifier = Flaky()
    assert asyncio.run(rs.process_due(db, notifier, long_after)) == 0
    assert notifier.sent == [] and all(r.sent for r in task.reminders)
