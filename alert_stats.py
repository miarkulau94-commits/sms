"""
Live-статистика алертов: лог в data/alert_log.json, исходы TP/SL/expired/no_fill по CSV.

Не импортирует bingx_scanner (циклический импорт). refresh CSV — через refresh_fn.
R gross: fee/slippage не учитываются. P&L в $ не считается.
Вход: касание entry на свечах, которые закрылись после created_at_ms
(включая свечу, внутри которой пришёл алерт; long low<=entry, short high>=entry).
"""

from __future__ import annotations

import html
import json
import threading
import time
from pathlib import Path
from typing import Any, Callable

import pandas as pd

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
ALERT_LOG_PATH = DATA_DIR / "alert_log.json"

# Как max_hold в бэктесте
STATS_EXPIRY_BARS: dict[str, int] = {
    "1h": 24,
    "4h": 18,
    "1d": 10,
}
# Длина свечи ТФ. Нужна, чтобы взять бар, внутри которого лежит created_at_ms.
STATS_TF_MS: dict[str, int] = {
    "1h": 3_600_000,
    "4h": 14_400_000,
    "1d": 86_400_000,
}

MAX_ALERT_LOG = 1000
# За один скан обновляем не больше N самых старых open (защита от rate limit).
MAX_OPEN_REFRESH = 50
DEFAULT_ALERT_FILTER = "sniper_sms"
DEFAULT_UNIVERSE_MODE = "all"
STATUS_OPEN = "open"
STATUS_TP = "hit_tp"
STATUS_SL = "hit_sl"
STATUS_EXPIRED = "expired"
STATUS_NO_FILL = "no_fill"
KNOWN_STATUSES = {STATUS_OPEN, STATUS_TP, STATUS_SL, STATUS_EXPIRED, STATUS_NO_FILL}
# R / expectancy: только исполненный вход. no_fill не входит.
CLOSED_STATUSES = {STATUS_TP, STATUS_SL, STATUS_EXPIRED}

R_GROSS_NOTE = "* R gross, без комиссий и проскальзывания"

_lock = threading.Lock()
_state: list[dict[str, Any]] = []
_loaded = False


def _now_ms(now_ms: int | None = None) -> int:
    if now_ms is not None:
        return int(now_ms)
    return int(time.time() * 1000)


def _path(path: Path | None = None) -> Path:
    return path or ALERT_LOG_PATH


def _tf_ms(tf: str) -> int:
    return {
        "1h": 60 * 60 * 1000,
        "4h": 4 * 60 * 60 * 1000,
        "1d": 24 * 60 * 60 * 1000,
    }.get(str(tf), 60 * 60 * 1000)


def _risk(entry: float, sl: float) -> float:
    return abs(float(entry) - float(sl))


def _r_multiple(
    *,
    direction: str,
    entry: float,
    sl: float,
    exit_price: float,
) -> float | None:
    risk = _risk(entry, sl)
    if risk <= 0:
        return None
    direction_l = str(direction).lower()
    if direction_l in {"bullish", "long"}:
        return (float(exit_price) - float(entry)) / risk
    if direction_l in {"bearish", "short"}:
        return (float(entry) - float(exit_price)) / risk
    return None


def _optional_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _optional_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _parse_is_sniper(raw: Any) -> bool | None:
    """True/False если поле есть; None — старая запись без is_sniper."""
    if not isinstance(raw, dict) or "is_sniper" not in raw or raw.get("is_sniper") is None:
        return None
    val = raw.get("is_sniper")
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)) and val in (0, 1):
        return bool(val)
    text = str(val).strip().lower()
    if text in {"1", "true", "yes", "y"}:
        return True
    if text in {"0", "false", "no", "n"}:
        return False
    return None


