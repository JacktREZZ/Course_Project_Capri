import asyncio
import json
import random
from datetime import date, datetime

import httpx
import pytest

from app.api.deps import get_llm_or_none, get_notifier, get_weather_client
from app.core.config import Settings
from app.core.database import get_db
from app.main import app
from app.models import WeatherReport
from app.services import weather_service as ws
from app.services.llm.base import LLMProvider
from app.services.notifier import Notifier, TelegramChannel
from app.services.telegram_notifier import TelegramNotifier

DAY = date(2026, 12, 16)
CFG = Settings(_env_file=None, app_timezone="Europe/Istanbul", weather_city="Istanbul")


def run(coro):
    return asyncio.run(coro)


def payload(temp, prob=None, mm=None, code=None, wind=None, uv=None):
    """Hourly Open-Meteo-shaped data for DAY. Each arg is a function hour -> value (or None)."""
    hours = range(24)
    f = lambda fn, default: [fn(h) if fn else default for h in hours]  # noqa: E731
    return {"hourly": {
        "time": [f"{DAY.isoformat()}T{h:02d}:00" for h in hours],
        "temperature_2m": f(temp, 10),
        "precipitation_probability": f(prob, 0),
        "precipitation": f(mm, 0.0),
        "weather_code": f(code, 3),
        "wind_speed_10m": f(wind, 8),
        "uv_index": f(uv, 0),
    }}


def cold_rainy():  # the user's own example: 5-9 degrees, rain 12:00-22:00
    return payload(
        temp=lambda h: 5 if h < 9 else 9 if 12 <= h <= 16 else 7,
        prob=lambda h: 80 if 12 <= h <= 21 else 5,
        mm=lambda h: 1.2 if 12 <= h <= 21 else 0.0,
        code=lambda h: 63 if 12 <= h <= 21 else 3,
    )


def hot_sunny():
    return payload(temp=lambda h: 24 + (h if h < 15 else 30 - h) * 0.6, code=lambda h: 0, uv=lambda h: 8 if 11 <= h <= 16 else 2)


# =========================================================================== facts

def test_users_example_day_becomes_the_right_facts():
    f = ws.build_facts("Istanbul", DAY, cold_rainy(), from_hour=8)  # the 08:00 report
    assert (f.temp_min, f.temp_max) == (5, 9)  # exactly "between 5 and 9 degrees"
    late = ws.build_facts("Istanbul", DAY, cold_rainy(), from_hour=10)  # a late catch-up report
    assert (late.temp_min, late.temp_max) == (7, 9)  # the 5-degree early morning is already behind us
    assert [(w.start, w.end, w.kind) for w in f.windows] == [(12, 22, "rain")]
    assert f.label == "cold" and f.sky == "overcast"
    assert "umbrella" in f.advice and "warm clothes" in f.advice


def test_hot_sunny_day_facts():
    f = ws.build_facts("Istanbul", DAY, hot_sunny(), from_hour=9)
    assert f.windows == [] and f.sky == "clear" and f.label in ("hot", "scorching", "warm")
    assert "sunscreen" in f.advice and "umbrella" not in f.advice


def test_rain_spells_merge_across_one_dry_hour_but_split_on_longer_gaps():
    wet = {10, 11, 13, 14, 19, 20}  # 12 dry (merge), 15-18 dry (split)
    f = ws.build_facts("X", DAY, payload(temp=lambda h: 12, prob=lambda h: 90 if h in wet else 0), from_hour=7)
    assert [(w.start, w.end) for w in f.windows] == [(10, 15), (19, 21)]


def test_snow_and_storm_kinds_and_wind():
    f = ws.build_facts("X", DAY, payload(temp=lambda h: -3, prob=lambda h: 90 if 8 <= h <= 10 else 0,
                                         code=lambda h: 73 if 8 <= h <= 10 else 3, wind=lambda h: 40), from_hour=7)
    assert f.windows[0].kind == "snow" and f.label == "freezing"
    assert {"umbrella", "snow boots", "warm clothes"} <= set(f.advice) and any("windy" in a for a in f.advice)
    g = ws.build_facts("X", DAY, payload(temp=lambda h: 20, prob=lambda h: 90 if h == 15 else 0, code=lambda h: 95 if h == 15 else 1), from_hour=7)
    assert g.windows[0].kind == "storm"


