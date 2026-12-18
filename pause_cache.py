"""
Кэш паузы BingX (109415): symbol → pause_until_ms из «Next trading session … to … UTC (ms)».

CSV при 109415 не чистим. Перед fetch — is_paused(); после ошибки — set_paused().
prune_expired: вызывать в начале scan_all_markets и в /status (не в load).
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
PAUSE_CACHE_PATH = DATA_DIR / "pause_cache.json"

def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or str(raw).strip() == "":
        return default
    try:
        return int(str(raw).strip())
    except ValueError:
        return default


# Минуты из .env → мс (не хардкодить margin в is_paused)
PAUSE_SAFETY_MARGIN_MIN = max(0, _env_int("PAUSE_SAFETY_MARGIN_MIN", 5))
SAFETY_MARGIN_MS = PAUSE_SAFETY_MARGIN_MIN * 60 * 1000

# parse failed (109415 без расписания): fallback TTL, дефолт 60 мин
PAUSE_PARSE_FAILED_FALLBACK_MIN = max(1, _env_int("PAUSE_PARSE_FAILED_FALLBACK_MIN", 60))
_FALLBACK_TTL_MS = PAUSE_PARSE_FAILED_FALLBACK_MIN * 60 * 1000

_lock = threading.Lock()

# last «to … UTC (ms)» в теле 109415 — конец текущей/следующей сессии
_RE_PAUSE_UNTIL = re.compile(
    r"to\s+\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}\s+UTC\s*\((\d+)\)",
    re.IGNORECASE,
)


def _now_ms(now_ms: int | None = None) -> int:
    if now_ms is not None:
        return int(now_ms)
    return int(time.time() * 1000)


def format_pause_until_utc(pause_until_ms: int) -> str:
    """HH:MM UTC для логов."""
    dt = datetime.fromtimestamp(int(pause_until_ms) / 1000.0, tz=timezone.utc)
    return dt.strftime("%H:%M UTC")


def parse_pause_until(msg) -> int | None:
    """
    Из тела 109415: «… to YYYY-MM-DD HH:MM:SS UTC (<ms_end>)» → ms_end.
    msg: str | dict (ccxt/bingx) | Exception.
    """
    text = _msg_to_text(msg)
    if not text:
        return None
    matches = _RE_PAUSE_UNTIL.findall(text)
    if not matches:
        return None
    try:
        return int(matches[-1])  # последний «to …» — конец сессии
    except (TypeError, ValueError):
        return None


def _msg_to_text(msg) -> str:
    if msg is None:
        return ""
    if isinstance(msg, dict):
        parts: list[str] = []
        for key in ("msg", "message", "info", "body"):
            val = msg.get(key)
            if val is None:
                continue
            if isinstance(val, dict):
                parts.append(_msg_to_text(val))
            else:
                parts.append(str(val))
        # сырой JSON тоже может содержать to … UTC (ms)
        try:
            parts.append(json.dumps(msg, ensure_ascii=False))
        except (TypeError, ValueError):
            parts.append(str(msg))
        return " ".join(parts)
    return str(msg)


def load_pause_cache(path: Path | None = None) -> dict[str, int]:
    """Читает JSON без prune (не терять записи при чтении)."""
    p = path or PAUSE_CACHE_PATH
    if not p.exists():
        return {}
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    out: dict[str, int] = {}
    for key, val in raw.items():
        try:
            out[str(key)] = int(val)
        except (TypeError, ValueError):
            continue
    return out


def save_pause_cache(cache: dict[str, int], path: Path | None = None) -> None:
    """Атомарная запись: tmp + replace."""
    p = path or PAUSE_CACHE_PATH
    normalized: dict[str, int] = {}
    for key, val in (cache or {}).items():
        try:
            normalized[str(key)] = int(val)
        except (TypeError, ValueError):
            continue
    with _lock:
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_suffix(".tmp")
            tmp.write_text(
                json.dumps(normalized, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            tmp.replace(p)
        except OSError as exc:
            print(f"[ошибка] save_pause_cache: {exc}")


def get_pause_until(symbol: str, path: Path | None = None) -> int | None:
    cache = load_pause_cache(path)
    val = cache.get(str(symbol))
    return int(val) if val is not None else None


def is_paused(
    symbol: str,
    now_ms: int | None = None,
    *,
    path: Path | None = None,
    margin_ms: int | None = None,
) -> bool:
    """
    True, пока now_ms < pause_until_ms - SAFETY_MARGIN_MS.
    На границе и после — False (можно пробовать fetch).
    """
    until = get_pause_until(symbol, path=path)
    if until is None:
        return False
    now = _now_ms(now_ms)
    margin = SAFETY_MARGIN_MS if margin_ms is None else int(margin_ms)
    return now < (int(until) - margin)


def set_paused(
    symbol: str,
    pause_until_ms: int | None = None,
    now_ms: int | None = None,
    body=None,
    *,
    path: Path | None = None,
    log: bool = True,
) -> int:
    """
    Пишет symbol → pause_until_ms в кэш.
    Если pause_until_ms is None → fallback now + PAUSE_PARSE_FAILED_FALLBACK_MIN.
    body — сырое тело 109415, логируется только при parse failed (первые 200 символов).
    CSV не чистим (здесь только JSON).
    Возвращает записанный pause_until_ms.
    """
    sym = str(symbol)
    now = _now_ms(now_ms)
    if pause_until_ms is None:
        until = now + _FALLBACK_TTL_MS
        if log:
            snippet = "" if body is None else str(body)[:200]
            print(
                f"[pause] {sym}: parse failed, fallback {PAUSE_PARSE_FAILED_FALLBACK_MIN}m | body: {snippet}"
            )
    else:
        until = int(pause_until_ms)
        if log:
            print(f"[pause] {sym}: до {format_pause_until_utc(until)}, кэш")
    cache = load_pause_cache(path)
    cache[sym] = until
    save_pause_cache(cache, path)
    return until


def prune_expired(
    now_ms: int | None = None,
    *,
    path: Path | None = None,
    margin_ms: int | None = None,
) -> int:
    """
    Удаляет записи, у которых already can fetch (now >= until - margin).
    Возвращает число оставшихся активных.
    Точки вызова: начало scan_all_markets; /status. НЕ вызывать из load.
    """
    now = _now_ms(now_ms)
    margin = SAFETY_MARGIN_MS if margin_ms is None else int(margin_ms)
    cache = load_pause_cache(path)
    if not cache:
        return 0
    kept: dict[str, int] = {}
    for sym, until in cache.items():
        if now < (int(until) - margin):
            kept[sym] = int(until)
    if kept != cache:
        save_pause_cache(kept, path)
    return len(kept)


def status_pause_cache_line(
    now_ms: int | None = None,
    *,
    path: Path | None = None,
) -> str:
    """
    Строка для /status. Сначала prune_expired.
    «Pause cache: 0» или «Pause cache: N монет, ближайшее открытие через Xч Yм»
    / «открывается сейчас» при delta==0.
    """
    now = _now_ms(now_ms)
    n = prune_expired(now, path=path)
    if n <= 0:
        return "Pause cache: 0"
    cache = load_pause_cache(path)
    if not cache:
        return "Pause cache: 0"
    nearest = min(int(v) for v in cache.values())
    delta_ms = max(0, nearest - now)
    if delta_ms == 0:
        return f"Pause cache: {n} монет, открывается сейчас"
    total_min = delta_ms // 60_000
    hours, minutes = divmod(int(total_min), 60)
    return (
        f"Pause cache: {n} монет, ближайшее открытие через {hours}ч {minutes}м"
    )
