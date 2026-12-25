"""The Capri control panel window (tkinter, so it needs nothing beyond Python itself and psutil)."""

from __future__ import annotations

import os
import queue
import subprocess
import sys
import threading
import tkinter as tk
import traceback
import webbrowser
from collections import deque
from datetime import datetime
from tkinter import font as tkfont
from tkinter import messagebox

from capri_panel import config
from capri_panel.health import HealthMonitor, Report
from capri_panel.logs import LogBuffer, LogLine, LogTailer
from capri_panel.metrics import MetricsSampler, Snapshot
from capri_panel.processes import StartError, Supervisor, build_supervisor

# Same palette as Capri's web interface.
BG, PANEL, EDGE = "#07090e", "#0a0e16", "#3a1020"
CYAN, CYAN_DIM, CYAN_SOFT = "#00ffff", "#03d8f3", "#55ead4"
PINK, BLOOD, MINT, YELLOW = "#ff007a", "#c5003c", "#00ff9f", "#fcee0c"
TEXT, MUTED, GRID = "#b8c7d6", "#5f7186", "#16202c"

STATUS_STYLE = {  # supervisor status -> (label, colour)
    "stopped": ("STOPPED", MUTED),
    "starting": ("STARTING...", YELLOW),
    "stopping": ("STOPPING...", YELLOW),
    "running": ("RUNNING", MINT),
    "partial": ("HALF RUNNING", PINK),
}
VERDICT_STYLE = {  # health level -> (headline, colour)
    "stopped": ("Capri is stopped", MUTED),
    "busy": ("Working on it...", YELLOW),
    "ok": ("All systems healthy", MINT),
    "warn": ("Running, needs attention", YELLOW),
    "down": ("Something is down", PINK),
}
LEVEL_COLOUR = {"info": TEXT, "warning": YELLOW, "error": PINK}
SOURCE_COLOUR = {"backend": CYAN_DIM, "frontend": MINT, "panel": PINK}
LEVEL_FILTERS = {"All messages": 0, "Warnings and errors": 1, "Errors only": 2}
LEVEL_RANK = {"info": 0, "warning": 1, "error": 2}
MAX_LOG_LINES = 5000


def pick_font(root: tk.Misc, candidates: list[str], fallback: str) -> str:
    available = set(tkfont.families(root))
    return next((name for name in candidates if name in available), fallback)


def fmt_duration(seconds: float) -> str:
    s = int(seconds)
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m {s % 60:02d}s"
    return f"{s // 3600}h {s % 3600 // 60:02d}m"


def open_folder(path) -> None:
    try:
        if sys.platform == "win32":
            os.startfile(path)  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(path)])
    except OSError:
        pass


class FlatButton(tk.Button):
    """A flat, dark button that lights up on hover."""

    def __init__(self, master, text, command, colour, font, **kw):
        super().__init__(
            master, text=text, command=command, font=font, bg=BG, fg=colour, activebackground=colour,
            activeforeground="#000000", disabledforeground=MUTED, relief="flat", bd=0, cursor="hand2",
            highlightthickness=1, highlightbackground=colour, highlightcolor=colour, padx=18, pady=8, **kw,
        )
        self._colour = colour
        self.bind("<Enter>", lambda e: self["state"] == "normal" and self.config(bg=colour, fg="#000000"))
        self.bind("<Leave>", lambda e: self.config(bg=BG, fg=colour))

    def set_enabled(self, enabled: bool) -> None:
        self.config(
            state="normal" if enabled else "disabled",
            cursor="hand2" if enabled else "arrow",
            highlightbackground=self._colour if enabled else EDGE,
            bg=BG, fg=self._colour,
        )


class PanelApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.ui_font = pick_font(root, ["Rajdhani", "Segoe UI", "Helvetica Neue", "DejaVu Sans"], "TkDefaultFont")
        self.mono = pick_font(root, ["Share Tech Mono", "Consolas", "Menlo", "DejaVu Sans Mono"], "TkFixedFont")

        self.logs = LogBuffer()
        self.supervisor: Supervisor = build_supervisor(on_event=self._on_event)
        self.supervisor.adopt()
        self.sampler = MetricsSampler(self.supervisor)
        self.monitor = HealthMonitor(self.supervisor, self.sampler)
        self.tailers = [
            LogTailer(config.LOG_DIR / f"{name}.log", name, self.logs.add_text) for name in ("backend", "frontend")
        ]

        self._ui_calls: queue.Queue = queue.Queue()  # worker threads hand work to the window through this
        self._op_running = False
        self._shown: deque[LogLine] = deque(maxlen=MAX_LOG_LINES)
        self._visible = 0
        self._check_rows: dict[str, tuple[tk.Label, tk.Label]] = {}

        self._build()
        for thread in (self.sampler, self.monitor, *self.tailers):
            thread.start()
        self._on_event("Panel ready. Press Start Capri.")
        root.protocol("WM_DELETE_WINDOW", self._on_close)
        root.after(100, self._tick_fast)
        root.after(300, self._tick_slow)

    # ---- building the window ---------------------------------------------------------------

    def _label(self, master, text="", size=10, colour=TEXT, bold=False, mono=False, **kw) -> tk.Label:
        face = self.mono if mono else self.ui_font
        return tk.Label(master, text=text, bg=kw.pop("bg", PANEL), fg=colour,
                        font=(face, size, "bold" if bold else "normal"), **kw)

    def _section(self, master, title: str) -> tk.Frame:
        outer = tk.Frame(master, bg=PANEL, highlightthickness=1, highlightbackground=EDGE)
        head = tk.Frame(outer, bg=PANEL)
        head.pack(fill="x", padx=14, pady=(10, 4))
        tk.Frame(head, bg=PINK, width=4, height=14).pack(side="left", padx=(0, 8))
        self._label(head, title.upper(), 10, PINK, bold=True).pack(side="left")
        body = tk.Frame(outer, bg=PANEL)
        body.pack(fill="both", expand=True, padx=14, pady=(2, 12))
        outer.body = body  # type: ignore[attr-defined]
        return outer

    def _build(self) -> None:
        root = self.root
        root.title("Capri Control Panel")
        root.configure(bg=BG)
        root.geometry("1180x820")
        root.minsize(980, 680)
        root.columnconfigure(0, weight=1)
        root.rowconfigure(2, weight=1)

        # header: title, status, the three buttons
        header = tk.Frame(root, bg=BG)
        header.grid(row=0, column=0, sticky="ew", padx=16, pady=(14, 8))
        self._label(header, "CAPRI", 22, CYAN, bold=True, bg=BG).pack(side="left")
        self._label(header, "  control panel", 12, MUTED, bg=BG).pack(side="left", pady=(8, 0))
        buttons = tk.Frame(header, bg=BG)
        buttons.pack(side="right")
        bf = (self.ui_font, 11, "bold")
        self.btn_start = FlatButton(buttons, "START CAPRI", self._start, MINT, bf)
        self.btn_stop = FlatButton(buttons, "STOP CAPRI", self._stop, PINK, bf)
        self.btn_open = FlatButton(buttons, "OPEN CAPRI", self._open, CYAN, bf)
        for b in (self.btn_start, self.btn_stop, self.btn_open):
            b.pack(side="left", padx=(8, 0))
        self.status_label = self._label(header, "STOPPED", 12, MUTED, bold=True, bg=BG)
        self.status_label.pack(side="right", padx=20)

        # two panels side by side
        top = tk.Frame(root, bg=BG)
        top.grid(row=1, column=0, sticky="ew", padx=16)
        top.columnconfigure((0, 1), weight=1, uniform="half")
        self._build_ram(top).grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        self._build_health(top).grid(row=0, column=1, sticky="nsew", padx=(6, 0))

        self._build_logs(root).grid(row=2, column=0, sticky="nsew", padx=16, pady=(12, 16))

    def _build_ram(self, master) -> tk.Frame:
        sec = self._section(master, "Memory usage")
        body = sec.body  # type: ignore[attr-defined]
        cards = tk.Frame(body, bg=PANEL)
        cards.pack(fill="x")
        cards.columnconfigure((0, 1, 2), weight=1, uniform="c")
        self.ram_values = {}
        for col, (key, title, colour) in enumerate(
            [("backend", "Backend", CYAN), ("frontend", "Frontend", MINT), ("total", "Capri total", YELLOW)]
        ):
            card = tk.Frame(cards, bg=BG, highlightthickness=1, highlightbackground=GRID)
            card.grid(row=0, column=col, sticky="ew", padx=(0 if col == 0 else 5, 0 if col == 2 else 5))
            self._label(card, title.upper(), 8, MUTED, bg=BG).pack(anchor="w", padx=10, pady=(6, 0))
            value = self._label(card, "-", 20, colour, bold=True, mono=True, bg=BG)
            value.pack(anchor="w", padx=10, pady=(0, 6))
            self.ram_values[key] = value

        self.chart = tk.Canvas(body, height=150, bg=BG, highlightthickness=1, highlightbackground=GRID)
        self.chart.pack(fill="x", pady=(10, 6))
        self.chart.bind("<Configure>", lambda e: self._draw_chart())

        self.sys_bar = tk.Canvas(body, height=10, bg=GRID, highlightthickness=0)
        self.sys_bar.pack(fill="x", pady=(2, 0))
        self.sys_text = self._label(body, "Computer memory: -", 9, MUTED)
        self.sys_text.pack(anchor="w", pady=(4, 0))
        return sec

    def _build_health(self, master) -> tk.Frame:
        sec = self._section(master, "Server health")
        body = sec.body  # type: ignore[attr-defined]
        verdict = tk.Frame(body, bg=PANEL)
        verdict.pack(fill="x")
        self.verdict_dot = tk.Canvas(verdict, width=18, height=18, bg=PANEL, highlightthickness=0)
        self.verdict_dot.pack(side="left")
        self.verdict_label = self._label(verdict, "Capri is stopped", 15, MUTED, bold=True)
        self.verdict_label.pack(side="left", padx=8)

        table = tk.Frame(body, bg=PANEL)
        table.pack(fill="x", pady=(8, 4))
        for c, head in enumerate(["", "STATUS", "RESPONSE", "UPTIME", "CPU", "PID"]):
            self._label(table, head, 8, MUTED).grid(row=0, column=c, sticky="w", padx=(0, 14))
        self.svc = {}
        for r, name in enumerate(["Backend", "Frontend"], start=1):
            cells = [self._label(table, name, 10, CYAN_SOFT, bold=True)]
            cells += [self._label(table, "-", 10, TEXT, mono=True) for _ in range(5)]
            for c, cell in enumerate(cells):
                cell.grid(row=r, column=c, sticky="w", padx=(0, 14), pady=2)
            self.svc[name.lower()] = cells[1:]

        self.checks = tk.Frame(body, bg=PANEL)
        self.checks.pack(fill="x", pady=(4, 0))
        self.issues = tk.Text(body, height=3, bg=PANEL, fg=TEXT, relief="flat", wrap="word",
                              font=(self.ui_font, 10), highlightthickness=0, state="disabled", cursor="arrow")
        self.issues.tag_config("warn", foreground=YELLOW)
        self.issues.tag_config("down", foreground=PINK)
        self.issues.pack(fill="x", pady=(8, 0))
        return sec

    def _build_logs(self, master) -> tk.Frame:
        sec = self._section(master, "Logs")
        body = sec.body  # type: ignore[attr-defined]
        bar = tk.Frame(body, bg=PANEL)
        bar.pack(fill="x", pady=(0, 6))

        def menu(var, values, width):
            m = tk.OptionMenu(bar, var, *values, command=lambda _: self._rerender())
            m.config(bg=BG, fg=CYAN, activebackground=CYAN, activeforeground="#000", relief="flat", bd=0,
                     highlightthickness=1, highlightbackground=EDGE, width=width, font=(self.ui_font, 10))
            m["menu"].config(bg=BG, fg=CYAN, font=(self.ui_font, 10))
            m.pack(side="left", padx=(0, 6))

        self.source_var = tk.StringVar(value="All sources")
        self.level_var = tk.StringVar(value="All messages")
        menu(self.source_var, ["All sources", "backend", "frontend", "panel"], 11)
        menu(self.level_var, list(LEVEL_FILTERS), 18)

        self.search_var = tk.StringVar()
        search = tk.Entry(bar, textvariable=self.search_var, bg=BG, fg=CYAN_SOFT, insertbackground=CYAN,
                          relief="flat", highlightthickness=1, highlightbackground=EDGE, highlightcolor=CYAN,
                          font=(self.mono, 10), width=22)
        search.pack(side="left", padx=(0, 6), ipady=4)
        self.search_var.trace_add("write", lambda *_: self._rerender())
        self._label(bar, "search", 9, MUTED).pack(side="left")

        self.autoscroll = tk.BooleanVar(value=True)
        for text, cmd in [("Open log folder", lambda: open_folder(config.LOG_DIR)),
                          ("Copy", self._copy_logs), ("Clear", self._clear_logs)]:
            tk.Button(bar, text=text, command=cmd, bg=BG, fg=CYAN_DIM, activebackground=CYAN, relief="flat",
                      bd=0, highlightthickness=1, highlightbackground=EDGE, cursor="hand2",
                      font=(self.ui_font, 10), padx=10, pady=3).pack(side="right", padx=(6, 0))
        tk.Checkbutton(bar, text="Follow", variable=self.autoscroll, bg=PANEL, fg=TEXT, selectcolor=BG,
                       activebackground=PANEL, activeforeground=CYAN, font=(self.ui_font, 10),
                       highlightthickness=0).pack(side="right", padx=(6, 0))

        frame = tk.Frame(body, bg=BG, highlightthickness=1, highlightbackground=GRID)
        frame.pack(fill="both", expand=True)
        scroll = tk.Scrollbar(frame, bg=BG, troughcolor=BG, relief="flat", bd=0)
        scroll.pack(side="right", fill="y")
        self.text = tk.Text(frame, bg=BG, fg=TEXT, font=(self.mono, 10), relief="flat", wrap="none", bd=0,
                            state="disabled", yscrollcommand=scroll.set, padx=8, pady=6, cursor="arrow",
                            highlightthickness=0, spacing1=1)
        hscroll = tk.Scrollbar(frame, orient="horizontal", command=self.text.xview, bg=BG, troughcolor=BG)
        hscroll.pack(side="bottom", fill="x")
        self.text.config(xscrollcommand=hscroll.set)
        scroll.config(command=self.text.yview)
        self.text.pack(side="left", fill="both", expand=True)
        self.text.tag_config("ts", foreground=MUTED)
        for src, colour in SOURCE_COLOUR.items():
            self.text.tag_config(f"src_{src}", foreground=colour)
        for lvl, colour in LEVEL_COLOUR.items():
            self.text.tag_config(f"lvl_{lvl}", foreground=colour)
        return sec

    # ---- start / stop / open ------------------------------------------------------------------

    def _on_event(self, message: str) -> None:
        for line in message.splitlines():
            self.logs.add_text("panel", line, datetime.now())

    def _post(self, fn) -> None:
        self._ui_calls.put(fn)

    def _run_op(self, work) -> None:
        if self._op_running:
            return
        self._op_running = True
        self._refresh_buttons()

        def runner():
            try:
                work()
            except StartError as exc:
                message = str(exc)  # `exc` is gone once this block ends, so keep the text itself
                for line in message.splitlines():
                    self.logs.add_text("panel", line, datetime.now(), level="error")
                self._post(lambda: messagebox.showerror("Capri could not start", message, parent=self.root))
            except Exception:  # never let a worker die silently
                for line in traceback.format_exc().splitlines():
                    self.logs.add_text("panel", line, datetime.now(), level="error")
            finally:
                self._op_running = False

        threading.Thread(target=runner, daemon=True, name="panel-op").start()

    def _start(self) -> None:
        self._run_op(self.supervisor.start)

    def _stop(self) -> None:
        self._run_op(self.supervisor.stop)

    def _open(self) -> None:
        if not webbrowser.open(config.FRONTEND_URL):
            self._on_event(f"Could not open a browser. Open {config.FRONTEND_URL} yourself.")

    def _refresh_buttons(self) -> None:
        status = self.supervisor.status()
        idle = not self._op_running and status in ("stopped", "partial", "running")
        self.btn_start.set_enabled(idle and status != "running")
        self.btn_stop.set_enabled(idle and status != "stopped")
        self.btn_open.set_enabled(self.supervisor.frontend.is_running() and not self._op_running)
        label, colour = STATUS_STYLE[status]
        self.status_label.config(text=label, fg=colour)

    def _on_close(self) -> None:
        if self.supervisor.status() in ("running", "partial") and not self._op_running:
            answer = messagebox.askyesnocancel(
                "Close the panel",
                "Capri is still running.\n\nYes: stop Capri and close\nNo: leave Capri running and close",
                parent=self.root,
            )
            if answer is None:
                return
            if answer:
                self.btn_stop.set_enabled(False)
                self.status_label.config(text="STOPPING...", fg=YELLOW)
                self.root.update_idletasks()
                self.supervisor.stop()
        elif self._op_running:
            if not messagebox.askokcancel("Please wait", "Capri is still starting or stopping. Close anyway?",
                                          parent=self.root):
                return
        self._shutdown()

    def _shutdown(self) -> None:
        for thread in (self.sampler, self.monitor, *self.tailers):
            thread.stop()
        self.root.destroy()

    # ---- periodic updates ---------------------------------------------------------------------

    def _tick_fast(self) -> None:
        try:
            while True:
                self._ui_calls.get_nowait()()
        except queue.Empty:
            pass
        self._append_lines(self.logs.drain())
        self.root.after(250, self._tick_fast)

    def _tick_slow(self) -> None:
        try:
            self._refresh_buttons()
            snap = self.sampler.latest
            if snap:
                self._update_memory(snap)
            self._update_health(self.monitor.latest, snap)
        except Exception:
            traceback.print_exc()
        self.root.after(1000, self._tick_slow)

    # ---- memory section -----------------------------------------------------------------------

    def _update_memory(self, snap: Snapshot) -> None:
        b, f = snap.backend.rss_mb, snap.frontend.rss_mb
        for key, val in (("backend", b), ("frontend", f), ("total", b + f)):
            self.ram_values[key].config(text=f"{val:,.0f} MB" if val else "off")
        s = snap.system
        self.sys_text.config(
            text=f"Computer memory: {s.ram_used_gb:.1f} of {s.ram_total_gb:.1f} GB in use ({s.ram_percent:.0f}%)"
            f"   |   CPU {s.cpu_percent:.0f}%"
        )
        self.sys_bar.update_idletasks()
        w = max(self.sys_bar.winfo_width(), 1)
        colour = PINK if s.ram_percent >= 90 else YELLOW if s.ram_percent >= 75 else CYAN_DIM
        self.sys_bar.delete("all")
        self.sys_bar.create_rectangle(0, 0, w * s.ram_percent / 100, 10, fill=colour, width=0)
        self._draw_chart()

    def _draw_chart(self) -> None:
        c = self.chart
        c.delete("all")
        w, h = c.winfo_width(), c.winfo_height()
        if w < 60 or h < 40:
            return
        samples = list(self.sampler.history)
        left, right, top, bottom = 46, 10, 10, 18
        series = [("total", YELLOW, [s.backend_mb + s.frontend_mb for s in samples]),
                  ("backend", CYAN, [s.backend_mb for s in samples]),
                  ("frontend", MINT, [s.frontend_mb for s in samples])]
        peak = max([v for _, _, vals in series for v in vals] + [100.0])
        step = next(s for s in (50, 100, 200, 250, 500, 1000, 2000, 5000) if peak / s <= 4)
        ymax = ((peak // step) + 1) * step
        pw, ph = w - left - right, h - top - bottom
        for i in range(0, int(ymax // step) + 1):
            y = top + ph - ph * (i * step) / ymax
            c.create_line(left, y, w - right, y, fill=GRID)
            c.create_text(left - 6, y, text=f"{i * step:,}", fill=MUTED, anchor="e", font=(self.mono, 8))
        c.create_text(left, h - 6, text="2 min ago", fill=MUTED, anchor="w", font=(self.mono, 8))
        c.create_text(w - right, h - 6, text="now", fill=MUTED, anchor="e", font=(self.mono, 8))
        n = self.sampler.history.maxlen or 120
        for name, colour, values in series:
            if len(values) < 2 or not any(values):
                continue
            points = []
            for i, v in enumerate(values):
                x = left + pw * (n - len(values) + i) / (n - 1)
                points += [x, top + ph - ph * v / ymax]
            c.create_line(*points, fill=colour, width=2 if name == "total" else 1, smooth=False)

    # ---- health section -----------------------------------------------------------------------

    def _set_check(self, key: str, title: str, ok: bool | None, detail: str) -> None:
        row = self._check_rows.get(key)
        if row is None:
            frame = tk.Frame(self.checks, bg=PANEL)
            frame.pack(fill="x")
            dot = self._label(frame, "●", 10, MUTED)
            dot.pack(side="left")
            self._label(frame, title, 10, TEXT, width=16, anchor="w").pack(side="left", padx=(6, 0))
            value = self._label(frame, "", 10, MUTED, mono=True)
            value.pack(side="left")
            row = self._check_rows[key] = (dot, value)
        colour = MUTED if ok is None else MINT if ok else PINK
        row[0].config(fg=colour)
        row[1].config(text=detail)

    def _update_health(self, report: Report, snap: Snapshot | None) -> None:
        headline, colour = VERDICT_STYLE.get(report.level, VERDICT_STYLE["stopped"])
        self.verdict_label.config(text=headline, fg=colour)
        self.verdict_dot.delete("all")
        self.verdict_dot.create_oval(3, 3, 15, 15, fill=colour, outline="")

        probes = {"backend": report.backend_probe, "frontend": report.frontend_probe}
        for name, cells in self.svc.items():
            stats = getattr(snap, name) if snap else None
            probe = probes[name]
            if not stats or not stats.running:
                text = ["not running", "-", "-", "-", "-"]
                cells[0].config(fg=MUTED)
            else:
                ok = probe is not None and probe.ok
                answering = "answering" if ok else ("checking..." if probe is None else "NOT ANSWERING")
                text = [answering, f"{probe.latency_ms:.0f} ms" if ok and probe.latency_ms is not None else "-",
                        fmt_duration(stats.uptime_s), f"{stats.cpu_percent:.0f}%", str(stats.pid)]
                cells[0].config(fg=MINT if ok else PINK if probe is not None else YELLOW)
            for cell, value in zip(cells, text):
                cell.config(text=value)

        d = report.details
        if d is None:
            for key in list(self._check_rows):
                self._set_check(key, key, None, "-")
        else:
            self._set_check("database", "Database", d.get("database"), "connected" if d.get("database") else "unreachable")
            self._set_check("telegram", "Telegram", d.get("telegram"), "configured" if d.get("telegram") else "not set up")
            self._set_check("gemini", "Gemini AI key", d.get("gemini"), "present" if d.get("gemini") else "missing")
            for name, info in (d.get("loops") or {}).items():
                healthy = info.get("healthy", True)
                ago = info.get("seconds_since_last_pass")
                detail = "running" if healthy else "stalled"
                self._set_check(f"loop_{name}", f"{name.capitalize()} loop", healthy,
                                f"{detail} (last pass {ago:.0f}s ago)" if isinstance(ago, (int, float)) else detail)

        self.issues.config(state="normal")
        self.issues.delete("1.0", "end")
        for issue in report.issues:
            self.issues.insert("end", f"{'!' if issue.level == 'down' else '•'} {issue.text}\n", issue.level)
        if not report.issues and report.level == "ok":
            self.issues.insert("end", "Nothing to report.")
        self.issues.config(state="disabled")

    # ---- logs section -------------------------------------------------------------------------

    def _wanted(self, line: LogLine) -> bool:
        source = self.source_var.get()
        if source != "All sources" and line.source != source:
            return False
        if LEVEL_RANK[line.level] < LEVEL_FILTERS[self.level_var.get()]:
            return False
        needle = self.search_var.get().strip().lower()
        return not needle or needle in line.text.lower()

    def _insert(self, line: LogLine) -> None:
        stamp = line.ts.strftime("%H:%M:%S") if line.ts else "        "
        self.text.insert("end", stamp + "  ", "ts")
        self.text.insert("end", f"{line.source:<9}", f"src_{line.source}")
        self.text.insert("end", line.text + "\n", f"lvl_{line.level}")
        self._visible += 1

    def _append_lines(self, lines: list[LogLine]) -> None:
        if not lines:
            return
        self._shown.extend(lines)
        wanted = [ln for ln in lines if self._wanted(ln)]
        if not wanted:
            return
        self.text.config(state="normal")
        for ln in wanted:
            self._insert(ln)
        extra = self._visible - MAX_LOG_LINES
        if extra > 0:
            self.text.delete("1.0", f"{extra + 1}.0")
            self._visible -= extra
        self.text.config(state="disabled")
        if self.autoscroll.get():
            self.text.see("end")

    def _rerender(self) -> None:
        self.text.config(state="normal")
        self.text.delete("1.0", "end")
        self._visible = 0
        for ln in self._shown:
            if self._wanted(ln):
                self._insert(ln)
        self.text.config(state="disabled")
        if self.autoscroll.get():
            self.text.see("end")

    def _clear_logs(self) -> None:
        self._shown.clear()
        self._rerender()

    def _copy_logs(self) -> None:
        self.root.clipboard_clear()
        self.root.clipboard_append(self.text.get("1.0", "end-1c"))


def main() -> None:
    config.LOG_DIR.mkdir(parents=True, exist_ok=True)
    root = tk.Tk()

    def report_error(exc, val, tb):  # pythonw has no console, so keep a record of UI errors
        text = "".join(traceback.format_exception(exc, val, tb))
        with open(config.LOG_DIR / "panel-errors.log", "a", encoding="utf-8") as fh:
            fh.write(f"{datetime.now():%Y-%m-%d %H:%M:%S}\n{text}\n")

    root.report_callback_exception = report_error
    PanelApp(root)
    root.mainloop()