def test_missing_values_and_too_little_data_are_handled():
    p = cold_rainy()
    p["hourly"]["precipitation_probability"] = [None] * 24  # API sometimes returns nulls
    p["hourly"]["uv_index"] = []
    assert ws.build_facts("X", DAY, p, from_hour=7).uv_max == 0.0
    with pytest.raises(ws.WeatherError, match="Not enough"):
        ws.build_facts("X", DAY, cold_rainy(), from_hour=22)  # only one hour left in the day


def test_temperature_labels():
    assert [ws.temperature_label(t) for t in (-5, 9, 14, 20, 26, 31, 38)] == [
        "freezing", "cold", "chilly", "mild", "warm", "hot", "scorching"]
    assert ws.temperature_label(9) == "cold"  # "5-9 degrees": wear warm clothes


# =========================================================================== writer

class ScriptedLLM(LLMProvider):
    def __init__(self, *replies):
        self.replies, self.calls = list(replies), []

    async def generate(self, turns, system_instruction=None, tools=None):
        self.calls.append((turns[-1].content, system_instruction))
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


@pytest.fixture
def facts():
    return ws.build_facts("Istanbul", DAY, cold_rainy(), from_hour=8)  # 5-9 degrees, rain 12-22


GOOD = "Brr, it's a cold one: 5 to 9°C all day, and rain moves in from 12 until 22. Umbrella and a warm coat!"


def test_llm_message_is_used_when_it_respects_the_facts(facts):
    llm = ScriptedLLM("**" + GOOD + "**")
    text = run(ws.compose_message(facts, llm, ["yesterday's message"], "English", random.Random(1)))
    assert text == GOOD  # markdown characters stripped
    prompt, system = llm.calls[0]
    assert '"hours": "12:00-22:00"' in prompt and "yesterday's message" in prompt
    assert "English" in system and "Do NOT reuse" in system


def test_invalid_llm_output_is_retried_once_then_falls_back(facts):
    wrong = "Lovely day, enjoy! Maybe take an umbrella."  # no numbers at all
    llm = ScriptedLLM(wrong, wrong)
    text = run(ws.compose_message(facts, llm, [], "English", random.Random(2)))
    assert len(llm.calls) == 2
    assert ws.validate_message(text, facts)  # the fallback is factually right


def test_second_attempt_can_succeed(facts):
    llm = ScriptedLLM("Cold today.", GOOD)
    assert run(ws.compose_message(facts, llm, [], "English")) == GOOD and len(llm.calls) == 2


def test_llm_failure_or_missing_llm_uses_fallback(facts):
    for llm in (None, ScriptedLLM(RuntimeError("quota exceeded"))):
        text = run(ws.compose_message(facts, llm, [], "English", random.Random(3)))
        assert ws.validate_message(text, facts)


def test_validation_rejects_wrong_facts(facts):
    assert ws.validate_message(GOOD, facts)
    assert not ws.validate_message("It's 15 to 19°C with rain from 12 to 22.", facts)  # wrong temps
    assert not ws.validate_message("5 to 9°C, rain at some point.", facts)  # missing rain hours
    assert not ws.validate_message("x" * 800, facts)
    assert not ws.validate_message("", facts)


def test_fallback_is_varied_not_robotic(facts):
    texts = {ws.fallback_message(facts, random.Random(seed)) for seed in range(40)}
    assert len(texts) >= 25  # many distinct messages for the same day
    openings = {t.split(" ")[0] for t in texts}
    assert len(openings) >= 3
    for t in texts:
        assert ws.validate_message(t, facts) and "{" not in t and "umbrella" in t.lower()


def test_flat_temperature_is_not_written_as_a_range():
    flat = ws.build_facts("X", DAY, payload(temp=lambda h: 9, code=lambda h: 3), 9)
    assert flat.temp_min == flat.temp_max == 9
    for seed in range(20):
        t = ws.fallback_message(flat, random.Random(seed))
        assert "9 to 9" not in t and "9–9" not in t and "between 9°C and 9°C" not in t and ws.validate_message(t, flat)
    # and the writer is told how to phrase it
    llm = ScriptedLLM("Cloudy and around 9°C today.")
    run(ws.compose_message(flat, llm, [], "English"))
    assert "equal" in llm.calls[0][1]


