"""Morning weather report.

Pipeline:  Open-Meteo forecast  ->  WeatherFacts (numbers + advice flags)  ->  a message that
sounds like a person wrote it  ->  Telegram.

The *numbers* always come from the forecast. The *wording* comes from Gemini, which is given a
random style hint and the last few messages so it doesn't repeat itself. Its output is checked
against the facts (temperatures and rain hours must appear); if it fails twice, or Gemini is
unavailable, a varied template writer produces the message instead, so the report always goes out.

Weather data by Open-Meteo.com (free for non-commercial use, no API key).
"""

from __future__ import annotations

import json
import logging
import random
import re
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.models import WeatherPreference, WeatherReport
from app.services.llm.base import ChatTurn, LLMProvider
from app.services.notifier import Notifier

logger = logging.getLogger("capri.weather")

FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"
HOURLY_VARS = "temperature_2m,precipitation_probability,precipitation,weather_code,wind_speed_10m,uv_index"

DAY_START_HOUR, DAY_END_HOUR = 7, 22  # the part of the day we describe
WET_PROBABILITY, WET_MM = 50, 0.3  # an hour counts as "wet" above either threshold
SNOW_CODES = {71, 73, 75, 77, 85, 86}
THUNDER_CODES = {95, 96, 99}


class WeatherError(Exception):
    """The forecast could not be fetched/understood, or the report could not be delivered."""


# --------------------------------------------------------------------------- data model


@dataclass(frozen=True)
class Place:
    name: str
    latitude: float
    longitude: float
    timezone: str | None = None  # the place's own IANA zone; None = the app's zone


@dataclass(frozen=True)
class Window:
    start: int  # hour, 24h clock
    end: int  # exclusive end hour
    kind: str  # rain | snow | storm

    def text(self) -> str:
        return f"{self.start:02d}:00-{self.end:02d}:00"


@dataclass
class WeatherFacts:
    city: str
    day: date
    temp_min: int
    temp_max: int
    label: str  # freezing | cold | chilly | mild | warm | hot | scorching
    sky: str  # clear | partly cloudy | overcast | foggy
    windows: list[Window]
    wind_max: int  # km/h
    uv_max: float
    advice: list[str] = field(default_factory=list)
    when: str = "today"  # today | tomorrow: how the message should refer to the day

    def for_prompt(self) -> dict[str, Any]:
        d = asdict(self)
        d["day"] = self.day.strftime("%A %d %B")
        d["windows"] = [{"kind": w.kind, "hours": w.text()} for w in self.windows]
        return d


# --------------------------------------------------------------------------- Open-Meteo client


class OpenMeteoClient:
    def __init__(self, client: httpx.AsyncClient | None = None):
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(15.0), headers={"User-Agent": "Capri/1.0 (personal weather report)"}
        )
        self._places: dict[str, Place] = {}

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def _get(self, url: str, params: dict[str, Any]) -> Any:
        try:
            resp = await self._client.get(url, params=params)
            resp.raise_for_status()
            return resp.json()
        except httpx.HTTPStatusError as exc:
            raise WeatherError(f"Weather service returned HTTP {exc.response.status_code}") from None
        except httpx.HTTPError as exc:
            raise WeatherError(f"Could not reach the weather service ({type(exc).__name__})") from None
        except ValueError:
            raise WeatherError("Weather service sent an invalid response") from None

    async def resolve_place(self, city: str, latitude: float | None, longitude: float | None) -> Place:
        if latitude is not None and longitude is not None:
            return Place(city or "your area", latitude, longitude)
        if not city.strip():
            raise WeatherError("Set WEATHER_CITY (or WEATHER_LATITUDE and WEATHER_LONGITUDE) in .env")
        key = city.strip().casefold()
        if key not in self._places:
            data = await self._get(GEOCODE_URL, {"name": city.strip(), "count": 1, "language": "en", "format": "json"})
            results = data.get("results") if isinstance(data, dict) else None
            if not results:
                raise WeatherError(f"Could not find a place called '{city}'")
            top = results[0]
            self._places[key] = Place(
                str(top.get("name") or city), float(top["latitude"]), float(top["longitude"]), top.get("timezone")
            )
        return self._places[key]

    async def forecast(self, place: Place, day: date, tz_name: str) -> dict[str, Any]:
        data = await self._get(
            FORECAST_URL,
            {
                "latitude": place.latitude,
                "longitude": place.longitude,
                "hourly": HOURLY_VARS,
                "timezone": tz_name,
                "start_date": day.isoformat(),
                "end_date": day.isoformat(),
            },
        )
        if not isinstance(data, dict) or not isinstance(data.get("hourly"), dict):
            raise WeatherError("Weather service response had no hourly forecast")
        return data


