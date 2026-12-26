#!/usr/bin/env python3
"""vf_autofish_v2.py - Auto-fishing bot untuk bot Discord "Virtual Fisher" (discord.py-self).

Bot ini memakai akun/token Discord milik sendiri dan mengirim slash command lewat
raw HTTP interaction (POST /interactions), lalu memantau balasan bot lewat gateway
discord.py-self. Captcha teks/gambar diselesaikan lewat /verify.

CARA PAKAI
==========
    pip install discord.py-self aiohttp pillow
    # opsional untuk OCR lokal: pip install pytesseract  (+ binary tesseract di PATH)

    export DISCORD_TOKEN="token-akun-kamu"
    export VF_CHANNEL_ID="123456789012345678"
    export VF_GUILD_ID="123456789012345678"        # opsional; kosongkan untuk DM
    export OCR_API_KEY="api-key-ocr.space"          # opsional; tanpa ini hanya captcha teks
    python vf_autofish_v2.py

Contoh lain:
    python vf_autofish_v2.py --once --dry-run
    python vf_autofish_v2.py --max-casts 50 --interval 4.0 --verbose
    python vf_autofish_v2.py --list-commands
    python vf_autofish_v2.py --dump-captcha captcha_dumps --no-ocr

ENV VAR
=======
    DISCORD_TOKEN            (wajib) token akun Discord
    VF_CHANNEL_ID            (wajib) id channel tempat memancing
    VF_GUILD_ID              (opsional) id guild; kosong = DM (payload tanpa guild_id)
    VF_FISH_INTERVAL         interval dasar antar cast dalam detik (default 3.6, clamp 2.0-15.0)
    OCR_API_KEY              apikey OCR.Space untuk captcha gambar
    VF_LOCAL_OCR             1 = coba pytesseract lebih dulu (default 0)
    VF_VERIFY_OPTION         nama opsi /verify (default "answer")
    VF_FISH_COMMAND          nama command fish (default "fish"); boleh prefix text mis. "!fish"
    VF_VERIFY_COMMAND        nama command verify (default "verify")
    VF_CLIENT_PROFILE        profil identitas klien untuk UA/X-Super-Properties
                             (default "discord-desktop-ptb-windows")
    VF_IDENTITY_API          endpoint generator identity
                             (default "https://mee.bar/api/v1/identity")
    LOG_LEVEL                DEBUG/INFO/WARNING/ERROR/CRITICAL (default INFO)
    VF_STATS_FILE            file JSON statistik (default stats.json)
    VF_LOG_FILE              file log (default logs/vf_autofish.log)
    VF_CAPTCHA_DUMP_DIR      folder dump captcha (default kosong = tidak dump)
    VF_MAX_CASTS_PER_HOUR    batas cast per 60 menit rolling (default 900; 0 = off)
    VF_BREAK_EVERY_MIN       batas bawah jumlah cast sebelum micro-pause (default 25)
    VF_BREAK_EVERY_MAX       batas atas jumlah cast sebelum micro-pause (default 45)
    VF_BREAK_SECONDS_MIN     durasi minimum micro-pause dalam detik (default 8)
    VF_BREAK_SECONDS_MAX     durasi maksimum micro-pause dalam detik (default 20)
    VF_DUMP_MESSAGES         1 = log JSON mentah pesan bot di channel (debug format pesan/captcha)

CATATAN IDENTITAS KLIEN
=======================
Sejak Desember 2026 Discord membatalkan token bila X-Super-Properties.browser tidak sama
dengan klien sumber token. Token dari Discord PTB desktop butuh browser "Discord Client"
(profil "discord-desktop-ptb-windows", default). Token dari browser Chrome butuh profil
"chrome-windows" (atau chrome-macos/chrome-linux), Firefox "firefox-windows", dst.
Ambil token dari klien yang sama dengan profil ini; jangan probe token dengan curl/urllib.

EXIT CODE
=========
    0    selesai normal (--once, --max-casts, --list-commands)
    1    error runtime yang tidak terklasifikasi
    2    konfigurasi salah (env/CLI)
    3    akun terdeteksi banned/blacklisted/temporarily blocked/suspended
    4    HTTP 401/403 (token tidak valid / akses ditolak)
    130  dihentikan lewat SIGINT / SIGTERM / Ctrl+C
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import contextlib
import email.utils
import io
import json
import logging
import os
import random
import re
import signal
import sys
import time
import uuid
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Iterable, Mapping
from urllib.parse import quote

import aiohttp

try:  # discord.py-self di-import malas supaya --help / --list-commands jalan tanpa library
    import discord  # type: ignore[import-not-found]
    _DISCORD_IMPORT_ERROR: str | None = None
except Exception as _exc:  # pragma: no cover - tergantung environment
    discord = None  # type: ignore[assignment]
    _DISCORD_IMPORT_ERROR = repr(_exc)


# ---------------------------------------------------------------------------
# Konstanta
# ---------------------------------------------------------------------------

VERSION = "2.2.0"

API_BASE = "https://discord.com/api/v10"
OCR_SPACE_URL = "https://api.ocr.space/parse/image"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36 vf-autofish/" + VERSION
)

# Identitas klien (token Discord terikat ke X-Super-Properties.browser sumber token)
DEFAULT_CLIENT_PROFILE = "discord-desktop-ptb-windows"
DEFAULT_IDENTITY_API = "https://mee.bar/api/v1/identity"
IDENTITY_TIMEOUT = 10.0
IDENTITY_MAX_ATTEMPTS = 2
IDENTITY_REFRESH_INTERVAL = 1800.0
IDENTITY_DISABLED_PROFILES = frozenset({"off", "none", "minimal"})
IDENTITY_HEADER_KEYS = (
    "Sec-CH-UA",
    "Sec-CH-UA-Mobile",
    "Sec-CH-UA-Platform",
    "Priority",
    "Accept-Language",
    "Origin",
    "Referer",
    "Sec-Fetch-Dest",
    "Sec-Fetch-Mode",
    "Sec-Fetch-Site",
    "X-Discord-Timezone",
    "X-Debug-Options",
    "X-Fingerprint",
    "X-Installation-ID",
)

# Default & batas
DEFAULT_INTERVAL = 3.6
MIN_INTERVAL = 2.0
MAX_INTERVAL = 15.0
MAX_JITTER = 0.35
DEFAULT_MAX_CASTS_PER_HOUR = 900
DEFAULT_BREAK_EVERY_MIN = 25
DEFAULT_BREAK_EVERY_MAX = 45
DEFAULT_BREAK_SECONDS_MIN = 8.0
DEFAULT_BREAK_SECONDS_MAX = 20.0
DEFAULT_STATS_FILE = "stats.json"
DEFAULT_LOG_FILE = "logs/vf_autofish.log"
DEFAULT_VERIFY_OPTION = "answer"
DEFAULT_FISH_COMMAND = "fish"
DEFAULT_VERIFY_COMMAND = "verify"

# Timeout & retry (detik)
HTTP_CONNECT_TIMEOUT = 10.0
HTTP_DEFAULT_TIMEOUT = 30.0
HTTP_INDEX_TIMEOUT = 20.0
HTTP_INTERACTION_TIMEOUT = 15.0
HTTP_ATTACHMENT_TIMEOUT = 20.0
HTTP_OCR_TIMEOUT = 20.0
HTTP_TEXT_SEND_TIMEOUT = 20.0
MAX_HTTP_ATTEMPTS = 5
HTTP_BACKOFF_BASE = 1.0
HTTP_BACKOFF_MAX = 30.0
DOWNLOAD_MAX_ATTEMPTS = 3
OCR_MAX_ATTEMPTS = 3
MIN_429_WAIT = 5.0

# Loop & captcha
CAST_REPLY_TIMEOUT = 15.0
CAST_REPLY_QUIET_WINDOW = 0.7
VERIFY_REPLY_TIMEOUT = 10.0
VERIFY_REPLY_QUIET_WINDOW = 0.5
VERIFY_RETRY_DELAY = 1.5
MAX_VERIFY_ATTEMPTS = 8
MAX_REGEN_ATTEMPTS = 3
REGEN_WAIT_TIMEOUT = 25.0
CAPTCHA_FAIL_COOLDOWN = 30.0
MAX_TOTAL_VERIFY_ATTEMPTS = MAX_VERIFY_ATTEMPTS * (1 + MAX_REGEN_ATTEMPTS)
MAX_CANDIDATES = 512
MAX_CANDIDATE_VARIANTS_PER_BASE = 96
MAX_CAPTCHA_IMAGES = 2
MAX_ATTACHMENT_BYTES = 8 * 1024 * 1024
MAX_BOT_REPLY_MESSAGES = 8
INBOX_MAXSIZE = 200
RAW_MESSAGE_CACHE_MAX = 256
RAW_DUMP_MAX_CHARS = 8000

# Cache command index & file
COMMAND_CACHE_TTL = 600.0
COMMAND_REFRESH_ON_MISS_AGE = 30.0
READY_TIMEOUT = 90.0
STATS_SAVE_INTERVAL = 30.0
LOG_FILE_MAX_BYTES = 2 * 1024 * 1024
LOG_FILE_BACKUP_COUNT = 3

# Exit code
EXIT_OK = 0
EXIT_FAILURE = 1
EXIT_CONFIG = 2
EXIT_BANNED = 3
EXIT_AUTH = 4
EXIT_INTERRUPTED = 130

# Regex pesan
RE_COOLDOWN_HINT = re.compile(
    r"\b(?:cooldown|wait|slow\s*down|too\s+fast|try\s+again\s+in|again\s+in|available\s+in|remaining)\b",
    re.IGNORECASE,
)
RE_SECONDS = re.compile(r"(?<![A-Za-z0-9])(\d+(?:\.\d+)?)\s*(?:seconds?|secs?|s)(?![A-Za-z0-9])", re.IGNORECASE)
RE_MINUTES = re.compile(r"(?<![A-Za-z0-9])(\d+(?:\.\d+)?)\s*(?:minutes?|mins?|m)(?![A-Za-z0-9])", re.IGNORECASE)

RE_BAN = re.compile(r"\b(?:banned|blacklisted|temporarily\s+blocked|suspended)\b", re.IGNORECASE)

RE_CAPTCHA_KEYWORD = re.compile(
    r"\b(?:captchas?|verify|verification|anti[-\s]?bot|human[-\s]?check)\b",
    re.IGNORECASE,
)
RE_CODE_HINT = re.compile(r"\b(?:code|answer|kode|jawaban)\b", re.IGNORECASE)
RE_FENCED_BLOCK = re.compile(r"```(.*?)```", re.DOTALL)
RE_CODE_BLOCK = re.compile(r"```(?:[A-Za-z0-9_-]*\s*\n)?\s*([A-Za-z0-9]{4,6})\s*```")
RE_LABELED_CODE = re.compile(
    r"(?<![A-Za-z0-9])(?:(?:captcha|verification|verify)\s+)?"
    r"(?:code|answer|kode|jawaban|verify|enter|type|solve|input)\b"
    r"[\s:：=\-]*(?:(?:is|adalah)\b[\s:：=\-]*)?"
    r"[`'\"*]*([A-Za-z0-9]{4,6})(?![A-Za-z0-9])",
    re.IGNORECASE,
)
RE_TOKEN_4_6 = re.compile(r"(?<![A-Za-z0-9])[A-Za-z0-9]{4,6}(?![A-Za-z0-9])")
RE_VALID_CODE = re.compile(r"^[A-Za-z0-9]{4,6}$")
RE_SLASH_NAME = re.compile(r"^[a-z0-9_-]+$")

RE_SUCCESS = re.compile(
    r"\b(?:verified|correct|success(?:ful|fully)?|thank(?:s|\s+you)?|passed|accepted)\b"
    r"|\b(?:verification|captcha|anti[-\s]?bot)\s+(?:complete(?:d)?|success(?:ful|fully)?|passed|solved)\b"
    r"|\bno\s+active\s+captcha\b|\bnot\s+active\b|\balready\s+verified\b|\bcaptcha\s+solved\b",
    re.IGNORECASE,
)
RE_FAIL = re.compile(
    r"\b(?:incorrect|wrong|invalid|failed|fail|try\s+again|not\s+correct|not\s+right"
    r"|expired|timed\s+out)\b",
    re.IGNORECASE,
)

# Peta konfusi OCR: huruf yang sering terbaca sebagai huruf lain / angka.
CONFUSION_MAP: dict[str, tuple[str, ...]] = {
    "O": ("0", "D", "Q"),
    "I": ("1", "l"),
    "S": ("5",),
    "B": ("8",),
    "Z": ("2",),
    "G": ("6",),
    "T": ("7",),
    "A": ("4",),
}
REVERSE_CONFUSION_MAP: dict[str, tuple[str, ...]] = {
    "0": ("O", "D", "Q"),
    "1": ("I", "l"),
    "5": ("S",),
    "8": ("B",),
    "2": ("Z",),
    "6": ("G",),
    "7": ("T",),
    "4": ("A",),
}
FORWARD_CONFUSION_LOWER: dict[str, tuple[str, ...]] = {
    key.lower(): tuple(item.lower() for item in values) for key, values in CONFUSION_MAP.items()
}

# Kata umum yang tidak boleh dianggap kode captcha saat scan token bebas.
STOPWORDS: frozenset[str] = frozenset(
    {
        "about", "above", "accepted", "across", "after", "again", "against", "almost",
        "along", "already", "also", "always", "among", "amount", "another", "answer",
        "anti", "anything", "around", "available", "back", "bag", "bait", "baits",
        "banned", "because", "been", "before", "being", "below", "between", "blacklisted",
        "blocked", "bonus", "both", "box", "bronze", "bundle", "captcha", "captchas",
        "cast", "catch", "caught", "check", "chest", "code", "coin", "coins", "come", "common",
        "cool", "copy", "correct", "could", "crate", "crates", "crystal", "current",
        "daily", "diamond", "discord", "done", "down", "each", "else", "emerald", "enter",
        "epic", "even", "event", "ever", "every", "exp", "failed", "fish", "fisher",
        "fishing", "from", "give", "golden", "good", "great", "have", "help", "here",
        "hold", "https", "human", "image", "incorrect", "info", "input", "into",
        "invalid", "inventory", "just", "kode", "legendary", "level", "levels", "like",
        "line", "link", "list", "lucky", "make", "many", "message", "more", "most",
        "much", "must", "mythical", "need", "next", "nice", "none", "only", "open",
        "other", "over", "pass", "passed", "paste", "ping", "please", "point", "points",
        "profile", "quest", "quests", "rare", "reel", "remaining", "reply", "reward",
        "right", "rod", "rods", "ruby", "same", "sapphire", "second", "seconds", "send",
        "server", "shiny", "shop", "should", "silver", "slow", "solve", "some", "special",
        "stats", "still", "such", "success", "successful", "sure", "take", "than",
        "thank", "thanks", "that", "their", "them", "then", "there", "these", "they",
        "thing", "this", "those", "time", "total", "trade", "treasure", "type", "uncommon",
        "under", "until", "upon", "use", "used", "using", "value", "verification", "verified",
        "verify", "very", "virtual", "wait", "want", "well", "were", "what", "when",
        "where", "which", "while", "will", "with", "without", "word", "words", "worth",
        "would", "wrong", "www", "yang", "dan", "ini", "itu", "untuk", "your", "com",
        "result", "source", "active", "case", "ensure", "images", "enabled", "settings",
        "continue", "playing", "sensitive", "please", "check", "anti", "using", "original",
        "message", "latest", "below", "above", "following", "shown", "displayed",
    }
)

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tiff", ".tif"}


# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

log = logging.getLogger("vf_autofish")
log.addHandler(logging.NullHandler())


def setup_logging(cfg: "Config") -> None:
    """Pasang console handler + RotatingFileHandler (2 MB x 3) sesuai LOG_LEVEL."""
    level = getattr(logging, cfg.log_level, logging.INFO)
    formatter = logging.Formatter("%(asctime)s | %(levelname)-8s | %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
    log.setLevel(level)
    log.propagate = False
    for handler in list(log.handlers):
        log.removeHandler(handler)
        with contextlib.suppress(Exception):
            handler.close()
    stream = sys.stdout if sys.stdout is not None else sys.stderr
    if stream is not None:
        console = logging.StreamHandler(stream=stream)
        console.setLevel(level)
        console.setFormatter(formatter)
        log.addHandler(console)
    try:
        cfg.log_file.parent.mkdir(parents=True, exist_ok=True)
        file_handler = RotatingFileHandler(
            cfg.log_file,
            maxBytes=LOG_FILE_MAX_BYTES,
            backupCount=LOG_FILE_BACKUP_COUNT,
            encoding="utf-8",
        )
        file_handler.setLevel(level)
        file_handler.setFormatter(formatter)
        log.addHandler(file_handler)
    except OSError as exc:
        log.warning("tidak bisa membuka file log %s: %s; log hanya ke console", cfg.log_file, exc)


# ---------------------------------------------------------------------------
# Exception
# ---------------------------------------------------------------------------


class ConfigError(Exception):
    """Konfigurasi env/CLI tidak valid."""


class HTTPFailure(Exception):
    """Request HTTP gagal setelah retry / error jaringan."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.status = status