def _normalize_record(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    try:
        created = int(raw.get("created_at_ms"))
    except (TypeError, ValueError):
        return None
    status = str(raw.get("status") or STATUS_OPEN)
    if status not in KNOWN_STATUSES:
        status = STATUS_OPEN
    out: dict[str, Any] = {
        "id": str(raw.get("id") or f"unknown_{created}"),
        "symbol": str(raw.get("symbol") or ""),
        "tf": str(raw.get("tf") or ""),
        "direction": str(raw.get("direction") or ""),
        "entry": float(raw.get("entry") or 0.0),
        "sl": float(raw.get("sl") or 0.0),
        "tp": float(raw.get("tp") or 0.0),
        "created_at_ms": created,
        "type": str(raw.get("type") or "SMS"),
        "wick": raw.get("wick"),
        "funding": raw.get("funding"),
        "alert_filter": str(raw.get("alert_filter") or ""),
        "universe_mode": str(raw.get("universe_mode") or ""),
        "is_sniper": _parse_is_sniper(raw),
        "strategy_filter": str(raw.get("strategy_filter") or ""),
        "entry_deviation_pct": _optional_float(raw.get("entry_deviation_pct")),
        "trend_strength": _optional_int(raw.get("trend_strength")),
        "status": status,
        "closed_at_ms": raw.get("closed_at_ms"),
        "exit_price": raw.get("exit_price"),
        "r_multiple": raw.get("r_multiple"),
    }
    if out["closed_at_ms"] is not None:
        try:
            out["closed_at_ms"] = int(out["closed_at_ms"])
        except (TypeError, ValueError):
            out["closed_at_ms"] = None
    if out["exit_price"] is not None:
        try:
            out["exit_price"] = float(out["exit_price"])
        except (TypeError, ValueError):
            out["exit_price"] = None
    if out["r_multiple"] is not None:
        try:
            out["r_multiple"] = float(out["r_multiple"])
        except (TypeError, ValueError):
            out["r_multiple"] = None
    return out


def _parse_file(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        return []
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    for item in raw:
        rec = _normalize_record(item)
        if rec is not None:
            out.append(rec)
    return out


def _prune(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Хранить ≤ MAX_ALERT_LOG. Сначала удаляем самые старые closed; open не трогаем."""
    if len(records) <= MAX_ALERT_LOG:
        return records
    open_recs = [r for r in records if r.get("status") == STATUS_OPEN]
    closed = [r for r in records if r.get("status") != STATUS_OPEN]
    closed.sort(key=lambda r: int(r.get("created_at_ms") or 0))
    keep_closed = max(0, MAX_ALERT_LOG - len(open_recs))
    kept = closed[-keep_closed:] if keep_closed else []
    merged = kept + open_recs
    merged.sort(key=lambda r: int(r.get("created_at_ms") or 0))
    return merged


def load_alert_log(
    path: Path | None = None,
    *,
    force: bool = False,
) -> list[dict[str, Any]]:
    """Читает JSON в _state. Битый JSON → []."""
    global _loaded
    if _loaded and not force:
        return [dict(r) for r in _state]
    p = _path(path)
    data = _parse_file(p)
    with _lock:
        _state.clear()
        _state.extend(data)
        _loaded = True
    return [dict(r) for r in _state]


def save_alert_log(
    records: list[dict[str, Any]] | None = None,
    path: Path | None = None,
) -> None:
    """Атомарная запись: tmp + replace. Prune до MAX_ALERT_LOG."""
    p = _path(path)
    src = _state if records is None else records
    normalized: list[dict[str, Any]] = []
    for item in src or []:
        rec = _normalize_record(item)
        if rec is not None:
            normalized.append(rec)
    normalized = _prune(normalized)
    with _lock:
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_suffix(".tmp")
            tmp.write_text(
                json.dumps(normalized, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            tmp.replace(p)
            _state.clear()
            _state.extend(normalized)
            global _loaded
            _loaded = True
        except OSError as exc:
            print(f"[ошибка] save_alert_log: {exc}")


def _ensure_loaded(path: Path | None = None) -> None:
    if not _loaded:
        load_alert_log(path)


def reset_alert_log_for_tests() -> None:
    """Только для pytest: сброс RAM."""
    global _loaded
    with _lock:
        _state.clear()
        _loaded = False


def log_alert(
    alert: dict[str, Any],
    path: Path | None = None,
    *,
    now_ms: int | None = None,
) -> dict[str, Any]:
    """
    Добавляет open-запись. Обязательные поля: symbol, tf, direction, entry, sl, tp.
    alert_filter / universe_mode — из текущих settings (передаёт вызывающий).
    is_sniper — из сигнала бота; нет поля → None (старые вызовы не падают).
    """
    _ensure_loaded(path)
    created = int(alert.get("created_at_ms") or _now_ms(now_ms))
    symbol = str(alert.get("symbol") or "")
    tf = str(alert.get("tf") or alert.get("timeframe") or "")
    alert_filter = str(alert.get("alert_filter") or "").strip() or DEFAULT_ALERT_FILTER
    universe_mode = str(alert.get("universe_mode") or "").strip() or DEFAULT_UNIVERSE_MODE
    rec = {
        "id": str(alert.get("id") or f"{symbol}_{tf}_{created}"),
        "symbol": symbol,
        "tf": tf,
        "direction": str(alert.get("direction") or ""),
        "entry": float(alert.get("entry") or 0.0),
        "sl": float(alert.get("sl") or alert.get("stop") or 0.0),
        "tp": float(alert.get("tp") or 0.0),
        "created_at_ms": created,
        "type": str(alert.get("type") or alert.get("signal_type") or "SMS"),
        "wick": alert.get("wick", alert.get("wick_vol_pct")),
        "funding": alert.get("funding", alert.get("funding_rate_pct")),
        "alert_filter": alert_filter,
        "universe_mode": universe_mode,
        "is_sniper": _parse_is_sniper(alert),
        "strategy_filter": str(alert.get("strategy_filter") or ""),
        "entry_deviation_pct": _optional_float(alert.get("entry_deviation_pct")),
        "trend_strength": _optional_int(alert.get("trend_strength")),
        "status": STATUS_OPEN,
        "closed_at_ms": None,
        "exit_price": None,
        "r_multiple": None,
    }
    with _lock:
        _state.append(rec)
        snapshot = [dict(r) for r in _state]
    save_alert_log(snapshot, path=path)
    return dict(rec)


def _normalize_ohlcv_df(df: pd.DataFrame | None) -> pd.DataFrame | None:
    """Приводит DataFrame (из update_data или CSV) к timestamp + ts_ms."""
    if df is None or getattr(df, "empty", True):
        return None
    try:
        need = {"timestamp", "open", "high", "low", "close", "volume"}
        if not need.issubset(df.columns):
            return None
        work = df.copy()
        work["timestamp"] = pd.to_datetime(work["timestamp"], utc=True, errors="coerce")
        work = work.dropna(subset=["timestamp"]).sort_values("timestamp").reset_index(drop=True)
        if work.empty:
            return None
        work["ts_ms"] = work["timestamp"].map(
            lambda ts: int(pd.Timestamp(ts).timestamp() * 1000)
        )
        return work
    except Exception:
        return None


def _load_ohlcv_csv(path: Path) -> pd.DataFrame | None:
    try:
        return _normalize_ohlcv_df(pd.read_csv(path))
    except Exception:
        return None


def _default_csv_path(symbol: str, tf: str) -> Path:
    safe = symbol.replace("/", "_").replace(":", "_")
    return DATA_DIR / f"{safe}_{tf}.csv"


def _bars_after_alert(df: pd.DataFrame, created_at_ms: int, tf: str) -> pd.DataFrame:
    """
    Свечи, которые закрылись после created_at_ms: open <= created_at_ms < close.
    Сюда входит свеча, внутри которой пришёл алерт, и все более поздние.
    Свеча, закрывшаяся в created_at_ms или раньше, не участвует.
    Expiry: N таких баров (N из STATS_EXPIRY_BARS).
    """
    tf_ms = STATS_TF_MS.get(str(tf))
    if tf_ms is None or df is None or df.empty:
        return df.iloc[0:0].reset_index(drop=True) if df is not None else df
    created = int(created_at_ms)
    return df.loc[df["ts_ms"] + int(tf_ms) > created].reset_index(drop=True)


def _bar_touches_entry(is_long: bool, row: pd.Series, entry: float) -> bool:
    if is_long:
        return float(row["low"]) <= float(entry)
    return float(row["high"]) >= float(entry)


def _bar_tp_sl_hits(
    is_long: bool, row: pd.Series, sl: float, tp: float
) -> tuple[bool, bool]:
    hi = float(row["high"])
    lo = float(row["low"])
    if is_long:
        return hi >= float(tp), lo <= float(sl)
    return lo <= float(tp), hi >= float(sl)


def _resolve_outcome_on_bars(
    alert: dict[str, Any],
    bars: pd.DataFrame,
) -> dict[str, Any] | None:
    """
    Бары, закрывшиеся после created_at_ms, включая свечу алерта.
    Fill: long low<=entry / short high>=entry в первых N барах (N=STATS_EXPIRY_BARS).
    Нет касания и баров < N → None (open). Нет касания за N баров → no_fill.
    После fill: TP/SL на барах entry_bar .. entry_bar+N-1 (бар входа включён).
    На одной свече TP и SL → hit_sl. После fill баров < N и нет TP/SL → open.
    Early-cancel по TP/SL до fill нет.
    """
    tf = str(alert.get("tf") or "")
    expiry_n = int(STATS_EXPIRY_BARS.get(tf, 24))
    direction = str(alert.get("direction") or "").lower()
    entry = float(alert["entry"])
    sl = float(alert["sl"])
    tp = float(alert["tp"])
    is_long = direction in {"bullish", "long"}
    n_bars = int(len(bars))

    fill_idx: int | None = None
    wait_end = min(n_bars, expiry_n)
    for i in range(wait_end):
        if _bar_touches_entry(is_long, bars.iloc[i], entry):
            fill_idx = i
            break

    if fill_idx is None:
        if n_bars < expiry_n:
            return None
        last_wait = bars.iloc[expiry_n - 1]
        return {
            "status": STATUS_NO_FILL,
            "closed_at_ms": int(last_wait["ts_ms"]),
            "exit_price": None,
            "r_multiple": None,
        }

    hold_end = fill_idx + expiry_n
    check_end = min(n_bars, hold_end)
    for i in range(fill_idx, check_end):
        row = bars.iloc[i]
        ts_ms = int(row["ts_ms"])
        hit_tp, hit_sl = _bar_tp_sl_hits(is_long, row, sl, tp)
        if hit_tp and hit_sl:
            return {
                "status": STATUS_SL,
                "closed_at_ms": ts_ms,
                "exit_price": sl,
                "r_multiple": -1.0,
            }
        if hit_sl:
            return {
                "status": STATUS_SL,
                "closed_at_ms": ts_ms,
                "exit_price": sl,
                "r_multiple": -1.0,
            }
        if hit_tp:
            r = _r_multiple(direction=direction, entry=entry, sl=sl, exit_price=tp)
            return {
                "status": STATUS_TP,
                "closed_at_ms": ts_ms,
                "exit_price": tp,
                "r_multiple": -1.0 if r is None else float(r),
            }

    if n_bars - fill_idx < expiry_n:
        return None

    last = bars.iloc[fill_idx + expiry_n - 1]
    close = float(last["close"])
    r = _r_multiple(direction=direction, entry=entry, sl=sl, exit_price=close)
    return {
        "status": STATUS_EXPIRED,
        "closed_at_ms": int(last["ts_ms"]),
        "exit_price": close,
        "r_multiple": 0.0 if r is None else float(r),
    }


def update_outcomes(
    path: Path | None = None,
    *,
    refresh_fn: Callable[[str, str], Any] | None = None,
    csv_path_fn: Callable[[str, str], Path] | None = None,
    now_ms: int | None = None,
    max_open: int | None = None,
) -> dict[str, int]:
    """
    Только open-алерты (до max_open самых старых по created_at_ms).
    max_open=None → MAX_OPEN_REFRESH (50). max_open<=0 → без лимита.

    refresh_fn(symbol, tf):
      - вернул DataFrame → используем его (CSV с диска не читаем);
      - вернул None / исключение → алерт оставляем open, идём дальше.
    Без refresh_fn читаем CSV через csv_path_fn (тесты / офлайн).
    """
    _ensure_loaded(path)
    _ = now_ms
    csv_path_fn = csv_path_fn or _default_csv_path
    limit = MAX_OPEN_REFRESH if max_open is None else int(max_open)
    with _lock:
        snapshot = [dict(r) for r in _state]

    open_recs = [
        r
        for r in snapshot
        if r.get("status") == STATUS_OPEN
        and str(r.get("tf") or "") in STATS_EXPIRY_BARS
        and str(r.get("symbol") or "")
    ]
    open_recs.sort(key=lambda r: int(r.get("created_at_ms") or 0))
    if limit > 0:
        open_recs = open_recs[:limit]
    open_ids = {r["id"] for r in open_recs}

    updated = 0
    n_tp = 0
    n_sl = 0
    n_exp = 0
    n_nf = 0
    changed = False

    for rec in snapshot:
        if rec.get("id") not in open_ids:
            continue
        symbol = str(rec.get("symbol") or "")
        tf = str(rec.get("tf") or "")
        df = None
        if refresh_fn is not None:
            try:
                refreshed = refresh_fn(symbol, tf)
            except Exception as exc:
                print(f"[warn] stats refresh {symbol} {tf}: {exc}")
                continue
            if refreshed is None:
                # pause / 100410 / timeout / нет данных — оставить open
                continue
            df = _normalize_ohlcv_df(refreshed)
            if df is None:
                continue
        else:
            df = _load_ohlcv_csv(csv_path_fn(symbol, tf))
            if df is None:
                continue
        bars = _bars_after_alert(df, int(rec["created_at_ms"]), tf)
        outcome = _resolve_outcome_on_bars(rec, bars)
        if outcome is None:
            continue
        rec.update(outcome)
        updated += 1
        changed = True
        if outcome["status"] == STATUS_TP:
            n_tp += 1
        elif outcome["status"] == STATUS_SL:
            n_sl += 1
        elif outcome["status"] == STATUS_EXPIRED:
            n_exp += 1
        elif outcome["status"] == STATUS_NO_FILL:
            n_nf += 1

    if changed:
        save_alert_log(snapshot, path=path)
    return {
        "updated": updated,
        "tp": n_tp,
        "sl": n_sl,
        "expired": n_exp,
        "no_fill": n_nf,
    }


def _period_start_ms(period: str | None, now_ms: int) -> int | None:
    if not period:
        return None
    key = str(period).strip().lower()
    if key == "7d":
        return now_ms - 7 * 24 * 60 * 60 * 1000
    if key == "30d":
        return now_ms - 30 * 24 * 60 * 60 * 1000
    return None


def _filter_records(
    records: list[dict[str, Any]],
    *,
    period: str | None = None,
    tf: str | None = None,
    type_: str | None = None,
    mode: str | None = None,
    now_ms: int | None = None,
) -> list[dict[str, Any]]:
    now = _now_ms(now_ms)
    start = _period_start_ms(period, now)
    out: list[dict[str, Any]] = []
    for r in records:
        created = int(r.get("created_at_ms") or 0)
        if start is not None and created < start:
            continue
        if tf and str(r.get("tf")) != str(tf):
            continue
        if type_ and str(r.get("type")) != str(type_):
            continue
        if mode:
            mode_s = str(mode)
            if mode_s not in {
                str(r.get("alert_filter") or ""),
                str(r.get("universe_mode") or ""),
            }:
                continue
        out.append(r)
    return out


def _agg(records: list[dict[str, Any]]) -> dict[str, Any]:
    tp = sum(1 for r in records if r.get("status") == STATUS_TP)
    sl = sum(1 for r in records if r.get("status") == STATUS_SL)
    opened = sum(1 for r in records if r.get("status") == STATUS_OPEN)
    expired = sum(1 for r in records if r.get("status") == STATUS_EXPIRED)
    no_fill = sum(1 for r in records if r.get("status") == STATUS_NO_FILL)
    closed_for_wr = tp + sl
    wr = (tp / closed_for_wr * 100.0) if closed_for_wr else 0.0
    rs: list[float] = []
    for r in records:
        if r.get("status") not in CLOSED_STATUSES:
            continue
        try:
            rs.append(float(r["r_multiple"]))
        except (TypeError, ValueError, KeyError):
            continue
    expectancy = (sum(rs) / len(rs)) if rs else 0.0
    filled = tp + sl + expired
    fill_denom = filled + no_fill
    fill_rate = (filled / fill_denom * 100.0) if fill_denom else None
    return {
        "total": len(records),
        "tp": tp,
        "sl": sl,
        "open": opened,
        "expired": expired,
        "no_fill": no_fill,
        "wr": wr,
        "expectancy": expectancy,
        "fill_rate": fill_rate,
    }


def get_stats(
    period: str | None = None,
    tf: str | None = None,
    type: str | None = None,
    mode: str | None = None,
    path: Path | None = None,
    *,
    now_ms: int | None = None,
) -> dict[str, Any]:
    _ensure_loaded(path)
    with _lock:
        all_recs = [dict(r) for r in _state]
    filtered = _filter_records(
        all_recs,
        period=period,
        tf=tf,
        type_=type,
        mode=mode,
        now_ms=now_ms,
    )
    stats = _agg(filtered)
    by_tf: dict[str, dict[str, Any]] = {}
    for key in ("1h", "4h", "1d"):
        subset = [r for r in filtered if str(r.get("tf")) == key]
        if subset:
            by_tf[key] = _agg(subset)
    by_type: dict[str, dict[str, Any]] = {}
    for key in sorted({str(r.get("type") or "SMS") for r in filtered}):
        subset = [r for r in filtered if str(r.get("type") or "SMS") == key]
        by_type[key] = _agg(subset)

    alert_filters = sorted(
        {str(r.get("alert_filter") or "") for r in filtered if str(r.get("alert_filter") or "")}
    )
    universe_modes = sorted(
        {
            str(r.get("universe_mode") or "")
            for r in filtered
            if str(r.get("universe_mode") or "")
        }
    )
    by_mode: dict[str, dict[str, Any]] = {}
    if len(alert_filters) > 1 or len(universe_modes) > 1:
        for af in alert_filters:
            subset = [r for r in filtered if str(r.get("alert_filter") or "") == af]
            by_mode[f"alert_filter={af}"] = _agg(subset)
        for um in universe_modes:
            subset = [r for r in filtered if str(r.get("universe_mode") or "") == um]
            by_mode[f"universe_mode={um}"] = _agg(subset)

    stats["by_tf"] = by_tf
    stats["by_type"] = by_type
    stats["by_mode"] = by_mode
    stats["period"] = period
    return stats


def _fmt_r(val: float) -> str:
    return f"{val:+.2f}R"


def _fmt_pct(val: float) -> str:
    return f"{val:.1f}%"


def _fmt_fill_rate(val: float | None) -> str:
    if val is None:
        return "n/a"
    return f"{val:.0f}%" if abs(val - round(val)) < 1e-9 else f"{val:.1f}%"


def _period_label(period: str | None) -> str:
    key = str(period or "").strip().lower()
    if key == "7d":
        return "7 дней"
    if key == "30d":
        return "30 дней"
    return "всё время"


def _fmt_counts_line(agg: dict[str, Any]) -> str:
    parts = [
        f"✅ TP: {agg['tp']}",
        f"❌ SL: {agg['sl']}",
        f"⏳ Open: {agg['open']}",
    ]
    if int(agg.get("expired") or 0) > 0:
        parts.append(f"⏰ Exp: {agg['expired']}")
    if int(agg.get("no_fill") or 0) > 0:
        parts.append(f"🚫 No-fill: {agg['no_fill']}")
    return " | ".join(parts)


def _fmt_line_agg(label: str, agg: dict[str, Any]) -> str:
    """Компактная строка разреза: TF / type / filter."""
    bits = [f"TP {agg['tp']}", f"SL {agg['sl']}", f"Open {agg['open']}"]
    if int(agg.get("expired") or 0) > 0:
        bits.append(f"Exp {agg['expired']}")
    if int(agg.get("no_fill") or 0) > 0:
        bits.append(f"No-fill {agg['no_fill']}")
    return (
        f"{label} ({agg['total']}): {' · '.join(bits)} | "
        f"WR {_fmt_pct(agg['wr'])} · E {_fmt_r(agg['expectancy'])}"
    )


def _fmt_mode_line(label: str, agg: dict[str, Any]) -> str:
    return (
        f"{label} ({agg['total']}): "
        f"WR {_fmt_pct(agg['wr'])} · E {_fmt_r(agg['expectancy'])}"
    )


def _group_aggs(
    records: list[dict[str, Any]], key: str
) -> dict[str, dict[str, Any]]:
    values = sorted(
        {str(r.get(key) or "") for r in records if str(r.get(key) or "")}
    )
    if len(values) <= 1:
        return {}
    out: dict[str, dict[str, Any]] = {}
    for val in values:
        subset = [r for r in records if str(r.get(key) or "") == val]
        out[val] = _agg(subset)
    return out


def format_stats(
    period: str | None = None,
    last_n: int | None = None,
    path: Path | None = None,
    *,
    now_ms: int | None = None,
) -> str:
    stats = get_stats(period=period, path=path, now_ms=now_ms)
    _ensure_loaded(path)
    with _lock:
        all_recs = [dict(r) for r in _state]
    filtered = _filter_records(all_recs, period=period, now_ms=now_ms)

    title = f"📊 Live stats · {_period_label(period)}"
    lines = [
        f"<b>{html.escape(title)}</b>",
        "",
        f"Сигналов: {stats['total']}",
        _fmt_counts_line(stats),
        (
            f"WR: {_fmt_pct(stats['wr'])} | E: {_fmt_r(stats['expectancy'])} | "
            f"Fill: {_fmt_fill_rate(stats.get('fill_rate'))}"
        ),
        html.escape(R_GROSS_NOTE),
    ]
    if stats["by_tf"]:
        lines.append("")
        lines.append("<b>По ТФ</b>")
        for key, agg in stats["by_tf"].items():
            lines.append(html.escape(_fmt_line_agg(key, agg)))
    if len(stats.get("by_type") or {}) > 1:
        lines.append("")
        lines.append("<b>По типу</b>")
        for key, agg in stats["by_type"].items():
            lines.append(html.escape(_fmt_line_agg(key, agg)))
    by_filter = _group_aggs(filtered, "alert_filter")
    if by_filter:
        lines.append("")
        lines.append("<b>По фильтру алертов</b>")
        for key, agg in by_filter.items():
            lines.append(html.escape(_fmt_mode_line(key, agg)))
    by_universe = _group_aggs(filtered, "universe_mode")
    if by_universe:
        lines.append("")
        lines.append("<b>По вселенной</b>")
        for key, agg in by_universe.items():
            lines.append(html.escape(_fmt_mode_line(key, agg)))
    strategy_keys = sorted(
        {str(r.get("strategy_filter") or "") for r in filtered if str(r.get("strategy_filter") or "")}
    )
    if strategy_keys:
        lines.append("")
        lines.append("<b>По фильтру стратегии</b>")
        for key in strategy_keys:
            subset = [r for r in filtered if str(r.get("strategy_filter") or "") == key]
            lines.append(html.escape(_fmt_mode_line(key, _agg(subset))))
    sniper_recs = [r for r in filtered if r.get("is_sniper") is True]
    ordinary_recs = [r for r in filtered if r.get("is_sniper") is False]
    if sniper_recs and ordinary_recs:
        lines.append("")
        lines.append("<b>По снайперу</b>")
        lines.append(
            html.escape(_fmt_mode_line("sniper", _agg(sniper_recs)))
        )
        lines.append(
            html.escape(_fmt_mode_line("ordinary", _agg(ordinary_recs)))
        )
    if last_n is not None and last_n > 0:
        lines.append("")
        lines.append(format_stats_last(last_n, path=path, period=period, now_ms=now_ms))
    return "\n".join(lines)


def _short_symbol(symbol: str) -> str:
    raw = str(symbol or "")
    return raw.split("/")[0] if raw else "—"


def _dir_arrow(direction: str) -> str:
    d = str(direction or "").lower()
    if d in {"bullish", "long"}:
        return "↑"
    if d in {"bearish", "short"}:
        return "↓"
    return "·"


def _last_status_tail(rec: dict[str, Any]) -> str:
    status = str(rec.get("status") or STATUS_OPEN)
    r_mult = rec.get("r_multiple")
    if status == STATUS_OPEN:
        return "open"
    if status == STATUS_TP:
        r_s = _fmt_r(float(r_mult)) if r_mult is not None else ""
        return f"TP {r_s}".strip()
    if status == STATUS_SL:
        r_s = _fmt_r(float(r_mult)) if r_mult is not None else "-1.00R"
        return f"SL {r_s}"
    if status == STATUS_EXPIRED:
        r_s = _fmt_r(float(r_mult)) if r_mult is not None else ""
        return f"expired {r_s}".strip()
    if status == STATUS_NO_FILL:
        return "no_fill"
    return status


def format_stats_last(
    n: int,
    path: Path | None = None,
    *,
    period: str | None = None,
    now_ms: int | None = None,
) -> str:
    _ensure_loaded(path)
    with _lock:
        all_recs = [dict(r) for r in _state]
    filtered = _filter_records(all_recs, period=period, now_ms=now_ms)
    filtered.sort(key=lambda r: int(r.get("created_at_ms") or 0), reverse=True)
    rows = filtered[: max(0, int(n))]
    lines = [f"<b>Последние {len(rows)}</b>"]
    if not rows:
        lines.append("—")
        return "\n".join(lines)
    for i, r in enumerate(rows, start=1):
        created = int(r.get("created_at_ms") or 0)
        date = time.strftime("%d.%m %H:%M", time.gmtime(created / 1000.0))
        line = (
            f"{i}. {_short_symbol(str(r.get('symbol') or ''))} "
            f"{r.get('tf')} {_dir_arrow(str(r.get('direction') or ''))} · "
            f"{_last_status_tail(r)} · {date}"
        )
        extra = []
        if r.get("entry_deviation_pct") is not None:
            extra.append(f"dev {float(r['entry_deviation_pct']):.2f}%")
        if r.get("trend_strength") is not None:
            extra.append(f"сила {int(r['trend_strength'])}")
        if extra:
            line += " · " + " · ".join(extra)
        lines.append(html.escape(line))
    return "\n".join(lines)