def test_fallback_covers_dry_hot_and_snowy_days():
    hot = ws.build_facts("X", DAY, hot_sunny(), 9)
    t = ws.fallback_message(hot, random.Random(4))
    assert any(w in t.lower() for w in ("hot", "water", "light")) and "rain" not in t.lower()
    assert any(w in t.lower() for w in ("dry", "no umbrella", "umbrella at home"))
    snow = ws.build_facts("X", DAY, payload(temp=lambda h: -4, prob=lambda h: 90 if 8 <= h <= 10 else 0,
                                            code=lambda h: 73 if 8 <= h <= 10 else 3), 7)
    assert "snow" in ws.fallback_message(snow, random.Random(5)).lower()


# =========================================================================== API client

def mock_client(forecast, geo=None, calls=None):
    def handler(req):
        if calls is not None:
            calls.append(str(req.url).split("?")[0])
        if "geocoding" in req.url.host:
            return httpx.Response(200, json=geo if geo is not None else {"results": [
                {"name": "Istanbul", "latitude": 41.01, "longitude": 28.95, "country": "Türkiye"}]})
        return httpx.Response(200, json=forecast)

    return ws.OpenMeteoClient(httpx.AsyncClient(transport=httpx.MockTransport(handler)))


def test_geocoding_is_cached_and_forecast_request_is_local_day():
    seen = []

    def handler(req):
        seen.append((req.url.host, dict(req.url.params)))
        if "geocoding" in req.url.host:
            return httpx.Response(200, json={"results": [{"name": "Istanbul", "latitude": 41.01, "longitude": 28.95}]})
        return httpx.Response(200, json=cold_rainy())

    c = ws.OpenMeteoClient(httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    now = datetime(2026, 12, 16, 8, 0)
    for _ in range(2):
        run(ws.facts_for(c, CFG, now))
    assert sum("geocoding" in h for h, _ in seen) == 1  # second report reused the coordinates
    host, params = next(x for x in seen if "geocoding" not in x[0])
    assert params["timezone"] == "Europe/Istanbul" and params["start_date"] == params["end_date"] == "2026-12-16"
    assert params["latitude"] == "41.01" and "precipitation_probability" in params["hourly"]


def test_explicit_coordinates_skip_geocoding():
    seen = []
    c = mock_client(cold_rainy(), calls=seen)
    cfg = Settings(_env_file=None, weather_city="Home", weather_latitude=40.0, weather_longitude=29.0)
    f = run(ws.facts_for(c, cfg, datetime(2026, 12, 16, 8, 0)))
    assert f.city == "Home" and not any("geocoding" in u for u in seen)


def test_unknown_city_and_http_failures_are_weather_errors():
    with pytest.raises(ws.WeatherError, match="Could not find"):
        run(mock_client(cold_rainy(), geo={}).resolve_place("Nowhereville", None, None))
    with pytest.raises(ws.WeatherError, match="WEATHER_CITY"):
        run(mock_client(cold_rainy()).resolve_place("  ", None, None))
    boom = ws.OpenMeteoClient(httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(500))))
    with pytest.raises(ws.WeatherError, match="HTTP 500"):
        run(boom.forecast(ws.Place("x", 1, 2), DAY, "UTC"))

    def down(req):
        raise httpx.ConnectError("no route", request=req)

    off = ws.OpenMeteoClient(httpx.AsyncClient(transport=httpx.MockTransport(down)))
    with pytest.raises(ws.WeatherError, match="Could not reach"):
        run(off.forecast(ws.Place("x", 1, 2), DAY, "UTC"))
    with pytest.raises(ws.WeatherError, match="no hourly"):
        run(mock_client({"oops": 1}).forecast(ws.Place("x", 1, 2), DAY, "UTC"))


# =========================================================================== the 08:00 job

class Rec(Notifier):
    def __init__(self):
        self.sent = []

    async def send(self, title, message):
        self.sent.append((title, message))


@pytest.fixture
def db(client):
    gen = app.dependency_overrides[get_db]()
    session = next(gen)
    yield session
    session.close()
    next(gen, None)


def job(db, now, notifier, llm=None, client=None):
    return run(ws.process_weather_report(db, now, client or mock_client(cold_rainy()), llm, notifier, CFG, random.Random(7)))


def test_nothing_before_nine_and_after_the_grace_window(db):
    rec = Rec()
    assert job(db, datetime(2026, 12, 16, 7, 59), rec) is None
    assert job(db, datetime(2026, 12, 16, 11, 1), rec) is None  # 08:00 + 3h grace is over
    assert rec.sent == []