class HTTPStatusError(HTTPFailure):
    """HTTP status non-2xx yang tidak di-retry (mis. 400/404)."""


class AuthError(Exception):
    """HTTP 401/403 - token tidak valid atau akses ditolak; bot harus berhenti."""


class CommandIndexError(Exception):
    """Gagal mengambil / mem-parse application command index."""


class StopRequested(Exception):
    """Sinyal stop (SIGINT/SIGTERM) diterima di tengah operasi."""


class FatalStop(Exception):
    """Berhenti dengan exit code tertentu (mis. banned = 3)."""

    def __init__(self, message: str, exit_code: int) -> None:
        super().__init__(message)
        self.message = message
        self.exit_code = exit_code


# ---------------------------------------------------------------------------
# Dataclass
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class Config:
    token: str
    channel_id: int
    guild_id: int | None
    interval: float
    interval_clamped: bool
    fish_command: str
    verify_command: str
    verify_option: str
    client_profile: str
    identity_api: str
    ocr_api_key: str
    local_ocr: bool
    no_ocr: bool
    log_level: str
    stats_file: Path
    log_file: Path
    captcha_dump_dir: Path | None
    max_casts_per_hour: int
    break_every_min: int
    break_every_max: int
    break_seconds_min: float
    break_seconds_max: float
    once: bool
    max_casts: int | None
    dry_run: bool
    verbose: bool
    list_commands: bool
    dump_messages: bool
    stats_save_interval: float = STATS_SAVE_INTERVAL


@dataclass(slots=True)
class CommandRef:
    name: str
    application_id: str
    id: str
    version: str
    guild_id: str | None = None
    app_name: str = ""
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class ClientIdentity:
    """Identitas klien (UA, client hints, X-Super-Properties) untuk REST + gateway."""

    profile: str
    properties: dict[str, Any] = field(default_factory=dict)
    encoded: str = ""
    rest_headers: dict[str, str] = field(default_factory=dict)
    platform: str = "Windows"
    major_version: int = 136
    gateway_extra: dict[str, Any] = field(default_factory=dict)
    browser: str = ""
    source: str = "off"


@dataclass(slots=True)
class ImageRef:
    url: str
    filename: str
    content_type: str | None = None


@dataclass(slots=True)
class OCRResult:
    local_text: str = ""
    engine2_text: str = ""
    engine1_text: str = ""
    errors: list[str] = field(default_factory=list)
    duration_ms: float = 0.0
    attempted: bool = False

    def texts(self) -> list[str]:
        out: list[str] = []
        for value in (self.local_text, self.engine2_text, self.engine1_text):
            if value and value.strip():
                out.append(value)
        return out


@dataclass(slots=True)
class CandidateBundle:
    message_text: str
    base_candidates: list[str] = field(default_factory=list)
    expanded: list[str] = field(default_factory=list)
    ocr_results: list[OCRResult] = field(default_factory=list)
    images: list[tuple[ImageRef, bytes]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    dump_path: Path | None = None


@dataclass(slots=True)
class Stats:
    casts_sent: int = 0
    cooldowns_seen: int = 0
    captchas_seen: int = 0
    captchas_solved: int = 0
    captchas_failed: int = 0
    regen_used: int = 0
    http_429: int = 0
    reconnects: int = 0
    uptime_s: float = 0.0
    avg_ocr_ms: float = 0.0

    def to_dict(self) -> dict[str, int | float]:
        return {
            "casts_sent": int(self.casts_sent),
            "cooldowns_seen": int(self.cooldowns_seen),
            "captchas_seen": int(self.captchas_seen),
            "captchas_solved": int(self.captchas_solved),
            "captchas_failed": int(self.captchas_failed),
            "regen_used": int(self.regen_used),
            "http_429": int(self.http_429),
            "reconnects": int(self.reconnects),
            "uptime_s": round(float(self.uptime_s), 1),
            "avg_ocr_ms": round(float(self.avg_ocr_ms), 2),
        }

    def save(self, path: Path) -> None:
        """Tulis statistik secara atomik (tmp file + os.replace)."""
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = path.with_name(path.name + ".tmp")
        tmp_path.write_text(json.dumps(self.to_dict(), indent=2), encoding="utf-8")
        os.replace(tmp_path, path)


# ---------------------------------------------------------------------------
# Helper parsing env / argumen
# ---------------------------------------------------------------------------


def _env_str(name: str, default: str = "") -> str:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip()


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw.strip())
    except ValueError as exc:
        raise ConfigError(f"{name} harus berupa angka (float), dapat {raw!r}.") from exc


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw.strip())
    except ValueError as exc:
        raise ConfigError(f"{name} harus berupa angka bulat (int), dapat {raw!r}.") from exc


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    value = raw.strip().lower()
    if value in {"1", "true", "yes", "on"}:
        return True
    if value in {"0", "false", "no", "off"}:
        return False
    raise ConfigError(f"{name} harus 0/1 (atau true/false), dapat {raw!r}.")


def _snowflake_arg(value: str) -> int:
    text = str(value).strip()
    if not text.isdigit() or int(text) <= 0:
        raise argparse.ArgumentTypeError(f"ID Discord harus berupa angka snowflake positif, dapat {value!r}")
    return int(text)


def _positive_int_arg(value: str) -> int:
    try:
        number = int(str(value).strip())
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"harus angka bulat positif, dapat {value!r}") from exc
    if number <= 0:
        raise argparse.ArgumentTypeError(f"harus angka bulat positif (> 0), dapat {value!r}")
    return number


def _parse_optional_snowflake(raw: str, name: str) -> int | None:
    text = raw.strip()
    if not text or text == "0":
        return None
    if not text.isdigit() or int(text) <= 0:
        raise ConfigError(f"{name} harus berupa angka snowflake positif, dapat {raw!r}.")
    return int(text)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="vf_autofish_v2.py",
        description=(
            "Auto-fishing untuk bot Discord Virtual Fisher (discord.py-self). "
            "Kirim /fish via raw HTTP interaction, selesaikan captcha lewat /verify, "
            "dengan stats, logging file, dry-run, dan fallback prefix command."
        ),
        epilog=(
            "Contoh:\n"
            "  DISCORD_TOKEN=YOUR_DISCORD_TOKEN VF_CHANNEL_ID=YOUR_CHANNEL_ID python vf_autofish_v2.py\n"
            "  python vf_autofish_v2.py --once --dry-run\n"
            "  python vf_autofish_v2.py --max-casts 50 --interval 4.0 --verbose\n"
            "  python vf_autofish_v2.py --list-commands\n"
            "  python vf_autofish_v2.py --dump-captcha captcha_dumps\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--channel-id", type=_snowflake_arg, default=None, metavar="ID",
                        help="override VF_CHANNEL_ID")
    parser.add_argument("--guild-id", type=_snowflake_arg, default=None, metavar="ID",
                        help="override VF_GUILD_ID (kosong = DM, payload tanpa guild_id)")
    parser.add_argument("--interval", type=float, default=None, metavar="DETIK",
                        help="override VF_FISH_INTERVAL (di-clamp 2.0-15.0)")
    parser.add_argument("--client-profile", default=None, metavar="PROFILE",
                        help="override VF_CLIENT_PROFILE (mis. discord-desktop-ptb-windows, chrome-windows, off)")
    parser.add_argument("--identity-api", default=None, metavar="URL",
                        help="override VF_IDENTITY_API (kosong/off = tanpa API, pakai fallback lokal)")
    parser.add_argument("--once", action="store_true", help="satu cast lalu exit")
    parser.add_argument("--max-casts", type=_positive_int_arg, default=None, metavar="N",
                        help="berhenti setelah N cast")
    parser.add_argument("--dry-run", action="store_true",
                        help="tidak mengirim POST interaction / pesan apa pun; log payload saja")
    parser.add_argument("--verbose", action="store_true", help="log level DEBUG")
    parser.add_argument("--stats-file", default=None, metavar="PATH", help="override VF_STATS_FILE")
    parser.add_argument("--log-file", default=None, metavar="PATH", help="override VF_LOG_FILE")
    parser.add_argument("--dump-captcha", default=None, metavar="DIR",
                        help="simpan gambar captcha + .txt (OCR & kandidat) ke DIR")
    parser.add_argument("--no-ocr", action="store_true", help="matikan OCR gambar (hanya captcha teks)")
    parser.add_argument("--list-commands", action="store_true",
                        help="cetak daftar application command yang ketemu lalu exit")
    parser.add_argument("--dump-messages", action="store_true",
                        help="log JSON mentah pesan bot di channel (untuk debug Components V2 / format captcha)")
    parser.add_argument("--version", action="version", version=f"vf_autofish {VERSION}")
    return parser


def build_config(args: argparse.Namespace) -> Config:
    """Gabungkan env + CLI menjadi Config; raise ConfigError untuk nilai tidak valid."""
    token = _env_str("DISCORD_TOKEN")
    if not token:
        raise ConfigError(
            "DISCORD_TOKEN belum di-set. Export env DISCORD_TOKEN (token akun Discord kamu) lalu jalankan lagi."
        )

    if args.channel_id is not None:
        channel_id = int(args.channel_id)
    else:
        raw_channel = _env_str("VF_CHANNEL_ID")
        if not raw_channel:
            raise ConfigError(
                "VF_CHANNEL_ID belum di-set. Set env VF_CHANNEL_ID=<id channel> "
                "atau pakai opsi --channel-id <id>."
            )
        if not raw_channel.isdigit() or int(raw_channel) <= 0:
            raise ConfigError(f"VF_CHANNEL_ID harus berupa angka snowflake positif, dapat {raw_channel!r}.")
        channel_id = int(raw_channel)

    if args.guild_id is not None:
        guild_id: int | None = int(args.guild_id)
    else:
        guild_id = _parse_optional_snowflake(_env_str("VF_GUILD_ID"), "VF_GUILD_ID")

    if args.interval is not None:
        interval_raw = float(args.interval)
    else:
        interval_raw = _env_float("VF_FISH_INTERVAL", DEFAULT_INTERVAL)
    interval = min(MAX_INTERVAL, max(MIN_INTERVAL, interval_raw))
    interval_clamped = abs(interval - interval_raw) > 1e-9

    fish_command = _env_str("VF_FISH_COMMAND", DEFAULT_FISH_COMMAND) or DEFAULT_FISH_COMMAND
    verify_command = _env_str("VF_VERIFY_COMMAND", DEFAULT_VERIFY_COMMAND) or DEFAULT_VERIFY_COMMAND
    verify_option = _env_str("VF_VERIFY_OPTION", DEFAULT_VERIFY_OPTION) or DEFAULT_VERIFY_OPTION
    if args.client_profile:
        client_profile = args.client_profile.strip()
    else:
        client_profile = _env_str("VF_CLIENT_PROFILE", DEFAULT_CLIENT_PROFILE) or DEFAULT_CLIENT_PROFILE
    if args.identity_api is not None:
        identity_api = args.identity_api.strip()
    else:
        identity_api = _env_str("VF_IDENTITY_API", DEFAULT_IDENTITY_API)

    ocr_api_key = _env_str("OCR_API_KEY")
    local_ocr = _env_bool("VF_LOCAL_OCR", False)
    no_ocr = bool(args.no_ocr)

    if args.verbose:
        log_level = "DEBUG"
    else:
        log_level = (_env_str("LOG_LEVEL", "INFO") or "INFO").upper()
        if log_level == "WARN":
            log_level = "WARNING"
        if log_level not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raise ConfigError(
                f"LOG_LEVEL tidak dikenal: {log_level!r}. Pakai DEBUG/INFO/WARNING/ERROR/CRITICAL."
            )

    stats_raw = args.stats_file if args.stats_file else (_env_str("VF_STATS_FILE", DEFAULT_STATS_FILE) or DEFAULT_STATS_FILE)
    log_raw = args.log_file if args.log_file else (_env_str("VF_LOG_FILE", DEFAULT_LOG_FILE) or DEFAULT_LOG_FILE)

    dump_raw = args.dump_captcha if args.dump_captcha else _env_str("VF_CAPTCHA_DUMP_DIR")
    dump_clean = dump_raw.strip() if dump_raw else ""
    captcha_dump_dir: Path | None = None if (not dump_clean or dump_clean == "0") else Path(dump_clean)

    max_per_hour = _env_int("VF_MAX_CASTS_PER_HOUR", DEFAULT_MAX_CASTS_PER_HOUR)
    if max_per_hour < 0:
        raise ConfigError("VF_MAX_CASTS_PER_HOUR tidak boleh negatif (0 = off).")

    break_every_min = _env_int("VF_BREAK_EVERY_MIN", DEFAULT_BREAK_EVERY_MIN)
    break_every_max = _env_int("VF_BREAK_EVERY_MAX", DEFAULT_BREAK_EVERY_MAX)
    if break_every_min < 1 or break_every_max < 1:
        raise ConfigError("VF_BREAK_EVERY_MIN / VF_BREAK_EVERY_MAX minimal 1.")
    if break_every_min > break_every_max:
        break_every_min, break_every_max = break_every_max, break_every_min

    break_seconds_min = _env_float("VF_BREAK_SECONDS_MIN", DEFAULT_BREAK_SECONDS_MIN)
    break_seconds_max = _env_float("VF_BREAK_SECONDS_MAX", DEFAULT_BREAK_SECONDS_MAX)
    if break_seconds_min < 0.0 or break_seconds_max < 0.0:
        raise ConfigError("VF_BREAK_SECONDS_MIN / VF_BREAK_SECONDS_MAX tidak boleh negatif.")
    if break_seconds_min > break_seconds_max:
        break_seconds_min, break_seconds_max = break_seconds_max, break_seconds_min

    max_casts: int | None = int(args.max_casts) if args.max_casts is not None else None
    once = bool(args.once)
    if once:
        max_casts = 1

    return Config(
        token=token,
        channel_id=channel_id,
        guild_id=guild_id,
        interval=interval,
        interval_clamped=interval_clamped,
        fish_command=fish_command,
        verify_command=verify_command,
        verify_option=verify_option,
        client_profile=client_profile,
        identity_api=identity_api,
        ocr_api_key=ocr_api_key,
        local_ocr=local_ocr,
        no_ocr=no_ocr,
        log_level=log_level,
        stats_file=Path(stats_raw),
        log_file=Path(log_raw),
        captcha_dump_dir=captcha_dump_dir,
        max_casts_per_hour=max_per_hour,
        break_every_min=break_every_min,
        break_every_max=break_every_max,
        break_seconds_min=break_seconds_min,
        break_seconds_max=break_seconds_max,
        once=once,
        max_casts=max_casts,
        dry_run=bool(args.dry_run),
        verbose=bool(args.verbose),
        list_commands=bool(args.list_commands),
        dump_messages=bool(args.dump_messages) or _env_bool("VF_DUMP_MESSAGES", False),
    )


# ---------------------------------------------------------------------------
# Helper murni: teks, regex, kandidat captcha
# ---------------------------------------------------------------------------


def _short(text: str, limit: int = 200) -> str:
    collapsed = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(collapsed) <= limit:
        return collapsed
    return collapsed[: max(0, limit - 3)] + "..."


