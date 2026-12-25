import json
import subprocess
import sys
import time
from pathlib import Path

import psutil
import pytest

from capri_panel import config
from capri_panel.processes import (
    ManagedProcess, Probe, Spec, StartError, StateStore, Supervisor, port_in_use,
)
from conftest import free_port

# A fake server: answers HTTP on its port, and (like npm -> node) starts a child process of its own.
SERVER = r"""
import http.server, subprocess, sys, os
port = int(sys.argv[1])
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
print("fake server up, child pid", child.pid, flush=True)
open(sys.argv[2], "w").write(str(child.pid))
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.end_headers(); self.wfile.write(b'{"status":"ok"}')
    def log_message(self, *a): pass
http.server.HTTPServer(("127.0.0.1", port), H).serve_forever()
"""
CRASHER = "import sys; print('boom: cannot bind', flush=True); sys.exit(3)"
HANGER = "import time; time.sleep(600)"  # starts, never answers HTTP
STUBBORN = r"""
import signal, time, sys
signal.signal(signal.SIGTERM, signal.SIG_IGN)   # ignores polite requests to stop
print("stubborn up", flush=True)
import http.server
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.end_headers(); self.wfile.write(b'{}')
    def log_message(self, *a): pass
http.server.HTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
"""


def ok_probe(url):
    import urllib.request
    try:
        urllib.request.urlopen(url, timeout=1).read()
        return Probe(True, 200)
    except Exception as exc:
        return Probe(False, error=str(exc))


def make(tmp_path, name, code, port=None, args=(), ready_timeout=15):
    port = port or free_port()
    script = tmp_path / f"{name}.py"
    script.write_text(code)
    spec = Spec(name, [sys.executable, str(script), str(port), *args], tmp_path, tmp_path / f"{name}.log",
                port, f"http://127.0.0.1:{port}/", ready_timeout)
    return ManagedProcess(spec, StateStore(tmp_path / "state.json")), port


def sup(backend, frontend, events=None):
    return Supervisor(backend, frontend, probe=ok_probe, on_event=(events.append if events is not None else lambda m: None),
                      preflight=False)


@pytest.fixture(autouse=True)
def reap():
    """Whatever a test leaves running is killed, so a failing test cannot leave stray processes."""
    yield
    for p in psutil.Process().children(recursive=True):
        try:
            p.kill()
        except psutil.NoSuchProcess:
            pass


def test_start_brings_both_servers_up_and_stop_kills_every_process_in_the_tree(tmp_path):
    b, bport = make(tmp_path, "backend", SERVER, args=[str(tmp_path / "b.child")])
    f, fport = make(tmp_path, "frontend", SERVER, args=[str(tmp_path / "f.child")])
    events = []
    s = sup(b, f, events)
    s.start()
    assert s.status() == "running" and port_in_use(bport) and port_in_use(fport)
    child_pids = [int((tmp_path / n).read_text()) for n in ("b.child", "f.child")]
    assert all(psutil.pid_exists(p) for p in child_pids)  # the grandchildren exist
    # the server and its child (Windows may add a conhost.exe of its own)
    assert {b.pid, child_pids[0]} <= {p.pid for p in b.tree()}

    s.stop()
    time.sleep(0.3)
    assert s.status() == "stopped" and not port_in_use(bport) and not port_in_use(fport)
    assert not any(psutil.pid_exists(p) and psutil.Process(p).status() != psutil.STATUS_ZOMBIE for p in child_pids)  # no orphans
    assert any("Capri is running" in e for e in events) and any("Capri stopped" in e for e in events)
    assert "starting backend" in (tmp_path / "backend.log").read_text()  # a marker line separates runs


def test_the_server_output_lands_in_its_log_file(tmp_path):
    b, _ = make(tmp_path, "backend", SERVER, args=[str(tmp_path / "x")])
    f, _ = make(tmp_path, "frontend", SERVER, args=[str(tmp_path / "y")])
    s = sup(b, f)
    s.start()
    assert "fake server up" in (tmp_path / "backend.log").read_text()
    s.stop()


def test_starting_twice_and_stopping_when_nothing_runs_are_harmless(tmp_path):
    b, _ = make(tmp_path, "backend", SERVER, args=[str(tmp_path / "x")])
    f, _ = make(tmp_path, "frontend", SERVER, args=[str(tmp_path / "y")])
    s = sup(b, f)
    s.stop()  # nothing running
    assert s.status() == "stopped"
    s.start()
    pid = b.pid
    s.start()  # already running: no second copy
    assert b.pid == pid and s.status() == "running"
    s.stop()
    s.stop()
    assert s.status() == "stopped"


