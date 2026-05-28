#!/usr/bin/env python3
"""
Claude Code session status widget.

A small, always-on-top panel for macOS that shows one color-coded row per
open Claude Code session, fed by cc_status_hook.py via a shared status file.

  RED  (pulsing)  NEEDS APPROVAL   -> blocked on a permission prompt, act now
  GREEN           DONE — your turn -> finished a task, waiting for next prompt
  AMBER           idle             -> sat waiting for input
  BLUE            working…         -> actively running, leave it alone

Rows needing you sort to the top, and the red rows pulse so they catch your
eye without any sound. The panel stays put until the session changes state.

Run it:
    python3 cc_status_widget.py
    python3 cc_status_widget.py --demo     # live demo, no hooks needed

Drag the header to move it; it remembers where you left it. Click ✕ to quit.
"""

import os
import sys
import json
import time
import pathlib
import tkinter as tk
import tkinter.font as tkfont

STATE = pathlib.Path(os.path.expanduser("~/.claude/session-status.json"))
POS = pathlib.Path(os.path.expanduser("~/.claude/cc_status_widget_pos.json"))
CONFIG = pathlib.Path(os.path.expanduser("~/.claude/cc_status_config.json"))

WIDTH = 320
HEADER_H = 34
PAD = 6
MARGIN = 24                # gap from screen edge when first placed
POLL_MS = 1000             # how often we re-read the status file
PULSE_MS = 450             # red-row pulse interval
STALE_SECONDS = 2 * 60 * 60  # hide sessions with no update for 2h

BG = "#1b1b21"
HEADER_BG = "#26262e"
TEXT = "#ededf0"
MUTED = "#8a8a96"
ROW_BG = "#23232b"
BAR_TRACK = "#33333d"

# context-fullness bar: blue under 60%, amber 60–85%, red above
BAR_OK = "#4d9fff"
BAR_WARN = "#ffc24d"
BAR_FULL = "#ff4d4d"

COLORS = {
    "waiting_approval": "#ff4d4d",
    "done": "#3ddc84",
    "idle": "#ffc24d",
    "working": "#4d9fff",
}
PULSE_DIM = {
    "waiting_approval": "#7a1f1f",
}
LABELS = {
    "waiting_approval": "NEEDS APPROVAL",
    "done": "DONE — your turn",
    "idle": "idle",
    "working": "working…",
}
ORDER = {"waiting_approval": 0, "done": 1, "idle": 2, "working": 3}


def fmt_elapsed(seconds):
    s = int(max(0, seconds))
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m"
    return f"{s // 3600}h{(s % 3600) // 60}m"


def fmt_tokens(n):
    n = int(n)
    if n < 1000:
        return str(n)
    if n < 1_000_000:
        return f"{n / 1000:.1f}k" if n < 10_000 else f"{n / 1000:.0f}k"
    return f"{n / 1_000_000:.1f}M"


def bar_color(pct):
    if pct >= 0.85:
        return BAR_FULL
    if pct >= 0.60:
        return BAR_WARN
    return BAR_OK


def limit_for_model(model):
    """Window guessed from the model name. Opus 4.8 is offered only as a
    1M-context model; Sonnet/Haiku assume 200k. Returns None if there's no
    model to go on, so the caller can fall back to the stored value."""
    m = (model or "").lower()
    if not m:
        return None
    if "[1m]" in m or "opus-4-8" in m:
        return 1_000_000
    return 200_000