# --------------------------------------------------------------------------- facts


def _num(values: list | None, i: int) -> float | None:
    if not values or i >= len(values):
        return None
    v = values[i]
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def temperature_label(temp_max: float) -> str:
    for limit, label in ((1, "freezing"), (12, "cold"), (17, "chilly"), (23, "mild"), (28, "warm"), (33, "hot")):
        if temp_max < limit:
            return label
    return "scorching"


def build_facts(
    city: str, day: date, payload: dict[str, Any], from_hour: int = DAY_START_HOUR, when: str = "today"
) -> WeatherFacts:
    """Condense an Open-Meteo hourly payload into what matters for 'what do I need today?'."""
    hourly = payload["hourly"]
    times = hourly.get("time") or []
    rows = []
    for i, t in enumerate(times):
        try:
            dt = datetime.fromisoformat(t)
        except (TypeError, ValueError):
            continue
        if dt.date() != day or not (max(from_hour, DAY_START_HOUR) <= dt.hour <= DAY_END_HOUR):
            continue
        temp = _num(hourly.get("temperature_2m"), i)
        if temp is None:
            continue
        code = _num(hourly.get("weather_code"), i)
        rows.append(
            {
                "hour": dt.hour,
                "temp": temp,
                "prob": _num(hourly.get("precipitation_probability"), i) or 0.0,
                "mm": _num(hourly.get("precipitation"), i) or 0.0,
                "code": int(code) if code is not None else -1,
                "wind": _num(hourly.get("wind_speed_10m"), i) or 0.0,
                "uv": _num(hourly.get("uv_index"), i) or 0.0,
            }
        )
    if len(rows) < 3:
        raise WeatherError("Not enough hourly forecast data for today")

    wet = [r for r in rows if r["prob"] >= WET_PROBABILITY or r["mm"] >= WET_MM]
    windows: list[Window] = []
    group: list[dict] = []
    for r in wet:
        if group and r["hour"] - group[-1]["hour"] > 2:  # 2+ dry hours in between = a new spell
            windows.append(_window(group))
            group = []
        group.append(r)
    if group:
        windows.append(_window(group))

    dry = [r for r in rows if r not in wet] or rows
    counts = {
        "clear": sum(r["code"] in (0, 1) for r in dry),
        "partly cloudy": sum(r["code"] == 2 for r in dry),
        "overcast": sum(r["code"] == 3 for r in dry),
        "foggy": sum(r["code"] in (45, 48) for r in dry),
    }
    sky = max(counts, key=lambda k: counts[k]) if any(counts.values()) else "overcast"

    facts = WeatherFacts(
        city=city,
        day=day,
        temp_min=round(min(r["temp"] for r in rows)),
        temp_max=round(max(r["temp"] for r in rows)),
        label=temperature_label(max(r["temp"] for r in rows)),
        sky=sky,
        windows=windows,
        wind_max=round(max(r["wind"] for r in rows)),
        uv_max=round(max(r["uv"] for r in rows), 1),
        when=when,
    )
    facts.advice = advice_for(facts)
    return facts


def _window(group: list[dict]) -> Window:
    codes = {r["code"] for r in group}
    kind = "storm" if codes & THUNDER_CODES else "snow" if codes & SNOW_CODES else "rain"
    return Window(group[0]["hour"], group[-1]["hour"] + 1, kind)


