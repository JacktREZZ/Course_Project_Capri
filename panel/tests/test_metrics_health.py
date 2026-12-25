import sys
import time
from pathlib import Path

import psutil

from capri_panel import health as h
from capri_panel.metrics import MetricsSampler, ServiceStats, StatsCache, SystemStats, system_stats
from capri_panel.processes import ManagedProcess, Probe, Spec, StateStore, Supervisor

UP = ServiceStats(True, 1, 60.0, 120.0, 1.0)
DOWN = ServiceStats(False)
SYS_OK = SystemStats(10.0, 4.0, 16.0, 25.0, 100.0)
OK = Probe(True, 200, 12.0, {"status": "ok", "database": True, "telegram": True, "gemini": True,
                             "loops": {"reminders": {"healthy": True, "seconds_since_last_pass": 1.0}}})


def ev(backend=UP, frontend=UP, bp=OK, fp=Probe(True, 200, 5.0), system=SYS_OK):
    return h.evaluate(backend, frontend, bp, fp, system)


def texts(issues):
    return [i.text for i in issues]


def test_everything_fine_is_ok_with_no_issues():
    assert ev() == ("ok", [])


def test_nothing_running_is_simply_stopped_not_an_alarm():
    assert h.evaluate(DOWN, DOWN, None, None, SYS_OK) == ("stopped", [])
    assert h.evaluate(DOWN, DOWN, None, None, SystemStats(10, 15.5, 16, 97.0, 0.2)) == ("stopped", [])  # even with a full disk


def test_a_dead_or_unresponsive_server_is_down():
    level, issues = ev(backend=DOWN, bp=None)
    assert level == "down" and "The backend is not running" in texts(issues)
    level, issues = ev(bp=Probe(False, error="Connection refused"))
    assert level == "down" and "The backend is not answering (Connection refused)" in texts(issues)
    level, issues = ev(frontend=DOWN, fp=None)
    assert level == "down" and "The frontend is not running" in texts(issues)
    level, issues = ev(fp=Probe(False, error="timed out"))
    assert level == "down" and "The frontend is not answering" in texts(issues)


def test_the_backend_reporting_a_broken_database_is_down():
    sick = Probe(True, 200, 10.0, {**OK.data, "database": False, "status": "degraded"})
    level, issues = ev(bp=sick)
    assert level == "down" and "The database is not reachable" in texts(issues)


def test_missing_setup_is_a_warning_with_a_plain_explanation():
    no_tg = Probe(True, 200, 10.0, {**OK.data, "telegram": False, "loops": {}})
    level, issues = ev(bp=no_tg)
    assert level == "warn" and any("Telegram is not configured" in t for t in texts(issues))
    assert not any("background loops" in t for t in texts(issues))  # no double complaint about the same thing
    no_ai = Probe(True, 200, 10.0, {**OK.data, "gemini": False})
    assert any("Gemini API key is missing" in t for t in texts(ev(bp=no_ai)[1]))


def test_background_loops_missing_or_stuck_are_warnings():
    none = Probe(True, 200, 10.0, {**OK.data, "loops": {}})
    assert any("background loops" in t and "not running" in t for t in texts(ev(bp=none)[1]))
    stuck = Probe(True, 200, 10.0, {**OK.data, "loops": {"weather": {"healthy": False, "seconds_since_last_pass": 400.0}}})
    level, issues = ev(bp=stuck)
    assert level == "warn" and "The weather loop has not run for 400.0 s" in texts(issues)


def test_slow_backend_and_resource_pressure_are_warnings():
    assert any("slow (1500 ms" in t for t in texts(ev(bp=Probe(True, 200, 1500.0, OK.data))[1]))
    assert ev(bp=Probe(True, 200, 999.0, OK.data))[0] == "ok"  # just under the limit
    level, issues = ev(system=SystemStats(10, 15.0, 16, 93.0, 100.0))
    assert level == "warn" and any("memory is almost full (93%" in t for t in texts(issues))
    assert any("Low disk space (0.5 GB" in t for t in texts(ev(system=SystemStats(10, 4, 16, 25, 0.5))[1]))


def test_down_outranks_warn_and_all_issues_are_listed():
    no_tg = Probe(True, 200, 10.0, {**OK.data, "telegram": False, "loops": {}})
    level, issues = ev(bp=no_tg, frontend=DOWN, fp=None)
    assert level == "down" and len(issues) == 2


# ---- the monitor ------------------------------------------------------------------------

class FakeSampler:
    def __init__(self, snapshot):
        self.latest = snapshot


def snapshot(backend=UP, frontend=UP, system=SYS_OK):
    from capri_panel.metrics import Snapshot
    return Snapshot(backend, frontend, system)