def is_valid_code(code: str) -> bool:
    return bool(code) and bool(RE_VALID_CODE.fullmatch(code))


def parse_retry_after(headers: Mapping[str, str], body_text: str = "") -> float:
    """Ambil Retry-After dari header (detik / HTTP-date) atau body JSON Discord (detik)."""
    candidates: list[float] = []
    raw_header = ""
    for key, value in headers.items():
        if key.lower() == "retry-after":
            raw_header = str(value).strip()
            break
    if raw_header:
        try:
            candidates.append(float(raw_header))
        except ValueError:
            try:
                dt = email.utils.parsedate_to_datetime(raw_header)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                candidates.append((dt - datetime.now(timezone.utc)).total_seconds())
            except (TypeError, ValueError):
                pass
    if body_text:
        try:
            payload = json.loads(body_text)
            if isinstance(payload, dict):
                value = payload.get("retry_after")
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    candidates.append(float(value))
        except (json.JSONDecodeError, TypeError):
            pass
    positive = [value for value in candidates if value > 0]
    return max(positive) if positive else 0.0


def parse_cooldown_seconds(text: str) -> float | None:
    """Parse pesan cooldown bot. Return None bila bukan pesan cooldown.

    Nilai kembali 0.0 berarti pesan cooldown tanpa angka (pakai interval dasar).
    """
    if not text:
        return None
    if not RE_COOLDOWN_HINT.search(text):
        return None
    best = 0.0
    found = False
    for match in RE_SECONDS.finditer(text):
        with contextlib.suppress(ValueError):
            best = max(best, float(match.group(1)))
            found = True
    for match in RE_MINUTES.finditer(text):
        with contextlib.suppress(ValueError):
            best = max(best, float(match.group(1)) * 60.0)
            found = True
    if not found:
        return 0.0
    return best


def _looks_like_free_code(token: str) -> bool:
    """Filter token bebas di teks pesan: hanya terima yang 'mirip kode' (ada angka, atau ALLCAPS).

    Kata biasa seperti 'result', 'source', 'active', 'case' tidak lolos; kode yang
    dilabeli (Code: **yL3j** / /verify `yL3j`) dan teks OCR (aggressive=True) tetap lolos.
    """
    if not token:
        return False
    has_digit = any(ch.isdigit() for ch in token)
    has_alpha = any(ch.isalpha() for ch in token)
    if has_digit and has_alpha:
        return True
    if token.isdigit():
        return True
    return has_alpha and token.isupper()


def extract_candidates_from_text(text: str, *, aggressive: bool = False) -> list[str]:
    """Ambil kandidat kode captcha (belum di-expand) dari teks: code block, label, token.

    aggressive=True dipakai untuk teks hasil OCR (semua token non-stopword diterima).
    """
    if not text:
        return []
    found: list[str] = []

    def add(raw: str) -> None:
        code = re.sub(r"\s+", "", raw or "")
        if is_valid_code(code) and code not in found:
            found.append(code)

    # 1) Fenced code block: bisa berisi kode langsung atau baris bahasa + kode.
    for block in RE_FENCED_BLOCK.findall(text):
        cleaned = block.strip()
        if not cleaned:
            continue
        add(cleaned)
        for line in cleaned.splitlines():
            add(line.strip())
        for token in RE_TOKEN_4_6.findall(cleaned):
            if token.lower() not in STOPWORDS:
                add(token)

    # 2) Label eksplisit: "code: AB12", "answer is Xy9Z", "verify answer: Qw12".
    for match in RE_LABELED_CODE.finditer(text):
        token = match.group(1)
        if token.lower() in STOPWORDS:
            continue
        add(token)

    # 3) Token bebas 4-6 karakter alfanumerik yang bukan kata umum (dan mirip kode).
    for match in RE_TOKEN_4_6.finditer(text):
        token = match.group(0)
        if token.lower() in STOPWORDS:
            continue
        if not aggressive and not _looks_like_free_code(token):
            continue
        add(token)

    return found


def _apply_confusion(base: str, mapping: Mapping[str, tuple[str, ...]], cap: int) -> list[str]:
    """Hasilkan kombinasi substitusi konfusi untuk satu base (termasuk base itu sendiri)."""
    variants: list[str] = [""]
    for ch in base:
        options = (ch, *mapping.get(ch, ()))
        if len(options) == 1:
            variants = [prefix + ch for prefix in variants]
            continue
        new_variants: list[str] = []
        stop = False
        for prefix in variants:
            for option in options:
                new_variants.append(prefix + option)
                if len(new_variants) >= cap:
                    stop = True
                    break
            if stop:
                break
        variants = new_variants
    return variants


def expand_candidates(base_codes: Iterable[str], limit: int = MAX_CANDIDATES) -> list[str]:
    """Expand kandidat: buang spasi, UPPER/lower, peta konfusi -> urutan unik."""
    result: list[str] = []
    seen: set[str] = set()

    def push(code: str) -> bool:
        if len(result) >= limit:
            return False
        if code and code not in seen and is_valid_code(code):
            seen.add(code)
            result.append(code)
        return len(result) < limit

    for raw in base_codes:
        compact = re.sub(r"\s+", "", str(raw or ""))
        if not compact or not is_valid_code(compact):
            continue
        if not push(compact):
            break
        upper = compact.upper()
        lower = compact.lower()
        if not push(upper) or not push(lower):
            break
        stopped = False
        for base, mapping in (
            (upper, CONFUSION_MAP),
            (lower, FORWARD_CONFUSION_LOWER),
            (upper, REVERSE_CONFUSION_MAP),
        ):
            for variant in _apply_confusion(base, mapping, MAX_CANDIDATE_VARIANTS_PER_BASE):
                if not push(variant):
                    stopped = True
                    break
            if stopped:
                break
        if stopped or len(result) >= limit:
            break
    return result


def _message_author_text(msg: Any) -> str:
    author = getattr(msg, "author", None)
    if author is None:
        return "?"
    name = getattr(author, "name", None) or getattr(author, "display_name", None) or "?"
    return str(name)


_RAW_MESSAGE_CACHE: "OrderedDict[str, dict[str, Any]]" = OrderedDict()


def _remember_raw_message(data: Mapping[str, Any]) -> None:
    message_id = str(data.get("id") or "")
    if not message_id:
        return
    _RAW_MESSAGE_CACHE[message_id] = dict(data)
    _RAW_MESSAGE_CACHE.move_to_end(message_id)
    while len(_RAW_MESSAGE_CACHE) > RAW_MESSAGE_CACHE_MAX:
        _RAW_MESSAGE_CACHE.popitem(last=False)


def _get_raw_message(msg: Any) -> dict[str, Any] | None:
    message_id = getattr(msg, "id", None)
    if message_id is None:
        return None
    return _RAW_MESSAGE_CACHE.get(str(message_id))


def _walk_raw_components(component: Any, texts: list[str], images: list[ImageRef]) -> None:
    """Telusuri components mentah (termasuk Components V2: TextDisplay/Container/Section/MediaGallery/Thumbnail)."""
    if isinstance(component, list):
        for item in component:
            _walk_raw_components(item, texts, images)
        return
    if not isinstance(component, dict):
        return
    ctype = component.get("type")
    if ctype == 10:  # TextDisplay
        content = component.get("content")
        if isinstance(content, str) and content.strip():
            texts.append(content)
        return
    if ctype in (11, 13):  # Thumbnail / MediaGallery
        items = component.get("items") if ctype == 13 else [component]
        if isinstance(items, list):
            for item in items:
                if not isinstance(item, dict):
                    continue
                description = item.get("description")
                if isinstance(description, str) and description.strip():
                    texts.append(description)
                media = item.get("media")
                url = media.get("url") if isinstance(media, dict) else None
                if isinstance(url, str) and url:
                    images.append(ImageRef(url=url, filename="component_media.png", content_type="image/png"))
        return
    if ctype == 12:  # Section: text children + accessory thumbnail
        _walk_raw_components(component.get("components") or [], texts, images)
        accessory = component.get("accessory")
        if isinstance(accessory, dict) and accessory.get("type") == 11:
            _walk_raw_components([accessory], texts, images)
        return
    if ctype == 17:  # Container (Components V2 wrapper)
        _walk_raw_components(component.get("components") or [], texts, images)
        return
    if ctype == 19:  # File component (Components V2)
        file_obj = component.get("file")
        if isinstance(file_obj, dict):
            url = file_obj.get("url")
            filename = str(file_obj.get("filename") or "file_component.png")
            if isinstance(url, str) and url and _is_image_filename(filename, None):
                images.append(ImageRef(url=url, filename=filename, content_type=None))
        return
    # Fallback generik: komponen tak dikenal yang punya anak components.
    children = component.get("components")
    if isinstance(children, list):
        _walk_raw_components(children, texts, images)


def _raw_components_parts(components: Any) -> tuple[list[str], list[ImageRef]]:
    texts: list[str] = []
    images: list[ImageRef] = []
    _walk_raw_components(components or [], texts, images)
    return texts, images


def _raw_embed_parts(embed: Any) -> list[str]:
    if not isinstance(embed, dict):
        return []
    out: list[str] = []
    for key in ("title", "description", "url"):
        value = embed.get(key)
        if value:
            out.append(str(value))
    for field_item in embed.get("fields") or []:
        if isinstance(field_item, dict):
            for key in ("name", "value"):
                value = field_item.get(key)
                if value:
                    out.append(str(value))
    footer = embed.get("footer")
    if isinstance(footer, dict) and footer.get("text"):
        out.append(str(footer["text"]))
    return out


def collect_message_text(msg: Any) -> str:
    """Gabungkan seluruh sumber teks pesan: content, embed, caption attachment, + raw Components V2."""
    parts: list[str] = []
    content = getattr(msg, "content", None)
    if content:
        parts.append(str(content))
    for embed in getattr(msg, "embeds", None) or []:
        for attr in ("title", "description", "url"):
            value = getattr(embed, attr, None)
            if value:
                parts.append(str(value))
        for embed_field in getattr(embed, "fields", None) or []:
            name = getattr(embed_field, "name", None)
            value = getattr(embed_field, "value", None)
            if name:
                parts.append(str(name))
            if value:
                parts.append(str(value))
        footer = getattr(embed, "footer", None)
        footer_text = getattr(footer, "text", None) if footer is not None else None
        if footer_text:
            parts.append(str(footer_text))
    for attachment in getattr(msg, "attachments", None) or []:
        description = getattr(attachment, "description", None)
        if description:
            parts.append(str(description))
        filename = getattr(attachment, "filename", None)
        if filename:
            parts.append(Path(str(filename)).stem)
    raw = _get_raw_message(msg)
    if raw is not None:
        if not content:
            raw_content = raw.get("content")
            if isinstance(raw_content, str) and raw_content.strip():
                parts.append(raw_content)
        if not (getattr(msg, "embeds", None) or []):
            for embed in raw.get("embeds") or []:
                parts.extend(_raw_embed_parts(embed))
        component_texts, _ = _raw_components_parts(raw.get("components"))
        parts.extend(component_texts)
    return "\n".join(parts)


def _is_image_filename(filename: str, content_type: str | None) -> bool:
    if content_type and str(content_type).lower().startswith("image/"):
        return True
    suffix = Path(filename or "").suffix.lower()
    return suffix in IMAGE_EXTENSIONS


def find_images(msg: Any) -> list[ImageRef]:
    """Kumpulkan attachment gambar + embed image/thumbnail dari pesan."""
    images: list[ImageRef] = []
    for attachment in getattr(msg, "attachments", None) or []:
        url = getattr(attachment, "url", None) or getattr(attachment, "proxy_url", None)
        if not url:
            continue
        filename = str(getattr(attachment, "filename", None) or "attachment.png")
        content_type = getattr(attachment, "content_type", None)
        if _is_image_filename(filename, content_type):
            images.append(
                ImageRef(
                    url=str(url),
                    filename=filename,
                    content_type=str(content_type) if content_type else None,
                )
            )
    for embed in getattr(msg, "embeds", None) or []:
        image = getattr(embed, "image", None)
        image_url = getattr(image, "url", None) if image is not None else None
        if image_url:
            images.append(ImageRef(url=str(image_url), filename="embed_image.png", content_type="image/png"))
            continue
        thumbnail = getattr(embed, "thumbnail", None)
        thumb_url = getattr(thumbnail, "url", None) if thumbnail is not None else None
        if thumb_url:
            images.append(ImageRef(url=str(thumb_url), filename="embed_thumbnail.png", content_type="image/png"))
    raw = _get_raw_message(msg)
    if raw is not None:
        if not (getattr(msg, "attachments", None) or []):
            for attachment in raw.get("attachments") or []:
                if not isinstance(attachment, dict):
                    continue
                att_url = attachment.get("url") or attachment.get("proxy_url")
                att_name = str(attachment.get("filename") or "attachment.png")
                att_type = attachment.get("content_type")
                if att_url and _is_image_filename(att_name, str(att_type) if att_type else None):
                    images.append(
                        ImageRef(url=str(att_url), filename=att_name, content_type=str(att_type) if att_type else None)
                    )
        if not (getattr(msg, "embeds", None) or []):
            for raw_embed in raw.get("embeds") or []:
                if not isinstance(raw_embed, dict):
                    continue
                for key in ("image", "thumbnail"):
                    media = raw_embed.get(key)
                    media_url = media.get("url") if isinstance(media, dict) else None
                    if media_url:
                        images.append(
                            ImageRef(url=str(media_url), filename=f"embed_{key}.png", content_type="image/png")
                        )
                        break
        _, component_images = _raw_components_parts(raw.get("components"))
        images.extend(component_images)
    unique: list[ImageRef] = []
    seen_urls: set[str] = set()
    for image in images:
        if image.url not in seen_urls:
            seen_urls.add(image.url)
            unique.append(image)
    return unique


def is_bot_author(msg: Any) -> bool:
    author = getattr(msg, "author", None)
    if author is None:
        return False
    if bool(getattr(author, "bot", False)):
        return True
    for attr in ("name", "display_name", "global_name"):
        value = getattr(author, attr, None)
        if value and "fisher" in str(value).lower():
            return True
    return False


def is_ban_message(msg: Any) -> bool:
    return bool(RE_BAN.search(collect_message_text(msg)))


def is_captcha_message(msg: Any) -> bool:
    """True bila pesan bot adalah captcha (keyword captcha ATAU gambar + code/answer)."""
    if not is_bot_author(msg):
        return False
    text = collect_message_text(msg)
    has_image = bool(find_images(msg))
    keyword = bool(RE_CAPTCHA_KEYWORD.search(text))
    if not has_image:
        if not keyword:
            return False
        # Abaikan pesan konfirmasi sukses seperti "Verification successful" / "Thanks for verifying".
        if (
            RE_SUCCESS.search(text)
            and not RE_FAIL.search(text)
            and not RE_LABELED_CODE.search(text)
            and not RE_CODE_BLOCK.search(text)
        ):
            return False
        return True
    return keyword or bool(RE_CODE_HINT.search(text))


def captcha_message_has_challenge(msg: Any) -> bool:
    """True bila pesan captcha memuat challenge baru: gambar, code block, atau kode berlabel."""
    if find_images(msg):
        return True
    text = collect_message_text(msg)
    if RE_FENCED_BLOCK.search(text):
        return True
    for match in RE_LABELED_CODE.finditer(text):
        token = match.group(1)
        if token.lower() not in STOPWORDS and is_valid_code(token):
            return True
    return bool(extract_candidates_from_text(text))