def test_a_port_that_is_taken_gives_a_clear_message_and_changes_nothing(tmp_path):
    import socket
    taken = socket.socket()
    taken.bind(("127.0.0.1", 0))
    taken.listen(1)
    port = taken.getsockname()[1]
    try:
        b, _ = make(tmp_path, "backend", SERVER, port=port, args=[str(tmp_path / "x")])
        f, _ = make(tmp_path, "frontend", SERVER, args=[str(tmp_path / "y")])
        s = sup(b, f)
        with pytest.raises(StartError, match=f"Port {port} is already in use"):
            s.start()
        assert s.status() == "stopped" and s.phase == "idle"
    finally:
        taken.close()


def test_a_server_that_crashes_on_start_reports_why_and_leaves_nothing_running(tmp_path):
    b, _ = make(tmp_path, "backend", SERVER, args=[str(tmp_path / "x")])
    f, _ = make(tmp_path, "frontend", CRASHER)
    s = sup(b, f)
    with pytest.raises(StartError) as err:
        s.start()
    assert "frontend stopped right after starting" in str(err.value) and "boom: cannot bind" in str(err.value)
    assert "exit code 3" in str(err.value)
    assert s.status() == "stopped" and not b.is_running()  # the backend that did start was stopped again


def test_a_server_that_never_answers_times_out_and_is_cleaned_up(tmp_path):
    b, _ = make(tmp_path, "backend", HANGER, ready_timeout=1.5)
    f, _ = make(tmp_path, "frontend", SERVER, args=[str(tmp_path / "y")])
    s = sup(b, f)
    t0 = time.monotonic()
    with pytest.raises(StartError, match="did not answer within"):
        s.start()
    assert time.monotonic() - t0 < 10 and s.status() == "stopped"


def test_a_server_that_ignores_the_polite_stop_is_forced_to_stop(tmp_path):
    b, bport = make(tmp_path, "backend", STUBBORN)
    f, _ = make(tmp_path, "frontend", SERVER, args=[str(tmp_path / "y")])
    s = sup(b, f)
    s.start()
    t0 = time.monotonic()
    b.stop(grace=1.0)
    assert time.monotonic() - t0 < 6 and not b.is_running() and not port_in_use(bport)
    s.stop()


def test_a_new_panel_adopts_servers_left_running_and_can_stop_them(tmp_path):
    b, bport = make(tmp_path, "backend", SERVER, args=[str(tmp_path / "x")])
    f, fport = make(tmp_path, "frontend", SERVER, args=[str(tmp_path / "y")])
    sup(b, f).start()
    # the panel "closes": new objects, same state file
    b2 = ManagedProcess(b.spec, StateStore(tmp_path / "state.json"))
    f2 = ManagedProcess(f.spec, StateStore(tmp_path / "state.json"))
    events = []
    s2 = sup(b2, f2, events)
    assert s2.status() == "stopped"  # before adopting it knows nothing
    s2.adopt()
    assert s2.status() == "running" and b2.pid == b.pid
    assert any("still running" in e for e in events)
    s2.stop()
    time.sleep(0.3)
    assert not port_in_use(bport) and not port_in_use(fport)
    assert json.loads((tmp_path / "state.json").read_text()) == {}  # state cleaned


def test_adoption_never_grabs_an_unrelated_process_that_reused_the_pid(tmp_path):
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        state = StateStore(tmp_path / "state.json")
        state.set("backend", other.pid, psutil.Process(other.pid).create_time() - 1000)  # different start time
        b, _ = make(tmp_path, "backend", SERVER)
        b2 = ManagedProcess(b.spec, state)
        assert b2.adopt() is False and not b2.is_running()
        assert state.get("backend") is None  # the stale entry is dropped
        assert other.poll() is None  # and the stranger was left alone
    finally:
        other.kill()
        other.wait()


def test_adoption_of_a_dead_process_is_dropped(tmp_path):
    state = StateStore(tmp_path / "state.json")
    state.set("backend", 2_000_000_000, 1.0)
    b, _ = make(tmp_path, "backend", SERVER)
    assert ManagedProcess(b.spec, state).adopt() is False and state.get("backend") is None


