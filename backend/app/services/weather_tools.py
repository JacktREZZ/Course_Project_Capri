"""Weather tools Gemini can call during a chat turn.

Unlike the database tools these are ``async`` (they call the weather service over the network);
the Gemini SDK awaits async tools directly. Like every tool they return a dict and never raise,
so the model can read an error and explain it.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Optional

from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models import WeatherPreference
from app.services.llm.base import LLMProvider
from app.services.notifier import Notifier
from app.services.reminder_service import now_local
from app.services.weather_service import (
    OpenMeteoClient,
    WeatherError,
    compose_message,
    facts_for,
    load_prefs,
)

_TIME_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
_TELEGRAM_OFF = "Telegram is not configured, so nothing can be sent to the user's phone yet"


def build_weather_tools(
    db: Session, client: OpenMeteoClient, llm: LLMProvider | None, notifier: Notifier | None
) -> list[Callable]:
    async def _facts(day: str, city: Optional[str]):
        day = (day or "today").strip().lower()
        if day not in ("today", "tomorrow"):
            raise WeatherError("day must be 'today' or 'tomorrow'; only those two are forecast")
        cfg = get_settings()
        chosen = (city or "").strip() or load_prefs(db, cfg).city
        try:
            return await facts_for(client, cfg, now_local(), day, chosen)
        except WeatherError as exc:
            if day == "today" and "Not enough" in str(exc):
                raise WeatherError("Today is almost over, so there is no forecast left; ask for tomorrow") from exc
            raise

    async def get_weather(day: str = "today", city: Optional[str] = None) -> dict:
        """Look up the weather forecast. day is 'today' (from now on) or 'tomorrow'. city is optional:
        leave it out for the user's usual city. Use this for ANY weather question and answer only from
        the result: temperatures are in °C, rain/snow hours are clock hours (24h), advice lists what the
        user should take or wear. Never guess a forecast."""
        try:
            facts = await _facts(day, city)
        except WeatherError as exc:
            return {"error": str(exc)}
        out = facts.for_prompt()
        out["day"] = facts.day.isoformat()
        return out

    async def send_weather_to_telegram(day: str = "today", city: Optional[str] = None) -> dict:
        """Send the weather forecast to the user's Telegram as a short friendly message, written
        for you by the weather writer. Use it when the user asks to be sent/texted/notified the weather.
        day is 'today' or 'tomorrow'; city is optional (default: the user's usual city). Afterwards
        just confirm in one short line; do not repeat the message."""
        if notifier is None:
            return {"error": _TELEGRAM_OFF}
        try:
            facts = await _facts(day, city)
        except WeatherError as exc:
            return {"error": str(exc)}
        text = await compose_message(facts, llm, [], get_settings().weather_language, morning=False)
        try:
            await notifier.send("", text)
        except Exception as exc:
            return {"error": f"Telegram delivery failed: {exc}"}
        return {"sent": True, "city": facts.city, "day": facts.when, "message": text}

    async def set_weather_report(
        enabled: Optional[bool] = None, report_time: Optional[str] = None, city: Optional[str] = None
    ) -> dict:
        """See or change the DAILY weather message sent to the user's Telegram. Call with no arguments
        to see the current settings. enabled: turn it on/off. report_time: when to send it, 24h 'HH:MM'
        (e.g. '07:30'). city: which city it is about; an empty string goes back to the default city.
        Only pass what the user asked to change."""
        cfg = get_settings()

        # Validate everything BEFORE touching the database: a tool must never roll back, because
        # that would also undo what other tools already did in the same chat turn.
        new_time = None
        if report_time is not None:
            match = _TIME_RE.match(report_time.strip())
            if not match:
                return {"error": "report_time must look like 08:00 (24-hour HH:MM)"}
            new_time = f"{int(match.group(1)):02d}:{match.group(2)}"
        new_city = None  # None = leave as is; "" = back to the default city
        if city is not None:
            new_city = ""
            if city.strip():
                try:  # fail now, not silently at 08:00 every morning
                    new_city = (await client.resolve_place(city, None, None)).name
                except WeatherError as exc:
                    return {"error": str(exc)}

        row = db.get(WeatherPreference, 1)
        if row is None:
            row = WeatherPreference(id=1)
            db.add(row)
        if enabled is not None:
            row.enabled = enabled
        if new_time is not None:
            row.report_time = new_time
        if new_city is not None:
            row.city = new_city or None
        db.flush()
        prefs = load_prefs(db, cfg)
        out = {
            "daily_report_enabled": prefs.enabled,
            "time": f"{prefs.hour:02d}:{prefs.minute:02d}",
            "city": prefs.city or cfg.weather_city,
        }
        if notifier is None:
            out["warning"] = _TELEGRAM_OFF
        return out

    return [get_weather, send_weather_to_telegram, set_weather_report]