def classify_verify_replies(messages: list[Any], sent_code: str = "") -> tuple[str, Any | None]:
    """Klasifikasi balasan bot setelah /verify.

    Return (verdict, captcha_message):
      success      -> captcha selesai (kata sukses, atau balasan bot non-captcha seperti hasil fish)
      fail         -> jawaban salah (kata gagal, atau pengingat captcha tanpa kode/gambar baru)
      new_captcha  -> bot mengirim challenge baru (kode berbeda / gambar) untuk dicoba
      unknown      -> tidak ada balasan sama sekali
    """
    texts: list[str] = []
    captcha_messages: list[Any] = []
    for msg in messages:
        if not is_bot_author(msg):
            continue
        texts.append(collect_message_text(msg))
        if is_captcha_message(msg):
            captcha_messages.append(msg)
    if not texts:
        return "unknown", None
    joined = "\n".join(texts)
    fail = bool(RE_FAIL.search(joined))
    success = bool(RE_SUCCESS.search(joined))

    challenge_msg: Any | None = None
    for candidate in reversed(captcha_messages):
        if not captcha_message_has_challenge(candidate):
            continue
        candidate_codes = extract_candidates_from_text(collect_message_text(candidate))
        has_image = bool(find_images(candidate))
        # Pesan yang hanya mengulang kode yang barusan dikirim bukan challenge baru.
        if not has_image and candidate_codes and sent_code and all(code == sent_code for code in candidate_codes):
            continue
        challenge_msg = candidate
        break

    if success and not fail:
        return "success", None
    if fail:
        if challenge_msg is not None:
            return "new_captcha", challenge_msg
        return "fail", None
    if challenge_msg is not None:
        return "new_captcha", challenge_msg
    if captcha_messages:
        # Pengingat "captcha masih aktif / gunakan /verify" tanpa kode atau gambar baru -> anggap gagal.
        return "fail", None
    # Balasan bot non-captcha dan bukan kata gagal (mis. hasil fish setelah verifikasi) -> selesai.
    return "success", None


def parse_command_index(raw: Any) -> dict[str, CommandRef]:
    """Parse response application-command-index -> {nama_command: CommandRef}."""
    if not isinstance(raw, dict):
        raise CommandIndexError("response command index bukan object JSON")
    app_names: dict[str, str] = {}
    for app in raw.get("applications") or []:
        if isinstance(app, dict) and app.get("id") is not None:
            app_names[str(app["id"])] = str(app.get("name") or "")

    commands_raw = raw.get("application_commands")
    if not isinstance(commands_raw, list):
        fallback_commands = raw.get("commands")
        commands_raw = fallback_commands if isinstance(fallback_commands, list) else []

    candidates: dict[str, list[tuple[int, CommandRef]]] = {}
    for item in commands_raw:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        cmd_type = item.get("type", 1)
        if not name or cmd_type not in (1, None):
            continue
        app_id = item.get("application_id")
        cmd_id = item.get("id")
        version = item.get("version")
        if app_id is None or cmd_id is None or version is None:
            continue
        gid = item.get("guild_id")
        app_name = app_names.get(str(app_id), "")
        ref = CommandRef(
            name=name,
            application_id=str(app_id),
            id=str(cmd_id),
            version=str(version),
            guild_id=str(gid) if gid is not None else None,
            app_name=app_name,
            raw=dict(item),
        )
        score = 0
        lowered = app_name.lower()
        if "fisher" in lowered:
            score += 10
        if "virtual" in lowered:
            score += 5
        if gid is not None:
            score += 2
        candidates.setdefault(name, []).append((score, ref))

    selected: dict[str, CommandRef] = {}
    for name, items in candidates.items():
        items.sort(key=lambda pair: pair[0], reverse=True)
        selected[name] = items[0][1]
    return selected


# ---------------------------------------------------------------------------
# Helper OCR / gambar
# ---------------------------------------------------------------------------


def _local_ocr_sync(image_bytes: bytes) -> str:
    """OCR lokal via pytesseract (dipanggil di thread). Raise bila pytesseract/tesseract tidak ada."""
    import pytesseract  # type: ignore[import-not-found]
    from PIL import Image, ImageOps

    with Image.open(io.BytesIO(image_bytes)) as image:
        gray = image.convert("L")
        if gray.width < 200 or gray.height < 80:
            gray = gray.resize((gray.width * 2, gray.height * 2))
        gray = ImageOps.autocontrast(gray)
        text = pytesseract.image_to_string(gray, config="--psm 7").strip()
        if not text:
            text = pytesseract.image_to_string(gray, config="--psm 6").strip()
    return text


def _image_to_png_data_uri(image_bytes: bytes) -> str:
    """Ubah bytes gambar menjadi data URI PNG base64 untuk OCR.Space."""
    if image_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        return "data:image/png;base64," + base64.b64encode(image_bytes).decode("ascii")
    try:
        from PIL import Image

        with Image.open(io.BytesIO(image_bytes)) as image:
            buffer = io.BytesIO()
            image.convert("RGB").save(buffer, format="PNG")
            return "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")
    except Exception:
        return "data:image/png;base64," + base64.b64encode(image_bytes).decode("ascii")


def _extension_for_image(filename: str, content_type: str | None, data: bytes) -> str:
    suffix = Path(filename or "").suffix.lower()
    if suffix in IMAGE_EXTENSIONS:
        return suffix
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith(b"GIF8"):
        return ".gif"
    ctype = (content_type or "").lower()
    if "jpeg" in ctype or "jpg" in ctype:
        return ".jpg"
    return ".png"


# ---------------------------------------------------------------------------
# Identitas klien (UA / client hints / X-Super-Properties)
# ---------------------------------------------------------------------------


def _identity_platform(profile: str) -> str:
    lowered = profile.lower()
    if "macos" in lowered or "mac" in lowered:
        return "macOS"
    if "android" in lowered:
        return "Android"
    if "ios" in lowered or "iphone" in lowered or "ipad" in lowered:
        return "iOS"
    if "linux" in lowered:
        return "Linux"
    return "Windows"


def _identity_major_version(properties: Mapping[str, Any]) -> int:
    match = re.match(r"(\d+)", str(properties.get("browser_version") or ""))
    if match:
        with contextlib.suppress(ValueError):
            return int(match.group(1))
    return 136


def _encode_xsp(properties: Mapping[str, Any]) -> str:
    compact = json.dumps(dict(properties), separators=(",", ":"), ensure_ascii=False)
    return base64.b64encode(compact.encode("utf-8")).decode("ascii")


def _fallback_browser_for_profile(profile: str) -> str:
    lowered = profile.lower()
    if "desktop" in lowered or "phoenix" in lowered:
        return "Discord Client"
    if "firefox" in lowered:
        return "Firefox"
    if "safari" in lowered:
        return "Safari"
    if "edge" in lowered:
        return "Edge"
    if "brave" in lowered:
        return "Brave"
    if "opera" in lowered:
        return "Opera"
    return "Chrome"


def build_fallback_identity(profile: str) -> ClientIdentity:
    """Identitas lokal minimal bila API identity tidak bisa dihubungi (browser dijamin cocok profil)."""
    platform = _identity_platform(profile)
    browser = _fallback_browser_for_profile(profile)
    lowered = profile.lower()
    if "canary" in lowered:
        release_channel = "canary"
    elif "ptb" in lowered:
        release_channel = "ptb"
    else:
        release_channel = "stable"
    if browser == "Discord Client":
        user_agent = (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) discord/1.0.0 Chrome/140.0.0.0 Electron/30.0.0 Safari/537.36"
        )
    else:
        user_agent = USER_AGENT
    properties: dict[str, Any] = {
        "os": platform,
        "browser": browser,
        "release_channel": release_channel,
        "client_version": "1.0.0",
        "os_version": "10.0",
        "system_locale": "en-US",
        "has_client_mods": False,
        "client_launch_id": str(uuid.uuid4()),
        "browser_user_agent": user_agent,
        "browser_version": "30.0.0" if browser == "Discord Client" else "140.0.0.0",
        "client_build_number": 0,
        "client_event_source": None,
        "client_app_state": "unfocused",
        "launch_signature": str(uuid.uuid4()),
        "client_heartbeat_session_id": str(uuid.uuid4()),
    }
    encoded = _encode_xsp(properties)
    rest_headers = {
        "User-Agent": user_agent,
        "X-Super-Properties": encoded,
        "Accept-Language": "en-US,en;q=0.9",
        "X-Discord-Locale": "en-US",
        "X-Debug-Options": "bugReporterEnabled",
    }
    return ClientIdentity(
        profile=profile,
        properties=properties,
        encoded=encoded,
        rest_headers=rest_headers,
        platform=platform,
        major_version=_identity_major_version(properties),
        gateway_extra={},
        browser=browser,
        source="fallback",
    )


def parse_client_identity(raw: Any, profile: str) -> ClientIdentity:
    """Parse response API identity (/api/v1/identity/{profile})."""
    if not isinstance(raw, dict):
        raise ValueError("response identity bukan object JSON")
    properties = raw.get("properties")
    if not isinstance(properties, dict) or not str(properties.get("browser") or "").strip():
        raise ValueError("response identity tidak punya properties.browser")
    encoded = raw.get("encoded")
    if not isinstance(encoded, str) or not encoded.strip():
        encoded = _encode_xsp(properties)
    raw_headers = raw.get("headers")
    rest_headers: dict[str, str] = {}
    if isinstance(raw_headers, dict):
        for key, value in raw_headers.items():
            if isinstance(key, str) and value is not None and key.lower() != "content-type":
                rest_headers[key] = str(value)
    profile_info = raw.get("profile") if isinstance(raw.get("profile"), dict) else {}
    profile_id = str(profile_info.get("id") or profile)
    platform = _identity_platform(profile_id)
    platform_raw = str(profile_info.get("platform") or "").lower()
    platform_map = {"windows": "Windows", "macos": "macOS", "linux": "Linux", "android": "Android", "ios": "iOS"}
    platform = platform_map.get(platform_raw, platform)
    gateway_extra: dict[str, Any] = {}
    raw_extra = raw.get("extra_gateway_properties")
    if isinstance(raw_extra, dict):
        gateway_extra.update(raw_extra)
    gateway_raw = raw.get("gateway") if isinstance(raw.get("gateway"), dict) else {}
    identify = gateway_raw.get("identify") if isinstance(gateway_raw.get("identify"), dict) else {}
    identify_d = identify.get("d") if isinstance(identify.get("d"), dict) else {}
    identify_props = identify_d.get("properties")
    if isinstance(identify_props, dict):
        for key, value in identify_props.items():
            if key != "browser":
                gateway_extra.setdefault(key, value)
    return ClientIdentity(
        profile=profile_id,
        properties=dict(properties),
        encoded=encoded,
        rest_headers=rest_headers,
        platform=platform,
        major_version=_identity_major_version(properties),
        gateway_extra=gateway_extra,
        browser=str(properties.get("browser")),
        source="api",
    )


async def fetch_client_identity(
    http: aiohttp.ClientSession,
    api_base: str,
    profile: str,
    timeout: float = IDENTITY_TIMEOUT,
) -> ClientIdentity:
    """GET {api_base}/{profile} dari API identity (tanpa token/cookie Discord)."""
    url = f"{api_base.rstrip('/')}/{quote(profile.strip(), safe='')}"
    last_error = "unknown"
    for attempt in range(1, IDENTITY_MAX_ATTEMPTS + 1):
        try:
            request_timeout = aiohttp.ClientTimeout(total=timeout, connect=min(HTTP_CONNECT_TIMEOUT, timeout))
            async with http.get(
                url,
                timeout=request_timeout,
                headers={"Accept": "application/json", "User-Agent": f"vf-autofish/{VERSION}"},
            ) as resp:
                status = resp.status
                body = await resp.text()
        except (aiohttp.ClientError, TimeoutError, OSError) as exc:
            last_error = repr(exc)
            if attempt < IDENTITY_MAX_ATTEMPTS:
                await asyncio.sleep(0.5 * attempt)
                continue
            break
        if status != 200:
            last_error = f"HTTP {status}: {_short(body, 160)}"
            if status >= 500 and attempt < IDENTITY_MAX_ATTEMPTS:
                await asyncio.sleep(0.5 * attempt)
                continue
            break
        try:
            data = json.loads(body)
        except json.JSONDecodeError as exc:
            last_error = f"JSON invalid: {exc}"
            break
        return parse_client_identity(data, profile)
    raise ValueError(f"gagal ambil identity {profile!r} dari {url}: {last_error}")


def _build_discord_headers(identity: ClientIdentity) -> Any:
    """Bikin discord.utils.Headers dari ClientIdentity untuk monkeypatch Headers.default."""
    if discord is None:
        raise RuntimeError("discord.py-self tidak tersedia")
    from discord import utils as discord_utils

    headers = discord_utils.Headers(
        platform=identity.platform,
        major_version=identity.major_version,
        super_properties=dict(identity.properties),
        encoded_super_properties=identity.encoded,
        extra_gateway_properties=dict(identity.gateway_extra),
    )
    hints: dict[str, str] = {}
    for key in ("Sec-CH-UA", "Sec-CH-UA-Mobile", "Sec-CH-UA-Platform", "Priority"):
        value = identity.rest_headers.get(key)
        if value:
            hints[key] = value
    if hints:
        # cached_property disimpan di __dict__ instance; ini mengganti client hints Chrome bawaan library.
        headers.__dict__["client_hints"] = hints
    return headers


# ---------------------------------------------------------------------------
# VFAutoFisher
# ---------------------------------------------------------------------------


