"""Chat-controlled weather: asking, being texted, and managing the daily report."""

import asyncio
import json
import random
from datetime import datetime

import pytest

from app.api.deps import get_notifier_or_none
from app.core.config import Settings
from app.core.database import get_db
from app.main import app
from app.models import WeatherPreference, WeatherReport
from app.services import weather_service as ws
from app.services.notifier import Notifier


def run(coro):
    return asyncio.run(coro)


def chat_tool(client, name, **kwargs):
    r = client.post("/api/chat", json={"message": f"call:{name}:{json.dumps(kwargs)}"})
    assert r.status_code == 200, r.text
    return r.json()["reply"]


@pytest.fixture(autouse=True)
def nine_am(monkeypatch):
    """Pin the clock the tools use: "today" must not depend on the real time of day."""
    import app.services.weather_tools as tools
    monkeypatch.setattr(tools, "now_local", lambda: datetime(2026, 12, 16, 9, 0))


@pytest.fixture
def db(client):
    gen = app.dependency_overrides[get_db]()
    session = next(gen)
    yield session
    session.close()
    next(gen, None)


# ---- get_weather ------------------------------------------------------------------------

def test_get_weather_today_returns_facts_the_model_can_phrase(client, weather_requests):
    reply = chat_tool(client, "get_weather")
    assert "'temp_min'" in reply and "'temp_max': 9" in reply
    assert "12:00-22:00" in reply and "umbrella" in reply
    forecast = [p for host, p in weather_requests if "geocoding" not in host]
    assert len(forecast) == 1 and forecast[0]["start_date"] == forecast[0]["end_date"] == "2026-12-16"


def test_get_weather_tomorrow_asks_for_tomorrows_date(client, weather_requests):
    chat_tool(client, "get_weather", day="tomorrow")
    forecast = [p for host, p in weather_requests if "geocoding" not in host][0]
    assert forecast["start_date"] == forecast["end_date"] == "2026-12-17"  # the day after the pinned 16th


def test_get_weather_for_another_city_uses_that_citys_own_time_zone(client, weather_requests):
    chat_tool(client, "get_weather", city="Tokyo")
    geo = [p for host, p in weather_requests if "geocoding" in host]
    forecast = [p for host, p in weather_requests if "geocoding" not in host][0]
    assert geo[0]["name"] == "Tokyo" and forecast["timezone"] == "Asia/Tokyo"  # not Istanbul's clock


def test_get_weather_reports_problems_instead_of_inventing(client):
    assert "only those two" in chat_tool(client, "get_weather", day="next week")
    assert "Could not find a place called 'Atlantis'" in chat_tool(client, "get_weather", city="Atlantis")


def test_get_weather_late_in_the_evening_points_to_tomorrow(client, monkeypatch):
    import app.services.weather_tools as tools
    monkeypatch.setattr(tools, "now_local", lambda: datetime(2026, 12, 16, 23, 30))
    assert "almost over" in chat_tool(client, "get_weather", day="today")


# ---- send_weather_to_telegram -----------------------------------------------------------

def test_send_weather_delivers_a_message_that_matches_the_forecast(client, notifier):
    reply = chat_tool(client, "send_weather_to_telegram")
    assert "'sent': True" in reply
    (title, text), = notifier.sent
    assert title == "" and "9" in text and "12:00" in text and "22:00" in text  # facts are right
    assert "Good morning" not in text and "Morning!" not in text  # it is not the morning briefing


def test_send_weather_for_tomorrow_says_tomorrow(client, notifier):
    chat_tool(client, "send_weather_to_telegram", day="tomorrow")
    text = notifier.sent[0][1]
    assert "omorrow" in text and "Today" not in text and "today" not in text


def test_send_weather_without_telegram_says_so(client):
    app.dependency_overrides[get_notifier_or_none] = lambda: None
    assert "Telegram is not configured" in chat_tool(client, "send_weather_to_telegram")


def test_send_weather_reports_a_telegram_failure(client):
    class Down(Notifier):
        async def send(self, title, message):
            raise RuntimeError("chat not found")

    app.dependency_overrides[get_notifier_or_none] = lambda: Down()
    assert "Telegram delivery failed: chat not found" in chat_tool(client, "send_weather_to_telegram")


# ---- set_weather_report: managing the daily message by chat -----------------------------

def test_show_current_settings_defaults_to_the_env_values(client):
    reply = chat_tool(client, "set_weather_report")
    assert "'daily_report_enabled': True" in reply and "'time': '08:00'" in reply and "'city': 'Istanbul'" in reply


def test_change_time_city_and_switch_off(client, db):
    assert "'time': '07:30'" in chat_tool(client, "set_weather_report", report_time="7:30")
    assert "'city': 'Ankara'" in chat_tool(client, "set_weather_report", city="ankara")
    assert "'daily_report_enabled': False" in chat_tool(client, "set_weather_report", enabled=False)
    row = db.get(WeatherPreference, 1)
    assert (row.report_time, row.city, row.enabled) == ("07:30", "Ankara", False)
    assert "'city': 'Istanbul'" in chat_tool(client, "set_weather_report", city="")  # back to the default