def test_a_corrupt_state_file_means_nothing_is_running(tmp_path):
    p = tmp_path / "state.json"
    p.write_text("{not json")
    state = StateStore(p)
    assert state.get("backend") is None
    state.set("backend", 1, 2.0)  # and it can be written again
    assert state.get("backend") == {"pid": 1, "create_time": 2.0}
    p.write_text('["a list"]')
    assert state.get("backend") is None


def test_a_server_that_dies_by_itself_is_noticed(tmp_path):
    b, _ = make(tmp_path, "backend", SERVER, args=[str(tmp_path / "x")])
    f, _ = make(tmp_path, "frontend", SERVER, args=[str(tmp_path / "y")])
    s = sup(b, f)
    s.start()
    b.tree()[0].kill()
    time.sleep(0.3)
    assert not b.is_running() and s.status() == "partial"
    s.stop()


def test_log_file_is_rotated_when_it_gets_too_big(tmp_path, monkeypatch):
    import capri_panel.processes as pr
    monkeypatch.setattr(pr, "LOG_ROTATE_BYTES", 100)
    b, _ = make(tmp_path, "backend", SERVER, args=[str(tmp_path / "x")])
    (tmp_path / "backend.log").write_text("x" * 500)
    b._prepare_log()
    assert (tmp_path / "backend.log.1").read_text() == "x" * 500
    assert "starting backend" in (tmp_path / "backend.log").read_text()


# ---- the checks before starting ---------------------------------------------------------

def preflight_supervisor(tmp_path, monkeypatch, python=sys.executable, npm="npm"):
    monkeypatch.setattr(config, "BACKEND_DIR", tmp_path / "backend")
    monkeypatch.setattr(config, "FRONTEND_DIR", tmp_path / "frontend")
    b, _ = make(tmp_path, "backend", SERVER)
    f, _ = make(tmp_path, "frontend", SERVER)
    events = []
    s = Supervisor(b, f, probe=ok_probe, on_event=events.append, python=python, npm=npm, preflight=True)
    return s, events


def test_missing_backend_or_node_or_packages_are_explained(tmp_path, monkeypatch):
    s, _ = preflight_supervisor(tmp_path, monkeypatch)
    with pytest.raises(StartError, match="backend was not found"):
        s.start()
    (tmp_path / "backend" / "app").mkdir(parents=True)
    (tmp_path / "backend" / "app" / "main.py").write_text("")

    import capri_panel.processes as pr
    monkeypatch.setattr(pr, "check_python_modules", lambda p: False)
    with pytest.raises(StartError, match="pip install -r backend/requirements.txt"):
        s.start()
    monkeypatch.setattr(pr, "check_python_modules", lambda p: True)

    s2, _ = preflight_supervisor(tmp_path, monkeypatch, npm=None)
    with pytest.raises(StartError, match="Node.js"):
        s2.start()
    with pytest.raises(StartError, match="npm install"):  # node exists but the frontend is not installed
        s.start()
    assert s.status() == "stopped"


def test_a_missing_env_file_is_only_a_note_not_a_blocker(tmp_path, monkeypatch):
    import capri_panel.processes as pr
    (tmp_path / "backend" / "app").mkdir(parents=True)
    (tmp_path / "backend" / "app" / "main.py").write_text("")
    (tmp_path / "frontend" / "node_modules").mkdir(parents=True)
    monkeypatch.setattr(pr, "check_python_modules", lambda p: True)
    s, events = preflight_supervisor(tmp_path, monkeypatch)
    s._check_ready()
    assert any(".env" in e for e in events)


def test_real_python_modules_check():
    import capri_panel.processes as pr
    assert pr.check_python_modules(Path("/nonexistent/python")) is False
    try:
        import fastapi  # noqa: F401
    except ImportError:  # the panel's own Python does not need the backend's packages
        assert pr.check_python_modules(sys.executable) is False
    else:
        assert pr.check_python_modules(sys.executable) is True


def test_default_probe_reads_json_and_reports_errors(tmp_path):
    from capri_panel.processes import default_probe
    b, bport = make(tmp_path, "backend", SERVER, args=[str(tmp_path / "x")])
    f, _ = make(tmp_path, "frontend", SERVER, args=[str(tmp_path / "y")])
    s = sup(b, f)
    s.start()
    got = default_probe(f"http://127.0.0.1:{bport}/")
    assert got.ok and got.status == 200 and got.data == {"status": "ok"} and got.latency_ms >= 0
    s.stop()
    time.sleep(0.2)
    dead = default_probe(f"http://127.0.0.1:{bport}/")
    assert dead.ok is False and dead.error
