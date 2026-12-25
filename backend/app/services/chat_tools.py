"""Functions Gemini may call during a chat turn.

Each tool returns a plain dict (never raises) so the model can read an error and
correct itself. They only flush; chat_service commits once the whole turn succeeded.
"""
from datetime import datetime
from typing import Callable, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import InternshipSearch, Task
from app.services import internship_service, task_service
from app.services.llm.base import LLMProvider
from app.services.notifier import Notifier
from app.services.reminder_service import now_local
from app.services.weather_service import OpenMeteoClient
from app.services.weather_tools import build_weather_tools

PRIORITIES = {"low", "medium", "high"}
STATUSES = {"todo", "done"}
_BAD_DATE = {"error": "due_at must be local ISO 8601 like 2026-11-07T17:00:00"}


def _view(t: Task) -> dict:
    return {
        "id": t.id,
        "title": t.title,
        "description": t.description,
        "due_at": t.due_at.isoformat() if t.due_at else None,
        "priority": t.priority,
        "status": t.status,
        "reminders": [r.remind_at.isoformat() for r in t.reminders if not r.sent],
    }


def _parse_due(value: str) -> tuple[bool, datetime | None]:
    """(ok, parsed). Empty string means 'no date'."""
    if not value.strip():
        return True, None
    parsed = task_service.to_datetime(value)
    return parsed is not None, parsed


def build_tools(
    db: Session,
    weather: OpenMeteoClient | None = None,
    llm: LLMProvider | None = None,
    notifier: Notifier | None = None,
) -> list[Callable]:
    def create_task(
        title: str,
        due_at: Optional[str] = None,
        priority: str = "medium",
        description: Optional[str] = None,
    ) -> dict:
        """Save a new task, event, meeting or reminder for the user.
        due_at is LOCAL time as ISO 8601 (YYYY-MM-DDTHH:MM:SS), resolved from the current
        date/time in the system prompt; omit it only if the user gave no time at all.
        priority: omit it unless the USER said the task is urgent or important, then use
        high; never decide it yourself. If due_at is set, reminders are scheduled
        automatically (1 day before and the morning of the event)."""
        if priority not in PRIORITIES:
            return {"error": "priority must be low, medium or high"}
        ok, due = _parse_due(due_at or "")
        if not ok:
            return _BAD_DATE
        task = task_service.create_task(db, title, due, priority, description)
        return {"created": _view(task)}

    def list_tasks(status: Optional[str] = None) -> dict:
        """List the user's tasks ordered by due date. status may be 'todo' or 'done'; omit for all.
        Call this to find task ids before updating or deleting."""
        if status is not None and status not in STATUSES:
            return {"error": "status must be todo or done"}
        q = select(Task).order_by(Task.due_at.is_(None), Task.due_at, Task.id).limit(50)
        if status:
            q = q.where(Task.status == status)
        return {"tasks": [_view(t) for t in db.scalars(q).all()]}

    def update_task(
        task_id: int,
        title: Optional[str] = None,
        due_at: Optional[str] = None,
        priority: Optional[str] = None,
        status: Optional[str] = None,
        description: Optional[str] = None,
    ) -> dict:
        """Change a task: rename, reschedule (due_at local ISO 8601, or empty string to remove
        the date), change priority, or mark it done/todo. Only pass fields that change.
        Reminders are rebuilt automatically when the date or status changes."""
        task = db.get(Task, task_id)
        if task is None:
            return {"error": f"no task with id {task_id}"}
        changes: dict = {}
        if title is not None:
            changes["title"] = title[:200]
        if description is not None:
            changes["description"] = description
        if priority is not None:
            if priority not in PRIORITIES:
                return {"error": "priority must be low, medium or high"}
            changes["priority"] = priority
        if status is not None:
            if status not in STATUSES:
                return {"error": "status must be todo or done"}
            changes["status"] = status
        if due_at is not None:
            ok, due = _parse_due(due_at)
            if not ok:
                return _BAD_DATE
            changes["due_at"] = due
        return {"updated": _view(task_service.update_task(db, task, changes))}

    def delete_task(task_id: int) -> dict:
        """Permanently delete a task and its reminders."""
        task = db.get(Task, task_id)
        if task is None:
            return {"error": f"no task with id {task_id}"}
        db.delete(task)
        db.flush()
        return {"deleted": task_id}

    # ---- internship watcher ------------------------------------------------------------

    def start_internship_search(
        field: str,
        keywords: Optional[list[str]] = None,
        location: Optional[str] = None,
    ) -> dict:
        """Start watching for internships and regular jobs in ONE field the USER named. Never call this with a
        field you chose yourself: if the user has not said which field, ask them first.
        keywords: 3-5 search terms for that field, e.g. for 'data science': ['data science',
        'machine learning', 'data analyst', 'veri bilimi']. Include Turkish terms too when
        useful. location: only if the user mentioned a city/country or 'remote'.
        The search runs in the background; the user is notified when openings appear."""
        if not field or not field.strip():
            return {"error": "field is required; ask the user which field they want"}
        search, created = internship_service.create_search(db, field, keywords, location, now_local())
        out = internship_service.view(search)
        out["already_existed"] = not created
        return {"search": out}

    def list_internship_searches() -> dict:
        """List the user's internship searches with their latest findings and when each is
        next checked. Use it to answer 'what did you find?' or to get an id."""
        rows = db.scalars(select(InternshipSearch).where(InternshipSearch.active.is_(True))).all()
        return {"searches": [internship_service.view(r) for r in rows]}

    def stop_internship_search(search_id: int) -> dict:
        """Stop and delete an internship search (and its stored findings)."""
        search = db.get(InternshipSearch, search_id)
        if search is None:
            return {"error": f"no internship search with id {search_id}"}
        db.delete(search)
        db.flush()
        return {"stopped": search_id}

    def check_internships_now(search_id: Optional[int] = None) -> dict:
        """Re-check internships right away instead of waiting for the next scheduled check
        (one search by id, or all when omitted). Results arrive as a notification shortly."""
        q = select(InternshipSearch).where(InternshipSearch.active.is_(True))
        if search_id is not None:
            q = q.where(InternshipSearch.id == search_id)
        rows = db.scalars(q).all()
        if not rows:
            return {"error": "no matching active internship search"}
        now = now_local()
        for r in rows:
            r.next_check_at = now
        db.flush()
        return {"scheduled": [r.id for r in rows]}

    tools = [
        create_task, list_tasks, update_task, delete_task,
        start_internship_search, list_internship_searches,
        stop_internship_search, check_internships_now,
    ]
    if weather is not None:
        tools += build_weather_tools(db, weather, llm, notifier)
    return tools
