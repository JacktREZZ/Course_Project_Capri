import asyncio
import json
import logging

import httpx
import pytest
from fastapi import HTTPException

from app.api import deps
from app.api.deps import get_notifier
from app.core.config import Settings, parse_check_times
from app.main import app
from app.services.notifier import TelegramChannel, build_notifier
from app.services.telegram_notifier import TelegramNotifier

TOKEN = "123456789:AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw"


def run(coro):
    return asyncio.run(coro)


def cfg(**kw) -> Settings:
    return Settings(_env_file=None, **kw)


# ---- config -> notifier ---------------------------------------------------------------

def test_telegram_is_the_only_channel_and_needs_both_settings():
    assert isinstance(build_notifier(cfg(telegram_bot_token=TOKEN, telegram_chat_id="42")), TelegramChannel)
    assert build_notifier(cfg()) is None
    assert build_notifier(cfg(telegram_bot_token=TOKEN)) is None  # no chat id
    assert build_notifier(cfg(telegram_chat_id="42")) is None  # no token
    assert build_notifier(cfg(telegram_bot_token="garbage", telegram_chat_id="42")) is None  # app still starts


# ---- delivery -------------------------------------------------------------------------

def channel(handler) -> TelegramChannel:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return TelegramChannel(TelegramNotifier(TOKEN, 42, client=client, max_retries=0))


def test_message_is_formatted_and_escaped():
    seen = {}

    def handler(req):
        seen.update(json.loads(req.content))
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})

    run(channel(handler).send("Reminder: Team_sync (v2)", "Tomorrow at 17:00"))
    assert seen["parse_mode"] == "MarkdownV2" and seen["chat_id"] == 42
    assert seen["text"] == "🔔 *Reminder: Team\\_sync \\(v2\\)*\nTomorrow at 17:00"


def test_send_raises_when_telegram_fails_so_callers_can_retry():
    def down(req):
        raise httpx.ConnectError("no internet", request=req)

    with pytest.raises(Exception, match="Could not reach Telegram"):
        run(channel(down).send("T", "M"))


# ---- not configured -------------------------------------------------------------------

def test_endpoints_say_clearly_that_telegram_is_not_configured(client):
    app.dependency_overrides.pop(get_notifier)  # use the real dependency (test env has no token)
    r = client.post("/api/reminders/test")
    assert r.status_code == 503 and "TELEGRAM_BOT_TOKEN" in r.json()["detail"]
    assert client.get("/health").json()["telegram"] is False
    with pytest.raises(HTTPException):
        deps.get_notifier()


def test_test_endpoint_reports_a_failed_delivery_as_502(client):
    class Boom:
        async def send(self, title, message):
            raise RuntimeError("chat not found")

    app.dependency_overrides[get_notifier] = lambda: Boom()
    r = client.post("/api/reminders/test")
    assert r.status_code == 502 and "chat not found" in r.json()["detail"]


# ---- startup: loops only run when Telegram is configured --------------------------------

def _patch_startup(monkeypatch, notifier):
    import app.main as m

    started = []

    def fake_loop(name):
        async def loop(*args):
            started.append(name)
            await asyncio.sleep(3600)

        return loop

    monkeypatch.setattr(m, "settings", Settings(_env_file=None, enable_scheduler=True))
    monkeypatch.setattr(m, "get_notifier_or_none", lambda: notifier)
    monkeypatch.setattr(m, "run_forever", fake_loop("reminders"))
    monkeypatch.setattr(m, "run_internship_checks", fake_loop("internships"))
    monkeypatch.setattr(m, "run_weather_reports", fake_loop("weather"))
    return started


def test_no_background_loop_starts_without_telegram_and_the_log_says_why(client, monkeypatch, caplog):
    from fastapi.testclient import TestClient

    started = _patch_startup(monkeypatch, None)
    with caplog.at_level(logging.WARNING, logger="capri"), TestClient(app):
        pass
    assert started == []  # nothing may mark reminders "sent" while they cannot be delivered
    assert "TELEGRAM IS NOT CONFIGURED" in caplog.text


def test_all_three_loops_start_when_telegram_is_configured(client, monkeypatch):
    from fastapi.testclient import TestClient

    class Rec:
        closed = False

        async def aclose(self):
            Rec.closed = True

    started = _patch_startup(monkeypatch, Rec())
    with TestClient(app):
        pass
    assert sorted(started) == ["internships", "reminders", "weather"] and Rec.closed


# ---- the internship check times setting ------------------------------------------------

def test_check_times_parsing_and_validation():
    assert [t.strftime("%H:%M") for t in parse_check_times("20:00, 08:00,08:00")] == ["08:00", "20:00"]
    assert [t.strftime("%H:%M") for t in cfg().check_times] == ["08:00", "20:00"]  # the default
    for bad in ("", " , ", "8am", "25:00", "08:00;20:00"):
        with pytest.raises(ValueError):
            parse_check_times(bad)
    with pytest.raises(ValueError):
        cfg(internship_check_times="whenever")  # a typo in .env fails loudly at startup