class VFAutoFisher:
    """Mesin utama: HTTP interaction, gateway inbox, solver captcha, loop, stats."""

    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self.stats = Stats()
        self._http: aiohttp.ClientSession | None = None
        self._client: Any = None
        self._stop_event: asyncio.Event | None = None
        self._inbox: asyncio.Queue[Any] = asyncio.Queue(maxsize=INBOX_MAXSIZE)
        self._ready_event = asyncio.Event()
        self._commands_cache: dict[str, CommandRef] | None = None
        self._commands_fetched_at: float = 0.0
        self._cast_times: deque[float] = deque()
        self._cooldown_delay_override: float = 0.0
        self._rng = random.Random()
        self._casts_since_break = 0
        self._casts_until_break = self._rng.randint(cfg.break_every_min, cfg.break_every_max)
        self._session_id_fallback: str = ""
        self._identity: ClientIdentity | None = None
        self._identity_fetched_at: float = 0.0
        self._pending_captcha: Any | None = None
        self._last_captcha_counted_id: Any = None
        self._discord_headers_previous: Any = None
        self._discord_headers_patched = False
        self._last_uptime_tick = time.monotonic()
        self._ocr_total_ms: float = 0.0
        self._ocr_samples: int = 0
        self._load_stats()

    # -- lifecycle ---------------------------------------------------------

    async def setup_http(self) -> None:
        if self._http is not None and not self._http.closed:
            return
        timeout = aiohttp.ClientTimeout(
            total=HTTP_DEFAULT_TIMEOUT,
            connect=HTTP_CONNECT_TIMEOUT,
            sock_read=HTTP_DEFAULT_TIMEOUT,
        )
        self._http = aiohttp.ClientSession(
            timeout=timeout,
            headers={"User-Agent": USER_AGENT},
            connector=aiohttp.TCPConnector(limit=10),
        )

    async def close(self) -> None:
        self.restore_discord_identity_patch()
        if self._http is not None and not self._http.closed:
            with contextlib.suppress(Exception):
                await self._http.close()
        self._http = None

    def attach_client(self, client: Any) -> None:
        self._client = client

    def set_stop_event(self, stop_event: asyncio.Event) -> None:
        self._stop_event = stop_event

    def _raise_if_stopping(self) -> None:
        if self._stop_event is not None and self._stop_event.is_set():
            raise StopRequested()

    async def _sleep(self, seconds: float, stop_event: asyncio.Event | None = None) -> None:
        """Sleep yang bisa dibangunkan oleh stop_event (SIGINT)."""
        if seconds <= 0:
            return
        event = stop_event if stop_event is not None else self._stop_event
        if event is None:
            await asyncio.sleep(seconds)
            return
        if event.is_set():
            return
        try:
            await asyncio.wait_for(event.wait(), timeout=seconds)
        except TimeoutError:
            pass

    # -- stats -------------------------------------------------------------

    def _load_stats(self) -> None:
        path = self.cfg.stats_file
        if not path.exists():
            return
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            log.warning("stats file %s tidak bisa dibaca (%s); mulai dari nol", path, exc)
            return
        if not isinstance(raw, dict):
            log.warning("stats file %s bukan object JSON; mulai dari nol", path)
            return

        def get_int(key: str) -> int | None:
            value = raw.get(key)
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                return None
            return max(0, int(value))

        for key in (
            "casts_sent", "cooldowns_seen", "captchas_seen", "captchas_solved",
            "captchas_failed", "regen_used", "http_429", "reconnects",
        ):
            value = get_int(key)
            if value is not None:
                setattr(self.stats, key, value)
        uptime_val = raw.get("uptime_s")
        if isinstance(uptime_val, (int, float)) and not isinstance(uptime_val, bool):
            self.stats.uptime_s = max(0.0, float(uptime_val))
        avg_val = raw.get("avg_ocr_ms")
        if isinstance(avg_val, (int, float)) and not isinstance(avg_val, bool):
            self.stats.avg_ocr_ms = max(0.0, round(float(avg_val), 2))
            self._ocr_total_ms = self.stats.avg_ocr_ms
            self._ocr_samples = 1 if self.stats.avg_ocr_ms > 0 else 0
        log.info(
            "stats dimuat dari %s (casts_sent=%d captchas=%d/%d)",
            path, self.stats.casts_sent, self.stats.captchas_solved, self.stats.captchas_seen,
        )

    def _tick_uptime(self) -> None:
        now = time.monotonic()
        delta = now - self._last_uptime_tick
        self._last_uptime_tick = now
        if delta > 0:
            self.stats.uptime_s = round(self.stats.uptime_s + delta, 1)

    def save_stats(self) -> None:
        self._tick_uptime()
        try:
            self.stats.save(self.cfg.stats_file)
        except Exception as exc:
            log.error("gagal simpan stats ke %s: %s", self.cfg.stats_file, exc)

    def _record_ocr(self, duration_ms: float) -> None:
        self._ocr_total_ms += max(0.0, duration_ms)
        self._ocr_samples += 1
        self.stats.avg_ocr_ms = round(self._ocr_total_ms / max(1, self._ocr_samples), 2)

    async def stats_saver(self, stop_event: asyncio.Event) -> None:
        while not stop_event.is_set():
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=self.cfg.stats_save_interval)
            except TimeoutError:
                pass
            self.save_stats()
            log.debug("stats disimpan berkala ke %s", self.cfg.stats_file)

    # -- HTTP --------------------------------------------------------------

    def _api_headers(self) -> dict[str, str]:
        identity = self._identity
        if identity is None or not identity.encoded:
            return {
                "Authorization": self.cfg.token,
                "User-Agent": USER_AGENT,
                "Accept": "application/json",
                "X-Discord-Locale": "en-US",
            }
        headers: dict[str, str] = {key: value for key, value in identity.rest_headers.items() if value}
        headers["User-Agent"] = identity.rest_headers.get("User-Agent") or USER_AGENT
        headers["X-Super-Properties"] = identity.encoded
        headers["Authorization"] = self.cfg.token
        headers["Accept"] = "application/json"
        headers.setdefault("X-Discord-Locale", "en-US")
        return headers

    async def _request_json(
        self,
        method: str,
        url: str,
        *,
        json_body: Any = None,
        timeout: float = HTTP_INDEX_TIMEOUT,
        ok_statuses: tuple[int, ...] = (200, 201, 204),
        label: str = "request",
    ) -> tuple[int, Any, dict[str, str]]:
        """Request JSON ke Discord API dengan retry backoff, 429 Retry-After, 401/403 fatal."""
        if self._http is None:
            raise HTTPFailure(f"HTTP session belum dibuat ({label})")
        attempt = 0
        while True:
            attempt += 1
            self._raise_if_stopping()
            try:
                request_timeout = aiohttp.ClientTimeout(total=timeout, connect=min(HTTP_CONNECT_TIMEOUT, timeout))
                kwargs: dict[str, Any] = {"headers": self._api_headers(), "timeout": request_timeout}
                if json_body is not None:
                    kwargs["json"] = json_body
                async with self._http.request(method, url, **kwargs) as resp:
                    status = resp.status
                    headers = {str(k).lower(): str(v) for k, v in resp.headers.items()}
                    body_text = await resp.text()
            except (aiohttp.ClientError, TimeoutError, OSError) as exc:
                if attempt >= MAX_HTTP_ATTEMPTS:
                    raise HTTPFailure(f"error jaringan pada {label} setelah {attempt} attempt: {exc!r}") from exc
                await self._backoff_sleep(attempt, label, f"jaringan: {exc!r}")
                continue
            except StopRequested:
                raise
            except Exception as exc:
                if attempt >= MAX_HTTP_ATTEMPTS:
                    raise HTTPFailure(f"error tak terduga pada {label}: {exc!r}") from exc
                await self._backoff_sleep(attempt, label, f"error: {exc!r}")
                continue

            if status == 429:
                self.stats.http_429 += 1
                wait = max(MIN_429_WAIT, parse_retry_after(headers, body_text))
                log.warning(
                    "HTTP 429 pada %s (attempt %d/%d); tunggu %.2f s",
                    label, attempt, MAX_HTTP_ATTEMPTS, wait,
                )
                if attempt >= MAX_HTTP_ATTEMPTS:
                    raise HTTPFailure(f"HTTP 429 berulang pada {label} setelah {attempt} attempt", status=429)
                await self._sleep(wait)
                continue
            if status in (401, 403):
                raise AuthError(f"HTTP {status} pada {label}: {_short(body_text, 200)}")
            if status >= 500:
                if attempt >= MAX_HTTP_ATTEMPTS:
                    raise HTTPFailure(
                        f"HTTP {status} pada {label} setelah {attempt} attempt: {_short(body_text, 200)}",
                        status=status,
                    )
                await self._backoff_sleep(attempt, label, f"HTTP {status}")
                continue
            if status not in ok_statuses:
                raise HTTPStatusError(f"HTTP {status} pada {label}: {_short(body_text, 300)}", status=status)

            data: Any = None
            if body_text:
                try:
                    data = json.loads(body_text)
                except json.JSONDecodeError as exc:
                    if attempt >= MAX_HTTP_ATTEMPTS:
                        raise HTTPFailure(f"JSON invalid dari {label}: {exc}") from exc
                    await self._backoff_sleep(attempt, label, f"JSON invalid: {exc}")
                    continue
            return status, data, headers

    async def _backoff_sleep(self, attempt: int, label: str, reason: str) -> None:
        delay = min(HTTP_BACKOFF_MAX, HTTP_BACKOFF_BASE * (2 ** max(0, attempt - 1)))
        delay += self._rng.uniform(0.0, 0.5)
        log.warning("retry %s dalam %.2f s (attempt %d/%d, sebab: %s)", label, delay, attempt, MAX_HTTP_ATTEMPTS, reason)
        await self._sleep(delay)

    def _session_id(self) -> str:
        client = self._client
        ws = getattr(client, "ws", None) if client is not None else None
        session_id = getattr(ws, "session_id", None) if ws is not None else None
        if session_id:
            self._session_id_fallback = str(session_id)
            return str(session_id)
        if self._session_id_fallback:
            return self._session_id_fallback
        return uuid.uuid4().hex

    # -- identitas klien ---------------------------------------------------

    async def load_identity(self, *, force: bool = False) -> ClientIdentity:
        """Ambil identitas klien (UA + X-Super-Properties) sesuai VF_CLIENT_PROFILE."""
        if self._identity is not None and not force:
            return self._identity
        profile = (self.cfg.client_profile or DEFAULT_CLIENT_PROFILE).strip() or DEFAULT_CLIENT_PROFILE
        if profile.lower() in IDENTITY_DISABLED_PROFILES:
            self._identity = ClientIdentity(profile=profile, source="off")
            self._identity_fetched_at = time.monotonic()
            log.warning("client identity dimatikan (profile=%r); X-Super-Properties tidak dikirim", profile)
            return self._identity
        if self._http is None:
            await self.setup_http()
        api_base = (self.cfg.identity_api or "").strip()
        identity: ClientIdentity | None = None
        if api_base and api_base.lower() not in IDENTITY_DISABLED_PROFILES and self._http is not None:
            try:
                identity = await fetch_client_identity(self._http, api_base, profile)
            except Exception as exc:
                log.warning("gagal ambil client identity %r dari %s: %s", profile, api_base, exc)
        if identity is None:
            identity = build_fallback_identity(profile)
            log.warning(
                "memakai fallback client identity lokal: profile=%s browser=%r "
                "(pastikan token berasal dari klien yang sama; kalau tidak, set VF_CLIENT_PROFILE)",
                profile, identity.browser,
            )
        self._identity = identity
        self._identity_fetched_at = time.monotonic()
        log.info(
            "client identity: profile=%s browser=%r release=%s client_version=%s build=%s source=%s",
            identity.profile, identity.browser, identity.properties.get("release_channel"),
            identity.properties.get("client_version"), identity.properties.get("client_build_number"),
            identity.source,
        )
        return identity

    async def maybe_refresh_identity(self, client: Any) -> None:
        """Rotasi identitas (heartbeat session ID) tiap 30 menit; update headers REST + library."""
        identity = self._identity
        if identity is None or identity.source == "off" or not identity.encoded:
            return
        if time.monotonic() - self._identity_fetched_at < IDENTITY_REFRESH_INTERVAL:
            return
        self._identity_fetched_at = time.monotonic()
        api_base = (self.cfg.identity_api or "").strip()
        if self._http is None or not api_base or api_base.lower() in IDENTITY_DISABLED_PROFILES:
            return
        try:
            fresh = await fetch_client_identity(self._http, api_base, self.cfg.client_profile)
        except Exception as exc:
            log.debug("refresh client identity gagal: %s; pakai identitas lama", exc)
            return
        self._identity = fresh
        http_obj = getattr(client, "http", None)
        if http_obj is not None and discord is not None:
            with contextlib.suppress(Exception):
                http_obj.headers = _build_discord_headers(fresh)
        log.info(
            "client identity di-refresh: profile=%s heartbeat=%s",
            fresh.profile, fresh.properties.get("client_heartbeat_session_id"),
        )

    def install_discord_identity_patch(self) -> None:
        """Patch discord.utils.Headers.default supaya REST + gateway IDENTIFY pakai XSP kita."""
        if discord is None or self._discord_headers_patched:
            return
        identity = self._identity
        if identity is None or identity.source == "off" or not identity.encoded:
            log.info("patch identity discord.py-self dilewati (identity off/kosong)")
            return
        fisher = self
        utils_module = discord.utils
        previous_descriptor = utils_module.Headers.__dict__.get("default")
        self._discord_headers_previous = previous_descriptor

        async def _patched_default(cls: Any, session: Any = None, proxy: Any = None, proxy_auth: Any = None) -> Any:
            current = fisher._identity
            if current is not None and current.encoded:
                return _build_discord_headers(current)
            if previous_descriptor is not None:
                return await previous_descriptor.__get__(None, cls)(session, proxy, proxy_auth)
            raise RuntimeError("Headers.default asli tidak tersedia")

        utils_module.Headers.default = classmethod(_patched_default)  # type: ignore[assignment]
        self._discord_headers_patched = True
        log.info("patch discord.utils.Headers.default aktif (browser=%r)", identity.browser)

    def restore_discord_identity_patch(self) -> None:
        if discord is None or not self._discord_headers_patched:
            return
        with contextlib.suppress(Exception):
            discord.utils.Headers.default = self._discord_headers_previous  # type: ignore[assignment]
        self._discord_headers_patched = False
        self._discord_headers_previous = None

    # -- command index -----------------------------------------------------

    async def fetch_commands(self, *, force: bool = False) -> dict[str, CommandRef]:
        now = time.monotonic()
        if (
            not force
            and self._commands_cache is not None
            and (now - self._commands_fetched_at) < COMMAND_CACHE_TTL
        ):
            return self._commands_cache

        if self.cfg.guild_id is not None:
            urls = [f"{API_BASE}/guilds/{self.cfg.guild_id}/application-command-index"]
        else:
            urls = [
                f"{API_BASE}/channels/{self.cfg.channel_id}/application-command-index",
                f"{API_BASE}/users/@me/application-command-index",
            ]

        last_error: Exception | None = None
        got_response = False
        empty_result: dict[str, CommandRef] = {}
        for url in urls:
            try:
                _, data, _ = await self._request_json(
                    "GET", url, timeout=HTTP_INDEX_TIMEOUT, label="command-index"
                )
            except AuthError:
                raise
            except HTTPFailure as exc:
                last_error = exc
                log.warning("command index %s gagal: %s", url, exc)
                continue
            got_response = True
            try:
                refs = parse_command_index(data)
            except CommandIndexError as exc:
                last_error = exc
                log.warning("command index %s tidak bisa di-parse: %s", url, exc)
                continue
            if refs:
                self._commands_cache = refs
                self._commands_fetched_at = time.monotonic()
                log.debug("command index dimuat: %d command dari %s", len(refs), url)
                return refs
            empty_result = refs
        if got_response:
            self._commands_cache = empty_result
            self._commands_fetched_at = time.monotonic()
            return empty_result
        raise CommandIndexError(str(last_error) if last_error else "tidak ada endpoint command index yang berhasil")

    async def resolve_command(self, raw_name: str) -> CommandRef | None:
        raw = str(raw_name or "").strip()
        if not raw:
            return None
        if raw.startswith("/"):
            raw = raw[1:].strip()
        if not raw or not RE_SLASH_NAME.fullmatch(raw.lower()):
            # Prefix text (mis. "!fish") atau nama tidak valid -> bukan slash command.
            return None
        slash_name = raw.lower()
        try:
            commands = await self.fetch_commands()
        except AuthError:
            raise
        except CommandIndexError as exc:
            log.warning("tidak bisa ambil command index: %s", exc)
            return None
        ref = commands.get(slash_name)
        if ref is None and (time.monotonic() - self._commands_fetched_at) >= COMMAND_REFRESH_ON_MISS_AGE:
            try:
                commands = await self.fetch_commands(force=True)
            except AuthError:
                raise
            except CommandIndexError as exc:
                log.debug("refresh command index gagal: %s", exc)
                return None
            ref = commands.get(slash_name)
        return ref

    def print_commands(self, commands: Mapping[str, CommandRef]) -> None:
        header = f"{'NAMA':<24} {'APPLICATION_ID':<20} {'COMMAND_ID':<20} {'VERSION':<20} {'APP':<24} GUILD_ID"
        if not commands:
            print("Tidak ada application command yang ditemukan.")
            print(header)
            return
        print(f"Ditemukan {len(commands)} application command:")
        print(header)
        for name in sorted(commands):
            ref = commands[name]
            print(
                f"{ref.name:<24} {ref.application_id:<20} {ref.id:<20} "
                f"{ref.version:<20} {(ref.app_name or '-'):<24} {ref.guild_id or '-'}"
            )

    # -- payload & kirim ---------------------------------------------------

    def build_interaction_payload(self, ref: CommandRef, options: list[dict[str, Any]]) -> dict[str, Any]:
        """Payload POST /interactions tipe 2 (APPLICATION_COMMAND)."""
        data: dict[str, Any] = {
            "version": str(ref.version),
            "id": str(ref.id),
            "name": ref.name,
            "type": 1,
            "options": options,
            "attachments": [],
        }
        application_command: dict[str, Any] = dict(ref.raw) if ref.raw else {
            "id": str(ref.id),
            "type": 1,
            "application_id": str(ref.application_id),
            "version": str(ref.version),
            "name": ref.name,
            "options": [],
        }
        data["application_command"] = application_command
        payload: dict[str, Any] = {
            "type": 2,
            "application_id": str(ref.application_id),
            "channel_id": str(self.cfg.channel_id),
            "session_id": self._session_id(),
            "nonce": str(self._rng.getrandbits(63)),
            "data": data,
        }
        if self.cfg.guild_id is not None:
            payload["guild_id"] = str(self.cfg.guild_id)
        return payload

    async def _post_interaction(self, payload: dict[str, Any], label: str) -> None:
        await self._request_json(
            "POST",
            f"{API_BASE}/interactions",
            json_body=payload,
            timeout=HTTP_INTERACTION_TIMEOUT,
            ok_statuses=(200, 204),
            label=f"interaction:{label}",
        )

    def fish_prefix_text(self) -> str:
        command = self.cfg.fish_command.strip()
        if command.startswith("/"):
            command = command[1:].strip()
        return command or DEFAULT_FISH_COMMAND

    def verify_prefix_text(self, value: str) -> str:
        command = self.cfg.verify_command.strip()
        if command.startswith("/"):
            text_command = "/" + (command[1:].strip() or DEFAULT_VERIFY_COMMAND)
        elif command and not RE_SLASH_NAME.fullmatch(command.lower()):
            text_command = command
        else:
            text_command = "/" + (command or DEFAULT_VERIFY_COMMAND)
        return f"{text_command} {self.cfg.verify_option}:{value}"

    async def send_channel_text(self, text: str, label: str) -> None:
        """Fallback kirim pesan teks lewat channel.send(...) dengan retry."""
        if self.cfg.dry_run:
            log.info("DRY-RUN channel.send (%s) text=%r", label, text)
            return
        client = self._client
        if client is None:
            raise HTTPFailure(f"discord client belum siap untuk channel.send ({label})")
        if discord is None:
            raise HTTPFailure(f"discord.py-self tidak tersedia: {_DISCORD_IMPORT_ERROR}")

        last_error: str = "unknown"
        for attempt in range(1, MAX_HTTP_ATTEMPTS + 1):
            self._raise_if_stopping()
            try:
                channel = client.get_channel(self.cfg.channel_id)
                if channel is None:
                    channel = await asyncio.wait_for(
                        client.fetch_channel(self.cfg.channel_id),
                        timeout=min(HTTP_TEXT_SEND_TIMEOUT, 15.0),
                    )
                await channel.send(text)
                log.debug("channel.send (%s) terkirim: %r", label, _short(text, 80))
                return
            except AuthError:
                raise
            except discord.Forbidden as exc:
                raise AuthError(f"HTTP 403 pada channel.send ({label}): {exc}") from exc
            except discord.HTTPException as exc:
                status = getattr(exc, "status", None)
                if status in (401, 403):
                    raise AuthError(f"HTTP {status} pada channel.send ({label}): {exc}") from exc
                last_error = f"HTTPException status={status}: {exc}"
                if status == 429:
                    self.stats.http_429 += 1
                    retry_after = getattr(exc, "retry_after", None)
                    try:
                        wait = max(MIN_429_WAIT, float(retry_after) if retry_after is not None else 0.0)
                    except (TypeError, ValueError):
                        wait = MIN_429_WAIT
                    log.warning("channel.send 429 (%s); tunggu %.2f s", label, wait)
                    if attempt >= MAX_HTTP_ATTEMPTS:
                        break
                    await self._sleep(wait)
                    continue
                if isinstance(status, int) and 400 <= status < 500:
                    raise HTTPStatusError(f"HTTP {status} pada channel.send ({label}): {exc}", status=status)
                if attempt >= MAX_HTTP_ATTEMPTS:
                    break
                await self._backoff_sleep(attempt, f"channel.send:{label}", str(exc))
            except (aiohttp.ClientError, TimeoutError, OSError) as exc:
                last_error = repr(exc)
                if attempt >= MAX_HTTP_ATTEMPTS:
                    break
                await self._backoff_sleep(attempt, f"channel.send:{label}", last_error)
            except StopRequested:
                raise
            except Exception as exc:
                last_error = repr(exc)
                if attempt >= MAX_HTTP_ATTEMPTS:
                    break
                await self._backoff_sleep(attempt, f"channel.send:{label}", last_error)
        raise HTTPFailure(f"channel.send gagal ({label}): {last_error}")

    async def send_fish_command(self, stop_event: asyncio.Event) -> bool:
        """Kirim /fish (slash interaction) atau fallback prefix text. True = terkirim/ter-log."""
        self._raise_if_stopping()
        ref: CommandRef | None = None
        try:
            ref = await self.resolve_command(self.cfg.fish_command)
        except AuthError:
            raise
        except Exception as exc:
            log.warning("resolve command fish gagal: %s", exc)
            ref = None

        if ref is not None:
            payload = self.build_interaction_payload(ref, [])
            if self.cfg.dry_run:
                log.info("DRY-RUN POST /interactions (fish) payload=%s", json.dumps(payload, ensure_ascii=False))
                return True
            try:
                await self._post_interaction(payload, "fish")
                log.debug(
                    "POST /interactions fish terkirim (app=%s cmd=%s version=%s)",
                    ref.application_id, ref.id, ref.version,
                )
                return True
            except AuthError:
                raise
            except HTTPFailure as exc:
                log.error("gagal kirim /fish via interaction: %s", exc.message)
                return False

        text = self.fish_prefix_text()
        if self.cfg.dry_run:
            log.info("DRY-RUN channel.send (fish fallback) text=%r", text)
            return True
        try:
            await self.send_channel_text(text, "fish")
            log.info("slash fish tidak tersedia; pesan prefix %r terkirim", text)
            return True
        except AuthError:
            raise
        except HTTPFailure as exc:
            log.error("gagal kirim prefix %r: %s", text, exc.message)
            return False

    async def send_verify(self, value: str, stop_event: asyncio.Event) -> bool:
        """Kirim /verify <option>:<value> lewat interaction, fallback ke pesan teks."""
        self._raise_if_stopping()
        ref: CommandRef | None = None
        try:
            ref = await self.resolve_command(self.cfg.verify_command)
        except AuthError:
            raise
        except Exception as exc:
            log.warning("resolve command verify gagal: %s", exc)
            ref = None

        options = [{"name": self.cfg.verify_option, "type": 3, "value": str(value)}]
        if ref is not None:
            payload = self.build_interaction_payload(ref, options)
            if self.cfg.dry_run:
                log.info("DRY-RUN POST /interactions (verify) payload=%s", json.dumps(payload, ensure_ascii=False))
                return True
            try:
                await self._post_interaction(payload, "verify")
                log.debug("POST /interactions verify terkirim (value=%r)", value)
                return True
            except AuthError:
                raise
            except HTTPFailure as exc:
                log.error("gagal kirim /verify (%r): %s", value, exc.message)
                return False

        text = self.verify_prefix_text(str(value))
        if self.cfg.dry_run:
            log.info("DRY-RUN channel.send (verify fallback) text=%r", text)
            return True
        try:
            await self.send_channel_text(text, "verify")
            log.debug("fallback pesan verify terkirim: %r", text)
            return True
        except AuthError:
            raise
        except HTTPFailure as exc:
            log.error("gagal kirim verify fallback %r: %s", text, exc.message)
            return False

    # -- gateway callbacks -------------------------------------------------

    def handle_ready(self, client: Any) -> None:
        self._ready_event.set()
        user = getattr(client, "user", None)
        log.info(
            "gateway READY sebagai %s (id=%s, session_id=%s)",
            getattr(user, "name", "?"),
            getattr(user, "id", "?"),
            self._session_id(),
        )

    def handle_disconnect(self) -> None:
        self.stats.reconnects += 1
        log.warning("gateway disconnect; reconnects=%d", self.stats.reconnects)

    def handle_resumed(self) -> None:
        log.info("gateway resumed (session dipulihkan)")

    def handle_message(self, message: Any) -> None:
        channel = getattr(message, "channel", None)
        if getattr(channel, "id", None) != self.cfg.channel_id:
            return
        author = getattr(message, "author", None)
        if author is None:
            return
        client = self._client
        me = getattr(client, "user", None) if client is not None else None
        if me is not None and getattr(author, "id", None) == getattr(me, "id", None):
            return
        try:
            self._inbox.put_nowait(message)
        except asyncio.QueueFull:
            with contextlib.suppress(asyncio.QueueEmpty):
                self._inbox.get_nowait()
            with contextlib.suppress(asyncio.QueueFull):
                self._inbox.put_nowait(message)

    def handle_raw_event(self, raw: Any) -> None:
        """Simpan payload MESSAGE_CREATE mentah (Components V2 tidak diparse discord.py-self 2.1.0)."""
        try:
            if isinstance(raw, (bytes, bytearray)):
                raw_text = bytes(raw).decode("utf-8", "replace")
            elif isinstance(raw, str):
                raw_text = raw
            else:
                raw_text = ""
            if raw_text:
                if '"MESSAGE_CREATE"' not in raw_text and '"MESSAGE_UPDATE"' not in raw_text:
                    return
                payload = json.loads(raw_text)
            elif isinstance(raw, dict):
                payload = raw
            else:
                return
        except Exception:
            return
        if not isinstance(payload, dict):
            return
        event = payload.get("t")
        if event not in ("MESSAGE_CREATE", "MESSAGE_UPDATE"):
            return
        data = payload.get("d")
        if not isinstance(data, dict):
            return
        if str(data.get("channel_id") or "") != str(self.cfg.channel_id):
            return
        if event == "MESSAGE_UPDATE":
            message_id = str(data.get("id") or "")
            existing = _RAW_MESSAGE_CACHE.get(message_id)
            if isinstance(existing, dict):
                merged = dict(existing)
                merged.update(data)
                _remember_raw_message(merged)
            else:
                _remember_raw_message(data)
            return
        _remember_raw_message(data)
        if not self.cfg.dump_messages:
            return
        author = data.get("author") if isinstance(data.get("author"), dict) else {}
        author_id = str(author.get("id") or "")
        client = self._client
        me = getattr(client, "user", None) if client is not None else None
        if me is not None and author_id == str(getattr(me, "id", "")):
            return
        username = str(author.get("username") or author.get("global_name") or "")
        if not author.get("bot") and "fisher" not in username.lower():
            return
        dumped = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        log.info("RAW MESSAGE id=%s: %s", data.get("id"), dumped[:RAW_DUMP_MAX_CHARS])

    # -- inbox helpers -----------------------------------------------------

    def _drain_inbox(self) -> list[Any]:
        drained: list[Any] = []
        while True:
            try:
                drained.append(self._inbox.get_nowait())
            except asyncio.QueueEmpty:
                break
        return drained

    def _raise_if_banned(self, msg: Any) -> None:
        if is_ban_message(msg):
            text = _short(collect_message_text(msg), 240)
            log.error("pesan banned/blocked terdeteksi: %s", text)
            self.save_stats()
            raise FatalStop(f"akun terdeteksi banned/blacklisted/temporarily blocked: {text}", EXIT_BANNED)

    async def collect_bot_replies(
        self,
        stop_event: asyncio.Event,
        *,
        first_timeout: float,
        quiet_window: float,
    ) -> list[Any]:
        """Tunggu balasan bot pertama lalu kumpulkan pesan lanjutan dalam quiet window."""
        messages: list[Any] = []
        loop = asyncio.get_running_loop()
        now = loop.time()
        deadline = now + first_timeout
        hard_deadline = now + first_timeout + 8.0
        while True:
            if stop_event.is_set():
                raise StopRequested()
            remaining = deadline - loop.time()
            if remaining <= 0:
                break
            try:
                msg = await asyncio.wait_for(self._inbox.get(), timeout=remaining)
            except TimeoutError:
                break
            if not is_bot_author(msg):
                continue
            messages.append(msg)
            if is_ban_message(msg) or is_captcha_message(msg):
                break
            deadline = min(loop.time() + quiet_window, hard_deadline)
            if len(messages) >= MAX_BOT_REPLY_MESSAGES:
                break
        return messages

    async def wait_for_captcha_or_resolution(
        self, stop_event: asyncio.Event, timeout: float
    ) -> tuple[str, Any | None]:
        """Tunggu captcha baru setelah regen.

        Return ('captcha', msg) | ('resolved', None) | ('timeout', None).
        'resolved' bila bot menyatakan captcha sudah tidak aktif / sudah terverifikasi.
        """
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            if stop_event.is_set():
                raise StopRequested()
            remaining = deadline - loop.time()
            if remaining <= 0:
                return "timeout", None
            try:
                msg = await asyncio.wait_for(self._inbox.get(), timeout=remaining)
            except TimeoutError:
                return "timeout", None
            if not is_bot_author(msg):
                continue
            self._raise_if_banned(msg)
            text = collect_message_text(msg)
            if is_captcha_message(msg) and captcha_message_has_challenge(msg):
                return "captcha", msg
            if RE_SUCCESS.search(text) and not RE_FAIL.search(text):
                return "resolved", None

    # -- OCR & download ----------------------------------------------------

    async def download_attachment(self, url: str, stop_event: asyncio.Event) -> bytes:
        if self._http is None:
            raise HTTPFailure("HTTP session belum dibuat")
        last_error = "unknown"
        for attempt in range(1, DOWNLOAD_MAX_ATTEMPTS + 1):
            if stop_event.is_set():
                raise StopRequested()
            try:
                timeout = aiohttp.ClientTimeout(total=HTTP_ATTACHMENT_TIMEOUT, connect=HTTP_CONNECT_TIMEOUT)
                async with self._http.get(
                    url,
                    timeout=timeout,
                    headers={"User-Agent": USER_AGENT, "Accept": "*/*"},
                ) as resp:
                    status = resp.status
                    if status == 429:
                        self.stats.http_429 += 1
                        wait = max(
                            MIN_429_WAIT,
                            parse_retry_after({k.lower(): v for k, v in resp.headers.items()}, ""),
                        )
                        last_error = "HTTP 429"
                        log.warning("download captcha 429; tunggu %.2f s", wait)
                        await self._sleep(wait, stop_event)
                        continue
                    if status != 200:
                        last_error = f"HTTP {status}"
                        if status >= 500 and attempt < DOWNLOAD_MAX_ATTEMPTS:
                            await self._sleep(1.0 * attempt, stop_event)
                            continue
                        raise HTTPFailure(f"download gambar gagal: HTTP {status}", status=status)
                    data = await resp.content.read(MAX_ATTACHMENT_BYTES + 1)
                    if len(data) > MAX_ATTACHMENT_BYTES:
                        raise HTTPFailure("gambar captcha terlalu besar (> 8 MB)")
                    return data
            except (HTTPFailure, StopRequested):
                raise
            except (aiohttp.ClientError, TimeoutError, OSError) as exc:
                last_error = repr(exc)
                if attempt < DOWNLOAD_MAX_ATTEMPTS:
                    await self._sleep(1.0 * attempt, stop_event)
                    continue
        raise HTTPFailure(f"download gambar gagal setelah {DOWNLOAD_MAX_ATTEMPTS} attempt: {last_error}")

    async def ocr_space_call(
        self, engine: int, data_uri: str, stop_event: asyncio.Event
    ) -> tuple[str | None, str | None, bool]:
        """Panggil OCR.Space untuk satu engine. Return (text, error, fatal)."""
        if self._http is None:
            return None, "HTTP session belum dibuat", False
        last_error: str | None = None
        for attempt in range(1, OCR_MAX_ATTEMPTS + 1):
            if stop_event.is_set():
                raise StopRequested()
            form = aiohttp.FormData()
            form.add_field("apikey", self.cfg.ocr_api_key)
            form.add_field("language", "eng")
            form.add_field("OCREngine", str(engine))
            form.add_field("isOverlayRequired", "false")
            form.add_field("base64Image", data_uri)
            retry_header = ""
            try:
                timeout = aiohttp.ClientTimeout(total=HTTP_OCR_TIMEOUT, connect=HTTP_CONNECT_TIMEOUT)
                async with self._http.post(
                    OCR_SPACE_URL,
                    data=form,
                    timeout=timeout,
                    headers={"apikey": self.cfg.ocr_api_key, "Accept": "application/json"},
                ) as resp:
                    status = resp.status
                    retry_header = resp.headers.get("Retry-After", "")
                    body = await resp.text()
            except (aiohttp.ClientError, TimeoutError, OSError) as exc:
                last_error = f"jaringan: {exc!r}"
                if attempt < OCR_MAX_ATTEMPTS:
                    await self._sleep(min(10.0, 1.0 * (2 ** (attempt - 1))), stop_event)
                    continue
                return None, last_error, False
            if status == 429:
                self.stats.http_429 += 1
                wait = max(MIN_429_WAIT, parse_retry_after({"retry-after": retry_header}, body))
                last_error = "HTTP 429"
                log.warning("OCR.Space 429 (engine %d); tunggu %.2f s", engine, wait)
                if attempt < OCR_MAX_ATTEMPTS:
                    await self._sleep(wait, stop_event)
                    continue
                return None, last_error, False
            if status in (401, 403):
                return None, f"HTTP {status}: {_short(body, 200)}", True
            if status != 200:
                last_error = f"HTTP {status}: {_short(body, 200)}"
                if status >= 500 and attempt < OCR_MAX_ATTEMPTS:
                    await self._sleep(min(10.0, 1.0 * (2 ** (attempt - 1))), stop_event)
                    continue
                return None, last_error, False
            try:
                data = json.loads(body)
            except json.JSONDecodeError as exc:
                last_error = f"JSON invalid: {exc}"
                if attempt < OCR_MAX_ATTEMPTS:
                    await self._sleep(1.0 * attempt, stop_event)
                    continue
                return None, last_error, False
            if not isinstance(data, dict):
                return None, "response OCR.Space bukan object JSON", False
            if data.get("IsErroredOnProcessing"):
                message = data.get("ErrorMessage")
                return None, f"OCR.Space error: {_short(str(message), 200)}", False
            parsed = data.get("ParsedResults") or []
            chunks: list[str] = []
            for item in parsed:
                if isinstance(item, dict):
                    parsed_text = item.get("ParsedText")
                    if isinstance(parsed_text, str) and parsed_text.strip():
                        chunks.append(parsed_text)
            return "\n".join(chunks), None, False
        return None, last_error or "OCR.Space gagal", False

    async def run_ocr(self, image_bytes: bytes, filename: str, stop_event: asyncio.Event) -> OCRResult:
        """OCR lokal (opsional) + OCR.Space engine 2 lalu fallback engine 1."""
        result = OCRResult()
        if self.cfg.no_ocr:
            result.errors.append("OCR dinonaktifkan (--no-ocr)")
            return result
        started = time.perf_counter()

        if self.cfg.local_ocr:
            result.attempted = True
            try:
                local_text = await asyncio.to_thread(_local_ocr_sync, image_bytes)
                if local_text and local_text.strip():
                    result.local_text = local_text
                    log.info("OCR lokal (pytesseract) untuk %s: %r", filename, _short(local_text, 120))
                else:
                    result.errors.append("OCR lokal kosong")
            except Exception as exc:
                result.errors.append(f"OCR lokal gagal: {exc!r}")
                log.warning("OCR lokal gagal untuk %s: %r", filename, exc)

        if self.cfg.ocr_api_key:
            result.attempted = True
            data_uri = _image_to_png_data_uri(image_bytes)
            text2, err2, fatal2 = await self.ocr_space_call(2, data_uri, stop_event)
            if text2:
                result.engine2_text = text2
            if err2:
                result.errors.append(f"OCR.Space engine 2: {err2}")
                log.warning("OCR.Space engine 2 gagal untuk %s: %s", filename, err2)
            need_engine1 = (not text2 or not extract_candidates_from_text(text2, aggressive=True)) and not fatal2
            if need_engine1:
                text1, err1, _ = await self.ocr_space_call(1, data_uri, stop_event)
                if text1:
                    result.engine1_text = text1
                if err1:
                    result.errors.append(f"OCR.Space engine 1: {err1}")
                    log.warning("OCR.Space engine 1 gagal untuk %s: %s", filename, err1)
        elif not self.cfg.local_ocr:
            result.errors.append("OCR gambar dilewati: OCR_API_KEY kosong dan VF_LOCAL_OCR=0")
            log.warning(
                "captcha bergambar tetapi OCR_API_KEY kosong dan VF_LOCAL_OCR=0; "
                "set OCR_API_KEY atau VF_LOCAL_OCR=1 (dan --no-ocr untuk mematikan)"
            )

        result.duration_ms = (time.perf_counter() - started) * 1000.0
        if result.attempted:
            self._record_ocr(result.duration_ms)
            log.info(
                "OCR selesai dalam %.1f ms (local=%s, engine2=%s, engine1=%s)",
                result.duration_ms, bool(result.local_text), bool(result.engine2_text), bool(result.engine1_text),
            )
        return result

    # -- dump captcha ------------------------------------------------------

    def _write_captcha_dump(self, msg: Any, bundle: CandidateBundle) -> Path | None:
        dump_dir = self.cfg.captcha_dump_dir
        if dump_dir is None:
            return None
        try:
            dump_dir.mkdir(parents=True, exist_ok=True)
            timestamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")[:-3]
            message_id = getattr(msg, "id", "unknown")
            base_name = f"captcha_{timestamp}_{message_id}"
            saved_images: list[str] = []
            for index, (img, data) in enumerate(bundle.images):
                extension = _extension_for_image(img.filename, img.content_type, data)
                image_path = dump_dir / f"{base_name}_{index}{extension}"
                image_path.write_bytes(data)
                saved_images.append(image_path.name)
            lines: list[str] = [
                "vf_autofish captcha dump",
                f"timestamp: {datetime.now().isoformat(timespec='seconds')}",
                f"message_id: {message_id}",
                f"channel_id: {self.cfg.channel_id}",
                f"author: {_message_author_text(msg)}",
                f"images: {', '.join(saved_images) if saved_images else '-'}",
                "--- message_text ---",
                bundle.message_text or "(kosong)",
                "--- OCR ---",
            ]
            if bundle.ocr_results:
                for idx, ocr in enumerate(bundle.ocr_results):
                    lines.append(f"[image {idx}] duration_ms={ocr.duration_ms:.1f} local={bool(ocr.local_text)} "
                                 f"engine2={bool(ocr.engine2_text)} engine1={bool(ocr.engine1_text)}")
                    if ocr.local_text:
                        lines.append("local_text:")
                        lines.append(ocr.local_text)
                    if ocr.engine2_text:
                        lines.append("engine2_text:")
                        lines.append(ocr.engine2_text)
                    if ocr.engine1_text:
                        lines.append("engine1_text:")
                        lines.append(ocr.engine1_text)
                    for error in ocr.errors:
                        lines.append(f"error: {error}")
            else:
                lines.append("(tidak ada OCR)")
            for note in bundle.notes:
                lines.append(f"note: {note}")
            lines.append(f"--- base_candidates ({len(bundle.base_candidates)}) ---")
            lines.append(", ".join(bundle.base_candidates) if bundle.base_candidates else "(kosong)")
            lines.append(f"--- expanded_candidates ({len(bundle.expanded)}) ---")
            lines.append(", ".join(bundle.expanded) if bundle.expanded else "(kosong)")
            txt_path = dump_dir / f"{base_name}.txt"
            txt_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            log.info("captcha dump disimpan: %s", txt_path)
            return txt_path
        except Exception as exc:
            log.warning("gagal menyimpan dump captcha: %s", exc)
            return None

    def _append_dump(self, path: Path | None, line: str) -> None:
        if path is None:
            return
        try:
            with path.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")
        except OSError as exc:
            log.debug("gagal append dump %s: %s", path, exc)

    # -- captcha -----------------------------------------------------------

    async def collect_candidates(
        self,
        msg: Any,
        stop_event: asyncio.Event,
        *,
        allow_ocr: bool = True,
    ) -> CandidateBundle:
        """Kumpulkan kandidat dari teks pesan + OCR gambar, lalu expand konfusi."""
        message_text = collect_message_text(msg)
        base: list[str] = []
        for code in extract_candidates_from_text(message_text):
            if code not in base:
                base.append(code)
        bundle = CandidateBundle(message_text=message_text, base_candidates=base)
        images = find_images(msg)

        if images and (self.cfg.no_ocr or not allow_ocr):
            reason = "--no-ocr" if self.cfg.no_ocr else "dry-run"
            bundle.notes.append(f"OCR dilewati ({reason})")
            log.info("captcha bergambar: OCR dilewati (%s)", reason)
        elif images:
            for img in images[:MAX_CAPTCHA_IMAGES]:
                if stop_event.is_set():
                    raise StopRequested()
                try:
                    data = await self.download_attachment(img.url, stop_event)
                except HTTPFailure as exc:
                    bundle.notes.append(f"download gagal {img.filename}: {exc.message}")
                    log.warning("gagal download gambar captcha %s: %s", img.filename, exc.message)
                    continue
                bundle.images.append((img, data))
                ocr_result = await self.run_ocr(data, img.filename, stop_event)
                bundle.ocr_results.append(ocr_result)
                found_new = False
                for raw_text in ocr_result.texts():
                    for code in extract_candidates_from_text(raw_text, aggressive=True):
                        if code not in base:
                            base.append(code)
                            found_new = True
                if found_new:
                    break

        bundle.base_candidates = base
        bundle.expanded = expand_candidates(base)
        if self.cfg.captcha_dump_dir is not None:
            bundle.dump_path = self._write_captcha_dump(msg, bundle)
        return bundle

    async def solve_captcha(self, captcha_msg: Any, stop_event: asyncio.Event) -> bool:
        """Selesaikan satu captcha: verify kandidat, fallback regen maks 3x, lalu jeda 30 s."""
        captcha_id = getattr(captcha_msg, "id", None)
        if captcha_id != self._last_captcha_counted_id:
            self.stats.captchas_seen += 1
            self._last_captcha_counted_id = captcha_id
        log.info(
            "captcha terdeteksi (id=%s): %s",
            getattr(captcha_msg, "id", "?"),
            _short(collect_message_text(captcha_msg), 200),
        )
        current_msg = captcha_msg
        regen_used = 0
        total_attempts = 0
        dump_path: Path | None = None

        while True:
            if stop_event.is_set():
                raise StopRequested()
            bundle = await self.collect_candidates(current_msg, stop_event)
            dump_path = bundle.dump_path
            candidates = bundle.expanded
            log.info(
                "kandidat captcha: %d total (base=%s, awal=%s)",
                len(candidates), bundle.base_candidates[:6], candidates[:8],
            )
            if candidates:
                attempts_this_captcha = 0
                restart_msg: Any | None = None
                for code in candidates:
                    if attempts_this_captcha >= MAX_VERIFY_ATTEMPTS or total_attempts >= MAX_TOTAL_VERIFY_ATTEMPTS:
                        log.info(
                            "batas attempt verify tercapai (captcha=%d, total=%d)",
                            attempts_this_captcha, total_attempts,
                        )
                        break
                    if stop_event.is_set():
                        raise StopRequested()
                    # Buang sisa pesan lama supaya balasan verify tidak tertukar dengan pesan sebelumnya.
                    for stale in self._drain_inbox():
                        self._raise_if_banned(stale)
                    attempts_this_captcha += 1
                    total_attempts += 1
                    sent = await self.send_verify(code, stop_event)
                    if not sent:
                        self._append_dump(dump_path, f"attempt {total_attempts}: code={code} -> kirim gagal")
                        break
                    replies = await self.collect_bot_replies(
                        stop_event,
                        first_timeout=VERIFY_REPLY_TIMEOUT,
                        quiet_window=VERIFY_REPLY_QUIET_WINDOW,
                    )
                    for reply in replies:
                        self._raise_if_banned(reply)
                    verdict, captcha_reply = classify_verify_replies(replies, sent_code=code)
                    reply_text = _short(" | ".join(collect_message_text(m) for m in replies), 240)
                    self._append_dump(
                        dump_path,
                        f"attempt {total_attempts}: code={code} -> {verdict} | reply={reply_text}",
                    )
                    log.info(
                        "verify %r -> %s | balasan: %s",
                        code, verdict, reply_text or "(tidak ada balasan)",
                    )
                    if verdict == "success":
                        log.info("captcha solved dengan kode %r (attempt %d)", code, attempts_this_captcha)
                        self.stats.captchas_solved += 1
                        self._pending_captcha = None
                        self._append_dump(dump_path, "RESULT: solved")
                        return True
                    if verdict == "new_captcha" and captcha_reply is not None:
                        log.info("bot mengirim captcha baru setelah verify; lanjut dengan captcha baru")
                        restart_msg = captcha_reply
                        break
                    await self._sleep(VERIFY_RETRY_DELAY, stop_event)
                if restart_msg is not None and total_attempts < MAX_TOTAL_VERIFY_ATTEMPTS:
                    current_msg = restart_msg
                    continue

            if total_attempts >= MAX_TOTAL_VERIFY_ATTEMPTS or regen_used >= MAX_REGEN_ATTEMPTS:
                break

            # Kandidat habis: kirim regen sampai dapat captcha baru atau kuota regen habis.
            new_msg: Any | None = None
            while new_msg is None and regen_used < MAX_REGEN_ATTEMPTS:
                regen_used += 1
                self.stats.regen_used += 1
                log.warning("kandidat captcha habis; kirim regen (%d/%d)", regen_used, MAX_REGEN_ATTEMPTS)
                sent = await self.send_verify("regen", stop_event)
                self._append_dump(dump_path, f"regen {regen_used}: sent={sent}")
                if sent:
                    status, new_msg = await self.wait_for_captcha_or_resolution(stop_event, timeout=REGEN_WAIT_TIMEOUT)
                else:
                    await self._sleep(2.0, stop_event)
                    status, new_msg = await self.wait_for_captcha_or_resolution(stop_event, timeout=5.0)
                if status == "resolved":
                    log.info("bot menyatakan captcha sudah tidak aktif/terverifikasi; dianggap selesai")
                    self.stats.captchas_solved += 1
                    self._pending_captcha = None
                    self._append_dump(dump_path, "RESULT: resolved by bot notice")
                    return True
                if new_msg is None:
                    log.info("regen %d: belum ada captcha baru dalam %.0f s", regen_used, REGEN_WAIT_TIMEOUT)
            if new_msg is not None:
                log.info("captcha baru diterima setelah regen %d", regen_used)
                current_msg = new_msg
                continue
            break

        self.stats.captchas_failed += 1
        self._append_dump(dump_path, "RESULT: failed")
        log.error(
            "captcha gagal diselesaikan (%d attempt, %d regen); jeda %.0f s lalu coba lagi",
            total_attempts, regen_used, CAPTCHA_FAIL_COOLDOWN,
        )
        await self._sleep(CAPTCHA_FAIL_COOLDOWN, stop_event)
        return False

    async def _dry_run_captcha(self, msg: Any, stop_event: asyncio.Event) -> None:
        bundle = await self.collect_candidates(msg, stop_event, allow_ocr=False)
        log.info("DRY-RUN captcha terdeteksi; base=%s", bundle.base_candidates[:8])
        log.info("DRY-RUN kandidat (OCR dilewati saat dry-run): %s", bundle.expanded[:12])
        if not bundle.expanded:
            log.info("DRY-RUN tidak ada kandidat; akan mengirim regen: %r", self.verify_prefix_text("regen"))
            return
        ref: CommandRef | None = None
        try:
            ref = await self.resolve_command(self.cfg.verify_command)
        except AuthError:
            raise
        except Exception as exc:
            log.warning("resolve verify gagal saat dry-run: %s", exc)
            ref = None
        options = [{"name": self.cfg.verify_option, "type": 3, "value": bundle.expanded[0]}]
        if ref is not None:
            payload = self.build_interaction_payload(ref, options)
            log.info("DRY-RUN POST /interactions (verify) payload=%s", json.dumps(payload, ensure_ascii=False))
        else:
            log.info("DRY-RUN channel.send (verify fallback) text=%r", self.verify_prefix_text(bundle.expanded[0]))

    # -- loop --------------------------------------------------------------

    def _cast_limit_reached(self, casts_done: int) -> bool:
        if self.cfg.once:
            return casts_done >= 1
        return self.cfg.max_casts is not None and casts_done >= self.cfg.max_casts

    async def _wait_for_hourly_slot(self, stop_event: asyncio.Event) -> None:
        cap = self.cfg.max_casts_per_hour
        if cap <= 0:
            return
        while not stop_event.is_set():
            now = time.monotonic()
            while self._cast_times and (now - self._cast_times[0]) >= 3600.0:
                self._cast_times.popleft()
            if len(self._cast_times) < cap:
                return
            wait = max(0.5, self._cast_times[0] + 3600.0 - now + 0.25)
            log.info("hourly cap %d tercapai; menunggu %.1f s agar slot rolling window bebas", cap, wait)
            await self._sleep(wait, stop_event)

    def _record_hourly_cast(self) -> None:
        if self.cfg.max_casts_per_hour <= 0:
            return
        now = time.monotonic()
        while self._cast_times and (now - self._cast_times[0]) >= 3600.0:
            self._cast_times.popleft()
        self._cast_times.append(now)

    def _log_startup_summary(self) -> None:
        log.info(
            "loop mulai: channel=%s guild=%s interval=%.2fs%s jitter=0-%.2fs hourly_cap=%s "
            "break_every=%d-%d break_s=%.1f-%.1f ocr=%s dry_run=%s once=%s max_casts=%s",
            self.cfg.channel_id,
            self.cfg.guild_id if self.cfg.guild_id is not None else "DM",
            self.cfg.interval,
            " (clamped)" if self.cfg.interval_clamped else "",
            MAX_JITTER,
            self.cfg.max_casts_per_hour if self.cfg.max_casts_per_hour > 0 else "off",
            self.cfg.break_every_min,
            self.cfg.break_every_max,
            self.cfg.break_seconds_min,
            self.cfg.break_seconds_max,
            "off" if self.cfg.no_ocr else ("local+remote" if (self.cfg.local_ocr and self.cfg.ocr_api_key) else
                                           ("local" if self.cfg.local_ocr else ("remote" if self.cfg.ocr_api_key else "none"))),
            self.cfg.dry_run,
            self.cfg.once,
            self.cfg.max_casts,
        )
        log.info(
            "command: fish=%r verify=%r option=%r | identity=%r (browser=%r) | dump=%s | stats=%s | log=%s",
            self.cfg.fish_command, self.cfg.verify_command, self.cfg.verify_option,
            self.cfg.client_profile,
            self._identity.browser if self._identity is not None else "?",
            self.cfg.captcha_dump_dir or "-", self.cfg.stats_file, self.cfg.log_file,
        )

    async def cast_once(self, client: Any, stop_event: asyncio.Event) -> str:
        """Satu siklus: kirim fish, tunggu balasan, tangani captcha/cooldown/ban."""
        drained = self._drain_inbox()
        pre_captcha: Any | None = None
        for msg in drained:
            self._raise_if_banned(msg)
            if is_captcha_message(msg) and captcha_message_has_challenge(msg):
                pre_captcha = msg
        self._cooldown_delay_override = 0.0

        # Captcha yang belum selesai harus dibereskan dulu; jangan kirim /fish baru.
        pending = pre_captcha if pre_captcha is not None else self._pending_captcha
        if pending is not None:
            if self.cfg.dry_run:
                await self._dry_run_captcha(pending, stop_event)
                return "captcha_dry_run"
            log.info("captcha masih pending; diselesaikan dulu sebelum cast baru")
            solved_pending = await self.solve_captcha(pending, stop_event)
            if not solved_pending:
                self._pending_captcha = pending
                return "captcha_failed"
            self._pending_captcha = None
            self._cooldown_delay_override = 0.0

        if self.cfg.dry_run:
            log.info("DRY-RUN cast (tidak ada POST/pesan yang dikirim)")
            await self.send_fish_command(stop_event)
            self.stats.casts_sent += 1
            self._record_hourly_cast()
            replies = await self.collect_bot_replies(
                stop_event, first_timeout=2.0, quiet_window=0.5
            )
        else:
            sent = await self.send_fish_command(stop_event)
            if not sent:
                log.error("gagal mengirim /fish; dicoba lagi pada iterasi berikutnya")
                return "send_failed"
            self.stats.casts_sent += 1
            self._record_hourly_cast()
            replies = await self.collect_bot_replies(
                stop_event,
                first_timeout=CAST_REPLY_TIMEOUT,
                quiet_window=CAST_REPLY_QUIET_WINDOW,
            )

        if not replies:
            log.debug("tidak ada balasan bot yang terdeteksi setelah cast")
            return "no_reply"

        for msg in replies:
            self._raise_if_banned(msg)

        for msg in replies:
            seconds = parse_cooldown_seconds(collect_message_text(msg))
            if seconds is None:
                continue
            self.stats.cooldowns_seen += 1
            delay = max((seconds + 0.25) if seconds > 0 else 0.0, self.cfg.interval)
            self._cooldown_delay_override = max(self._cooldown_delay_override, delay)
            log.info("cooldown terdeteksi: X=%.2f s -> jadwal cast berikutnya %.2f s", seconds, delay)

        captcha_messages = [msg for msg in replies if is_captcha_message(msg)]
        if captcha_messages:
            target = captcha_messages[-1]
            if self.cfg.dry_run:
                await self._dry_run_captcha(target, stop_event)
                return "captcha_dry_run"
            solved = await self.solve_captcha(target, stop_event)
            self._pending_captcha = None if solved else target
            if solved:
                log.info("captcha selesai; lanjut ke cast berikutnya")
            else:
                log.warning("captcha gagal; akan dicoba lagi sebelum cast berikutnya (tidak cast selama pending)")
            return "captcha_solved" if solved else "captcha_failed"

        summary = _short(" | ".join(collect_message_text(m) for m in replies if not is_captcha_message(m)), 200)
        log.info("balasan cast: %s", summary or "(kosong)")
        return "ok"

    async def fishing_loop(self, client: Any, stop_event: asyncio.Event) -> int:
        """Loop utama: cast -> tunggu balasan/captcha -> jeda human-like -> cast berikutnya."""
        self._stop_event = stop_event
        self._log_startup_summary()
        casts_done = 0
        await self._sleep(self._rng.uniform(0.4, 1.2), stop_event)

        while not stop_event.is_set():
            await self.maybe_refresh_identity(client)
            if self._cast_limit_reached(casts_done):
                break
            await self._wait_for_hourly_slot(stop_event)
            if stop_event.is_set():
                break
            try:
                await self.cast_once(client, stop_event)
            except (AuthError, FatalStop):
                raise
            except StopRequested:
                if stop_event.is_set():
                    break
                raise
            except HTTPFailure as exc:
                log.error("cast gagal (HTTP): %s", exc.message)
            except Exception as exc:
                log.exception("error tak terduga saat cast: %s", exc)

            casts_done += 1
            if stop_event.is_set():
                break
            if self._cast_limit_reached(casts_done):
                break

            delay = self.cfg.interval + self._rng.uniform(0.0, MAX_JITTER)
            if self._cooldown_delay_override > 0:
                delay = max(delay, self._cooldown_delay_override)
            self._cooldown_delay_override = 0.0

            self._casts_since_break += 1
            if self._casts_since_break >= self._casts_until_break:
                pause = self._rng.uniform(self.cfg.break_seconds_min, self.cfg.break_seconds_max)
                log.info(
                    "micro-pause setelah %d cast: jeda %.1f s",
                    self._casts_since_break, pause,
                )
                self._casts_since_break = 0
                self._casts_until_break = self._rng.randint(self.cfg.break_every_min, self.cfg.break_every_max)
                await self._sleep(pause, stop_event)
                if stop_event.is_set():
                    break
                delay = self.cfg.interval + self._rng.uniform(0.0, MAX_JITTER)

            log.debug("cast berikutnya dalam %.2f s", delay)
            await self._sleep(delay, stop_event)

        log.info("loop memancing selesai (casts_done=%d)", casts_done)
        return EXIT_OK

    # -- readiness ---------------------------------------------------------

    async def wait_for_ready(
        self,
        client: Any,
        gateway_task: asyncio.Task[Any],
        stop_event: asyncio.Event,
        timeout: float = READY_TIMEOUT,
    ) -> None:
        deadline = time.monotonic() + timeout
        while True:
            if self._ready_event.is_set():
                return
            if stop_event.is_set():
                raise StopRequested()
            if gateway_task.done():
                exc: BaseException | None = None
                if not gateway_task.cancelled():
                    exc = gateway_task.exception()
                if exc is not None:
                    raise exc
                raise RuntimeError("gateway berhenti sebelum READY")
            if time.monotonic() > deadline:
                raise TimeoutError(f"login/READY tidak selesai dalam {timeout:.0f} s")
            await asyncio.sleep(0.1)


