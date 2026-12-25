import threading
import time
from datetime import datetime

from capri_panel.logs import LogBuffer, LogTailer, classify, read_tail, strip_ansi, tail_lines


def test_strip_ansi_removes_colour_codes():
    assert strip_ansi("\x1b[32mINFO\x1b[0m:     started") == "INFO:     started"
    assert strip_ansi("\x1b[1m\x1b[36m[vite]\x1b[39m\x1b[22m ready") == "[vite] ready"
    assert strip_ansi("plain") == "plain"


def test_classify_levels():
    assert classify("12:00:01 ERROR   capri.notifier: Telegram failed") == "error"
    assert classify("CRITICAL something") == "error"
    assert classify("sqlalchemy.exc.OperationalError: no such table") == "error"
    assert classify("Traceback (most recent call last):") == "error"
    assert classify("[vite] http proxy error: /api/chat") == "error"
    assert classify("Error: listen EADDRINUSE: address already in use") == "error"
    assert classify("12:00:01 WARNING capri.weather: not sent") == "warning"
    assert classify("[warn] something") == "warning"
    assert classify("INFO:     Application startup complete.") == "info"
    # ordinary words must not trigger it
    assert classify("Telegram notification sent (1 message(s), 65 chars)") == "info"
    assert classify("last_error cleared; errors: none") == "info"


def test_stack_trace_lines_inherit_the_level_of_the_line_above():
    lines = ["ERROR boom", "Traceback (most recent call last):", '  File "x.py", line 1, in f', "    raise X", "ValueError: bad"]
    prev, out = "info", []
    for line in lines:
        prev = classify(line, prev)
        out.append(prev)
    assert out == ["error"] * 5
    assert classify("    indented but harmless", "info") == "info"  # no error above: stays info
    assert classify("next normal line", "error") == "info"  # an unindented line ends the trace


def test_log_buffer_cleans_lines_and_skips_blank_ones():
    buf = LogBuffer()
    buf.add_text("backend", "line 1")
    buf.add_text("backend", "   ")
    buf.add_text("backend", "\x1b[31mERROR colourful\x1b[0m")
    assert [(x.text, x.level) for x in buf.drain()] == [("line 1", "info"), ("ERROR colourful", "error")]


def test_log_buffer_drain_hands_each_new_line_over_once():
    buf = LogBuffer()
    buf.add_text("panel", "a")
    buf.add_text("panel", "b")
    assert [x.text for x in buf.drain()] == ["a", "b"]
    assert buf.drain() == []


def test_read_tail_returns_the_last_lines_even_of_a_big_file(tmp_path):
    p = tmp_path / "big.log"
    p.write_text("".join(f"line {i}\n" for i in range(50_000)))
    assert read_tail(p, p.stat().st_size, 3) == ["line 49997", "line 49998", "line 49999"]
    assert tail_lines(p, 2) == ["line 49998", "line 49999"]
    assert tail_lines(tmp_path / "missing.log") == []


def wait_for(cond, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


class Collector:
    def __init__(self):
        self.lines = []
        self.lock = threading.Lock()

    def __call__(self, source, text, ts):
        with self.lock:
            # Windows ends lines with \r\n; LogBuffer.add_text strips the \r the same way
            self.lines.append((source, text.rstrip("\r\n"), ts))

    def texts(self):
        with self.lock:
            return [t for _, t, _ in self.lines]


def start_tailer(path, **kw):
    sink = Collector()
    t = LogTailer(path, "backend", sink, poll=0.02, **kw)
    t.start()
    return t, sink


def test_tailer_replays_history_then_follows_new_lines(tmp_path):
    p = tmp_path / "a.log"
    p.write_text("old 1\nold 2\n")
    t, sink = start_tailer(p)
    assert wait_for(lambda: sink.texts() == ["old 1", "old 2"])
    assert all(ts is None for _, _, ts in sink.lines)  # history has no real timestamp
    with open(p, "a") as f:
        f.write("new 1\nnew 2\n")
    assert wait_for(lambda: sink.texts()[-2:] == ["new 1", "new 2"])
    assert isinstance(sink.lines[-1][2], datetime)
    t.stop()


def test_tailer_limits_history_and_waits_for_a_file_that_does_not_exist_yet(tmp_path):
    p = tmp_path / "later.log"
    t, sink = start_tailer(p, history=2)
    time.sleep(0.1)
    assert sink.texts() == []
    p.write_text("1\n2\n3\n4\n")
    assert wait_for(lambda: sink.texts() == ["3", "4"])
    t.stop()


def test_tailer_never_emits_half_a_line(tmp_path):
    p = tmp_path / "b.log"
    p.write_text("")
    t, sink = start_tailer(p)
    time.sleep(0.1)
    with open(p, "a") as f:
        f.write("hel")
        f.flush()
    time.sleep(0.15)
    assert sink.texts() == []  # incomplete: held back
    with open(p, "a") as f:
        f.write("lo\nnext\n")
    assert wait_for(lambda: sink.texts() == ["hello", "next"])
    t.stop()


def test_tailer_flushes_a_line_that_never_gets_a_newline(tmp_path):
    p = tmp_path / "c.log"
    p.write_text("")
    t, sink = start_tailer(p)
    time.sleep(0.1)
    with open(p, "a") as f:
        f.write("prompt> ")
    assert wait_for(lambda: sink.texts() == ["prompt> "], timeout=3)
    t.stop()


def test_tailer_follows_a_truncated_or_replaced_file(tmp_path):
    p = tmp_path / "d.log"
    p.write_text("one\ntwo\nthree\n")
    t, sink = start_tailer(p)
    assert wait_for(lambda: len(sink.texts()) == 3)
    p.write_text("fresh\n")  # truncated and rewritten, shorter than before
    assert wait_for(lambda: sink.texts()[-1] == "fresh")
    p.rename(tmp_path / "d.log.1")  # rotated: a new file appears under the same name
    p.write_text("after rotation 1\nafter rotation 2\nafter rotation 3\n")
    assert wait_for(lambda: sink.texts()[-1] == "after rotation 3")
    t.stop()


def test_tailer_survives_bytes_that_are_not_utf8(tmp_path):
    p = tmp_path / "e.log"
    p.write_bytes(b"")
    t, sink = start_tailer(p)
    time.sleep(0.1)
    with open(p, "ab") as f:
        f.write(b"caf\xe9 ok\n")
    assert wait_for(lambda: len(sink.texts()) == 1 and "ok" in sink.texts()[0])
    t.stop()
