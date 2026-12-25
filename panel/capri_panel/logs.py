"""Reading the servers' log files, and turning raw lines into something the window can show.

The servers write straight to files (``panel/logs/*.log``) instead of through a pipe to the panel.
So closing or crashing the panel can never break a server, and a restarted panel can pick up
where things are, including the history.
"""

from __future__ import annotations

import queue
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_ERROR = re.compile(
    r"(^|\s)(ERROR|CRITICAL|FATAL)\b|Traceback \(most recent|\b[\w.]*(Error|Exception):|\bECONN\w+|\bEADDRINUSE\b"
)
_ERROR_VITE = re.compile(r"\[vite\].*\berror\b", re.IGNORECASE)
_WARNING = re.compile(r"(^|\s)(WARNING|WARN)\b|\[warn(ing)?\]", re.IGNORECASE)
_CONTINUATION = re.compile(r'^(\s+|File ".*|During handling of the above.*|The above exception.*)')


def strip_ansi(text: str) -> str:
    return _ANSI.sub("", text)


def classify(text: str, previous: str = "info") -> str:
    """'error' | 'warning' | 'info'. Indented lines (stack traces) inherit the previous line's level."""
    if _ERROR.search(text) or _ERROR_VITE.search(text):
        return "error"
    if _WARNING.search(text):
        return "warning"
    if previous in ("error", "warning") and _CONTINUATION.match(text):
        return previous
    return "info"


@dataclass(frozen=True)
class LogLine:
    ts: datetime | None  # None for history read from a file (the real time is unknown)
    source: str  # backend | frontend | panel
    level: str  # info | warning | error
    text: str


class LogBuffer:
    """A queue of log lines, from every source, that the window has not drawn yet."""

    def __init__(self) -> None:
        self._pending: queue.Queue[LogLine] = queue.Queue()
        self._last_level: dict[str, str] = {}

    def add_text(self, source: str, text: str, ts: datetime | None = None, level: str | None = None) -> None:
        """Add a raw line: strips colour codes and works out the level (stack traces stay together)."""
        clean = strip_ansi(text).rstrip("\r\n")
        if not clean.strip():
            return
        prev = self._last_level.get(source, "info")
        lvl = level or classify(clean, prev)
        self._last_level[source] = lvl
        self._pending.put(LogLine(ts, source, lvl, clean))

    def drain(self, limit: int = 500) -> list[LogLine]:
        out: list[LogLine] = []
        while len(out) < limit:
            try:
                out.append(self._pending.get_nowait())
            except queue.Empty:
                break
        return out


def read_tail(path: Path, upto: int, max_lines: int = 300, chunk: int = 64 * 1024) -> list[str]:
    """The last ``max_lines`` lines among the first ``upto`` bytes of the file."""
    data = b""
    pos = upto
    while pos > 0 and data.count(b"\n") <= max_lines:
        step = min(chunk, pos)
        pos -= step
        with open(path, "rb") as f:
            f.seek(pos)
            data = f.read(step) + data
    lines = data.decode("utf-8", errors="replace").splitlines()
    return lines[-max_lines:]


def tail_lines(path: Path, n: int = 12) -> list[str]:
    """Last ``n`` lines of a log file (for error messages). Empty if there is no file."""
    try:
        return read_tail(path, path.stat().st_size, n)
    except OSError:
        return []


class LogTailer(threading.Thread):
    """Follows a log file: first replays its recent history, then every new line as it is written."""

    def __init__(
        self,
        path: Path,
        source: str,
        sink: Callable[[str, str, datetime | None], None],
        history: int = 300,
        poll: float = 0.2,
    ):
        super().__init__(daemon=True, name=f"tail-{source}")
        self.path, self.source, self._sink = path, source, sink
        self._history, self._poll = history, poll
        self._stop_event = threading.Event()

    def stop(self) -> None:
        self._stop_event.set()

    @staticmethod
    def _identity(st) -> tuple[int, int]:
        return (st.st_ino, st.st_dev)

    def run(self) -> None:
        offset: int | None = None
        ident: tuple[int, int] | None = None
        partial = b""
        partial_since = 0.0
        while not self._stop_event.is_set():
            try:
                st = self.path.stat()
            except OSError:  # not created yet
                self._stop_event.wait(self._poll)
                continue

            if offset is None:  # first look: replay the history, then follow from here
                for line in read_tail(self.path, st.st_size, self._history):
                    self._sink(self.source, line, None)
                offset, ident = st.st_size, self._identity(st)
                continue

            # Windows reports inode 0 for every file, so only trust the identity when it is real
            replaced = ident is not None and ident[0] != 0 and ident != self._identity(st)
            if st.st_size < offset or replaced:  # rotated or truncated: start over
                offset, partial = 0, b""
                ident = self._identity(st)

            if st.st_size > offset:
                try:
                    with open(self.path, "rb") as f:
                        f.seek(offset)
                        data = f.read(st.st_size - offset)
                except OSError:
                    self._stop_event.wait(self._poll)
                    continue
                offset += len(data)
                parts = (partial + data).split(b"\n")
                partial = parts.pop()  # an unfinished last line waits for the rest
                partial_since = time.monotonic()
                now = datetime.now()
                for raw in parts:
                    self._sink(self.source, raw.decode("utf-8", errors="replace"), now)
            elif partial and time.monotonic() - partial_since > 1.0:  # a prompt with no newline
                self._sink(self.source, partial.decode("utf-8", errors="replace"), datetime.now())
                partial = b""
            self._stop_event.wait(self._poll)
