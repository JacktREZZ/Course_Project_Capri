"""Paths, ports and the commands that start Capri's two servers."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]  # the project folder (contains backend/ frontend/ panel/)
BACKEND_DIR = ROOT / "backend"
FRONTEND_DIR = ROOT / "frontend"
PANEL_DIR = ROOT / "panel"
LOG_DIR = PANEL_DIR / "logs"
STATE_FILE = PANEL_DIR / ".state.json"

# Fixed on purpose: the frontend's dev proxy (frontend/vite.config.ts) points at the backend port.
HOST = "127.0.0.1"
BACKEND_PORT = 8000
FRONTEND_PORT = 5173
BACKEND_URL = f"http://{HOST}:{BACKEND_PORT}"
FRONTEND_URL = f"http://{HOST}:{FRONTEND_PORT}"


def resolve_python() -> Path:
    """The interpreter that runs the backend: the project's virtualenv if there is one, else ours."""
    for base in (BACKEND_DIR, ROOT):
        for venv in (".venv", "venv"):
            for rel in (("Scripts", "python.exe"), ("bin", "python")):
                candidate = base.joinpath(venv, *rel)
                if candidate.exists():
                    return candidate
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe":  # the panel runs without a console; the server should not need one
        sibling = exe.with_name("python.exe")
        if sibling.exists():
            return sibling
    return exe


def resolve_npm() -> str | None:
    """Full path to npm (on Windows this is npm.cmd), or None if Node.js is not installed."""
    return shutil.which("npm")


def backend_command(python: Path | str) -> list[str]:
    return [str(python), "-m", "uvicorn", "app.main:app", "--host", HOST, "--port", str(BACKEND_PORT), "--no-use-colors"]


def frontend_command(npm: str) -> list[str]:
    return [npm, "run", "dev", "--", "--host", HOST, "--port", str(FRONTEND_PORT), "--strictPort"]
