import asyncio
import logging
from collections.abc import Callable
from datetime import timedelta

from app.core.config import get_settings
from app.services.health import beat
from app.core.database import SessionLocal
from app.services.internship_service import process_due_searches
from app.services.internship_sources import JobSource
from app.services.llm.base import LLMProvider
from app.services.notifier import Notifier
from app.services.reminder_service import now_local, process_due
from app.services.weather_service import OpenMeteoClient, process_weather_report

logger = logging.getLogger("capri.scheduler")


async def run_forever(notifier: Notifier, interval: int) -> None:
    """Poll for due reminders. The first pass also catches up on reminders missed while off."""
    while True:
        beat("reminders")
        try:
            with SessionLocal() as db:
                await process_due(db, notifier, now_local())
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Reminder pass failed; will retry")
        await asyncio.sleep(interval)


async def run_internship_checks(sources: list[JobSource], notifier: Notifier, poll_seconds: int) -> None:
    """Poll for internship searches that are due and run them. Each search has its own
    schedule (next_check_at), so this loop is cheap and most passes do nothing."""
    cfg = get_settings()
    while True:
        beat("internships")
        try:
            with SessionLocal() as db:
                await process_due_searches(
                    db, sources, notifier, now_local(),
                    cfg.check_times, cfg.internship_retry_minutes,
                )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Internship pass failed; will retry")
        await asyncio.sleep(poll_seconds)


async def run_weather_reports(
    client: OpenMeteoClient,
    get_llm: Callable[[], LLMProvider | None],
    notifier: Notifier,
    poll_seconds: int = 30,
) -> None:
    """Send the morning weather text once per day. Cheap polling: a pass only does work during
    the report window, and a failed attempt (no internet, Telegram down) waits before retrying."""
    cfg = get_settings()
    retry_at = None
    while True:
        beat("weather")
        try:
            now = now_local()
            if retry_at is None or now >= retry_at:
                with SessionLocal() as db:
                    await process_weather_report(db, now, client, get_llm(), notifier, cfg)
                retry_at = None
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            retry_at = now_local() + timedelta(minutes=cfg.weather_retry_minutes)
            logger.warning("Weather report not sent (%s); retrying at %s", exc, retry_at.strftime("%H:%M"))
        await asyncio.sleep(poll_seconds)