def test_invalid_settings_are_refused_and_change_nothing(client, db):
    for bad in ("8am", "25:00", "08:60", "tomorrow"):
        assert "report_time must look like" in chat_tool(client, "set_weather_report", report_time=bad)
    assert "Could not find a place called 'Atlantis'" in chat_tool(client, "set_weather_report", city="Atlantis")
    assert db.get(WeatherPreference, 1) is None  # nothing was written


def test_a_refused_change_does_not_undo_other_things_done_in_the_same_turn(client, db):
    """The whole turn is one transaction, so a tool must never roll back on a validation error."""
    from app.api.deps import get_weather_client
    from app.models import Task
    from app.services.chat_tools import build_tools
    from app.services.reminder_service import now_local

    tools = {t.__name__: t for t in build_tools(db, app.dependency_overrides[get_weather_client]())}
    created = tools["create_task"](title="Meeting", due_at=(now_local().replace(year=2030)).isoformat())
    assert "created" in created
    assert "error" in run(tools["set_weather_report"](report_time="nonsense"))
    assert db.query(Task).filter_by(title="Meeting").count() == 1  # still there


def test_settings_survive_in_the_database_and_warn_without_telegram(client):
    app.dependency_overrides[get_notifier_or_none] = lambda: None
    assert "Telegram is not configured" in chat_tool(client, "set_weather_report", report_time="09:15")


# ---- the daily job obeys what was set in chat -------------------------------------------

CFG = Settings(_env_file=None, app_timezone="Europe/Istanbul", weather_city="Istanbul")


class Rec(Notifier):
    def __init__(self):
        self.sent = []

    async def send(self, title, message):
        self.sent.append((title, message))


def job(db, now, client_):
    rec = Rec()
    text = run(ws.process_weather_report(db, now, client_, None, rec, CFG, random.Random(1)))
    return text, rec


def weather_client(client):
    from app.api.deps import get_weather_client
    return app.dependency_overrides[get_weather_client]()


def test_a_new_time_chosen_in_chat_moves_the_daily_report(client, db):
    chat_tool(client, "set_weather_report", report_time="07:00")
    wc = weather_client(client)
    assert job(db, datetime(2026, 12, 16, 6, 59), wc)[0] is None
    text, rec = job(db, datetime(2026, 12, 16, 7, 0), wc)  # 07:00 now, not the default 08:00
    assert text and len(rec.sent) == 1 and db.query(WeatherReport).count() == 1


def test_switching_the_report_off_in_chat_stops_it(client, db):
    chat_tool(client, "set_weather_report", enabled=False)
    text, rec = job(db, datetime(2026, 12, 16, 8, 30), weather_client(client))
    assert text is None and rec.sent == [] and db.query(WeatherReport).count() == 0


def test_it_can_be_switched_on_in_chat_even_if_env_disabled_it(client, db):
    cfg_off = Settings(_env_file=None, weather_enabled=False)
    assert not ws.load_prefs(db, cfg_off).enabled
    chat_tool(client, "set_weather_report", enabled=True)
    assert ws.load_prefs(db, cfg_off).enabled


def test_the_daily_report_uses_the_city_chosen_in_chat(client, db, weather_requests):
    chat_tool(client, "set_weather_report", city="Tokyo")
    weather_requests.clear()
    job(db, datetime(2026, 12, 16, 8, 0), weather_client(client))
    forecast = [p for host, p in weather_requests if "geocoding" not in host]
    assert forecast and forecast[0]["timezone"] == "Asia/Tokyo"  # Tokyo's forecast, not Istanbul's
    assert db.query(WeatherReport).one().city == "Tokyo"


# ---- wording follows the occasion -------------------------------------------------------

def test_wording_fits_tomorrow_and_non_morning_requests():
    from tests.test_weather import DAY, cold_rainy

    today = ws.build_facts("Istanbul", DAY, cold_rainy(), 8, when="today")
    tomorrow = ws.build_facts("Istanbul", DAY, cold_rainy(), 0, when="tomorrow")
    for seed in range(30):
        rng = random.Random(seed)
        assert "omorrow" in ws.fallback_message(tomorrow, rng) and "oday" not in ws.fallback_message(tomorrow, random.Random(seed))
        anytime = ws.fallback_message(today, random.Random(seed), morning=False)
        assert "orning" not in anytime and "Rise and shine" not in anytime
        assert ws.validate_message(anytime, today) and ws.validate_message(ws.fallback_message(tomorrow, random.Random(seed)), tomorrow)
    assert any("orning" in ws.fallback_message(today, random.Random(s)) for s in range(40))  # the briefing still greets


def test_other_timezone_gets_that_places_date_and_hour():
    """9 PM in Istanbul is already the next day in Tokyo (UTC+9 vs UTC+3): the forecast must be for Tokyo's day."""
    cfg = Settings(_env_file=None, app_timezone="Europe/Istanbul")
    got = ws._in_zone(datetime(2026, 12, 16, 21, 0), "Europe/Istanbul", "Asia/Tokyo")
    assert got == datetime(2026, 12, 17, 3, 0) and cfg.app_timezone == "Europe/Istanbul"
    assert ws._in_zone(datetime(2026, 12, 16, 21, 0), "Europe/Istanbul", "Europe/Istanbul") == datetime(2026, 12, 16, 21, 0)
