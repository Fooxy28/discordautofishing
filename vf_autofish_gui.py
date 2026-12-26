#!/usr/bin/env python3
"""vf_autofish_gui.py - GUI (Tkinter) untuk vf_autofish_v2.py (Virtual Fisher auto-fishing).

Dijalankan langsung:
    python vf_autofish_gui.py

Atau sebagai hasil build PyInstaller (VFAutoFish.exe):
    VFAutoFish.exe               -> membuka jendela GUI
    VFAutoFish.exe --selftest    -> cek bundling (discord, aiohttp, curl_cffi, identity API)
    VFAutoFish.exe --smoke-test  -> buka-tutup jendela lalu exit 0

Semua logika bot ada di vf_autofish_v2.py; file ini hanya UI + thread runner.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import queue
import sys
import threading
import time
import traceback
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Any

import vf_autofish_v2 as vf

APP_NAME = "VF AutoFish"
APP_VERSION = vf.VERSION

# ---------------------------------------------------------------------------
# Path & konstanta
# ---------------------------------------------------------------------------


def _base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


BASE_DIR = _base_dir()
SETTINGS_PATH = Path(os.getenv("APPDATA") or str(Path.home())) / "vf_autofish_gui" / "settings.json"


def resource_path(name: str) -> Path:
    base = getattr(sys, "_MEIPASS", None)
    if base:
        candidate = Path(base) / name
        if candidate.exists():
            return candidate
    return BASE_DIR / name


EXIT_MESSAGES: dict[int, str] = {
    0: "Selesai normal",
    1: "Error runtime (lihat log)",
    2: "Konfigurasi tidak valid",
    3: "Akun terdeteksi banned/blacklisted/blocked - bot berhenti",
    4: "Autentikasi gagal (token/identity) - ambil token baru dari PTB",
    130: "Dihentikan oleh pengguna",
}

DEFAULTS: dict[str, Any] = {
    "token": "",
    "channel_id": "",
    "guild_id": "",
    "ocr_api_key": "",
    "interval": "3.6",
    "verify_option": "answer",
    "client_profile": vf.DEFAULT_CLIENT_PROFILE,
    "max_casts": "0",
    "max_per_hour": "900",
    "break_every_min": "25",
    "break_every_max": "45",
    "break_seconds_min": "8",
    "break_seconds_max": "20",
    "stats_file": str(BASE_DIR / "stats.json"),
    "log_file": str(BASE_DIR / "logs" / "vf_autofish.log"),
    "dump_dir": str(BASE_DIR / "captcha_dumps"),
    "dump_captcha": True,
    "dry_run": False,
    "once": False,
    "dump_messages": False,
    "no_ocr": False,
    "verbose": False,
    "remember_token": True,
    "autoscroll": True,
}

# Palet warna (dark dashboard)
BG = "#0b1220"
BG_DEEP = "#070d1a"
CARD = "#111a2e"
CARD2 = "#172440"
BORDER = "#22314f"
INPUT = "#0f1b33"
TEXT = "#e6edf7"
MUTED = "#8ea0bd"
ACCENT = "#38bdf8"
ACCENT_ACTIVE = "#7dd3fc"
ACCENT_FG = "#04121f"
OK = "#22c55e"
OK_FG = "#052e16"
WARN = "#f59e0b"
WARN_FG = "#3b2503"
ERR = "#dc2626"
ERR_ACTIVE = "#ef4444"
ERR_FG = "#ffffff"
BTN_DARK = "#1c2b4a"
BTN_DARK_ACTIVE = "#26395f"

FONT = "Segoe UI"
FONT_TITLE = (FONT, 18, "bold")
FONT_SUB = (FONT, 9)
FONT_CARD = (FONT, 9, "bold")
FONT_SM = (FONT, 9)
FONT_IN = (FONT, 10)
FONT_BTN = (FONT, 10, "bold")
FONT_STAT = (FONT, 16, "bold")
FONT_STAT_CAP = (FONT, 8, "bold")
FONT_LOG = ("Consolas", 9)

TAG_COLORS = {
    "DEBUG": "#64748b",
    "INFO": "#cbd5e1",
    "WARNING": "#fbbf24",
    "ERROR": "#f87171",
    "CRITICAL": "#ef4444",
}


# ---------------------------------------------------------------------------
# Logging bridge & bot runner
# ---------------------------------------------------------------------------


class QueueLogHandler(logging.Handler):
    """Kirim record log vf_autofish ke antrean yang dibaca GUI."""

    def __init__(self, log_queue: "queue.Queue[tuple[int, str, str]]") -> None:
        super().__init__(level=logging.DEBUG)
        self.log_queue = log_queue

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.log_queue.put_nowait((record.levelno, record.levelname, record.getMessage()))
        except Exception:
            pass


class BotRunner(threading.Thread):
    """Menjalankan vf.run_async(cfg, stop_event) di thread dengan event loop sendiri."""

    def __init__(self, cfg: "vf.Config", log_queue: "queue.Queue[tuple[int, str, str]]") -> None:
        super().__init__(daemon=True, name="vf-bot-runner")
        self.cfg = cfg
        self.log_queue = log_queue
        self.loop: asyncio.AbstractEventLoop | None = None
        self.stop_event: asyncio.Event | None = None
        self.exit_code: int | None = None
        self._stop_requested = False
        self.started_at: float = 0.0

    def run(self) -> None:
        self.started_at = time.monotonic()
        loop = asyncio.new_event_loop()
        self.loop = loop
        asyncio.set_event_loop(loop)
        stop_event = asyncio.Event()
        self.stop_event = stop_event
        if self._stop_requested:
            stop_event.set()
        queue_handler: QueueLogHandler | None = None
        code = 1
        try:
            vf.setup_logging(self.cfg)
            queue_handler = QueueLogHandler(self.log_queue)
            queue_handler.setLevel(logging.DEBUG)
            vf.log.addHandler(queue_handler)
            code = loop.run_until_complete(vf.run_async(self.cfg, stop_event=stop_event))
        except Exception:
            try:
                vf.log.exception("GUI worker error tak terduga")
            except Exception:
                pass
            code = 1
        finally:
            if queue_handler is not None:
                try:
                    vf.log.removeHandler(queue_handler)
                except Exception:
                    pass
            try:
                pending = [task for task in asyncio.all_tasks(loop) if not task.done()]
                for task in pending:
                    task.cancel()
                if pending:
                    loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            except Exception:
                pass
            try:
                loop.close()
            except Exception:
                pass
            self.exit_code = code

    def stop(self) -> None:
        self._stop_requested = True
        loop = self.loop
        event = self.stop_event
        if loop is not None and event is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(event.set)
            except Exception:
                pass


# ---------------------------------------------------------------------------
# Widget helpers
# ---------------------------------------------------------------------------


def _entry(parent: tk.Misc, var: tk.Variable, *, show: str = "", width: int = 0) -> tk.Entry:
    kwargs: dict[str, Any] = {
        "textvariable": var,
        "bg": INPUT,
        "fg": TEXT,
        "insertbackground": TEXT,
        "relief": "flat",
        "bd": 0,
        "highlightthickness": 1,
        "highlightbackground": BORDER,
        "highlightcolor": ACCENT,
        "font": FONT_IN,
        "show": show,
    }
    if width:
        kwargs["width"] = width
    return tk.Entry(parent, **kwargs)


def _button(
    parent: tk.Misc,
    text: str,
    command: Any,
    *,
    bg: str = ACCENT,
    fg: str = ACCENT_FG,
    active_bg: str = ACCENT_ACTIVE,
    small: bool = False,
) -> tk.Button:
    font = (FONT, 9, "bold") if small else FONT_BTN
    padx, pady = (8, 3) if small else (14, 8)
    btn = tk.Button(
        parent,
        text=text,
        command=command,
        bg=bg,
        fg=fg,
        activebackground=active_bg,
        activeforeground=fg,
        disabledforeground="#5b6b86",
        relief="flat",
        bd=0,
        padx=padx,
        pady=pady,
        font=font,
        cursor="hand2",
        highlightthickness=0,
    )

    def _enter(_event: Any) -> None:
        if str(btn.cget("state")) != "disabled":
            btn.configure(bg=active_bg)

    def _leave(_event: Any) -> None:
        if str(btn.cget("state")) != "disabled":
            btn.configure(bg=bg)

    btn.bind("<Enter>", _enter)
    btn.bind("<Leave>", _leave)
    return btn


def _check(parent: tk.Misc, text: str, var: tk.Variable, *, bg: str = CARD) -> tk.Checkbutton:
    return tk.Checkbutton(
        parent,
        text=text,
        variable=var,
        bg=bg,
        fg=TEXT,
        activebackground=bg,
        activeforeground=TEXT,
        selectcolor=INPUT,
        font=FONT_SM,
        highlightthickness=0,
        bd=0,
        cursor="hand2",
    )


class ScrollFrame(tk.Frame):
    """Frame kiri yang bisa di-scroll (mouse wheel) bila jendela diperkecil."""

    def __init__(self, parent: tk.Misc, bg: str) -> None:
        super().__init__(parent, bg=bg)
        self.canvas = tk.Canvas(self, bg=bg, highlightthickness=0, bd=0)
        self.scrollbar = ttk.Scrollbar(
            self, orient="vertical", command=self.canvas.yview, style="Dark.Vertical.TScrollbar"
        )
        self.inner = tk.Frame(self.canvas, bg=bg)
        self._win = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self.canvas.configure(yscrollcommand=self.scrollbar.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.scrollbar.pack(side="right", fill="y")
        self.inner.bind("<Configure>", self._on_inner)
        self.canvas.bind("<Configure>", self._on_canvas)
        self.canvas.bind_all("<MouseWheel>", self._on_wheel)

    def _on_inner(self, _event: Any) -> None:
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))

    def _on_canvas(self, event: Any) -> None:
        self.canvas.itemconfigure(self._win, width=event.width)

    def _on_wheel(self, event: Any) -> None:
        widget = self.winfo_containing(event.x_root, event.y_root)
        if widget is None:
            return
        path = str(widget)
        mine = str(self)
        if path == mine or path.startswith(mine + "."):
            self.canvas.yview_scroll(-1 if event.delta > 0 else 1, "units")


# ---------------------------------------------------------------------------
# Aplikasi GUI
# ---------------------------------------------------------------------------


class App(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title(f"{APP_NAME} {APP_VERSION} - Virtual Fisher Control Panel")
        self.configure(bg=BG)
        self.geometry("1280x880")
        self.minsize(1120, 760)
        self._init_scrollbar_style()
        self._apply_icon()

        self.vars: dict[str, tk.Variable] = {}
        for key, default in DEFAULTS.items():
            if isinstance(default, bool):
                self.vars[key] = tk.BooleanVar(value=default)
            else:
                self.vars[key] = tk.StringVar(value=str(default))
        self._load_settings()

        self._log_queue: "queue.Queue[tuple[int, str, str]]" = queue.Queue()
        self.runner: BotRunner | None = None
        self._runner_handled: BotRunner | None = None
        self._last_cfg: "vf.Config | None" = None
        self._start_mono = 0.0
        self.stat_labels: dict[str, tk.Label] = {}
        self._log_autoscroll = True
        self.token_reveal = tk.BooleanVar(value=False)
        self.token_reveal.trace_add("write", self._toggle_token_visibility)
        self.ocr_reveal = tk.BooleanVar(value=False)
        self.ocr_reveal.trace_add("write", self._toggle_ocr_visibility)

        self._build_ui()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.bind("<Control-Return>", lambda _e: self._on_start())
        self.bind("<Escape>", lambda _e: self._on_stop())
        self._apply_dark_titlebar()
        self.after(120, self._apply_dark_titlebar)

        self._append_log("INFO", f"{APP_NAME} {APP_VERSION} siap. Isi token PTB lalu tekan Start (Ctrl+Enter).")
        self._poll_logs()
        self._poll_runner()
        self._poll_stats()

    # -- konfigurasi awal -------------------------------------------------

    def _init_scrollbar_style(self) -> None:
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except Exception:
            pass
        style.configure(
            "Dark.Vertical.TScrollbar",
            gripcount=0,
            background="#2f4776",
            darkcolor="#2f4776",
            lightcolor="#2f4776",
            troughcolor=BG_DEEP,
            bordercolor=BG_DEEP,
            arrowcolor=MUTED,
            relief="flat",
            width=12,
        )
        style.map(
            "Dark.Vertical.TScrollbar",
            background=[("active", "#44619b"), ("pressed", ACCENT)],
            arrowcolor=[("active", TEXT)],
        )

    def _apply_dark_titlebar(self) -> None:
        """Buat title bar native ikut gelap di Windows 10 1809+/11 (best-effort)."""
        if sys.platform != "win32":
            return
        try:
            import ctypes
            from ctypes import wintypes

            hwnd = ctypes.windll.user32.GetParent(self.winfo_id())
            if not hwnd:
                hwnd = self.winfo_id()
            value = ctypes.c_int(1)
            for attribute in (20, 19):
                result = ctypes.windll.dwmapi.DwmSetWindowAttribute(
                    wintypes.HWND(hwnd), wintypes.DWORD(attribute), ctypes.byref(value), ctypes.sizeof(value)
                )
                if result == 0:
                    break
        except Exception:
            pass

    def _apply_icon(self) -> None:
        try:
            ico = resource_path("vf_autofish.ico")
            if ico.exists():
                self.iconbitmap(str(ico))
        except Exception:
            pass

    def _load_settings(self) -> None:
        data: dict[str, Any] = {}
        try:
            if SETTINGS_PATH.exists():
                loaded = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    data = loaded
        except Exception:
            data = {}
        for key, default in DEFAULTS.items():
            value = data.get(key, default)
            var = self.vars[key]
            if isinstance(var, tk.BooleanVar):
                var.set(bool(value))
            else:
                var.set("" if value is None else str(value))

    def _save_settings(self) -> None:
        data: dict[str, Any] = {}
        for key, var in self.vars.items():
            data[key] = bool(var.get()) if isinstance(var, tk.BooleanVar) else str(var.get())
        if not self.vars["remember_token"].get():
            data["token"] = ""
        try:
            SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
            SETTINGS_PATH.write_text(json.dumps(data, indent=2), encoding="utf-8")
        except Exception:
            pass

    # -- UI ---------------------------------------------------------------

    def _build_ui(self) -> None:
        self._build_header()
        body = tk.Frame(self, bg=BG)
        body.pack(fill="both", expand=True)
        body.grid_columnconfigure(0, minsize=520, weight=0)
        body.grid_columnconfigure(1, weight=1)
        body.grid_rowconfigure(0, weight=1)

        left_scroll = ScrollFrame(body, BG)
        left_scroll.grid(row=0, column=0, sticky="nsew", padx=(14, 7), pady=(2, 8))
        self._build_left(left_scroll.inner)
        self._build_log_panel(body).grid(row=0, column=1, sticky="nsew", padx=(7, 14), pady=(2, 8))
        self._build_stats_bar()
        self._build_footer()

    def _build_header(self) -> None:
        header = tk.Frame(self, bg=BG_DEEP, highlightbackground=BORDER, highlightthickness=0)
        header.pack(fill="x")
        inner = tk.Frame(header, bg=BG_DEEP)
        inner.pack(fill="x", padx=16, pady=9)

        title_box = tk.Frame(inner, bg=BG_DEEP)
        title_box.pack(side="left")
        tk.Label(title_box, text=APP_NAME, bg=BG_DEEP, fg=TEXT, font=FONT_TITLE).pack(side="left")
        tk.Label(
            title_box,
            text=f"  v{APP_VERSION}  ·  Virtual Fisher control panel",
            bg=BG_DEEP,
            fg=MUTED,
            font=FONT_SUB,
        ).pack(side="left", pady=(7, 0))

        right_box = tk.Frame(inner, bg=BG_DEEP)
        right_box.pack(side="right")
        self.status_detail = tk.Label(right_box, text="belum berjalan", bg=BG_DEEP, fg=MUTED, font=FONT_SM)
        self.status_detail.pack(side="right", padx=(10, 0))
        self.status_pill = tk.Label(
            right_box,
            text="BERHENTI",
            bg=CARD2,
            fg=TEXT,
            font=(FONT, 9, "bold"),
            padx=14,
            pady=5,
        )
        self.status_pill.pack(side="right")

    def _card(self, parent: tk.Misc, title: str) -> tk.Frame:
        card = tk.Frame(parent, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        card.pack(fill="x", padx=2, pady=(0, 6))
        tk.Label(card, text=title, bg=CARD, fg=ACCENT, font=FONT_CARD).pack(anchor="w", padx=14, pady=(6, 2))
        body = tk.Frame(card, bg=CARD)
        body.pack(fill="x", padx=14, pady=(0, 7))
        return body

    def _form_row(
        self,
        parent: tk.Misc,
        label: str,
        key: str,
        *,
        show: str = "",
        browse: Any = None,
    ) -> tk.Entry:
        row = tk.Frame(parent, bg=CARD)
        row.pack(fill="x", pady=1)
        tk.Label(row, text=label, bg=CARD, fg=MUTED, font=FONT_SM, width=15, anchor="w").pack(side="left")
        entry = _entry(row, self.vars[key], show=show)
        entry.pack(side="left", fill="x", expand=True, ipady=2)
        if browse is not None:
            _button(row, "...", browse, bg=BTN_DARK, fg=TEXT, active_bg=BTN_DARK_ACTIVE, small=True).pack(
                side="left", padx=(5, 0)
            )
        return entry

    def _pair_row(self, parent: tk.Misc, l1: str, k1: str, l2: str, k2: str) -> None:
        row = tk.Frame(parent, bg=CARD)
        row.pack(fill="x", pady=1)
        row.grid_columnconfigure(1, weight=1)
        row.grid_columnconfigure(3, weight=1)
        for col, (lab, key) in enumerate(((l1, k1), (l2, k2))):
            if not lab:
                continue
            tk.Label(row, text=lab, bg=CARD, fg=MUTED, font=FONT_SM, width=15, anchor="w").grid(
                row=0, column=col * 2, sticky="w", padx=(0 if col == 0 else 10, 4)
            )
            _entry(row, self.vars[key]).grid(row=0, column=col * 2 + 1, sticky="ew", ipady=2)

    def _build_left(self, parent: tk.Misc) -> None:
        # --- Kredensial ---
        cred = self._card(parent, "KREDENSIAL")
        tok_row = tk.Frame(cred, bg=CARD)
        tok_row.pack(fill="x", pady=1)
        tk.Label(tok_row, text="Discord Token", bg=CARD, fg=MUTED, font=FONT_SM, width=15, anchor="w").pack(side="left")
        self.token_entry = _entry(tok_row, self.vars["token"], show="•")
        self.token_entry.pack(side="left", fill="x", expand=True, ipady=2)
        _check(tok_row, "Lihat", self.token_reveal, bg=CARD).pack(side="left", padx=(6, 0))
        self._form_row(cred, "Channel ID", "channel_id")
        self._form_row(cred, "Guild ID (ops.)", "guild_id")
        ocr_row = tk.Frame(cred, bg=CARD)
        ocr_row.pack(fill="x", pady=1)
        tk.Label(ocr_row, text="OCR API Key", bg=CARD, fg=MUTED, font=FONT_SM, width=15, anchor="w").pack(side="left")
        self.ocr_entry = _entry(ocr_row, self.vars["ocr_api_key"], show="•")
        self.ocr_entry.pack(side="left", fill="x", expand=True, ipady=2)
        _check(ocr_row, "Lihat", self.ocr_reveal, bg=CARD).pack(side="left", padx=(6, 0))

        # --- Pengaturan ---
        setting = self._card(parent, "PENGATURAN")
        self._pair_row(setting, "Interval (s)", "interval", "Verify option", "verify_option")
        self._pair_row(setting, "Client profile", "client_profile", "Max casts", "max_casts")
        self._pair_row(setting, "Max cast/jam", "max_per_hour", "Break every min", "break_every_min")
        self._pair_row(setting, "Break every max", "break_every_max", "Break s min", "break_seconds_min")
        self._pair_row(setting, "Break s max", "break_seconds_max", "", "")

        # --- File & mode ---
        files = self._card(parent, "FILE & MODE")
        self._form_row(files, "Stats file", "stats_file", browse=lambda: self._browse_save("stats_file", "Simpan stats JSON", ".json"))
        self._form_row(files, "Log file", "log_file", browse=lambda: self._browse_save("log_file", "Simpan log", ".log"))
        self._form_row(files, "Dump captcha", "dump_dir", browse=lambda: self._browse_dir("dump_dir", "Folder dump captcha"))

        modes1 = tk.Frame(files, bg=CARD)
        modes1.pack(fill="x", pady=(8, 0))
        for text, key in (("Dry-run", "dry_run"), ("Once", "once"), ("Dump captcha", "dump_captcha")):
            _check(modes1, text, self.vars[key]).pack(side="left", padx=(0, 12))
        modes2 = tk.Frame(files, bg=CARD)
        modes2.pack(fill="x", pady=(2, 0))
        for text, key in (("Dump messages (debug)", "dump_messages"), ("No OCR", "no_ocr"), ("Verbose", "verbose")):
            _check(modes2, text, self.vars[key]).pack(side="left", padx=(0, 12))
        modes3 = tk.Frame(files, bg=CARD)
        modes3.pack(fill="x", pady=(2, 0))
        _check(modes3, "Ingat token di komputer ini (plaintext)", self.vars["remember_token"]).pack(side="left")

        # --- Tombol aksi ---
        actions = tk.Frame(parent, bg=BG)
        actions.pack(fill="x", padx=2, pady=(2, 10))
        for col in range(3):
            actions.grid_columnconfigure(col, weight=1)
        self.btn_start = _button(actions, "START  (Ctrl+Enter)", self._on_start)
        self.btn_start.grid(row=0, column=0, sticky="ew", padx=(0, 4))
        self.btn_stop = _button(
            actions, "STOP  (Esc)", self._on_stop, bg=ERR, fg=ERR_FG, active_bg=ERR_ACTIVE
        )
        self.btn_stop.configure(state="disabled")
        self.btn_stop.grid(row=0, column=1, sticky="ew", padx=4)
        _button(actions, "Reset stats", self._on_reset_stats, bg=BTN_DARK, fg=TEXT, active_bg=BTN_DARK_ACTIVE).grid(
            row=0, column=2, sticky="ew", padx=(4, 0)
        )
        actions2 = tk.Frame(parent, bg=BG)
        actions2.pack(fill="x", padx=2, pady=(0, 10))
        for col in range(2):
            actions2.grid_columnconfigure(col, weight=1)
        _button(actions2, "Buka folder log", self._open_log_folder, bg=BTN_DARK, fg=TEXT, active_bg=BTN_DARK_ACTIVE, small=True).grid(
            row=0, column=0, sticky="ew", padx=(0, 4)
        )
        _button(actions2, "Buka folder dump", self._open_dump_folder, bg=BTN_DARK, fg=TEXT, active_bg=BTN_DARK_ACTIVE, small=True).grid(
            row=0, column=1, sticky="ew", padx=(4, 0)
        )

    def _build_stats_bar(self) -> None:
        stats = tk.Frame(self, bg=BG)
        stats.pack(fill="x", padx=14, pady=(0, 6))
        cells = (
            ("casts", "CASTS"),
            ("solved", "CAPTCHA OK"),
            ("failed", "CAPTCHA X"),
            ("429", "HTTP 429"),
            ("uptime", "UPTIME"),
        )
        for col, (key, caption) in enumerate(cells):
            stats.grid_columnconfigure(col, weight=1)
            cell = tk.Frame(stats, bg=CARD2, highlightbackground=BORDER, highlightthickness=1)
            cell.grid(row=0, column=col, sticky="ew", padx=(0 if col == 0 else 8, 0))
            stats.grid_columnconfigure(col, weight=1, uniform="statcell")
            inner = tk.Frame(cell, bg=CARD2)
            inner.pack(fill="x", padx=12, pady=6)
            tk.Label(inner, text=caption, bg=CARD2, fg=MUTED, font=FONT_STAT_CAP).pack(side="left", pady=(3, 0))
            value = tk.Label(inner, text="0" if key != "uptime" else "00:00:00", bg=CARD2, fg=TEXT, font=FONT_STAT)
            value.pack(side="right")
            self.stat_labels[key] = value

    def _build_log_panel(self, parent: tk.Misc) -> tk.Frame:
        panel = tk.Frame(parent, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        top = tk.Frame(panel, bg=CARD)
        top.pack(fill="x", padx=12, pady=(10, 6))
        tk.Label(top, text="LOG LANGSUNG", bg=CARD, fg=ACCENT, font=FONT_CARD).pack(side="left")
        _button(top, "Bersihkan", self._clear_log, bg=BTN_DARK, fg=TEXT, active_bg=BTN_DARK_ACTIVE, small=True).pack(
            side="right"
        )
        self.autoscroll_check = _check(top, "Auto-scroll", self.vars["autoscroll"])
        self.autoscroll_check.pack(side="right", padx=(0, 10))

        text_wrap = tk.Frame(panel, bg=CARD)
        text_wrap.pack(fill="both", expand=True, padx=12, pady=(0, 12))
        self.log_text = tk.Text(
            text_wrap,
            bg=BG_DEEP,
            fg=TEXT,
            insertbackground=TEXT,
            relief="flat",
            bd=0,
            wrap="word",
            font=FONT_LOG,
            state="disabled",
            padx=10,
            pady=8,
            highlightthickness=1,
            highlightbackground=BORDER,
        )
        scroll = ttk.Scrollbar(
            text_wrap, orient="vertical", command=self.log_text.yview, style="Dark.Vertical.TScrollbar"
        )
        self.log_text.configure(yscrollcommand=scroll.set)
        self.log_text.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        for tag, color in TAG_COLORS.items():
            self.log_text.tag_configure(tag, foreground=color)
        self.log_text.tag_configure("CRITICAL", foreground="#ef4444", font=(FONT_LOG[0], FONT_LOG[1], "bold"))
        return panel

    def _build_footer(self) -> None:
        footer = tk.Frame(self, bg=BG_DEEP)
        footer.pack(fill="x")
        tk.Label(
            footer,
            text="Ctrl+Enter = Start · Esc = Stop · Pengaturan & token: %APPDATA%\\vf_autofish_gui\\settings.json · Bot: vf_autofish_v2.py",
            bg=BG_DEEP,
            fg=MUTED,
            font=(FONT, 8),
        ).pack(anchor="w", padx=16, pady=6)

    # -- helper kecil -----------------------------------------------------

    def _toggle_token_visibility(self, *_args: Any) -> None:
        entry = getattr(self, "token_entry", None)
        if entry is None:
            return
        try:
            entry.configure(show="" if self.token_reveal.get() else "•")
        except Exception:
            pass

    def _toggle_ocr_visibility(self, *_args: Any) -> None:
        entry = getattr(self, "ocr_entry", None)
        if entry is None:
            return
        try:
            entry.configure(show="" if self.ocr_reveal.get() else "•")
        except Exception:
            pass

    def _browse_save(self, key: str, title: str, extension: str) -> None:
        current = self.vars[key].get().strip()
        initial_dir = str(Path(current).parent) if current else str(BASE_DIR)
        initial_file = Path(current).name if current else ""
        path = filedialog.asksaveasfilename(
            title=title, initialdir=initial_dir, initialfile=initial_file, defaultextension=extension
        )
        if path:
            self.vars[key].set(path)

    def _browse_dir(self, key: str, title: str) -> None:
        current = self.vars[key].get().strip()
        initial_dir = current if current and Path(current).exists() else str(BASE_DIR)
        path = filedialog.askdirectory(title=title, initialdir=initial_dir)
        if path:
            self.vars[key].set(path)

    def _clear_log(self) -> None:
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")

    def _append_log(self, levelname: str, message: str) -> None:
        line = f"{time.strftime('%H:%M:%S')} | {levelname:<8} | {message}\n"
        tag = levelname if levelname in TAG_COLORS else "INFO"
        self.log_text.configure(state="normal")
        self.log_text.insert("end", line, tag)
        # batasi jumlah baris agar widget tetap ringan
        try:
            line_count = int(self.log_text.index("end-1c").split(".")[0])
            if line_count > 5000:
                self.log_text.delete("1.0", f"{line_count - 4000}.0")
        except Exception:
            pass
        if self.vars["autoscroll"].get():
            self.log_text.see("end")
        self.log_text.configure(state="disabled")

    # -- status -----------------------------------------------------------

    def _set_status(self, text: str, bg: str, fg: str, detail: str = "") -> None:
        self.status_pill.configure(text=text, bg=bg, fg=fg)
        if detail:
            self.status_detail.configure(text=detail)

    def _fmt_uptime(self, seconds: int) -> str:
        seconds = max(0, int(seconds))
        return f"{seconds // 3600:02d}:{(seconds % 3600) // 60:02d}:{seconds % 60:02d}"

    # -- start / stop -----------------------------------------------------

    def _collect_config(self) -> "vf.Config":
        token = str(self.vars["token"].get()).strip()
        if not token:
            raise ValueError("Discord Token wajib diisi (token akun kamu dari Discord PTB).")
        channel = str(self.vars["channel_id"].get()).strip()
        if not channel.isdigit():
            raise ValueError("Channel ID harus berupa angka snowflake.")
        guild = str(self.vars["guild_id"].get()).strip()
        if guild and not guild.isdigit():
            raise ValueError("Guild ID harus berupa angka snowflake (kosongkan untuk DM).")

        args: list[str] = ["--channel-id", channel]
        if guild:
            args += ["--guild-id", guild]

        interval = str(self.vars["interval"].get()).strip().replace(",", ".")
        if interval:
            try:
                float(interval)
            except ValueError as exc:
                raise ValueError("Interval harus berupa angka (mis. 3.6).") from exc
            args += ["--interval", interval]

        max_casts = str(self.vars["max_casts"].get()).strip()
        if max_casts and max_casts != "0":
            if not max_casts.isdigit() or int(max_casts) <= 0:
                raise ValueError("Max casts harus angka bulat > 0 (kosong atau 0 = tanpa batas).")
            args += ["--max-casts", max_casts]

        profile = str(self.vars["client_profile"].get()).strip()
        if profile:
            args += ["--client-profile", profile]

        stats_file = str(self.vars["stats_file"].get()).strip()
        if stats_file:
            args += ["--stats-file", stats_file]
        log_file = str(self.vars["log_file"].get()).strip()
        if log_file:
            args += ["--log-file", log_file]
        if self.vars["dump_captcha"].get():
            dump_dir = str(self.vars["dump_dir"].get()).strip() or str(BASE_DIR / "captcha_dumps")
            args += ["--dump-captcha", dump_dir]

        if self.vars["dry_run"].get():
            args.append("--dry-run")
        if self.vars["once"].get():
            args.append("--once")
        if self.vars["dump_messages"].get():
            args.append("--dump-messages")
        if self.vars["no_ocr"].get():
            args.append("--no-ocr")
        if self.vars["verbose"].get():
            args.append("--verbose")

        env = os.environ
        env["DISCORD_TOKEN"] = token
        ocr = str(self.vars["ocr_api_key"].get()).strip()
        if ocr:
            env["OCR_API_KEY"] = ocr
        else:
            env.pop("OCR_API_KEY", None)
        env["VF_VERIFY_OPTION"] = str(self.vars["verify_option"].get()).strip() or vf.DEFAULT_VERIFY_OPTION

        def set_env(name: str, key: str, default: Any) -> None:
            value = str(self.vars[key].get()).strip()
            env[name] = value if value else str(default)

        set_env("VF_MAX_CASTS_PER_HOUR", "max_per_hour", vf.DEFAULT_MAX_CASTS_PER_HOUR)
        set_env("VF_BREAK_EVERY_MIN", "break_every_min", vf.DEFAULT_BREAK_EVERY_MIN)
        set_env("VF_BREAK_EVERY_MAX", "break_every_max", vf.DEFAULT_BREAK_EVERY_MAX)
        set_env("VF_BREAK_SECONDS_MIN", "break_seconds_min", vf.DEFAULT_BREAK_SECONDS_MIN)
        set_env("VF_BREAK_SECONDS_MAX", "break_seconds_max", vf.DEFAULT_BREAK_SECONDS_MAX)

        # Buang env lama yang tidak diatur lewat GUI supaya tidak bocor ke Config.
        for name in (
            "VF_CHANNEL_ID", "VF_GUILD_ID", "VF_FISH_INTERVAL", "VF_CLIENT_PROFILE", "VF_IDENTITY_API",
            "VF_FISH_COMMAND", "VF_VERIFY_COMMAND", "VF_STATS_FILE", "VF_LOG_FILE", "VF_CAPTCHA_DUMP_DIR",
            "VF_LOCAL_OCR", "LOG_LEVEL", "VF_DUMP_MESSAGES",
        ):
            env.pop(name, None)

        parser = vf.build_parser()
        try:
            parsed = parser.parse_args(args)
            return vf.build_config(parsed)
        except vf.ConfigError as exc:
            raise ValueError(str(exc)) from exc
        except SystemExit as exc:
            raise ValueError("Argumen tidak valid; periksa kembali isian form.") from exc

    def _on_start(self) -> None:
        if self.runner is not None and self.runner.is_alive():
            return
        try:
            cfg = self._collect_config()
        except Exception as exc:
            self._append_log("ERROR", f"Konfigurasi: {exc}")
            messagebox.showerror(f"{APP_NAME} - Konfigurasi", str(exc), parent=self)
            return

        self._save_settings()
        self._last_cfg = cfg
        self._start_mono = time.monotonic()
        self._set_status("BERJALAN", OK, OK_FG, f"channel {cfg.channel_id} · {cfg.interval:.2f}s")
        self._append_log(
            "INFO",
            f"=== START: channel={cfg.channel_id} guild={cfg.guild_id or 'DM'} interval={cfg.interval:.2f}s "
            f"profile={cfg.client_profile} dry_run={cfg.dry_run} once={cfg.once} max_casts={cfg.max_casts} ===",
        )
        self.btn_start.configure(state="disabled")
        self.btn_stop.configure(state="normal")
        self.runner = BotRunner(cfg, self._log_queue)
        self.runner.start()

    def _on_stop(self) -> None:
        if self.runner is None or not self.runner.is_alive():
            return
        self.runner.stop()
        self._set_status("MENGUNDURKAN DIRI", WARN, WARN_FG, "menunggu bot berhenti...")
        self.btn_stop.configure(state="disabled")
        self._append_log("WARNING", "Permintaan berhenti dikirim; menunggu bot menutup koneksi & menyimpan stats...")

    def _on_finished(self, code: int) -> None:
        message = EXIT_MESSAGES.get(code, "Selesai")
        self._set_status("BERHENTI", CARD2, TEXT, f"exit {code} · {message}")
        self.btn_start.configure(state="normal")
        self.btn_stop.configure(state="disabled")
        self._append_log("INFO", f"=== Bot berhenti: exit {code} ({message}) ===")
        self._refresh_stats_from_file()
        if code not in (0, 130):
            messagebox.showwarning(
                f"{APP_NAME} - Bot berhenti",
                f"Exit code {code}: {message}\n\nLihat panel log untuk detail.",
                parent=self,
            )

    # -- polling ----------------------------------------------------------

    def _poll_logs(self) -> None:
        try:
            while True:
                _levelno, levelname, message = self._log_queue.get_nowait()
                self._append_log(levelname, message)
        except queue.Empty:
            pass
        self.after(100, self._poll_logs)

    def _poll_runner(self) -> None:
        runner = self.runner
        if runner is not None and runner is not self._runner_handled and not runner.is_alive():
            self._runner_handled = runner
            self._on_finished(int(runner.exit_code if runner.exit_code is not None else 1))
        self.after(150, self._poll_runner)

    def _refresh_stats_from_file(self) -> None:
        cfg = self._last_cfg
        if cfg is None:
            return
        try:
            data = json.loads(Path(cfg.stats_file).read_text(encoding="utf-8"))
        except Exception:
            return
        if not isinstance(data, dict):
            return
        self.stat_labels["casts"].configure(text=str(data.get("casts_sent", 0)))
        self.stat_labels["solved"].configure(text=str(data.get("captchas_solved", 0)))
        self.stat_labels["failed"].configure(text=str(data.get("captchas_failed", 0)))
        self.stat_labels["429"].configure(text=str(data.get("http_429", 0)))

    def _poll_stats(self) -> None:
        runner = self.runner
        if runner is not None and runner.is_alive():
            self.stat_labels["uptime"].configure(text=self._fmt_uptime(time.monotonic() - self._start_mono))
            self._refresh_stats_from_file()
        self.after(1000, self._poll_stats)

    # -- aksi lain --------------------------------------------------------

    def _on_reset_stats(self) -> None:
        cfg_file = Path(str(self.vars["stats_file"].get()).strip() or (BASE_DIR / "stats.json"))
        if not messagebox.askyesno(f"{APP_NAME} - Reset stats", f"Hapus file statistik?\n\n{cfg_file}", parent=self):
            return
        try:
            cfg_file.unlink(missing_ok=True)
            self._append_log("INFO", f"Stats direset: {cfg_file} dihapus.")
            for key in ("casts", "solved", "failed", "429"):
                self.stat_labels[key].configure(text="0")
            if not (self.runner is not None and self.runner.is_alive()):
                self.stat_labels["uptime"].configure(text="00:00:00")
        except OSError as exc:
            messagebox.showerror(f"{APP_NAME} - Reset stats", f"Gagal menghapus: {exc}", parent=self)

    def _open_log_folder(self) -> None:
        log_path = Path(str(self.vars["log_file"].get()).strip() or (BASE_DIR / "logs" / "vf_autofish.log"))
        folder = log_path.parent
        try:
            folder.mkdir(parents=True, exist_ok=True)
            os.startfile(str(folder))  # type: ignore[attr-defined]
        except Exception as exc:
            messagebox.showerror(f"{APP_NAME}", f"Tidak bisa membuka folder:\n{folder}\n\n{exc}", parent=self)

    def _open_dump_folder(self) -> None:
        dump_path = Path(str(self.vars["dump_dir"].get()).strip() or (BASE_DIR / "captcha_dumps"))
        try:
            dump_path.mkdir(parents=True, exist_ok=True)
            os.startfile(str(dump_path))  # type: ignore[attr-defined]
        except Exception as exc:
            messagebox.showerror(f"{APP_NAME}", f"Tidak bisa membuka folder:\n{dump_path}\n\n{exc}", parent=self)

    def _on_close(self) -> None:
        self._save_settings()
        runner = self.runner
        if runner is not None and runner.is_alive():
            runner.stop()
            try:
                runner.join(timeout=4.0)
            except Exception:
                pass
        self.destroy()


# ---------------------------------------------------------------------------
# Selftest (untuk memverifikasi hasil build .exe) & main
# ---------------------------------------------------------------------------


def _run_selftest() -> int:
    result: dict[str, Any]

    async def _check() -> dict[str, Any]:
        import aiohttp
        import discord  # type: ignore

        res: dict[str, Any] = {
            "ok": False,
            "frozen": bool(getattr(sys, "frozen", False)),
            "version": APP_VERSION,
            "discord": getattr(discord, "__version__", "?"),
            "aiohttp": aiohttp.__version__,
        }
        async with aiohttp.ClientSession() as http:
            ident = await vf.fetch_client_identity(http, vf.DEFAULT_IDENTITY_API, "discord-desktop-ptb-windows")
        res["identity_browser"] = ident.browser
        res["identity_source"] = ident.source

        os.environ["DISCORD_TOKEN"] = "dummy-selftest"
        os.environ["VF_CHANNEL_ID"] = "123456789012345678"
        tmp_dir = Path(os.getenv("TEMP") or str(BASE_DIR)) / "vf_autofish_selftest"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        cfg = vf.build_config(
            vf.build_parser().parse_args(
                ["--stats-file", str(tmp_dir / "s.json"), "--log-file", str(tmp_dir / "l.log")]
            )
        )
        fisher = vf.VFAutoFisher(cfg)
        await fisher.setup_http()
        await fisher.load_identity()
        fisher.install_discord_identity_patch()
        client = discord.Client(enable_debug_events=True)
        await client.http.startup()
        res["gateway_browser"] = client.http.headers.gateway_properties.get("browser")
        await client.http.close()
        await fisher.close()
        res["ok"] = res["identity_browser"] == "Discord Client" and res["gateway_browser"] == "Discord Client"
        return res

    try:
        result = asyncio.run(_check())
    except Exception as exc:
        result = {"ok": False, "error": repr(exc), "trace": traceback.format_exc()}
    try:
        (BASE_DIR / "selftest_result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    except Exception:
        pass
    return 0 if result.get("ok") else 1


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else list(argv)
    if "--selftest" in args:
        return _run_selftest()
    smoke = "--smoke-test" in args
    try:
        app = App()
    except Exception:
        detail = traceback.format_exc()
        try:
            root = tk.Tk()
            root.withdraw()
            messagebox.showerror(f"{APP_NAME} - Gagal memulai", detail)
            root.destroy()
        except Exception:
            pass
        return 1
    if smoke:
        app.after(1500, app._on_close)
    app.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