def advice_for(f: WeatherFacts) -> list[str]:
    tips: list[str] = []
    kinds = {w.kind for w in f.windows}
    if kinds:
        tips.append("umbrella")
    if "snow" in kinds:
        tips.append("snow boots")
    if "storm" in kinds:
        tips.append("stay careful: thunderstorms")
    if f.label in ("freezing", "cold"):
        tips.append("warm clothes")
    elif f.label == "chilly":
        tips.append("a jacket")
    if f.label in ("hot", "scorching"):
        tips.append("water and light clothes")
    if f.uv_max >= 6 and f.sky in ("clear", "partly cloudy"):
        tips.append("sunscreen")
    if f.wind_max >= 35:
        tips.append("windbreaker: it will be windy")
    return tips


# --------------------------------------------------------------------------- the writer


STYLES = [
    "casual and cheerful, like a friend texting",
    "calm and warm",
    "playful, with a light touch of humour",
    "brief and punchy",
    "gentle and caring, like someone looking out for you",
    "upbeat and energetic",
]
ANGLES = [
    "start with how it will feel outside",
    "start with the one thing they most need to prepare for",
    "start with a greeting that suits the weather",
    "start with the temperature range",
    "start with a small observation about the sky",
]

WRITER_SYSTEM = """You are Capri, a personal assistant, texting your user {occasion} in a Telegram
chat. Write it the way a thoughtful friend would text it, not like a report.

Rules:
- Language: {language}. Length: 2 to 4 short sentences. Plain text only: no markdown, no lists, no bold.
- Use the numbers EXACTLY as given in the facts: the temperature range in °C (if the minimum and
  maximum are equal, say "around X°C" instead of a range) and any rain/snow
  hours as clock hours (e.g. "between 12 and 22" or "from 12:00 to 22:00"). Never invent numbers or conditions.
- Turn the facts into practical advice (umbrella, warm clothes, sunscreen...) only where the
  facts' "advice" list asks for it. If the day is simply pleasant, say so; don't invent chores.
- Tone this time: {style}. Structure: {angle}.
- Use at most one or two emojis, and not always the same ones.
- Do NOT reuse the openings, phrasing or structure of the recent messages below."""

WRITER_USER = """Facts for {city}, {when} (JSON):
{facts}

Recent messages you already sent (avoid repeating them):
{recent}

Write the message now. Output only the message text."""


def _has_number(text: str, n: int) -> bool:
    return re.search(rf"(?<!\d){abs(n)}(?!\d)", text) is not None


def validate_message(text: str, facts: WeatherFacts) -> bool:
    """The writer may be creative with words, never with facts."""
    if not text or len(text) > 700:
        return False
    if not (_has_number(text, facts.temp_min) and _has_number(text, facts.temp_max)):
        return False
    return all(_has_number(text, w.start) and _has_number(text, w.end) for w in facts.windows)


def clean_message(text: str) -> str:
    # the message is sent as MarkdownV2-escaped text, so markdown characters would show literally
    return re.sub(r"[*_`#]+", "", text).strip().strip('"').strip()


async def compose_message(
    facts: WeatherFacts,
    llm: LLMProvider | None,
    recent: list[str],
    language: str = "English",
    rng: random.Random | None = None,
    morning: bool = True,
) -> str:
    """``morning=True`` is the scheduled briefing (greets with good morning); False is an update
    the user asked for at any time of day."""
    rng = rng or random.Random()
    if llm is not None:
        occasion = (
            "the forecast for tomorrow that they asked for" if facts.when == "tomorrow"
            else "their morning weather briefing for today" if morning
            else "the weather update for today that they just asked for"
        )
        system = WRITER_SYSTEM.format(
            occasion=occasion, language=language, style=rng.choice(STYLES), angle=rng.choice(ANGLES)
        )
        prompt = WRITER_USER.format(
            city=facts.city,
            when=facts.when,
            facts=json.dumps(facts.for_prompt(), ensure_ascii=False),
            recent="\n".join(f"- {m}" for m in recent) or "(none yet)",
        )
        for attempt in (1, 2):
            try:
                text = clean_message(await llm.generate([ChatTurn("user", prompt)], system_instruction=system))
            except Exception as exc:
                logger.warning("Weather writer (LLM) unavailable: %s", exc)
                break
            if validate_message(text, facts):
                return text
            logger.warning("Weather writer output failed fact check (attempt %d): %r", attempt, text[:120])
    return fallback_message(facts, rng, morning)


