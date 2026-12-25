"""Starting and stopping Capri's two servers.

* Each server's output goes to a log file, not to a pipe into this program, so the servers never
  depend on the panel being alive.
* Their process ids are saved in a small state file. If the panel is closed or crashes while
  Capri is running, the next panel finds them again ("adopts" them) and can still stop them.
* Stopping kills the whole process tree (``npm`` starts ``node`` which starts the real server).
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import psutil

from capri_panel import config
from capri_panel.logs import tail_lines

LOG_ROTATE_BYTES = 2 * 1024 * 1024


class StartError(Exception):
    """Capri could not be started. The message is written for the user."""


@dataclass(frozen=True)
class Spec:
    name: str  # backend | frontend
    command: list[str]
    cwd: Path
    log_path: Path
    port: int
    ready_url: str
    ready_timeout: float
    env: dict[str, str] = field(default_factory=dict)


def port_in_use(port: int, host: str = config.HOST) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.4)
        return s.connect_ex((host, port)) == 0


class StateStore:
    """pid + start time of each server we launched, kept in a JSON file (so a new panel can adopt them)."""

    def __init__(self, path: Path):
        self._path = path
        self._lock = threading.Lock()

    def _read(self) -> dict:
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}  # missing or corrupt: behave as if nothing was running

    def _write(self, data: dict) -> None:
        tmp = self._path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        os.replace(tmp, self._path)  # atomic: never leaves a half-written file

    def get(self, name: str) -> dict | None:
        with self._lock:
            entry = self._read().get(name)
            return entry if isinstance(entry, dict) and {"pid", "create_time"} <= entry.keys() else None

    def set(self, name: str, pid: int, create_time: float) -> None:
        with self._lock:
            data = self._read()
            data[name] = {"pid": pid, "create_time": create_time}
            self._write(data)

    def clear(self, name: str) -> None:
        with self._lock:
            data = self._read()
            if data.pop(name, None) is not None:
                self._write(data)


class ManagedProcess:
    def __init__(self, spec: Spec, state: StateStore):
        self.spec = spec
        self._state = state
        self._ps: psutil.Process | None = None
        self._popen: subprocess.Popen | None = None

    # ---- identity / status ---------------------------------------------------------------

    def adopt(self) -> bool:
        """Re-attach to a server started by an earlier panel. The start time must match, so a
        recycled process id belonging to some other program is never mistaken for Capri."""
        saved = self._state.get(self.spec.name)
        if saved is None:
            return False
        try:
            ps = psutil.Process(saved["pid"])
            if abs(ps.create_time() - saved["create_time"]) < 1 and ps.status() != psutil.STATUS_ZOMBIE:
                self._ps = ps
                return True
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
        self._state.clear(self.spec.name)
        return False

    @property
    def pid(self) -> int | None:
        return self._ps.pid if self._ps else None

    def exit_code(self) -> int | None:
        return self._popen.poll() if self._popen else None

    def is_running(self) -> bool:
        if self._popen is not None and self._popen.poll() is not None:
            self._ps = None  # it exited (and poll() reaped it)
        if self._ps is None:
            return False
        try:
            return self._ps.is_running() and self._ps.status() != psutil.STATUS_ZOMBIE
        except psutil.NoSuchProcess:
            return False

    def tree(self) -> list[psutil.Process]:
        """The server process and everything it started."""
        if not self.is_running():
            return []
        try:
            return [self._ps, *self._ps.children(recursive=True)]  # type: ignore[list-item]
        except psutil.NoSuchProcess:
            return []

    # ---- start / stop --------------------------------------------------------------------

    def _prepare_log(self) -> None:
        log = self.spec.log_path
        log.parent.mkdir(parents=True, exist_ok=True)
        try:
            if log.stat().st_size > LOG_ROTATE_BYTES:
                os.replace(log, log.with_name(log.name + ".1"))
        except OSError:
            pass
        with open(log, "ab") as f:
            f.write(f"\n===== {datetime.now():%Y-%m-%d %H:%M:%S}  panel: starting {self.spec.name} =====\n".encode())

    def start(self) -> None:
        if self.is_running():
            return
        spec = self.spec
        if port_in_use(spec.port):
            raise StartError(
                f"Port {spec.port} is already in use by another program, so the {spec.name} cannot start. "
                "Close that program (or an older Capri window) and try again."
            )
        self._prepare_log()
        env = {**os.environ, "PYTHONUNBUFFERED": "1", "NO_COLOR": "1", "FORCE_COLOR": "0", **spec.env}
        kwargs: dict = {}
        if os.name == "nt":  # no black console window; its own process group
            kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
        else:
            kwargs["start_new_session"] = True  # not tied to the panel's terminal
        try:
            with open(spec.log_path, "ab") as log:
                self._popen = subprocess.Popen(
                    spec.command, cwd=spec.cwd, env=env, stdin=subprocess.DEVNULL,
                    stdout=log, stderr=subprocess.STDOUT, **kwargs,
                )
        except OSError as exc:
            raise StartError(f"Could not start the {spec.name}: {exc}") from exc
        self._ps = psutil.Process(self._popen.pid)
        self._state.set(spec.name, self._ps.pid, self._ps.create_time())

    @staticmethod
    def _alive(proc: psutil.Process) -> bool:
        """Running for real: a zombie (dead, waiting for its parent to collect it) does not count."""
        try:
            return proc.is_running() and proc.status() != psutil.STATUS_ZOMBIE
        except psutil.NoSuchProcess:
            return False

    def _wait_until_dead(self, procs: list[psutil.Process], timeout: float) -> list[psutil.Process]:
        """Wait up to ``timeout`` seconds; returns the processes that are still alive."""
        deadline = time.monotonic() + timeout
        alive = [p for p in procs if self._alive(p)]
        while alive and time.monotonic() < deadline:
            time.sleep(0.05)
            alive = [p for p in alive if self._alive(p)]
        return alive

    def stop(self, grace: float = 8.0) -> None:
        """Ask the whole tree to exit, then force whatever is still alive after ``grace`` seconds."""
        procs = self.tree()
        for p in procs:
            try:
                p.terminate()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
        for p in self._wait_until_dead(procs, grace):
            try:
                p.kill()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
        self._wait_until_dead(procs, 3)
        if self._popen is not None:
            try:
                self._popen.wait(timeout=1)  # reap it so it does not linger as a zombie
            except subprocess.TimeoutExpired:
                pass
        self._ps = self._popen = None
        self._state.clear(self.spec.name)


@dataclass(frozen=True)
class Probe:
    ok: bool
    status: int | None = None
    latency_ms: float | None = None
    data: dict | None = None
    error: str | None = None


def default_probe(url: str, timeout: float = 2.0) -> Probe:
    """GET ``url``. Ignores system proxy settings (this is always localhost)."""
    import urllib.error
    import urllib.request

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    started = time.perf_counter()
    try:
        with opener.open(urllib.request.Request(url, headers={"User-Agent": "capri-panel"}), timeout=timeout) as r:
            body = r.read(200_000)
            ms = (time.perf_counter() - started) * 1000
            try:
                data = json.loads(body)
                data = data if isinstance(data, dict) else None
            except ValueError:
                data = None
            return Probe(200 <= r.status < 300, r.status, ms, data)
    except urllib.error.HTTPError as exc:
        return Probe(False, exc.code, (time.perf_counter() - started) * 1000, error=f"HTTP {exc.code}")
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        reason = getattr(exc, "reason", exc)
        return Probe(False, error=str(reason) or type(exc).__name__)


PYTHON_CHECK = "import fastapi, uvicorn, sqlalchemy, pydantic_settings, httpx"


def check_python_modules(python: Path | str) -> bool:
    try:
        r = subprocess.run([str(python), "-c", PYTHON_CHECK], capture_output=True, timeout=30)
        return r.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


class Supervisor:
    """Starts and stops backend + frontend as one unit, and tells the user clearly when it cannot."""

    def __init__(
        self,
        backend: ManagedProcess,
        frontend: ManagedProcess,
        probe: Callable[[str], Probe] = default_probe,
        on_event: Callable[[str], None] = lambda msg: None,
        python: Path | str | None = None,
        npm: str | None = None,
        preflight: bool = True,
    ):
        self.backend, self.frontend = backend, frontend
        self._probe, self._emit = probe, on_event
        self._python, self._npm, self._preflight = python, npm, preflight
        self.phase = "idle"  # idle | starting | stopping
        self._op_lock = threading.Lock()

    # ---- status --------------------------------------------------------------------------

    def adopt(self) -> None:
        """Pick up servers a previous panel left running."""
        for proc in (self.backend, self.frontend):
            if proc.adopt():
                self._emit(f"Found the {proc.spec.name} still running (pid {proc.pid}); managing it again.")

    def status(self) -> str:
        """stopped | starting | stopping | running | partial"""
        if self.phase != "idle":
            return self.phase
        up = (self.backend.is_running(), self.frontend.is_running())
        return "running" if all(up) else "stopped" if not any(up) else "partial"

    # ---- start ---------------------------------------------------------------------------

    def _check_ready(self) -> None:
        if not self._preflight:
            return
        if not (config.BACKEND_DIR / "app" / "main.py").exists():
            raise StartError(f"The backend was not found in {config.BACKEND_DIR}.")
        if self._python is not None and not check_python_modules(self._python):
            raise StartError(
                "The backend's Python packages are not installed for this Python:\n"
                f"  {self._python}\nInstall them with:\n  \"{self._python}\" -m pip install -r backend/requirements.txt"
            )
        if not self._npm:
            raise StartError("Node.js (npm) was not found. Install Node.js from https://nodejs.org and try again.")
        if not (config.FRONTEND_DIR / "node_modules").is_dir():
            raise StartError("The frontend is not installed yet. Run this once in the frontend folder:\n  npm install")
        if not (config.BACKEND_DIR / ".env").exists():
            self._emit("Note: backend/.env was not found, so the AI, Telegram and other keys are not set.")

    def _wait_ready(self, proc: ManagedProcess, timeout: float) -> float:
        name, started = proc.spec.name, time.monotonic()
        while time.monotonic() - started < timeout:
            if not proc.is_running():
                last = "\n".join(tail_lines(proc.spec.log_path, 12))
                raise StartError(
                    f"The {name} stopped right after starting (exit code {proc.exit_code()}). Last log lines:\n{last}"
                )
            if self._probe(proc.spec.ready_url).ok:
                return time.monotonic() - started
            time.sleep(0.4)
        raise StartError(f"The {name} did not answer within {timeout:.0f} seconds. Check the logs.")

    def start(self) -> None:
        with self._op_lock:
            if self.status() == "running":
                return
            self.phase = "starting"
            try:
                self._check_ready()
                for proc in (self.backend, self.frontend):
                    if proc.is_running():
                        continue
                    self._emit(f"Starting the {proc.spec.name}...")
                    proc.start()
                    took = self._wait_ready(proc, proc.spec.ready_timeout)
                    self._emit(f"The {proc.spec.name} is ready ({took:.1f}s).")
                self._emit("Capri is running.")
            except StartError:
                self._stop_all()  # never leave half of Capri running after a failed start
                raise
            finally:
                self.phase = "idle"

    # ---- stop ----------------------------------------------------------------------------

    def _stop_all(self) -> None:
        for proc in (self.frontend, self.backend):  # frontend first: it depends on the backend
            if proc.is_running():
                self._emit(f"Stopping the {proc.spec.name}...")
            proc.stop()

    def stop(self) -> None:
        with self._op_lock:
            self.phase = "stopping"
            try:
                self._stop_all()
                self._emit("Capri stopped.")
            finally:
                self.phase = "idle"


def build_supervisor(on_event: Callable[[str], None] = lambda msg: None) -> Supervisor:
    """The real thing: the project's own backend and frontend."""
    state = StateStore(config.STATE_FILE)
    python, npm = config.resolve_python(), config.resolve_npm()
    backend = ManagedProcess(
        Spec(
            "backend", config.backend_command(python), config.BACKEND_DIR, config.LOG_DIR / "backend.log",
            config.BACKEND_PORT, f"{config.BACKEND_URL}/health", ready_timeout=45,
        ),
        state,
    )
    frontend = ManagedProcess(
        Spec(
            "frontend", config.frontend_command(npm or "npm"), config.FRONTEND_DIR, config.LOG_DIR / "frontend.log",
            config.FRONTEND_PORT, f"{config.FRONTEND_URL}/", ready_timeout=60,
        ),
        state,
    )
    return Supervisor(backend, frontend, on_event=on_event, python=python, npm=npm)