def supervisor(tmp_path, phase="idle"):
    spec = lambda n: Spec(n, ["x"], tmp_path, tmp_path / f"{n}.log", 1, "http://x", 1)  # noqa: E731
    state = StateStore(tmp_path / "s.json")
    s = Supervisor(ManagedProcess(spec("backend"), state), ManagedProcess(spec("frontend"), state), preflight=False)
    s.phase = phase
    return s


def test_monitor_probes_only_what_is_running_and_uses_the_backends_own_report(tmp_path):
    asked = []

    def probe(url):
        asked.append(url)
        return OK if url.endswith("/health") else Probe(True, 200, 3.0)

    m = h.HealthMonitor(supervisor(tmp_path), FakeSampler(snapshot()), probe=probe)
    report = m.check_once()
    assert report.level == "ok" and report.details["database"] is True and len(asked) == 2

    asked.clear()
    m = h.HealthMonitor(supervisor(tmp_path), FakeSampler(snapshot(backend=DOWN, frontend=DOWN)), probe=probe)
    assert m.check_once().level == "stopped" and asked == []  # nothing running: nothing to probe


def test_monitor_says_busy_while_starting_or_stopping_instead_of_crying_down(tmp_path):
    m = h.HealthMonitor(supervisor(tmp_path, phase="starting"), FakeSampler(snapshot(backend=DOWN)), probe=lambda u: Probe(False))
    assert m.check_once().level == "busy"
    m = h.HealthMonitor(supervisor(tmp_path, phase="stopping"), FakeSampler(snapshot()), probe=lambda u: Probe(False))
    assert m.check_once().level == "busy"


def test_monitor_without_a_first_sample_keeps_its_previous_verdict(tmp_path):
    m = h.HealthMonitor(supervisor(tmp_path), FakeSampler(None), probe=lambda u: OK)
    assert m.check_once().level == "stopped"


# ---- metrics ----------------------------------------------------------------------------

def test_system_stats_are_sane_numbers():
    s = system_stats(Path("."))
    assert 0 < s.ram_percent <= 100 and 0 < s.ram_used_gb <= s.ram_total_gb and s.disk_free_gb > 0


def managed_for(proc):
    spec = Spec("backend", ["x"], Path("."), Path("l"), 1, "http://x", 1)
    m = ManagedProcess(spec, StateStore(Path("unused.json")))
    m._ps = psutil.Process(proc.pid)
    m._popen = proc
    return m


def test_service_stats_count_the_whole_process_tree_memory():
    import subprocess
    code = ("import subprocess, sys, time; "
            "subprocess.Popen([sys.executable, '-c', 'x=bytearray(40_000_000); import time; time.sleep(30)']); "
            "time.sleep(30)")
    proc = subprocess.Popen([sys.executable, "-c", code])
    try:
        time.sleep(1.2)
        m = managed_for(proc)
        stats = StatsCache().stats(m)
        assert stats.running and len(m.tree()) >= 2
        assert stats.rss_mb > 38  # the child's 40 MB is included, not just the parent's few MB
        assert stats.uptime_s >= 1 and stats.pid == proc.pid
    finally:
        proc.kill()
        proc.wait()


def test_service_stats_for_a_stopped_server_are_empty():
    assert StatsCache().stats(ManagedProcess(Spec("backend", ["x"], Path("."), Path("l"), 1, "http://x", 1),
                                             StateStore(Path("unused.json")))) == ServiceStats(False)


def test_cpu_is_measured_across_samples_of_the_same_process():
    import subprocess
    proc = subprocess.Popen([sys.executable, "-c", "while True: pass"])
    try:
        cache, m = StatsCache(), managed_for(proc)
        cache.stats(m)  # first look: no baseline yet
        time.sleep(0.6)
        assert cache.stats(m).cpu_percent > 30  # a busy loop uses a good part of a core
    finally:
        proc.kill()
        proc.wait()


def test_sampler_records_history_and_survives_a_failing_reading(tmp_path, monkeypatch):
    import capri_panel.metrics as mt
    sampler = MetricsSampler(supervisor(tmp_path), interval=0.02, history=5)
    snap = sampler.sample_once()
    assert snap.backend.running is False and len(sampler.history) == 1 and sampler.latest is snap

    calls = {"n": 0}
    real = mt.system_stats

    def flaky(*a, **k):
        calls["n"] += 1
        if calls["n"] == 2:
            raise OSError("transient")
        return real(*a, **k)

    monkeypatch.setattr(mt, "system_stats", flaky)
    sampler.start()
    time.sleep(0.4)
    sampler.stop()
    assert calls["n"] >= 4 and len(sampler.history) == 5  # kept going after the error; history is capped
