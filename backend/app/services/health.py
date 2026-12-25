"""Liveness information for GET /health.

"The server answers" is not the same as "Capri is working": a background loop can die or hang
while the web server keeps responding. Each loop calls ``beat(name)`` on every pass; /health then
reports whether each loop was seen recently.
"""

import time

_started = time.monotonic()
_loops: dict[str, dict[str, float]] = {}


def register(name: str, max_silence: float) -> None:
    """Declare a loop that must report in at least every ``max_silence`` seconds."""
    _loops[name] = {"max_silence": max_silence, "last": time.monotonic()}


def beat(name: str) -> None:
    """Called by a loop on every pass. Unregistered names are ignored."""
    if name in _loops:
        _loops[name]["last"] = time.monotonic()


def reset() -> None:
    _loops.clear()


def snapshot() -> dict:
    now = time.monotonic()
    return {
        "uptime_seconds": round(now - _started),
        "loops": {
            name: {
                "healthy": now - v["last"] <= v["max_silence"],
                "seconds_since_last_pass": round(now - v["last"], 1),
            }
            for name, v in _loops.items()
        },
    }