# ---------------------------------------------------------------------------
# Discord client factory
# ---------------------------------------------------------------------------


def _is_auth_exception(exc: BaseException) -> bool:
    """True bila exception berasal dari token/login yang ditolak (exit 4)."""
    if isinstance(exc, AuthError):
        return True
    if discord is not None:
        if isinstance(exc, discord.LoginFailure):
            return True
        if isinstance(exc, discord.HTTPException) and getattr(exc, "status", None) in (401, 403):
            return True
    return False


def _create_discord_client(fisher: VFAutoFisher) -> Any:
    if discord is None:
        raise RuntimeError(
            "discord.py-self tidak tersedia: %s. Install dengan: pip install discord.py-self"
            % (_DISCORD_IMPORT_ERROR or "import gagal")
        )
    client = discord.Client(enable_debug_events=True)

    @client.event
    async def on_ready() -> None:
        fisher.handle_ready(client)

    @client.event
    async def on_socket_raw_receive(raw: Any) -> None:
        fisher.handle_raw_event(raw)

    @client.event
    async def on_message(message: Any) -> None:
        fisher.handle_message(message)

    @client.event
    async def on_disconnect() -> None:
        fisher.handle_disconnect()

    @client.event
    async def on_resumed() -> None:
        fisher.handle_resumed()

    return client