class Widget:
    def __init__(self, demo=False):
        self.demo = demo
        self.rows = {}          # sid -> dict of widgets
        self.pulse_on = True

        self.root = tk.Tk()
        self.root.title("Claude Code Sessions")
        self.root.configure(bg=BG)
        self.root.overrideredirect(True)          # borderless
        self.root.attributes("-topmost", True)    # always on top
        try:
            self.root.attributes("-alpha", 0.96)
        except tk.TclError:
            pass

        self.font_name = tkfont.Font(family="Helvetica Neue", size=12, weight="bold")
        self.font_status = tkfont.Font(family="Helvetica Neue", size=11)
        self.font_small = tkfont.Font(family="Helvetica Neue", size=10)
        self.font_header = tkfont.Font(family="Helvetica Neue", size=11, weight="bold")

        # ---- header (drag handle + quit) ----
        self.header = tk.Frame(self.root, bg=HEADER_BG, height=HEADER_H)
        self.header.pack(fill="x")
        self.header.pack_propagate(False)

        self.title_lbl = tk.Label(
            self.header, text="Claude Code", bg=HEADER_BG, fg=TEXT,
            font=self.font_header, anchor="w", padx=10,
        )
        self.title_lbl.pack(side="left", fill="y")

        self.quit_btn = tk.Label(
            self.header, text="✕", bg=HEADER_BG, fg=MUTED,
            font=self.font_header, padx=10, cursor="hand2",
        )
        self.quit_btn.pack(side="right", fill="y")
        self.quit_btn.bind("<Button-1>", lambda e: self.root.destroy())

        for w in (self.header, self.title_lbl):
            w.bind("<Button-1>", self._start_drag)
            w.bind("<B1-Motion>", self._on_drag)

        # ---- body (rows) ----
        self.body = tk.Frame(self.root, bg=BG)
        self.body.pack(fill="both", expand=True)

        self.empty_lbl = tk.Label(
            self.body, text="No active Claude sessions", bg=BG, fg=MUTED,
            font=self.font_status, pady=18,
        )

        self._place_window(0)
        self._tick()
        self._pulse()

    # ---------- window placement / drag ----------
    def _place_window(self, n_rows):
        # Rows size themselves to their content (no fixed ROW_H), so measure the
        # real required height after layout instead of guessing pixels — that
        # way the bars can't clip no matter how the fonts render.
        self.root.update_idletasks()
        h = self.root.winfo_reqheight() + PAD
        if h < HEADER_H + 56:
            h = HEADER_H + 56
        x, y = self._load_pos()
        if x is None:
            sw = self.root.winfo_screenwidth()
            x = sw - WIDTH - MARGIN
            y = MARGIN
        self.root.geometry(f"{WIDTH}x{h}+{x}+{y}")

    def _start_drag(self, e):
        self._dx = e.x
        self._dy = e.y

    def _on_drag(self, e):
        x = self.root.winfo_x() + (e.x - self._dx)
        y = self.root.winfo_y() + (e.y - self._dy)
        self.root.geometry(f"+{x}+{y}")
        self._save_pos(x, y)

    def _load_pos(self):
        try:
            d = json.loads(POS.read_text())
            return int(d["x"]), int(d["y"])
        except Exception:
            return None, None

    def _save_pos(self, x, y):
        try:
            POS.write_text(json.dumps({"x": x, "y": y}))
        except Exception:
            pass

    # ---------- data ----------
    def _cfg_limit(self):
        """User-set context window from CC_CONTEXT_LIMIT or
        ~/.claude/cc_status_config.json. Read live so editing it takes effect
        without restarting the widget. None means 'use whatever the hook
        recorded'."""
        try:
            env = os.environ.get("CC_CONTEXT_LIMIT")
            if env:
                return int(env)
        except Exception:
            pass
        try:
            v = json.loads(CONFIG.read_text()).get("context_limit")
            if v:
                return int(v)
        except Exception:
            pass
        return None

    def _read_state(self):
        if self.demo:
            return self._demo_state()
        try:
            data = json.loads(STATE.read_text() or "{}")
            if not isinstance(data, dict):
                return {}
            return data
        except Exception:
            return {}

    def _demo_state(self):
        # A scripted demo so you can watch transitions + pulsing with no hooks.
        t = int(time.time())
        phase = (t // 4) % 4
        api_status = ["working", "waiting_approval", "waiting_approval", "done"][phase]
        return {
            "a": {"project": "api-server", "status": api_status, "updated": time.time() - 3,
                  "tokens": 178_000, "context_limit": 200_000},
            "b": {"project": "web-frontend", "status": "done", "updated": time.time() - 40,
                  "tokens": 132_000, "context_limit": 200_000},
            "c": {"project": "data-pipeline", "status": "working", "updated": time.time() - 8,
                  "tokens": 46_000, "context_limit": 200_000},
            "d": {"project": "infra-scripts", "status": "idle", "updated": time.time() - 130,
                  "tokens": 9_500, "context_limit": 200_000},
        }

    # ---------- rendering ----------
    def _make_row(self, sid):
        # No fixed height / pack_propagate(False): let the row grow to fit its
        # name + status + bar so nothing ever clips.
        f = tk.Frame(self.body, bg=ROW_BG)
        f.pack(fill="x", padx=PAD, pady=(PAD, 0))

        dot = tk.Canvas(f, width=16, height=16, bg=ROW_BG, highlightthickness=0)
        oval = dot.create_oval(3, 3, 14, 14, fill="#555", outline="")
        dot.pack(side="left", padx=(10, 8))

        text_col = tk.Frame(f, bg=ROW_BG)
        text_col.pack(side="left", fill="both", expand=True)

        name = tk.Label(text_col, text="", bg=ROW_BG, fg=TEXT,
                        font=self.font_name, anchor="w")
        name.pack(fill="x", pady=(8, 0))
        status = tk.Label(text_col, text="", bg=ROW_BG, fg=MUTED,
                          font=self.font_status, anchor="w")
        status.pack(fill="x")

        # context-fullness bar + "27k / 200k" readout
        bar_wrap = tk.Frame(text_col, bg=ROW_BG)
        bar_wrap.pack(fill="x", pady=(6, 8))
        tok_lbl = tk.Label(bar_wrap, text="", bg=ROW_BG, fg=MUTED,
                           font=self.font_small, anchor="e")
        tok_lbl.pack(side="right", padx=(8, 2))
        bar = tk.Canvas(bar_wrap, height=6, bg=ROW_BG, highlightthickness=0)
        bar.pack(side="left", fill="x", expand=True)
        bar_track = bar.create_rectangle(0, 0, 0, 6, fill=BAR_TRACK, outline="")
        bar_fill = bar.create_rectangle(0, 0, 0, 6, fill=BAR_OK, outline="")
        bar.bind("<Configure>", lambda e, s=sid: self._draw_bar(s))

        elapsed = tk.Label(f, text="", bg=ROW_BG, fg=MUTED,
                           font=self.font_small, anchor="e")
        elapsed.pack(side="right", padx=10)

        widgets = {"frame": f, "dot": dot, "oval": oval,
                   "name": name, "status": status, "elapsed": elapsed,
                   "bar": bar, "bar_track": bar_track, "bar_fill": bar_fill,
                   "tok_lbl": tok_lbl, "pct": 0.0, "bar_color": BAR_OK}
        self.rows[sid] = widgets
        return widgets

    def _draw_bar(self, sid):
        w = self.rows.get(sid)
        if not w:
            return
        c = w["bar"]
        width = max(1, c.winfo_width())
        pct = max(0.0, min(1.0, w.get("pct", 0.0)))
        c.coords(w["bar_track"], 0, 0, width, 6)
        c.coords(w["bar_fill"], 0, 0, int(width * pct), 6)
        c.itemconfig(w["bar_fill"], fill=w.get("bar_color", BAR_OK))

    def _refresh(self):
        state = self._read_state()
        now = time.time()
        cfg_limit = self._cfg_limit()

        # filter out stale entries
        items = [
            (sid, rec) for sid, rec in state.items()
            if isinstance(rec, dict) and (now - rec.get("updated", 0)) < STALE_SECONDS
        ]
        # urgent first
        items.sort(key=lambda kv: (ORDER.get(kv[1].get("status"), 9),
                                   -kv[1].get("updated", 0)))

        live = {sid for sid, _ in items}
        for sid in list(self.rows):
            if sid not in live:
                self.rows[sid]["frame"].destroy()
                del self.rows[sid]

        if not items:
            self.empty_lbl.pack()
        else:
            self.empty_lbl.pack_forget()

        for sid, rec in items:
            w = self.rows.get(sid) or self._make_row(sid)
            w["frame"].pack_forget()
            w["frame"].pack(fill="x", padx=PAD, pady=(PAD, 0))  # re-order

            st = rec.get("status", "working")
            color = COLORS.get(st, "#888")
            w["dot"].itemconfig(w["oval"], fill=color)
            w["name"].config(text=rec.get("project", "session"))
            w["status"].config(text=LABELS.get(st, st),
                               fg=color if st == "waiting_approval" else MUTED)
            w["elapsed"].config(text=fmt_elapsed(now - rec.get("updated", now)))

            tokens = rec.get("tokens")
            if tokens:
                # Resolve the window live, so even a stale/idle session's bar is
                # right without waiting for its next hook event:
                #   1. explicit config override
                #   2. guess from the model name (recomputed every refresh)
                #   3. whatever the hook last recorded
                limit = (cfg_limit
                         or limit_for_model(rec.get("model"))
                         or rec.get("context_limit") or 200_000)
                if tokens > limit:
                    limit = 1_000_000
                w["pct"] = tokens / limit
                w["bar_color"] = bar_color(w["pct"])
                w["tok_lbl"].config(
                    text=f"{fmt_tokens(tokens)} / {fmt_tokens(limit)}")
            else:
                w["pct"] = 0.0
                w["tok_lbl"].config(text="")
            self._draw_bar(sid)

        n_waiting = sum(1 for _, r in items if r.get("status") == "waiting_approval")
        title = "Claude Code"
        if n_waiting:
            title += f"   ● {n_waiting} waiting"
        self.title_lbl.config(text=title,
                              fg=COLORS["waiting_approval"] if n_waiting else TEXT)

        self._place_window(len(items))

    def _tick(self):
        try:
            self._refresh()
        except Exception:
            pass
        self.root.after(POLL_MS, self._tick)

    def _pulse(self):
        self.pulse_on = not self.pulse_on
        for sid, w in self.rows.items():
            try:
                fill = w["dot"].itemcget(w["oval"], "fill")
                if fill.lower() in (COLORS["waiting_approval"].lower(),
                                    PULSE_DIM["waiting_approval"].lower()):
                    w["dot"].itemconfig(
                        w["oval"],
                        fill=COLORS["waiting_approval"] if self.pulse_on
                        else PULSE_DIM["waiting_approval"],
                    )
            except Exception:
                pass
        self.root.after(PULSE_MS, self._pulse)

    def run(self):
        self.root.mainloop()


if __name__ == "__main__":
    Widget(demo="--demo" in sys.argv).run()
