import asyncio
import logging
import time

from app.core.config import Settings
from app.core.logging_setup import _SkipHealthChecks
from app.main import app
from app.services import health as loop_health


def test_a_loop_is_healthy_only_while_it_keeps_reporting_in():
    loop_health.reset()
    loop_health.register("demo", max_silence=0.05)
    assert loop_health.snapshot()["loops"]["demo"]["healthy"] is True
    time.sleep(0.08)
    assert loop_health.snapshot()["loops"]["demo"]["healthy"] is False  # went silent
    loop_health.beat("demo")
    assert loop_health.snapshot()["loops"]["demo"]["healthy"] is True  # and recovered
    loop_health.beat("not-registered")  # ignored, never raises
    assert list(loop_health.snapshot()["loops"]) == ["demo"]
    loop_health.reset()


def test_health_endpoint_reports_what_the_panel_needs(client):
    body = client.get("/health").json()
    assert body["status"] == "ok" and body["database"] is True
    assert body["telegram"] is False and body["gemini"] is False  # the test env has no secrets
    assert isinstance(body["uptime_seconds"], int) and body["loops"] == {}  # scheduler is off in tests


def test_health_shows_a_configured_gemini_key(client, monkeypatch):
    import app.main as m
    monkeypatch.setattr(m, "settings", Settings(_env_file=None, gemini_api_key="abc"))
    assert client.get("/health").json()["gemini"] is True


def test_a_broken_database_is_reported_as_degraded_not_as_a_crash(client, monkeypatch):
    import app.main as m

    class BrokenEngine:
        def connect(self):
            raise RuntimeError("disk I/O error")

    monkeypatch.setattr(m, "engine", BrokenEngine())
    r = client.get("/health")
    assert r.status_code == 200 and r.json()["status"] == "degraded" and r.json()["database"] is False


def test_started_loops_are_registered_and_shown_by_health(client, monkeypatch):
    from fastapi.testclient import TestClient
    import app.main as m

    async def idle(*args):
        await asyncio.sleep(3600)

    class Rec:
        async def aclose(self):
            pass

    monkeypatch.setattr(m, "settings", Settings(_env_file=None, enable_scheduler=True))
    monkeypatch.setattr(m, "get_notifier_or_none", lambda: Rec())
    for name in ("run_forever", "run_internship_checks", "run_weather_reports"):
        monkeypatch.setattr(m, name, idle)
    with TestClient(app) as c:
        loops = c.get("/health").json()["loops"]
        assert sorted(loops) == ["internships", "reminders", "weather"]
        assert all(v["healthy"] for v in loops.values())
    assert loop_health.snapshot()["loops"] == {}  # unregistered again on shutdown


def test_every_scheduler_loop_reports_in_on_each_pass(monkeypatch):
    import app.services.scheduler as sched

    async def nothing(*a, **k):
        return None

    class Rec:
        pass

    monkeypatch.setattr(sched, "process_due", nothing)
    monkeypatch.setattr(sched, "process_due_searches", nothing)
    monkeypatch.setattr(sched, "process_weather_report", nothing)

    async def run_briefly(factory):
        loop_health.reset()
        for n in ("reminders", "internships", "weather"):
            loop_health.register(n, 100)
        time.sleep(0.05)
        task = asyncio.create_task(factory())
        await asyncio.sleep(0.15)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        return loop_health.snapshot()["loops"]

    loops = asyncio.run(run_briefly(lambda: sched.run_forever(Rec(), 0.01)))
    assert loops["reminders"]["seconds_since_last_pass"] < 0.1 and loops["internships"]["seconds_since_last_pass"] >= 0.05
    loops = asyncio.run(run_briefly(lambda: sched.run_internship_checks([], Rec(), 0.01)))
    assert loops["internships"]["seconds_since_last_pass"] < 0.1
    loops = asyncio.run(run_briefly(lambda: sched.run_weather_reports(None, lambda: None, Rec(), 0.01)))
    assert loops["weather"]["seconds_since_last_pass"] < 0.1
    loop_health.reset()


def test_panel_health_polls_do_not_flood_the_access_log():
    f = _SkipHealthChecks()
    make = lambda msg: logging.LogRecord("uvicorn.access", logging.INFO, "", 0, msg, None, None)  # noqa: E731
    assert f.filter(make('127.0.0.1:5 - "GET /health HTTP/1.1" 200 OK')) is False
    assert f.filter(make('127.0.0.1:5 - "POST /api/chat HTTP/1.1" 200 OK')) is True