# ---- fallback: templates with many interchangeable pieces, so even this is not repetitive ----

_GREETINGS_MORNING = ["Good morning!", "Morning!", "Hey, good morning.", "Rise and shine!", "Hi there, quick weather check.", "Morning, here's your day outside."]
_GREETINGS_ANYTIME = ["Hey, quick weather update.", "Here's the weather.", "Okay, here's the forecast.", "Here's what it looks like outside."]
_GREETINGS_TOMORROW = ["Here's tomorrow's forecast.", "Heads-up for tomorrow.", "Quick look at tomorrow's weather.", "Here's what tomorrow looks like."]
_TEMP = [
    "{Day} stays between {lo}°C and {hi}°C",
    "You're looking at {lo} to {hi}°C {day}",
    "Expect {lo}–{hi}°C through the day",
    "Temperatures will hover between {lo}°C and {hi}°C",
]
_TEMP_FLAT = [
    "{Day} sits around {hi}°C",
    "It'll stay close to {hi}°C all day",
    "Temperatures hold steady at about {hi}°C",
]
_FEEL = {
    "freezing": ["it's properly freezing out there", "it's going to be bitterly cold"],
    "cold": ["it'll feel properly cold", "it's a cold one", "it's a cold day"],
    "chilly": ["it'll be a bit chilly", "it's on the cool side"],
    "mild": ["it's pleasantly mild", "it's comfortable out there"],
    "warm": ["it'll be nice and warm", "it's a warm one"],
    "hot": ["it's going to be hot", "ahh, it's properly hot"],
    "scorching": ["it's scorching hot", "it's going to be brutally hot"],
}
_RAIN = [
    "rain is likely between {a} and {b}, so don't forget your umbrella",
    "it'll rain from about {a} to {b}, so grab an umbrella before you leave",
    "there's rain in the forecast between {a} and {b}, so keep an umbrella handy",
]
_SNOW = ["snow is on the way between {a} and {b}, so wear boots that can handle it"]
_STORM = ["thunderstorms are possible between {a} and {b}, so be careful and keep an umbrella close"]
_CLOTHES = {
    "warm clothes": ["wear something warm", "bundle up"],
    "a jacket": ["a jacket would be a good idea", "take a light jacket"],
    "water and light clothes": ["drink plenty of water and wear something light", "dress light and keep a bottle of water with you"],
    "sunscreen": ["put on some sunscreen, the UV is strong", "sunscreen is a good idea {day}"],
}
_DRY = ["No rain expected, so you can leave the umbrella at home", "It should stay dry all day", "Looks dry {day}, no umbrella needed"]
_WIND = ["It'll be windy too, so a windbreaker helps."]


def fallback_message(f: WeatherFacts, rng: random.Random | None = None, morning: bool = True) -> str:
    rng = rng or random.Random()
    ctx = {"day": f.when, "Day": f.when.capitalize(), "lo": f.temp_min, "hi": f.temp_max}

    greetings = _GREETINGS_TOMORROW if f.when == "tomorrow" else _GREETINGS_MORNING if morning else _GREETINGS_ANYTIME
    parts = [rng.choice(greetings)]
    temp = rng.choice(_TEMP_FLAT if f.temp_min == f.temp_max else _TEMP).format(**ctx)
    parts.append(f"{temp} and {rng.choice(_FEEL[f.label])}.")

    clauses: list[str] = []
    for w in f.windows:
        pool = {"rain": _RAIN, "snow": _SNOW, "storm": _STORM}[w.kind]
        clauses.append(rng.choice(pool).format(a=f"{w.start:02d}:00", b=f"{w.end:02d}:00"))
    if clauses:
        parts.extend(c[0].upper() + c[1:] + "." for c in clauses)
    else:
        parts.append(rng.choice(_DRY).format(**ctx) + ".")

    # one sentence per tip: joining them with "and" produced run-on sentences
    tips = (rng.choice(_CLOTHES[t]).format(**ctx) for t in f.advice if t in _CLOTHES)
    parts.extend(tip[0].upper() + tip[1:] + "." for tip in tips)
    if f.wind_max >= 35:
        parts.append(rng.choice(_WIND))
    return " ".join(parts)


