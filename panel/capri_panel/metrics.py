"""Live resource usage: memory (and CPU) of each server's whole process tree, and of the machine."""

from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path

import psutil

from capri_panel import config
from capri_panel.processes import ManagedProcess, Supervisor

MB = 1024 * 1024
GB = 1024 * MB


@dataclass(frozen=True)
class ServiceStats:
    running: bool
    pid: int | None = None
    uptime_s: float = 0.0
    rss_mb: float = 0.0  # resident memory of the process and all its children
    cpu_percent: float = 0.0


@dataclass(frozen=True)
class SystemStats:
    cpu_percent: float
    ram_used_gb: float
    ram_total_gb: float
    ram_percent: float
    disk_free_gb: float


@dataclass(frozen=True)
class Sample:
    backend_mb: float
    frontend_mb: float


@dataclass(frozen=True)
class Snapshot:
    backend: ServiceStats
    frontend: ServiceStats
    system: SystemStats


class StatsCache:
    """psutil measures CPU between two calls on the *same* Process object, so keep them."""

    def __init__(self) -> None:
        self._procs: dict[tuple[int, float], psutil.Process] = {}

    def stats(self, managed: ManagedProcess) -> ServiceStats:
        tree = managed.tree()
        if not tree:
            self._procs.clear()
            return ServiceStats(False)
        rss = cpu = 0.0
        live: dict[tuple[int, float], psutil.Process] = {}
        for p in tree:
            try:
                key = (p.pid, p.create_time())
                proc = self._procs.get(key, p)  # reuse the cached object when we have one
                live[key] = proc
                rss += proc.memory_info().rss
                cpu += proc.cpu_percent(None)  # 0.0 the first time a process is seen
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        self._procs = live
        root = tree[0]
        try:
            uptime = max(0.0, time.time() - root.create_time())
        except psutil.NoSuchProcess:
            uptime = 0.0
        return ServiceStats(True, root.pid, uptime, rss / MB, cpu)


def system_stats(disk_path: Path | str = config.ROOT) -> SystemStats:
    vm = psutil.virtual_memory()
    disk = psutil.disk_usage(str(disk_path))
    return SystemStats(
        cpu_percent=psutil.cpu_percent(None),
        ram_used_gb=(vm.total - vm.available) / GB,
        ram_total_gb=vm.total / GB,
        ram_percent=vm.percent,
        disk_free_gb=disk.free / GB,
    )


class MetricsSampler(threading.Thread):
    """Samples once a second and keeps the last two minutes for the chart."""

    def __init__(self, supervisor: Supervisor, interval: float = 1.0, history: int = 120):
        super().__init__(daemon=True, name="metrics")
        self._sup, self._interval = supervisor, interval
        self.history: deque[Sample] = deque(maxlen=history)
        self.latest: Snapshot | None = None
        self._cache = {"backend": StatsCache(), "frontend": StatsCache()}
        self._stop_event = threading.Event()
        psutil.cpu_percent(None)  # the first reading is meaningless; this primes the next one

    def stop(self) -> None:
        self._stop_event.set()

    def sample_once(self) -> Snapshot:
        backend = self._cache["backend"].stats(self._sup.backend)
        frontend = self._cache["frontend"].stats(self._sup.frontend)
        system = system_stats()
        self.history.append(Sample(backend.rss_mb, frontend.rss_mb))
        self.latest = Snapshot(backend, frontend, system)
        return self.latest

    def run(self) -> None:
        while not self._stop_event.is_set():
            try:
                self.sample_once()
            except Exception:  # a failed reading must never stop the sampler
                pass
            self._stop_event.wait(self._interval)