def test_report_sent_once_per_day_and_recorded(db):
    rec, llm = Rec(), ScriptedLLM(GOOD)
    text = job(db, datetime(2026, 12, 16, 8, 0), rec, llm)
    assert text == GOOD and rec.sent == [("", GOOD)]  # empty title = plain message
    assert db.query(WeatherReport).one().message == GOOD
    assert job(db, datetime(2026, 12, 16, 8, 1), rec, llm) is None  # same day: never twice
    assert len(rec.sent) == 1


def test_catch_up_when_the_pc_starts_late_and_next_day_works(db):
    rec = Rec()
    assert job(db, datetime(2026, 12, 16, 9, 40), rec) is not None  # started at 09:40
    # next day: new report, and the previous message is handed to the writer as "recent"
    llm = ScriptedLLM(GOOD)
    run(ws.process_weather_report(db, datetime(2026, 12, 17, 8, 0), mock_client(cold_rainy_for(date(2026, 12, 17))), llm, rec, CFG))
    assert "- " + db.query(WeatherReport).order_by(WeatherReport.report_date).first().message in llm.calls[0][0]


def cold_rainy_for(day):
    p = cold_rainy()
    p["hourly"]["time"] = [t.replace(DAY.isoformat(), day.isoformat()) for t in p["hourly"]["time"]]
    return p


def test_failed_delivery_is_not_recorded_so_it_can_retry(db):
    class Down(Notifier):
        async def send(self, title, message):
            raise RuntimeError("telegram down")

    with pytest.raises(ws.WeatherError, match="Delivery failed: telegram down"):
        job(db, datetime(2026, 12, 16, 8, 0), Down())
    assert db.query(WeatherReport).count() == 0
    rec = Rec()  # Telegram recovers a few minutes later
    assert job(db, datetime(2026, 12, 16, 8, 10), rec) is not None and len(rec.sent) == 1


def test_forecast_failure_raises_and_records_nothing(db):
    dead = ws.OpenMeteoClient(httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(503))))
    with pytest.raises(ws.WeatherError):
        job(db, datetime(2026, 12, 16, 8, 0), Rec(), client=dead)
    assert db.query(WeatherReport).count() == 0


# =========================================================================== telegram formatting + API

def test_telegram_channel_sends_plain_message_when_title_is_empty():
    sent = {}

    def handler(req):
        sent.update(json.loads(req.content))
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})

    tn = TelegramNotifier("123456789:AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw", 42,
                          client=httpx.AsyncClient(transport=httpx.MockTransport(handler)), max_retries=0)
    run(TelegramChannel(tn).send("", "Cold one: 7–9°C. Umbrella from 12.00!"))
    assert sent["text"] == "Cold one: 7–9°C\\. Umbrella from 12\\.00\\!" and "🔔" not in sent["text"]
    assert sent["parse_mode"] == "MarkdownV2"


@pytest.fixture
def eight_am(monkeypatch):
    """Pin the clock the weather routes use, so tests don't depend on the real time of day."""
    import app.api.routes.weather as route
    monkeypatch.setattr(route, "now_local", lambda: datetime(2026, 12, 16, 8, 0))


def test_preview_and_send_now_endpoints(client, eight_am):
    rec = Rec()
    app.dependency_overrides[get_weather_client] = lambda: mock_client(cold_rainy())
    app.dependency_overrides[get_llm_or_none] = lambda: None
    app.dependency_overrides[get_notifier] = lambda: rec

    out = client.get("/api/weather/preview").json()
    assert out["facts"]["windows"][0]["kind"] == "rain" and out["message"]
    assert rec.sent == []  # preview never sends

    sent = client.post("/api/weather/send-now").json()
    assert sent["sent"] is True and rec.sent[0][0] == "" and rec.sent[0][1] == sent["message"]


def test_preview_reports_forecast_problems_as_502(client, eight_am):
    dead = ws.OpenMeteoClient(httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(503))))
    app.dependency_overrides[get_weather_client] = lambda: dead
    app.dependency_overrides[get_llm_or_none] = lambda: None
    r = client.get("/api/weather/preview")
    assert r.status_code == 502 and "HTTP 503" in r.json()["detail"]


def test_send_now_reports_a_telegram_failure_as_502(client, eight_am):
    class Boom(Notifier):
        async def send(self, title, message):
            raise RuntimeError("chat not found")

    app.dependency_overrides[get_weather_client] = lambda: mock_client(cold_rainy())
    app.dependency_overrides[get_llm_or_none] = lambda: None
    app.dependency_overrides[get_notifier] = lambda: Boom()
    r = client.post("/api/weather/send-now")
    assert r.status_code == 502 and "chat not found" in r.json()["detail"]