# --------------------------------------------------------------------------- the daily job


def _in_zone(now: datetime, from_tz: str, to_tz: str) -> datetime:
    """A naive wall-clock time in ``from_tz`` expressed as a naive wall-clock time in ``to_tz``."""
    if from_tz == to_tz:
        return now
    return now.replace(tzinfo=ZoneInfo(from_tz)).astimezone(ZoneInfo(to_tz)).replace(tzinfo=None)


async def facts_for(
    client: OpenMeteoClient, cfg: Settings, now: datetime, day: str = "today", city: str | None = None
) -> WeatherFacts:
    """Forecast facts for ``day`` ("today": from the current hour on; "tomorrow": the whole day).

    ``city`` None means the configured one. Dates and hours follow the *place's* clock, so asking
    about Tokyo from Istanbul describes Tokyo's day, not Istanbul's.
    """
    if city:
        place = await client.resolve_place(city, None, None)
    else:
        place = await client.resolve_place(cfg.weather_city, cfg.weather_latitude, cfg.weather_longitude)
    tz = place.timezone or cfg.app_timezone
    there = _in_zone(now, cfg.app_timezone, tz)
    target = there.date() + timedelta(days=1 if day == "tomorrow" else 0)
    payload = await client.forecast(place, target, tz)
    return build_facts(place.name, target, payload, from_hour=there.hour if day == "today" else 0, when=day)


@dataclass(frozen=True)
class WeatherPrefs:
    enabled: bool
    city: str | None  # chosen in chat; None = the configured WEATHER_CITY
    hour: int
    minute: int


def load_prefs(db: Session, cfg: Settings) -> WeatherPrefs:
    """The daily report's settings: what was set in chat, else the defaults from .env."""
    row = db.get(WeatherPreference, 1)
    hour, minute = cfg.weather_report_hour, cfg.weather_report_minute
    if row is not None and row.report_time:
        hour, minute = (int(x) for x in row.report_time.split(":"))
    enabled = cfg.weather_enabled if row is None or row.enabled is None else row.enabled
    return WeatherPrefs(enabled, row.city if row else None, hour, minute)


def recent_messages(db: Session) -> list[str]:
    return list(db.scalars(select(WeatherReport.message).order_by(WeatherReport.report_date.desc()).limit(4)))


async def process_weather_report(
    db: Session,
    now: datetime,
    client: OpenMeteoClient,
    llm: LLMProvider | None,
    notifier: Notifier,
    cfg: Settings,
    rng: random.Random | None = None,
) -> str | None:
    """Send today's report if it is due and not sent yet. Returns the message, or None when
    nothing was due. Raises WeatherError if it was due but could not be delivered (the caller
    retries later); nothing is recorded in that case."""
    prefs = load_prefs(db, cfg)
    if not prefs.enabled:
        return None
    scheduled = datetime.combine(now.date(), time(prefs.hour, prefs.minute))
    if now < scheduled or now > scheduled + timedelta(hours=cfg.weather_catchup_hours):
        return None
    if db.scalar(select(WeatherReport.id).where(WeatherReport.report_date == now.date())):
        return None

    facts = await facts_for(client, cfg, now, "today", prefs.city)
    text = await compose_message(facts, llm, recent_messages(db), cfg.weather_language, rng)
    try:
        await notifier.send("", text)
    except Exception as exc:
        raise WeatherError(f"Delivery failed: {exc}") from exc

    db.add(WeatherReport(report_date=now.date(), sent_at=now, city=facts.city, message=text))
    db.commit()
    logger.info("Weather report sent for %s", facts.city)
    return text
