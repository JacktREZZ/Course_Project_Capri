"""Is Capri healthy? Combines process status, HTTP probes and what the backend itself reports."""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass, field

from capri_panel import config
from capri_panel.metrics import MetricsSampler, ServiceStats, SystemStats
from capri_panel.processes import Probe, Supervisor, default_probe

SLOW_MS = 1000
RAM_WARN_PERCENT = 90
DISK_WARN_GB = 1.0


@dataclass(frozen=True)
class Issue:
    level: str  # warn | down
    text: str


@dataclass(frozen=True)
class Report:
    level: str  # stopped | busy | ok | warn | down
    issues: list[Issue] = field(default_factory=list)
    backend_probe: Probe | None = None
    frontend_probe: Probe | None = None
    details: dict | None = None  # the backend's own /health answer


def evaluate(
    backend: ServiceStats,
    frontend: ServiceStats,
    backend_probe: Probe | None,
    frontend_probe: Probe | None,
    system: SystemStats,
) -> tuple[str, list[Issue]]:
    if not backend.running and not frontend.running:
        return "stopped", []

    issues: list[Issue] = []
    down, warn = (lambda t: issues.append(Issue("down", t))), (lambda t: issues.append(Issue("warn", t)))

    if not backend.running:
        down("The backend is not running")
    elif backend_probe is None or not backend_probe.ok:
        why = f" ({backend_probe.error})" if backend_probe and backend_probe.error else ""
        down(f"The backend is not answering{why}")
    else:
        if backend_probe.latency_ms and backend_probe.latency_ms > SLOW_MS:
            warn(f"The backend is slow ({backend_probe.latency_ms:.0f} ms to answer)")
        d = backend_probe.data or {}
        if d.get("database") is False:
            down("The database is not reachable")
        if d.get("telegram") is False:
            warn("Telegram is not configured: reminders, internship alerts and the weather report are off")
        if d.get("gemini") is False:
            warn("The Gemini API key is missing: chat will not work")
        loops = d.get("loops") or {}
        if d.get("telegram") and not loops:
            warn("The background loops (reminders, internships, weather) are not running")
        for name, info in loops.items():
            if not info.get("healthy", True):
                warn(f"The {name} loop has not run for {info.get('seconds_since_last_pass', '?')} s")

    if not frontend.running:
        down("The frontend is not running")
    elif frontend_probe is None or not frontend_probe.ok:
        down("The frontend is not answering")

    if system.ram_percent >= RAM_WARN_PERCENT:
        warn(f"The computer's memory is almost full ({system.ram_percent:.0f}% used)")
    if system.disk_free_gb < DISK_WARN_GB:
        warn(f"Low disk space ({system.disk_free_gb:.1f} GB free)")

    level = "down" if any(i.level == "down" for i in issues) else "warn" if issues else "ok"
    return level, issues


class HealthMonitor(threading.Thread):
    """Probes both servers every couple of seconds and keeps the latest verdict."""

    def __init__(
        self,
        supervisor: Supervisor,
        sampler: MetricsSampler,
        probe: Callable[[str], Probe] = default_probe,
        interval: float = 2.0,
    ):
        super().__init__(daemon=True, name="health")
        self._sup, self._sampler, self._probe, self._interval = supervisor, sampler, probe, interval
        self.latest: Report = Report("stopped")
        self._stop_event = threading.Event()

    def stop(self) -> None:
        self._stop_event.set()

    def check_once(self) -> Report:
        snap = self._sampler.latest
        if snap is None:
            return self.latest
        if self._sup.phase != "idle":  # starting or stopping: servers are expected to be unreachable
            self.latest = Report("busy")
            return self.latest
        b_probe = self._probe(f"{config.BACKEND_URL}/health") if snap.backend.running else None
        f_probe = self._probe(f"{config.FRONTEND_URL}/") if snap.frontend.running else None
        level, issues = evaluate(snap.backend, snap.frontend, b_probe, f_probe, snap.system)
        self.latest = Report(level, issues, b_probe, f_probe, b_probe.data if b_probe else None)
        return self.latest

    def run(self) -> None:
        while not self._stop_event.is_set():
            try:
                self.check_once()
            except Exception:
                pass
            self._stop_event.wait(self._interval)