# ---------------------------------------------------------------------------
# Signal & main async
# ---------------------------------------------------------------------------


def _install_signal_handlers(stop_event: asyncio.Event) -> dict[int, Any]:
    loop = asyncio.get_running_loop()
    previous: dict[int, Any] = {}

    def request_stop(signame: str) -> None:
        log.warning("sinyal %s diterima; menghentikan bot, simpan stats, tutup koneksi...", signame)
        stop_event.set()

    def handler(signum: int, _frame: Any) -> None:
        try:
            signame = signal.Signals(signum).name
        except ValueError:
            signame = str(signum)
        with contextlib.suppress(RuntimeError):
            loop.call_soon_threadsafe(request_stop, signame)

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            previous[sig] = signal.getsignal(sig)
            signal.signal(sig, handler)
        except (ValueError, OSError, AttributeError):
            continue
    return previous


def _restore_signal_handlers(previous: Mapping[int, Any]) -> None:
    for sig, old_handler in previous.items():
        with contextlib.suppress(ValueError, OSError):
            signal.signal(sig, old_handler)


async def _async_main(cfg: Config, stop_event: asyncio.Event | None = None) -> int:
    fisher = VFAutoFisher(cfg)
    await fisher.setup_http()
    await fisher.load_identity()

    owns_signal_handlers = stop_event is None
    if stop_event is None:
        stop_event = asyncio.Event()
    previous_handlers = _install_signal_handlers(stop_event) if owns_signal_handlers else {}
    client: Any = None
    gateway_task: asyncio.Task[Any] | None = None
    fish_task: asyncio.Task[Any] | None = None
    stats_task: asyncio.Task[Any] | None = None
    exit_code = EXIT_OK

    try:
        if cfg.list_commands:
            commands = await fisher.fetch_commands(force=True)
            fisher.print_commands(commands)
            return EXIT_OK

        fisher.set_stop_event(stop_event)
        fisher.install_discord_identity_patch()
        client = _create_discord_client(fisher)
        fisher.attach_client(client)
        stats_task = asyncio.create_task(fisher.stats_saver(stop_event), name="vf-stats-saver")

        gateway_task = asyncio.create_task(client.start(cfg.token, reconnect=True), name="vf-gateway")
        await fisher.wait_for_ready(client, gateway_task, stop_event)
        log.info("login siap; memulai loop memancing")

        fish_task = asyncio.create_task(fisher.fishing_loop(client, stop_event), name="vf-fishing-loop")
        stop_wait = asyncio.create_task(stop_event.wait(), name="vf-stop-wait")
        try:
            done, _ = await asyncio.wait(
                {fish_task, gateway_task, stop_wait},
                return_when=asyncio.FIRST_COMPLETED,
            )
        finally:
            if not stop_wait.done():
                stop_wait.cancel()
            await asyncio.gather(stop_wait, return_exceptions=True)

        if fish_task in done:
            if fish_task.cancelled():
                exit_code = EXIT_INTERRUPTED if stop_event.is_set() else EXIT_FAILURE
            else:
                exc = fish_task.exception()
                if exc is not None:
                    raise exc
                exit_code = EXIT_INTERRUPTED if stop_event.is_set() else EXIT_OK
        elif stop_event.is_set():
            exit_code = EXIT_INTERRUPTED
        elif gateway_task in done:
            exc = gateway_task.exception() if not gateway_task.cancelled() else None
            if exc is not None:
                raise exc
            log.error("gateway berhenti tak terduga sebelum loop selesai")
            exit_code = EXIT_FAILURE
        else:
            exit_code = EXIT_OK
    except FatalStop as exc:
        log.error("STOP (exit %d): %s", exc.exit_code, exc.message)
        exit_code = exc.exit_code
    except AuthError as exc:
        log.error("AUTH ERROR (exit %d): %s", EXIT_AUTH, exc)
        exit_code = EXIT_AUTH
    except StopRequested:
        exit_code = EXIT_INTERRUPTED if stop_event.is_set() else EXIT_OK
    except Exception as exc:
        if _is_auth_exception(exc):
            log.error("AUTH ERROR (exit %d): %s", EXIT_AUTH, exc)
            exit_code = EXIT_AUTH
        else:
            log.exception("fatal error tak terduga: %s", exc)
            exit_code = EXIT_FAILURE
    finally:
        if fish_task is not None and not fish_task.done():
            fish_task.cancel()
            await asyncio.gather(fish_task, return_exceptions=True)
        if stats_task is not None:
            if not stats_task.done():
                stats_task.cancel()
            await asyncio.gather(stats_task, return_exceptions=True)
        if client is not None:
            try:
                await client.close()
            except Exception as exc:
                log.debug("client.close() error: %r", exc)
        if gateway_task is not None:
            if not gateway_task.done():
                try:
                    await asyncio.wait_for(gateway_task, timeout=10.0)
                except Exception:
                    gateway_task.cancel()
                    await asyncio.gather(gateway_task, return_exceptions=True)
            else:
                await asyncio.gather(gateway_task, return_exceptions=True)
            if not gateway_task.cancelled():
                with contextlib.suppress(Exception):
                    gateway_task.exception()
        fisher.save_stats()
        log.info(
            "stats akhir: casts_sent=%d cooldowns=%d captchas=%d solved=%d failed=%d regen=%d http_429=%d "
            "reconnects=%d uptime=%.1fs avg_ocr_ms=%.2f",
            fisher.stats.casts_sent, fisher.stats.cooldowns_seen, fisher.stats.captchas_seen,
            fisher.stats.captchas_solved, fisher.stats.captchas_failed, fisher.stats.regen_used,
            fisher.stats.http_429, fisher.stats.reconnects, fisher.stats.uptime_s,
            fisher.stats.avg_ocr_ms,
        )
        await fisher.close()
        _restore_signal_handlers(previous_handlers)
    return exit_code


