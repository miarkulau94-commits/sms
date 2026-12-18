"""
Персистентный антиспам: symbol → last_alert_ts_ms.

Состояние в памяти (_state). load_alert_memory() читает диск один раз при старте
(без prune). can_send_alert / mark_alert_sent работают с _state; save — при mark.
prune_expired: начало scan_all_markets и /status (не в load).
"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
ALERT_MEMORY_PATH = DATA_DIR / "alert_memory.json"


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or str(raw).strip() == "":
        return default
    try:
        return int(str(raw).strip())
    except ValueError:
        return default


# Часы из .env; дефолт 24. Порог антиспама — миллисекунды.
ANTISPAM_HOURS = max(1, _env_int("ANTISPAM_HOURS", 24))
ANTISPAM_MS = ANTISPAM_HOURS * 3600 * 1000

_lock = threading.Lock()
# RAM: symbol → last_alert_ts_ms. Диск не читаем на каждой монете.
_state: dict[str, int] = {}
_loaded = False


def _now_ms(now_ms: int | None = None) -> int:
    if now_ms is not None:
        return int(now_ms)
    return int(time.time() * 1000)


def _path(path: Path | None = None) -> Path:
    return path or ALERT_MEMORY_PATH


def _parse_file(path: Path) -> dict[str, int]:
    if not path.exists():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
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


def load_alert_memory(
    path: Path | None = None,
    *,
    force: bool = False,
) -> dict[str, int]:
    """
    Читает JSON в _state без prune. Вызывать при старте процесса.
    Повторный вызов при _loaded=True не сбрасывает RAM (force=True — перечитать диск).
    """
    global _loaded
    if _loaded and not force:
        return dict(_state)
    p = _path(path)
    data = _parse_file(p)
    with _lock:
        _state.clear()
        _state.update(data)
        _loaded = True
    return dict(_state)


def save_alert_memory(
    memory: dict[str, int] | None = None,
    path: Path | None = None,
) -> None:
    """Атомарная запись: tmp + replace. По умолчанию пишет текущий _state."""
    p = _path(path)
    src = _state if memory is None else memory
    normalized: dict[str, int] = {}
    for key, val in (src or {}).items():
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
            print(f"[ошибка] save_alert_memory: {exc}")


def _ensure_loaded(path: Path | None = None) -> None:
    if not _loaded:
        load_alert_memory(path)


def get_last_alert_ms(symbol: str) -> int | None:
    _ensure_loaded()
    val = _state.get(str(symbol))
    return int(val) if val is not None else None


def can_send_alert(symbol: str, now_ms: int | None = None) -> bool:
    """
    True, если symbol нет в памяти ИЛИ now_ms - last >= ANTISPAM_MS.
    Ровно на границе ANTISPAM_HOURS → True (можно слать).
    Диск не читает — только _state.
    """
    _ensure_loaded()
    last = get_last_alert_ms(symbol)
    if last is None:
        return True
    now = _now_ms(now_ms)
    return (now - last) >= ANTISPAM_MS


def format_antispam_age(symbol: str, now_ms: int | None = None) -> str:
    """
    Для лога skip: «был 12м назад» (< 1ч) или «был 5ч назад» / «был 5.2ч назад».
    Не писать «был 0ч назад».
    """
    last = get_last_alert_ms(symbol)
    if last is None:
        return "был только что назад"
    now = _now_ms(now_ms)
    delta_ms = max(0, now - last)
    if delta_ms < 3600 * 1000:
        minutes = max(0, delta_ms // 60_000)
        return f"был {minutes}м назад"
    hours = delta_ms / (3600 * 1000)
    if abs(hours - round(hours)) < 0.05:
        return f"был {int(round(hours))}ч назад"
    return f"был {hours:.1f}ч назад"


def mark_alert_sent(
    symbol: str,
    now_ms: int | None = None,
    *,
    path: Path | None = None,
) -> int:
    """Пишет now_ms в _state и сразу save на диск. Только после успешной отправки."""
    _ensure_loaded(path)
    ts = _now_ms(now_ms)
    with _lock:
        _state[str(symbol)] = ts
        snapshot = dict(_state)
    save_alert_memory(snapshot, path=path)
    return ts


def prune_expired(
    now_ms: int | None = None,
    *,
    path: Path | None = None,
) -> int:
    """
    Удаляет записи старше ANTISPAM_HOURS (now - last >= ANTISPAM_MS).
    Возвращает число оставшихся. Точки: начало скана; /status. Не из load.
    """
    _ensure_loaded(path)
    now = _now_ms(now_ms)
    with _lock:
        kept = {
            sym: int(ts)
            for sym, ts in _state.items()
            if (now - int(ts)) < ANTISPAM_MS
        }
        changed = kept != _state
        _state.clear()
        _state.update(kept)
        snapshot = dict(_state)
        left = len(_state)
    if changed:
        save_alert_memory(snapshot, path=path)
    return left


def status_alert_memory_line(
    now_ms: int | None = None,
    *,
    path: Path | None = None,
) -> str:
    """«Alert memory: 0» или «Alert memory: N монет». Сначала prune_expired."""
    n = prune_expired(now_ms, path=path)
    if n <= 0:
        return "Alert memory: 0"
    return f"Alert memory: {n} монет"


def reset_alert_memory_for_tests() -> None:
    """Сброс RAM-состояния (юнит-тесты)."""
    global _loaded
    with _lock:
        _state.clear()
        _loaded = False
