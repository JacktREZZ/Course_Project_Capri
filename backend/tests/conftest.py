import asyncio
import inspect
import json
import os

os.environ["ENABLE_SCHEDULER"] = "false"  # tests must never start the notification loop
os.environ["DATABASE_URL"] = "sqlite://"  # never create or touch the real app.db
for _secret in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "JOOBLE_API_KEY", "GEMINI_API_KEY"):
    os.environ[_secret] = ""  # env beats .env: a real token in backend/.env must not reach tests

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.deps import get_llm, get_notifier, get_notifier_or_none, get_weather_client
from app.core.database import Base, get_db
from app.main import app
from app.services.llm.base import LLMProvider
from app.services.notifier import Notifier
from app.services.weather_service import OpenMeteoClient


class FakeLLM(LLMProvider):
    """Echoes. A message like 'call:create_task:{json}' makes it invoke that tool.

    Tools are executed exactly the way the Gemini SDK does it in async mode: coroutine functions are
    awaited, plain functions run in a worker thread (asyncio.to_thread). A thread-unsafe tool would
    fail here instead of in production.
    """

    async def generate(self, turns, system_instruction=None, tools=None):
        last = turns[-1].content
        if tools and last.startswith("call:"):
            _, name, payload = last.split(":", 2)
            fn = next(t for t in tools if t.__name__ == name)
            kwargs = json.loads(payload)
            if inspect.iscoroutinefunction(fn):
                result = await fn(**kwargs)
            else:
                result = await asyncio.to_thread(fn, **kwargs)
            return f"tool-result: {result}"
        return f"echo({len(turns)}): {last}"


class FakeNotifier(Notifier):
    def __init__(self):
        self.sent: list[tuple[str, str]] = []

    async def send(self, title, message):
        self.sent.append((title, message))


def forecast_payload(day: str) -> dict:
    """A cold day, 5-9 degrees, with rain from 12:00 to 22:00, for the requested date."""
    hours = range(24)
    return {"hourly": {
        "time": [f"{day}T{h:02d}:00" for h in hours],
        "temperature_2m": [5 if h < 9 else 9 for h in hours],
        "precipitation_probability": [80 if 12 <= h <= 21 else 5 for h in hours],
        "precipitation": [1.0 if 12 <= h <= 21 else 0.0 for h in hours],
        "weather_code": [63 if 12 <= h <= 21 else 3 for h in hours],
        "wind_speed_10m": [10] * 24,
        "uv_index": [1] * 24,
    }}


@pytest.fixture
def weather_requests():
    """Every request the fake Open-Meteo received: (host, query params)."""
    return []


@pytest.fixture
def notifier():
    return FakeNotifier()


@pytest.fixture
def client(notifier, weather_requests):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, expire_on_commit=False)

    def override_db():
        db = Session()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_llm] = lambda: FakeLLM()
    app.dependency_overrides[get_notifier] = lambda: notifier
    app.dependency_overrides[get_notifier_or_none] = lambda: notifier

    def open_meteo(req: httpx.Request) -> httpx.Response:
        weather_requests.append((req.url.host, dict(req.url.params)))
        if "geocoding" in req.url.host:
            name = req.url.params["name"]
            if name.lower() == "atlantis":
                return httpx.Response(200, json={})  # no such place
            zone = {"tokyo": "Asia/Tokyo"}.get(name.lower())
            return httpx.Response(200, json={"results": [
                {"name": name.title(), "latitude": 1.0, "longitude": 2.0, **({"timezone": zone} if zone else {})}]})
        return httpx.Response(200, json=forecast_payload(req.url.params["start_date"]))

    weather = OpenMeteoClient(httpx.AsyncClient(transport=httpx.MockTransport(open_meteo)))
    app.dependency_overrides[get_weather_client] = lambda: weather
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()