async def run_async(cfg: Config, stop_event: asyncio.Event | None = None) -> int:
    """Entry point untuk GUI/embedding.

    Bila stop_event diberikan, signal handler tidak dipasang (aman dijalankan di thread);
    pemanggil cukup memanggil loop.call_soon_threadsafe(stop_event.set) untuk berhenti.
    """
    return await _async_main(cfg, stop_event=stop_event)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        cfg = build_config(args)
    except ConfigError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return EXIT_CONFIG
    setup_logging(cfg)
    log.info(
        "vf_autofish v%s start (dry_run=%s, list_commands=%s, channel=%s, guild=%s)",
        VERSION, cfg.dry_run, cfg.list_commands, cfg.channel_id,
        cfg.guild_id if cfg.guild_id is not None else "DM",
    )
    if cfg.interval_clamped:
        log.warning("VF_FISH_INTERVAL/--interval di-clamp ke %.2f s (batas %.1f-%.1f)", cfg.interval, MIN_INTERVAL, MAX_INTERVAL)
    if cfg.verbose:
        log.debug("mode verbose aktif")
    if not cfg.list_commands and discord is None:
        log.error(
            "discord.py-self tidak bisa di-import (%s). Install: pip install discord.py-self aiohttp pillow",
            _DISCORD_IMPORT_ERROR,
        )
        return EXIT_CONFIG
    try:
        return asyncio.run(_async_main(cfg))
    except KeyboardInterrupt:
        log.warning("KeyboardInterrupt diterima; keluar")
        return EXIT_INTERRUPTED


if __name__ == "__main__":
    sys.exit(main())
