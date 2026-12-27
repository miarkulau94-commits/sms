"""Сканер фьючерсов BingX: SMS/Breakout + Telegram-управление режимами ТФ."""

from __future__ import annotations

import html
import json
import os
import random
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import ccxt
import pandas as pd
import requests
from dotenv import load_dotenv

import alert_memory as _alert_memory
import alert_stats as _alert_stats
import pause_cache as _pause_cache
import universe as _universe

MSK = ZoneInfo("Europe/Moscow")

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

DATA_DIR = BASE_DIR / "data"
SETTINGS_PATH = DATA_DIR / "bot_settings.json"
# pause_cache читает DATA_DIR / pause_cache.json (рядом с bot_settings)
TIMEFRAMES = ("1h", "4h", "1d")
TIMEFRAME_MS = {
    "1h": 60 * 60 * 1000,
    "4h": 4 * 60 * 60 * 1000,
    "1d": 24 * 60 * 60 * 1000,
}
TF_PERIOD = {
    "1h": timedelta(hours=1),
    "4h": timedelta(hours=4),
    "1d": timedelta(days=1),
}
BOOTSTRAP_DAYS = {
    "1h": 14,
    "4h": 30,
    "1d": 120,
}
SCAN_INTERVAL = 60 * 60  # 1 час
CONFIRM_TTL_SEC = 60
DEFAULT_PIVOT_LEFT = 10
DEFAULT_PIVOT_RIGHT = 1
PIVOT_LEFT_MIN, PIVOT_LEFT_MAX = 1, 20
PIVOT_RIGHT_MIN, PIVOT_RIGHT_MAX = 1, 10
# max_entry_deviation в настройках — в процентах (1.0 = 1%); константа/env — доля (0.01 = 1%)
MAX_ENTRY_DEVIATION_PCT_MIN, MAX_ENTRY_DEVIATION_PCT_MAX = 0.1, 5.0
# HTF CSV: не дергать API, если файл ещё «свежий» (сек с mtime)
_HTF_CSV_CACHE_SEC = {
    "4h": 4 * 60 * 60,
    "1d": 24 * 60 * 60,
}


def _env_int(name: str, default: int) -> int:
    try:
        return int(float(os.getenv(name, str(default))))
    except (TypeError, ValueError):
        return default


def _env_max_entry_deviation_frac() -> float:
    try:
        frac = float(os.getenv("MAX_ENTRY_DEVIATION", "0.01"))
    except (TypeError, ValueError):
        frac = 0.01
    # 0.1% … 5% в долях
    return max(0.001, min(0.05, frac))


MAX_ENTRY_DEVIATION = _env_max_entry_deviation_frac()


def _default_max_entry_deviation_pct() -> float:
    """Доля MAX_ENTRY_DEVIATION → проценты для bot_settings / Telegram."""
    pct = MAX_ENTRY_DEVIATION * 100.0
    return max(
        MAX_ENTRY_DEVIATION_PCT_MIN,
        min(MAX_ENTRY_DEVIATION_PCT_MAX, pct),
    )


DEFAULT_MAX_ENTRY_DEVIATION_PCT = _default_max_entry_deviation_pct()

# Риск/прибыль: стоп за структурой + TP = N × риск (RR 1:N)
DEFAULT_TP_RR = 2.0
TP_RR_MIN, TP_RR_MAX = 0.5, 10.0
DEFAULT_STOP_BUFFER_PCT = 0.2  # % за пивотом/блоком
STOP_BUFFER_PCT_MIN, STOP_BUFFER_PCT_MAX = 0.05, 2.0


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


# Лимит запросов к BingX (пауза = 1/RPS). Дефолт 4 → ~0.25 с.
GLOBAL_RPS_LIMIT = max(1, _env_int("GLOBAL_RPS_LIMIT", 4))

# 100410: 1 исходный запрос + 3 повтора; паузы 2→4→8 с + jitter [0, 1]
_TOO_MANY_BACKOFF_SEC = (2.0, 4.0, 8.0)
_TOO_MANY_MAX_RETRIES = 3

# SMS: доля объёма 5m-свечей в тени пивота (wick volume %)
DEFAULT_WICK_VOL_MIN = _env_float("WICK_VOL_MIN", 20.0)
DEFAULT_WICK_VOL_STRONG = _env_float("WICK_VOL_STRONG", 40.0)

# TP vs дневные препятствия (пивоты / EQH-EQL / Day Open)
DEFAULT_MIN_RR_FACT = _env_float("MIN_RR_FACT", 1.0)
MIN_RR_FACT_MIN, MIN_RR_FACT_MAX = 0.5, 5.0
DEFAULT_TP_BARRIER_BUFFER = _env_float("TP_BARRIER_BUFFER", 0.1)  # % от барьера
TP_BARRIER_BUFFER_MIN, TP_BARRIER_BUFFER_MAX = 0.05, 2.0


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or str(raw).strip() == "":
        return default
    return str(raw).strip().lower() in {"1", "true", "yes", "on", "да"}


DEFAULT_USE_TP_BARRIERS = _env_bool("USE_TP_BARRIERS", True)
DEFAULT_USE_DAY_OPEN_BARRIER = _env_bool("USE_DAY_OPEN_BARRIER", False)
EQ_LEVEL_TOL_PCT = 0.15  # допуск «равных» пивотов для EQH/EQL

# Тип алертов (независимо от /mode_* таймфреймов поиска)
ALERT_FILTER_SNIPER = "sniper_sms"
ALERT_FILTER_ORDINARY = "ordinary_sms"
ALERT_FILTER_ALL_SMS = "all_sms"
ALERT_FILTER_ALL = "all"  # SMS + Breakout
ALERT_FILTERS = (
    ALERT_FILTER_SNIPER,
    ALERT_FILTER_ORDINARY,
    ALERT_FILTER_ALL_SMS,
    ALERT_FILTER_ALL,
)
ALERT_FILTER_LABELS = {
    ALERT_FILTER_SNIPER: "только снайпер SMS",
    ALERT_FILTER_ORDINARY: "только обычные SMS",
    ALERT_FILTER_ALL_SMS: "все SMS (снайпер + обычные)",
    ALERT_FILTER_ALL: "SMS + Breakout (все)",
}

DEFAULT_BOT_SETTINGS: dict = {
    "paused": False,
    "signal_tfs": ["1h", "4h"],
    "pivot_left": DEFAULT_PIVOT_LEFT,
    "pivot_right": DEFAULT_PIVOT_RIGHT,
    # дефолт: только снайперский SMS (без обычных и без Breakout)
    "alert_filter": ALERT_FILTER_SNIPER,
    # совместимость со старыми settings / тестами
    "sniper_sms_only": True,
    "max_entry_deviation": DEFAULT_MAX_ENTRY_DEVIATION_PCT,
    "tp_rr": DEFAULT_TP_RR,
    "stop_buffer_pct": DEFAULT_STOP_BUFFER_PCT,
    "wick_vol_min": DEFAULT_WICK_VOL_MIN,
    "wick_vol_strong": DEFAULT_WICK_VOL_STRONG,
    "min_rr_fact": DEFAULT_MIN_RR_FACT,
    "tp_barrier_buffer": DEFAULT_TP_BARRIER_BUFFER,
    "use_tp_barriers": DEFAULT_USE_TP_BARRIERS,
    "use_day_open_barrier": DEFAULT_USE_DAY_OPEN_BARRIER,
    "universe_mode": "all",
}

UNIVERSE_MODE_ALL = "all"
UNIVERSE_MODE_TOP200 = "top200"
# Live-проверка 4h sniper. Бэктест брал deviation по close алерта;
# live считает |тикер − Entry| / Entry. Строго больше 1%.
SNIPER_QUALITY_FILTER = True
STRATEGY_FILTER_NAME = "4h_sniper_dev_strength"
STRATEGY_FILTER_LABEL = "4h sniper + deviation > 1% + сила 1D ≥ 4"
MIN_LIVE_ENTRY_DEVIATION_PCT = 1.0
MIN_1D_TREND_STRENGTH = 4
# Число пар BingX с последнего скана. /status не ходит в биржу.
_bingx_universe_pair_count: int | None = None

TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

# Кэш wick volume %: f"{symbol}_{pivot_ts_ms}" → pct | None
wick_cache: dict[str, float | None] = {}

# Telegram-управление: пробуждение главного цикла + pending-подтверждения
_wake_event = threading.Event()
_pending_confirm: dict[str, dict] = {}
_pivot_draft: dict[str, dict] = {}  # chat_id → {left?: int}
_tg_offset: int | None = None
_settings_lock = threading.Lock()


class MarketPausedError(Exception):
    """Рынок на паузе у BingX (код 109415 / is pause)."""


def rate_limit_sleep() -> None:
    """Пауза между запросами к BingX (~0.25 с при GLOBAL_RPS_LIMIT=4)."""
    time.sleep(1.0 / GLOBAL_RPS_LIMIT)


def _make_exchange() -> ccxt.bingx:
    return ccxt.bingx(
        {
            "enableRateLimit": True,
            "options": {"defaultType": "swap"},
        }
    )


def _is_pause_error(exc: Exception) -> bool:
    """Только реальный pause рынка. 109429 (бан за много 109415) — НЕ pause."""
    text = str(exc).lower()
    if "109429" in text or "over 10 error" in text:
        return False
    return "is pause" in text or "109415" in text


def _is_too_many_requests_error(exc: Exception) -> bool:
    """BingX 100410 / Too many requests — backoff 2→4→8 с jitter, 3 повтора."""
    text = str(exc)
    low = text.lower()
    return (
        "100410" in text
        or "too many requests" in low
        or "请稍后重试" in text
    )


def _is_retryable_api_error(exc: Exception) -> bool:
    """Временные ошибки BingX (не 100410): 109429 и т.п."""
    if _is_too_many_requests_error(exc):
        return False
    text = str(exc)
    return "109429" in text or "over 10 error" in text.lower()


def _retry_sleep_seconds(exc: Exception) -> float:
    """Для 109429 ждём до can retry after time; иначе 5 сек."""
    text = str(exc)
    if "109429" in text or "over 10 error" in text.lower():
        # "...can retry after time: 1795908743527"
        m = re.search(r"retry after time:\s*(\d+)", text, re.I)
        if m:
            retry_ms = int(m.group(1))
            wait = max(5.0, retry_ms / 1000.0 - time.time())
            # не больше 15 минут за один sleep
            return min(wait, 15 * 60)
        return 60.0
    return 5.0


def _too_many_backoff_sleep(retry_n: int) -> float:
    """Пауза перед повтором N (1..3): 2/4/8 + random.uniform(0, 1)."""
    base = _TOO_MANY_BACKOFF_SEC[retry_n - 1]
    return base + random.uniform(0.0, 1.0)


def _fetch_ohlcv_with_retry(
    exchange: ccxt.bingx,
    symbol: str,
    timeframe: str,
    since: int | None = None,
    limit: int = 500,
) -> list | None:
    """OHLCV с retry. 100410 → backoff 2→4→8 + jitter, 3 повтора; pause → MarketPausedError."""
    too_many_retries = 0
    timeout_retried = False
    while True:
        try:
            batch = exchange.fetch_ohlcv(symbol, timeframe, since=since, limit=limit)
            rate_limit_sleep()
            return batch or []
        except (ccxt.RateLimitExceeded, ccxt.DDoSProtection) as exc:
            print(f"[rate limit] {symbol} {timeframe}: {exc}; пауза 5 сек, повтор...")
            time.sleep(5)
        except ccxt.RequestTimeout:
            # RequestTimeout → NetworkError → OperationFailed; не 100410, без backoff
            if timeout_retried:
                raise
            timeout_retried = True
            print(
                f"[info] request timeout retry 1/1 sleep 2s: "
                f"{symbol} {timeframe}"
            )
            time.sleep(2)
            continue
        except (ccxt.ExchangeError, ccxt.OperationFailed) as exc:
            # BingX 100410 в ccxt 4.x → OperationFailed, не ExchangeError
            if _is_pause_error(exc):
                raise MarketPausedError(f"{symbol} {timeframe}: {exc}") from exc
            if _is_too_many_requests_error(exc):
                if too_many_retries >= _TOO_MANY_MAX_RETRIES:
                    print(
                        f"[warn] rate limit retry failed after 3 retries: "
                        f"{symbol} {timeframe}"
                    )
                    return None
                too_many_retries += 1
                sleep_s = _too_many_backoff_sleep(too_many_retries)
                print(
                    f"[info] rate limit retry {too_many_retries}/3 "
                    f"sleep {sleep_s:.2f}s"
                )
                time.sleep(sleep_s)
                continue
            if _is_retryable_api_error(exc):
                wait = _retry_sleep_seconds(exc)
                print(
                    f"[retry] {symbol} {timeframe}: временная ошибка API, "
                    f"пауза {wait:.0f} сек, повтор... ({exc})"
                )
                time.sleep(wait)
                continue
            raise

def _symbol_to_filename(symbol: str, timeframe: str) -> str:
    """BTC/USDT:USDT + 1h -> BTC_USDT_USDT_1h.csv"""
    safe = symbol.replace("/", "_").replace(":", "_")
    return f"{safe}_{timeframe}.csv"


def _csv_path(symbol: str, timeframe: str) -> Path:
    return DATA_DIR / _symbol_to_filename(symbol, timeframe)


def _ohlcv_to_dataframe(ohlcv: list) -> pd.DataFrame:
    df = pd.DataFrame(ohlcv, columns=["timestamp", "open", "high", "low", "close", "volume"])
    df["timestamp"] = pd.to_datetime(df["timestamp"], unit="ms", utc=True)
    return df


def _normalize_ts(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    if out["timestamp"].dt.tz is None:
        out["timestamp"] = out["timestamp"].dt.tz_localize("UTC")
    else:
        out["timestamp"] = out["timestamp"].dt.tz_convert("UTC")
    return out


def get_all_usdt_futures(exchange: ccxt.bingx | None = None) -> list[str]:
    """Возвращает список всех USDT swap-пар на BingX."""
    ex = exchange or _make_exchange()
    try:
        while True:
            try:
                markets = ex.load_markets()
                rate_limit_sleep()
                break
            except (ccxt.RateLimitExceeded, ccxt.DDoSProtection) as exc:
                print(f"[rate limit] load_markets: {exc}; пауза 5 сек, повтор...")
                time.sleep(5)
        symbols = []
        for symbol, market in markets.items():
            if market.get("active") is not True:
                continue
            # только USDT-M perpetual swap (не COIN-M)
            if market.get("type") != "swap" and not market.get("swap"):
                continue
            if market.get("quote") != "USDT":
                continue
            if market.get("linear") is not True:
                continue
            # NCC/TradFi не режем здесь — пропускаем только при реальном pause в API
            symbols.append(symbol)
        return sorted(symbols)
    except Exception as exc:
        print(f"[ошибка] get_all_usdt_futures: {exc}")
        return []


def _log_skip_pause_cache(symbol: str) -> None:
    until = _pause_cache.get_pause_until(symbol)
    if until is None:
        print(f"[skip] pause cache (до ?)")
        return
    print(
        f"[skip] pause cache (до {_pause_cache.format_pause_until_utc(until)})"
    )


def download_initial_data(
    symbol: str,
    timeframe: str = "1h",
    days: int | None = None,
    exchange: ccxt.bingx | None = None,
) -> pd.DataFrame | None:
    """Скачивает свечи и сохраняет в data/*_{timeframe}.csv."""
    if timeframe not in TIMEFRAME_MS:
        raise ValueError(f"Неизвестный таймфрейм: {timeframe}")
    if _pause_cache.is_paused(symbol):
        _log_skip_pause_cache(symbol)
        return None

    ex = exchange or _make_exchange()
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    path = _csv_path(symbol, timeframe)
    days = days if days is not None else BOOTSTRAP_DAYS.get(timeframe, 14)
    tf_ms = TIMEFRAME_MS[timeframe]
    since = ex.milliseconds() - days * 24 * 60 * 60 * 1000
    all_rows: list = []
    closed_before = ex.milliseconds() - tf_ms

    try:
        while True:
            batch = _fetch_ohlcv_with_retry(ex, symbol, timeframe, since=since, limit=500)
            if not batch:
                break
            last_ts = batch[-1][0]
            for row in batch:
                if row[0] <= closed_before:
                    all_rows.append(row)
            if last_ts > closed_before:
                break
            if len(batch) < 500:
                break
            since = last_ts + tf_ms

        if not all_rows:
            return None

        df = _ohlcv_to_dataframe(all_rows)
        df = df.drop_duplicates(subset=["timestamp"]).sort_values("timestamp").reset_index(drop=True)
        df.to_csv(path, index=False)
        print(f"[ok] {symbol} {timeframe}: сохранено {len(df)} свечей -> {path.name}")
        return df
    except MarketPausedError:
        raise
    except Exception as exc:
        if _is_pause_error(exc):
            raise MarketPausedError(f"{symbol} {timeframe}: {exc}") from exc
        print(f"[ошибка] download_initial_data({symbol}, {timeframe}): {exc}")
        return None


def update_data(
    symbol: str,
    timeframe: str = "1h",
    exchange: ccxt.bingx | None = None,
) -> pd.DataFrame | None:
    """Обновляет CSV указанного таймфрейма; если нет файла — bootstrap."""
    if timeframe not in TIMEFRAME_MS:
        raise ValueError(f"Неизвестный таймфрейм: {timeframe}")
    if _pause_cache.is_paused(symbol):
        _log_skip_pause_cache(symbol)
        return None

    ex = exchange or _make_exchange()
    path = _csv_path(symbol, timeframe)
    tf_ms = TIMEFRAME_MS[timeframe]

    if not path.exists():
        print(f"[info] CSV {symbol} {timeframe} не найден — первичная загрузка")
        return download_initial_data(symbol, timeframe=timeframe, exchange=ex)

    # 4h/1d: если CSV ещё свежий — без fetch (режет 100410 на режиме 1h)
    cache_sec = _HTF_CSV_CACHE_SEC.get(timeframe)
    if cache_sec is not None:
        try:
            age = time.time() - path.stat().st_mtime
        except OSError:
            age = cache_sec + 1
        if age < cache_sec:
            try:
                cached = _normalize_ts(pd.read_csv(path, parse_dates=["timestamp"]))
                if not cached.empty:
                    print(
                        f"[cache] {symbol} {timeframe}: CSV свежий "
                        f"({age / 3600:.1f}ч < {cache_sec / 3600:.0f}ч), без fetch"
                    )
                    return cached
            except Exception:
                pass  # битый CSV → обычное обновление ниже

    try:
        df = _normalize_ts(pd.read_csv(path, parse_dates=["timestamp"]))
        if df.empty:
            return download_initial_data(symbol, timeframe=timeframe, exchange=ex)

        last_ts = int(df["timestamp"].iloc[-1].timestamp() * 1000)
        # Отступаем на 3 свечи назад — перекачиваем хвост и перезаписываем через keep="last"
        since = last_ts - 3 * tf_ms
        new_rows: list = []
        # Свеча open=ts закрыта при now >= ts + tf_ms  =>  ts <= now - tf_ms
        closed_before = ex.milliseconds() - tf_ms

        while True:
            batch = _fetch_ohlcv_with_retry(ex, symbol, timeframe, since=since, limit=500)
            if not batch:
                break

            last_batch_ts = batch[-1][0]

            # Добавляем только закрытые свечи
            for row in batch:
                if row[0] <= closed_before:
                    new_rows.append(row)

            # Если последняя свеча в ответе ещё не закрыта — закрытые уже забрали, стоп
            if last_batch_ts > closed_before:
                break

            # Последняя в batch закрыта: если биржа отдала неполный лимит — это всё
            if len(batch) < 500:
                break

            # Иначе листаем дальше
            since = last_batch_ts + tf_ms

        # Если после цикла last закрытая свеча всё ещё не дотянута — один доп. запрос
        newest_closed = max((r[0] for r in new_rows), default=last_ts)
        if newest_closed < closed_before:
            batch = _fetch_ohlcv_with_retry(
                ex, symbol, timeframe, since=newest_closed, limit=500
            )
            if batch:
                for row in batch:
                    if newest_closed < row[0] <= closed_before:
                        new_rows.append(row)

        if not new_rows:
            print(f"[info] {symbol} {timeframe}: новых свечей нет")
            return df

        new_df = _ohlcv_to_dataframe(new_rows)
        combined = (
            pd.concat([df, new_df], ignore_index=True)
            .drop_duplicates(subset=["timestamp"], keep="last")
            .sort_values("timestamp")
            .reset_index(drop=True)
        )
        combined.to_csv(path, index=False)
        print(f"[ok] {symbol} {timeframe}: было {len(df)}, стало {len(combined)}")
        return combined
    except MarketPausedError:
        raise
    except Exception as exc:
        if _is_pause_error(exc):
            raise MarketPausedError(f"{symbol} {timeframe}: {exc}") from exc
        print(
            f"[ошибка] update_data({symbol}, {timeframe}): "
            f"{type(exc).__name__}: {exc}"
        )
        return None


def _delete_symbol_csvs(symbol: str) -> None:
    """
    Удаляет CSV всех ТФ по монете.
    Не вызывать из 109415 / pause_cache — ручная очистка / data_io / тесты.
    """
    for tf in TIMEFRAMES:
        path = _csv_path(symbol, tf)
        if path.exists():
            try:
                path.unlink()
                print(f"[clean] удалён {path.name}")
            except OSError as exc:
                print(f"[clean] не удалось удалить {path.name}: {exc}")


def find_pivots(
    df: pd.DataFrame,
    left: int = DEFAULT_PIVOT_LEFT,
    right: int = DEFAULT_PIVOT_RIGHT,
) -> tuple[list[dict], list[dict]]:
    highs: list[dict] = []
    lows: list[dict] = []
    n = len(df)
    if n < left + right + 1:
        return highs, lows

    high = df["high"].to_numpy()
    low = df["low"].to_numpy()
    ts = df["timestamp"]

    for i in range(left, n - right):
        h = high[i]
        left_ok_h = bool(h > high[i - left : i].max()) if left > 0 else True
        right_ok_h = bool(h > high[i + 1 : i + right + 1].max())
        if left_ok_h and right_ok_h:
            highs.append({"index": i, "price": float(h), "timestamp": ts.iloc[i]})
        l = low[i]
        left_ok_l = bool(l < low[i - left : i].min()) if left > 0 else True
        right_ok_l = bool(l < low[i + 1 : i + right + 1].min())
        if left_ok_l and right_ok_l:
            lows.append({"index": i, "price": float(l), "timestamp": ts.iloc[i]})

    return highs, lows


def get_trend(
    df: pd.DataFrame,
    left: int = DEFAULT_PIVOT_LEFT,
    right: int = DEFAULT_PIVOT_RIGHT,
) -> str:
    """
    Тренд по последним 2 подтверждённым High и Low.
    bullish: HH + HL | bearish: LH + LL | иначе neutral.
    """
    try:
        work = df.reset_index(drop=True)
        highs, lows = find_pivots(work, left=left, right=right)
        if len(highs) < 2 or len(lows) < 2:
            return "neutral"

        h1, h2 = highs[-2], highs[-1]
        l1, l2 = lows[-2], lows[-1]

        if h2["price"] > h1["price"] and l2["price"] > l1["price"]:
            return "bullish"
        if h2["price"] < h1["price"] and l2["price"] < l1["price"]:
            return "bearish"
        return "neutral"
    except Exception as exc:
        print(f"[ошибка] get_trend: {exc}")
        return "neutral"


def find_sms_signals(
    df: pd.DataFrame,
    symbol: str = "",
    left: int = DEFAULT_PIVOT_LEFT,
    right: int = DEFAULT_PIVOT_RIGHT,
    only_last: bool = True,
    vol_sma: int = 20,
    vol_mult: float = 1.1,
    stop_buffer_pct: float = DEFAULT_STOP_BUFFER_PCT,
    tp_rr: float = DEFAULT_TP_RR,
) -> list[dict]:
    """
    SMS (Failed Swing) — сигнал в момент пивота h2/l2 (без ожидания BOS).
    Entry = close свечи пивота; Stop за пивотом; TP = риск × tp_rr.
    only_last: паттерн только что подтверждён (confirm bar = последняя закрытая свеча).
    """
    required = {"timestamp", "open", "high", "low", "close", "volume"}
    if not required.issubset(df.columns):
        missing = required - set(df.columns)
        raise ValueError(f"В DataFrame нет колонок: {sorted(missing)}")

    try:
        work = df.reset_index(drop=True)
        n = len(work)
        vol_ma = work["volume"].rolling(vol_sma).mean()
        pivot_highs, pivot_lows = find_pivots(work, left=left, right=right)
        signals: list[dict] = []

        def _volume_ok(j: int) -> bool:
            sma = vol_ma.iloc[j]
            if pd.isna(sma):
                return False
            return float(work["volume"].iloc[j]) > float(sma) * vol_mult

        def _just_confirmed(pivot_idx: int) -> bool:
            """Пивот подтверждён строго на последней закрытой свече (после right баров).

            Важно: не брать penultimate — иначе при часовом скане 4h/1d
            паттерн «свежий» ещё один бар и алертится каждый час.
            """
            confirm_idx = pivot_idx + right
            return confirm_idx == n - 1

        # Медвежий SMS: HH затем LH — сигнал на h2
        for i in range(2, len(pivot_highs)):
            h0, h1, h2 = pivot_highs[i - 2], pivot_highs[i - 1], pivot_highs[i]
            if not (h1["price"] > h0["price"] and h2["price"] < h1["price"]):
                continue
            j = h2["index"]
            if only_last and not _just_confirmed(j):
                continue
            if not _volume_ok(j):
                continue
            entry = float(work["close"].iloc[j])
            pivot_high = float(work["high"].iloc[j])
            stop, tp = levels_from_structure(
                "bearish",
                entry,
                pivot_high,
                stop_buffer_pct=stop_buffer_pct,
                tp_rr=tp_rr,
            )
            signals.append(
                {
                    "symbol": symbol,
                    "signal_type": "SMS",
                    "direction": "bearish",
                    "entry": entry,
                    "stop": stop,
                    "tp": tp,
                    "tp_rr": normalize_tp_rr(tp_rr),
                    "stop_buffer_pct": normalize_stop_buffer_pct(stop_buffer_pct),
                    "volume": float(work["volume"].iloc[j]),
                    "timestamp": work["timestamp"].iloc[j],
                    "pivot_idx": int(j),
                }
            )

        # Бычий SMS: LL затем HL — сигнал на l2
        for i in range(2, len(pivot_lows)):
            l0, l1, l2 = pivot_lows[i - 2], pivot_lows[i - 1], pivot_lows[i]
            if not (l1["price"] < l0["price"] and l2["price"] > l1["price"]):
                continue
            j = l2["index"]
            if only_last and not _just_confirmed(j):
                continue
            if not _volume_ok(j):
                continue
            entry = float(work["close"].iloc[j])
            pivot_low = float(work["low"].iloc[j])
            stop, tp = levels_from_structure(
                "bullish",
                entry,
                pivot_low,
                stop_buffer_pct=stop_buffer_pct,
                tp_rr=tp_rr,
            )
            signals.append(
                {
                    "symbol": symbol,
                    "signal_type": "SMS",
                    "direction": "bullish",
                    "entry": entry,
                    "stop": stop,
                    "tp": tp,
                    "tp_rr": normalize_tp_rr(tp_rr),
                    "stop_buffer_pct": normalize_stop_buffer_pct(stop_buffer_pct),
                    "volume": float(work["volume"].iloc[j]),
                    "timestamp": work["timestamp"].iloc[j],
                    "pivot_idx": int(j),
                }
            )

        signals.sort(key=lambda s: s["timestamp"])
        if not only_last:
            return signals
        return [signals[-1]] if signals else []
    except Exception as exc:
        print(f"[ошибка] find_sms_signals: {exc}")
        return []


def find_ote_signals(
    df: pd.DataFrame,
    symbol: str = "",
    left: int = DEFAULT_PIVOT_LEFT,
    right: int = DEFAULT_PIVOT_RIGHT,
    only_last: bool = True,
    max_bars_after_bos: int = 20,
) -> list[dict]:
    """
    A+ (OTE): после последнего BOS — зона Fib 0.618 импульса.
    Сигнал, если свеча коснулась entry (±0.1%) не позже max_bars_after_bos.
    TP = entry ± risk*2 (RR 1:2).
    """
    try:
        work = df.reset_index(drop=True)
        highs, lows = find_pivots(work, left=left, right=right)
        if len(highs) < 1 or len(lows) < 1 or len(work) < 3:
            return []

        signals: list[dict] = []
        buffer = 0.001  # 0.1%

        def _touched(j: int, entry: float) -> bool:
            lo = float(work["low"].iloc[j])
            hi = float(work["high"].iloc[j])
            return lo <= entry * (1 + buffer) and hi >= entry * (1 - buffer)

        # --- Последний бычий BOS: close выше swing high ---
        last_bull: dict | None = None
        for sh in highs:
            prior_lows = [p for p in lows if p["index"] < sh["index"]]
            if not prior_lows:
                continue
            sl = prior_lows[-1]
            for j in range(sh["index"] + 1, len(work)):
                if float(work["close"].iloc[j]) > sh["price"]:
                    cand = {"bos_idx": j, "high": sh["price"], "low": sl["price"]}
                    if last_bull is None or cand["bos_idx"] >= last_bull["bos_idx"]:
                        last_bull = cand
                    break

        if last_bull is not None:
            impulse = last_bull["high"] - last_bull["low"]
            if impulse > 0:
                entry = last_bull["high"] - 0.618 * impulse
                stop = last_bull["low"] * 0.998
                risk = abs(entry - stop)
                tp = entry + risk * 2.0
                start = last_bull["bos_idx"] + 1
                idxs = range(start, len(work))
                if only_last:
                    idxs = [len(work) - 1] if len(work) - 1 >= start else []
                for j in idxs:
                    if j - last_bull["bos_idx"] > max_bars_after_bos:
                        break  # сетап просрочен
                    if not _touched(j, entry):
                        continue
                    signals.append(
                        {
                            "symbol": symbol,
                            "signal_type": "A+ (OTE)",
                            "direction": "bullish",
                            "entry": entry,
                            "stop": stop,
                            "tp": tp,
                            "volume": float(work["volume"].iloc[j]),
                            "timestamp": work["timestamp"].iloc[j],
                        }
                    )
                    if only_last:
                        break

        # --- Последний медвежий BOS: close ниже swing low ---
        last_bear: dict | None = None
        for sl in lows:
            prior_highs = [p for p in highs if p["index"] < sl["index"]]
            if not prior_highs:
                continue
            sh = prior_highs[-1]
            for j in range(sl["index"] + 1, len(work)):
                if float(work["close"].iloc[j]) < sl["price"]:
                    cand = {"bos_idx": j, "high": sh["price"], "low": sl["price"]}
                    if last_bear is None or cand["bos_idx"] >= last_bear["bos_idx"]:
                        last_bear = cand
                    break

        if last_bear is not None:
            impulse = last_bear["high"] - last_bear["low"]
            if impulse > 0:
                entry = last_bear["low"] + 0.618 * impulse
                stop = last_bear["high"] * 1.002
                risk = abs(entry - stop)
                tp = entry - risk * 2.0
                start = last_bear["bos_idx"] + 1
                idxs = range(start, len(work))
                if only_last:
                    idxs = [len(work) - 1] if len(work) - 1 >= start else []
                for j in idxs:
                    if j - last_bear["bos_idx"] > max_bars_after_bos:
                        break  # сетап просрочен
                    if not _touched(j, entry):
                        continue
                    signals.append(
                        {
                            "symbol": symbol,
                            "signal_type": "A+ (OTE)",
                            "direction": "bearish",
                            "entry": entry,
                            "stop": stop,
                            "tp": tp,
                            "volume": float(work["volume"].iloc[j]),
                            "timestamp": work["timestamp"].iloc[j],
                        }
                    )
                    if only_last:
                        break

        signals.sort(key=lambda s: s["timestamp"])
        return signals
    except Exception as exc:
        print(f"[ошибка] find_ote_signals: {exc}")
        return []


def find_breaker_signals(
    df: pd.DataFrame,
    symbol: str = "",
    left: int = DEFAULT_PIVOT_LEFT,
    right: int = DEFAULT_PIVOT_RIGHT,
    only_last: bool = True,
    stop_buffer_pct: float = DEFAULT_STOP_BUFFER_PCT,
    tp_rr: float = DEFAULT_TP_RR,
) -> list[dict]:
    """
    Breakout & Close: пробой блока с закреплением после последнего BOS.
    Медвежий: после нисходящего BOS блок = последняя бычья свеча до BOS;
      сигнал, если close строго ниже Low блока.
    Бычий: после восходящего BOS блок = последняя медвежья свеча до BOS;
      сигнал, если close строго выше High блока.
    only_last: пробой на последней закрытой свече.
    """
    try:
        work = df.reset_index(drop=True)
        n = len(work)
        highs, lows = find_pivots(work, left=left, right=right)
        if len(highs) < 1 or len(lows) < 1 or n < 20:
            return []

        signals: list[dict] = []
        avg_candle_size = float((work["high"] - work["low"]).abs().rolling(20).mean().iloc[-1])
        vol_sma = work["volume"].rolling(20).mean()
        if pd.isna(avg_candle_size) or avg_candle_size <= 0:
            return []

        # Фильтр ренджа: узкий боковик (< 2.5%) — без Breakout
        max_high_20 = float(work["high"].rolling(20).max().iloc[-1])
        min_low_20 = float(work["low"].rolling(20).min().iloc[-1])
        if pd.isna(max_high_20) or pd.isna(min_low_20) or min_low_20 <= 0:
            return []
        range_percent = (max_high_20 - min_low_20) / min_low_20 * 100.0
        if range_percent < 2.5:
            return []

        def _last_bear_bos() -> int | None:
            last: int | None = None
            for sl in lows:
                for j in range(sl["index"] + 1, n):
                    if float(work["close"].iloc[j]) < sl["price"]:
                        if last is None or j >= last:
                            last = j
                        break
            return last

        def _last_bull_bos() -> int | None:
            last: int | None = None
            for sh in highs:
                for j in range(sh["index"] + 1, n):
                    if float(work["close"].iloc[j]) > sh["price"]:
                        if last is None or j >= last:
                            last = j
                        break
            return last

        def _block_before(bos_idx: int, bullish_candle: bool) -> int | None:
            for k in range(bos_idx - 1, -1, -1):
                o = float(work["open"].iloc[k])
                c = float(work["close"].iloc[k])
                if bullish_candle and c > o:
                    return k
                if not bullish_candle and c < o:
                    return k
            return None

        def _check_idxs(bos_idx: int) -> list[int]:
            if only_last:
                # только последняя закрытая свеча (см. find_sms_signals._just_confirmed)
                return [n - 1] if n - 1 >= bos_idx else []
            return list(range(bos_idx, n))

        def _block_size_ok(block_high: float, block_low: float) -> bool:
            """Только крупные блоки: >= 1.2 × средней свечи (20)."""
            block_size = abs(block_high - block_low)
            return block_size >= avg_candle_size * 1.2

        def _body_ok(j: int, block_high: float, block_low: float) -> bool:
            """Отсекает свечи-монстры: body > 50% размера блока."""
            body_size = abs(
                float(work["close"].iloc[j]) - float(work["open"].iloc[j])
            )
            zone_size = abs(block_high - block_low)
            if zone_size <= 0:
                return False
            return body_size <= zone_size * 0.5

        def _volume_ok(j: int) -> bool:
            """Объём пробоя > SMA(20) × 1.2."""
            sma = vol_sma.iloc[j]
            if pd.isna(sma):
                return False
            return float(work["volume"].iloc[j]) > float(sma) * 1.2

        # --- Шорт: нисходящий BOS → бычий блок → close < Low блока ---
        bear_bos = _last_bear_bos()
        if bear_bos is not None:
            block_i = _block_before(bear_bos, bullish_candle=True)
            if block_i is not None:
                block_high = float(work["high"].iloc[block_i])
                block_low = float(work["low"].iloc[block_i])
                if _block_size_ok(block_high, block_low):
                    for j in _check_idxs(bear_bos):
                        close_j = float(work["close"].iloc[j])
                        if close_j >= block_low:
                            continue
                        # пробой: предыдущая свеча ещё не закрылась ниже Low
                        if j > 0 and float(work["close"].iloc[j - 1]) < block_low:
                            continue
                        if not _body_ok(j, block_high, block_low):
                            continue
                        if not _volume_ok(j):
                            continue
                        entry = block_low
                        stop, tp = levels_from_structure(
                            "bearish",
                            entry,
                            block_high,
                            stop_buffer_pct=stop_buffer_pct,
                            tp_rr=tp_rr,
                        )
                        signals.append(
                            {
                                "symbol": symbol,
                                "signal_type": "Breakout",
                                "direction": "bearish",
                                "entry": entry,
                                "stop": stop,
                                "tp": tp,
                                "tp_rr": normalize_tp_rr(tp_rr),
                                "stop_buffer_pct": normalize_stop_buffer_pct(
                                    stop_buffer_pct
                                ),
                                "volume": float(work["volume"].iloc[j]),
                                "timestamp": work["timestamp"].iloc[j],
                            }
                        )
                        break

        # --- Лонг: восходящий BOS → медвежий блок → close > High блока ---
        bull_bos = _last_bull_bos()
        if bull_bos is not None:
            block_i = _block_before(bull_bos, bullish_candle=False)
            if block_i is not None:
                block_high = float(work["high"].iloc[block_i])
                block_low = float(work["low"].iloc[block_i])
                if _block_size_ok(block_high, block_low):
                    for j in _check_idxs(bull_bos):
                        close_j = float(work["close"].iloc[j])
                        if close_j <= block_high:
                            continue
                        if j > 0 and float(work["close"].iloc[j - 1]) > block_high:
                            continue
                        if not _body_ok(j, block_high, block_low):
                            continue
                        if not _volume_ok(j):
                            continue
                        entry = block_high
                        stop, tp = levels_from_structure(
                            "bullish",
                            entry,
                            block_low,
                            stop_buffer_pct=stop_buffer_pct,
                            tp_rr=tp_rr,
                        )
                        signals.append(
                            {
                                "symbol": symbol,
                                "signal_type": "Breakout",
                                "direction": "bullish",
                                "entry": entry,
                                "stop": stop,
                                "tp": tp,
                                "tp_rr": normalize_tp_rr(tp_rr),
                                "stop_buffer_pct": normalize_stop_buffer_pct(
                                    stop_buffer_pct
                                ),
                                "volume": float(work["volume"].iloc[j]),
                                "timestamp": work["timestamp"].iloc[j],
                            }
                        )
                        break

        signals.sort(key=lambda s: s["timestamp"])
        return signals
    except Exception as exc:
        print(f"[ошибка] find_breaker_signals: {exc}")
        return []


def _print_signal(sig: dict) -> None:
    tag = "СНАЙПЕР" if sig.get("is_sniper") else "ОБЫЧНЫЙ"
    tf = sig.get("timeframe", "?")
    fund = sig.get("funding_rate_pct")
    fund_s = _fmt_funding_pct(fund) if fund is not None else "n/a"
    print(
        f"  [{tag}] {sig.get('signal_type', '?')} {tf} | {sig['symbol']} | {sig['direction']} | "
        f"entry={sig['entry']:.4f} stop={sig['stop']:.4f} tp={sig['tp']:.4f} | "
        f"fund={fund_s} | "
        f"1d={sig.get('trend_1d')} 4h={sig.get('trend_4h')} 1h={sig.get('trend_1h')} | "
        f"{sig['timestamp']}"
    )


def _pair_from_symbol(symbol: str) -> tuple[str, str]:
    base = symbol.split("/")[0] if "/" in symbol else symbol
    rest = symbol.split("/", 1)[1] if "/" in symbol else "USDT"
    quote = rest.split(":")[0]
    return base, quote


def _tradingview_bingx_url(symbol: str) -> str:
    """Ссылка на монету BingX на TradingView, напр. .../symbols/EWZSUSDT.P/?exchange=BINGX"""
    base, quote = _pair_from_symbol(symbol)
    return (
        f"https://www.tradingview.com/symbols/{base}{quote}.P/"
        f"?exchange=BINGX"
    )


def normalize_universe_mode(value) -> str:
    raw = str(value or "").strip().lower()
    if raw == UNIVERSE_MODE_TOP200:
        return UNIVERSE_MODE_TOP200
    return UNIVERSE_MODE_ALL


def normalize_signal_tfs(tfs: list | tuple | None) -> list[str]:
    """Оставляет только 1h/4h/1d в стабильном порядке; пусто → дефолт настроек."""
    allowed = set(TIMEFRAMES)
    chosen = {str(t) for t in (tfs or []) if str(t) in allowed}
    out = [t for t in TIMEFRAMES if t in chosen]
    return out or list(DEFAULT_BOT_SETTINGS["signal_tfs"])


def normalize_pivot_left(value) -> int:
    try:
        v = int(value)
    except (TypeError, ValueError):
        return DEFAULT_PIVOT_LEFT
    return max(PIVOT_LEFT_MIN, min(PIVOT_LEFT_MAX, v))


def normalize_pivot_right(value) -> int:
    try:
        v = int(value)
    except (TypeError, ValueError):
        return DEFAULT_PIVOT_RIGHT
    return max(PIVOT_RIGHT_MIN, min(PIVOT_RIGHT_MAX, v))


def normalize_max_entry_deviation_pct(value) -> float:
    """Значение в процентах (0.1…5.0)."""
    try:
        v = float(value)
    except (TypeError, ValueError):
        return float(DEFAULT_MAX_ENTRY_DEVIATION_PCT)
    return max(
        MAX_ENTRY_DEVIATION_PCT_MIN,
        min(MAX_ENTRY_DEVIATION_PCT_MAX, v),
    )


def normalize_tp_rr(value) -> float:
    """Множитель TP к риску (RR 1:N), диапазон 0.5…10."""
    try:
        rr = float(value)
    except (TypeError, ValueError):
        rr = DEFAULT_TP_RR
    return max(TP_RR_MIN, min(TP_RR_MAX, rr))


def normalize_stop_buffer_pct(value) -> float:
    """Буфер стопа за пивотом/блоком в %, диапазон 0.05…2.0."""
    try:
        pct = float(value)
    except (TypeError, ValueError):
        pct = DEFAULT_STOP_BUFFER_PCT
    return max(STOP_BUFFER_PCT_MIN, min(STOP_BUFFER_PCT_MAX, pct))


def normalize_wick_vol_min(value) -> float:
    """Порог отсечки wick volume %, 0…100 (дефолт WICK_VOL_MIN)."""
    try:
        pct = float(value)
    except (TypeError, ValueError):
        pct = DEFAULT_WICK_VOL_MIN
    return max(0.0, min(100.0, pct))


def normalize_wick_vol_strong(value) -> float:
    """Порог «сильной» тени wick volume %, 0…100 (дефолт WICK_VOL_STRONG)."""
    try:
        pct = float(value)
    except (TypeError, ValueError):
        pct = DEFAULT_WICK_VOL_STRONG
    return max(0.0, min(100.0, pct))


def wick_vol_pair_valid(min_pct: float, strong_pct: float) -> bool:
    """Правило Telegram: 0 < min < strong ≤ 100."""
    try:
        mn = float(min_pct)
        st = float(strong_pct)
    except (TypeError, ValueError):
        return False
    return 0.0 < mn < st <= 100.0


def normalize_min_rr_fact(value) -> float:
    """Минимальный фактический RR после обрезки TP (0.5…5)."""
    try:
        v = float(value)
    except (TypeError, ValueError):
        v = DEFAULT_MIN_RR_FACT
    return max(MIN_RR_FACT_MIN, min(MIN_RR_FACT_MAX, v))


def normalize_tp_barrier_buffer(value) -> float:
    """Буфер TP от дневного барьера в % (0.05…2.0)."""
    try:
        v = float(value)
    except (TypeError, ValueError):
        v = DEFAULT_TP_BARRIER_BUFFER
    return max(TP_BARRIER_BUFFER_MIN, min(TP_BARRIER_BUFFER_MAX, v))


def normalize_use_tp_barriers(value) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return bool(DEFAULT_USE_TP_BARRIERS)
    if isinstance(value, (int, float)):
        return bool(value)
    s = str(value).strip().lower()
    if s in {"1", "true", "yes", "on", "да", "вкл", "enable", "enabled"}:
        return True
    if s in {"0", "false", "no", "off", "нет", "выкл", "disable", "disabled"}:
        return False
    return bool(DEFAULT_USE_TP_BARRIERS)


def normalize_use_day_open_barrier(value) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return bool(DEFAULT_USE_DAY_OPEN_BARRIER)
    if isinstance(value, (int, float)):
        return bool(value)
    s = str(value).strip().lower()
    if s in {"1", "true", "yes", "on", "да", "вкл", "enable", "enabled"}:
        return True
    if s in {"0", "false", "no", "off", "нет", "выкл", "disable", "disabled"}:
        return False
    return bool(DEFAULT_USE_DAY_OPEN_BARRIER)


def _eq_levels_from_pivots(
    pivots: list[dict],
    *,
    tol_pct: float = EQ_LEVEL_TOL_PCT,
) -> list[float]:
    """EQH/EQL: среднее двух соседних пивотов с близкой ценой."""
    levels: list[float] = []
    prices = [float(p["price"]) for p in pivots if p.get("price") is not None]
    for i in range(1, len(prices)):
        a, b = prices[i - 1], prices[i]
        base = max(abs(a), abs(b), 1e-12)
        if abs(a - b) / base * 100.0 <= tol_pct:
            levels.append((a + b) / 2.0)
    return levels


def find_tp_barrier(
    df_1d: pd.DataFrame,
    direction: str,
    entry: float,
    tp: float,
    *,
    left: int = DEFAULT_PIVOT_LEFT,
    right: int = DEFAULT_PIVOT_RIGHT,
    use_day_open: bool = False,
) -> float | None:
    """
    Ближайшее дневное препятствие между Entry и TP.
    LONG: пивоты High / EQH [ / Day Open ] в (entry, tp).
    SHORT: пивоты Low / EQL [ / Day Open ] в (tp, entry).
    Day Open учитывается только если use_day_open=True (дефолт False).
    """
    if df_1d is None or getattr(df_1d, "empty", True):
        return None
    try:
        entry_f = float(entry)
        tp_f = float(tp)
    except (TypeError, ValueError):
        return None
    if entry_f <= 0 or tp_f <= 0:
        return None

    work = df_1d.reset_index(drop=True)
    highs, lows = find_pivots(work, left=left, right=right)
    d = str(direction).lower()
    is_long = d in {"bullish", "long"}
    include_day_open = bool(use_day_open)

    candidates: list[float] = []
    if is_long:
        lo, hi = entry_f, tp_f
        if not (hi > lo):
            return None
        for p in highs:
            price = float(p["price"])
            if lo < price < hi:
                candidates.append(price)
        for price in _eq_levels_from_pivots(highs):
            if lo < price < hi:
                candidates.append(price)
        if include_day_open:
            day_open = float(work["open"].iloc[-1])
            if lo < day_open < hi:
                candidates.append(day_open)
        if not candidates:
            return None
        return float(min(candidates))  # ближайший к entry сверху

    # SHORT
    lo, hi = tp_f, entry_f
    if not (hi > lo):
        return None
    for p in lows:
        price = float(p["price"])
        if lo < price < hi:
            candidates.append(price)
    for price in _eq_levels_from_pivots(lows):
        if lo < price < hi:
            candidates.append(price)
    if include_day_open:
        day_open = float(work["open"].iloc[-1])
        if lo < day_open < hi:
            candidates.append(day_open)
    if not candidates:
        return None
    return float(max(candidates))  # ближайший к entry снизу


def adjust_tp_for_barrier(
    direction: str,
    entry: float,
    stop: float,
    tp: float,
    barrier: float | None,
    *,
    buffer_pct: float = DEFAULT_TP_BARRIER_BUFFER,
) -> tuple[float, float, bool]:
    """
    Обрезает TP до barrier±buffer. Возвращает (tp_new, rr_fact, adjusted).
    """
    entry_f = float(entry)
    stop_f = float(stop)
    tp_f = float(tp)
    risk = abs(entry_f - stop_f)
    if risk <= 0:
        return tp_f, 0.0, False
    rr_orig = abs(tp_f - entry_f) / risk
    if barrier is None:
        return tp_f, float(rr_orig), False

    buf = normalize_tp_barrier_buffer(buffer_pct) / 100.0
    b = float(barrier)
    d = str(direction).lower()
    if d in {"bullish", "long"}:
        tp_new = b * (1.0 - buf)
        if tp_new <= entry_f:
            return tp_f, float(rr_orig), False
        if tp_new >= tp_f:
            return tp_f, float(rr_orig), False
    else:
        tp_new = b * (1.0 + buf)
        if tp_new >= entry_f:
            return tp_f, float(rr_orig), False
        if tp_new <= tp_f:
            return tp_f, float(rr_orig), False
    rr_fact = abs(tp_new - entry_f) / risk
    return float(tp_new), float(rr_fact), True


def levels_from_structure(
    direction: str,
    entry: float,
    structure_price: float,
    *,
    stop_buffer_pct: float = DEFAULT_STOP_BUFFER_PCT,
    tp_rr: float = DEFAULT_TP_RR,
) -> tuple[float, float]:
    """
    Stop за структурой + TP по RR.
    long: stop ниже structure; short: stop выше structure.
    """
    entry_f = float(entry)
    struct = float(structure_price)
    buf = normalize_stop_buffer_pct(stop_buffer_pct) / 100.0
    rr = normalize_tp_rr(tp_rr)
    d = str(direction).lower()
    if d in ("bullish", "long"):
        stop = struct * (1.0 - buf)
        risk = abs(entry_f - stop)
        tp = entry_f + risk * rr
    else:
        stop = struct * (1.0 + buf)
        risk = abs(entry_f - stop)
        tp = entry_f - risk * rr
    return float(stop), float(tp)


def sniper_quality_enabled() -> bool:
    return bool(SNIPER_QUALITY_FILTER)


def effective_signal_tfs(
    signal_tfs: list[str] | tuple[str, ...] | None = None,
) -> list[str]:
    """При фильтре стратегии поиск только 4h, даже если в settings другой режим."""
    if sniper_quality_enabled():
        return ["4h"]
    return normalize_signal_tfs(list(signal_tfs) if signal_tfs is not None else None)


def trend_strength_1d(
    df_1d: pd.DataFrame | None,
    direction: str,
    left: int = DEFAULT_PIVOT_LEFT,
    right: int = DEFAULT_PIVOT_RIGHT,
) -> tuple[int | None, str]:
    """
    Сила 1D: среди последних 4 pivot high и 4 pivot low число шагов по тренду, 0..6.
    strong >= 5, mid = 4, weak <= 3. Меньше 4 пивотов или < 20 баров → short.
    """
    if df_1d is None or getattr(df_1d, "empty", True) or len(df_1d) < 20:
        return None, "short"
    try:
        work = df_1d.reset_index(drop=True)
        highs, lows = find_pivots(work, left=left, right=right)
    except Exception as exc:
        print(f"[ошибка] trend_strength_1d: {exc}")
        return None, "short"
    if len(highs) < 4 or len(lows) < 4:
        return None, "short"
    hs = highs[-4:]
    ls = lows[-4:]
    if str(direction).lower() in {"bullish", "long"}:
        score = sum(hs[i]["price"] > hs[i - 1]["price"] for i in range(1, 4))
        score += sum(ls[i]["price"] > ls[i - 1]["price"] for i in range(1, 4))
    else:
        score = sum(hs[i]["price"] < hs[i - 1]["price"] for i in range(1, 4))
        score += sum(ls[i]["price"] < ls[i - 1]["price"] for i in range(1, 4))
    score = int(score)
    if score >= 5:
        return score, "strong"
    if score <= 3:
        return score, "weak"
    return score, "mid"


def entry_deviation_pct(entry: float, price: float) -> float | None:
    try:
        e = float(entry)
        p = float(price)
    except (TypeError, ValueError):
        return None
    if e <= 0 or p <= 0:
        return None
    return abs(p - e) / e * 100.0


def live_deviation_too_small(entry: float, price: float, min_pct: float = MIN_LIVE_ENTRY_DEVIATION_PCT) -> bool:
    """True, если deviation не строго больше min_pct. Ровно 1% не проходит."""
    dev = entry_deviation_pct(entry, price)
    if dev is None:
        return True
    return dev <= float(min_pct)


def entry_deviation_exceeded(entry: float, price: float, max_pct: float) -> bool:
    """True, если |price-entry|/entry > max_pct/100."""
    try:
        e = float(entry)
        p = float(price)
        lim = float(max_pct) / 100.0
    except (TypeError, ValueError):
        return True
    if e <= 0 or p <= 0 or lim < 0:
        return True
    return abs(p - e) / e > lim


def _timestamp_to_ms(ts) -> int | None:
    """Timestamp свечи → unix ms для fetch_ohlcv(since=...)."""
    if ts is None or (isinstance(ts, float) and pd.isna(ts)):
        return None
    try:
        if isinstance(ts, pd.Timestamp):
            return int(ts.timestamp() * 1000)
        if isinstance(ts, datetime):
            dt = ts if ts.tzinfo is not None else ts.replace(tzinfo=timezone.utc)
            return int(dt.timestamp() * 1000)
        if isinstance(ts, (int, float)):
            val = float(ts)
            if val > 1e12:
                return int(val)
            if val > 1e9:
                return int(val * 1000)
            return int(val * 1000)
        parsed = pd.to_datetime(ts, utc=True)
        return int(parsed.timestamp() * 1000)
    except Exception:
        return None


def _find_pivot_idx_by_timestamp(df: pd.DataFrame, ts) -> int | None:
    """Индекс строки df по timestamp сигнала (если pivot_idx не передан)."""
    if df is None or getattr(df, "empty", True) or ts is None:
        return None
    try:
        work = df.reset_index(drop=True)
        target_ms = _timestamp_to_ms(ts)
        if target_ms is None:
            return None
        for i, raw in enumerate(work["timestamp"]):
            ms = _timestamp_to_ms(raw)
            if ms is not None and ms == target_ms:
                return i
    except Exception:
        return None
    return None


def check_wick_volume(
    exchange,
    symbol: str,
    df_signal: pd.DataFrame,
    pivot_idx: int,
    direction: str,
) -> float | None:
    """
    Доля объёма 5m-свечей, пересекающих тень свечи пивота SMS.

    zone (bearish/шорт): [max(open,close), high]
    zone (bullish/лонг): [low, min(open,close)]
    wick_vol_pct = sum(vol_5m in zone) / vol_pivot * 100
    """
    try:
        work = df_signal.reset_index(drop=True)
        idx = int(pivot_idx)
        if idx < 0 or idx >= len(work):
            return None

        row = work.iloc[idx]
        ts_ms = _timestamp_to_ms(row["timestamp"])
        if ts_ms is None:
            return None

        cache_key = f"{symbol}_{ts_ms}"
        if cache_key in wick_cache:
            return wick_cache[cache_key]

        try:
            ohlcv = exchange.fetch_ohlcv(symbol, "5m", since=ts_ms, limit=12)
        except (ccxt.RateLimitExceeded, ccxt.DDoSProtection) as exc:
            print(f"[rate limit] wick_vol {symbol}: {exc}; пауза 5 сек...")
            time.sleep(5)
            raise
        rate_limit_sleep()

        if not isinstance(ohlcv, (list, tuple)):
            wick_cache[cache_key] = None
            return None

        open_ = float(row["open"])
        high = float(row["high"])
        low = float(row["low"])
        close = float(row["close"])
        vol_total = float(row["volume"])
        if vol_total <= 0:
            wick_cache[cache_key] = None
            return None

        direction_l = str(direction).lower()
        if direction_l in {"bearish", "short"}:
            zone_bottom = max(open_, close)
            zone_top = high
        else:
            zone_bottom = low
            zone_top = min(open_, close)

        vol_wick = 0.0
        for candle in ohlcv:
            if not isinstance(candle, (list, tuple)) or len(candle) < 6:
                continue
            high_5m = float(candle[2])
            low_5m = float(candle[3])
            if low_5m <= zone_top and high_5m >= zone_bottom:
                vol_wick += float(candle[5])

        pct = vol_wick / vol_total * 100.0
        wick_cache[cache_key] = pct
        return pct
    except (ccxt.RateLimitExceeded, ccxt.DDoSProtection):
        raise
    except Exception as exc:
        print(f"[warn] wick_vol error: {symbol}: {exc}")
        return None


def fetch_last_price(exchange, symbol: str) -> float | None:
    """Текущая цена с биржи; None при ошибке API / пустом тикере."""
    try:
        ticker = exchange.fetch_ticker(symbol)
        rate_limit_sleep()
        if not isinstance(ticker, dict):
            print(f"[skip] fetch_ticker: пустой ответ {symbol}")
            return None
        last = ticker.get("last")
        if last is None:
            last = ticker.get("close")
        price = float(last)
        if price <= 0:
            print(f"[skip] fetch_ticker: нет last {symbol}")
            return None
        return price
    except Exception as exc:
        print(f"[skip] fetch_ticker ошибка: {symbol}: {exc}")
        return None


def fetch_funding_rate_pct(exchange, symbol: str) -> float | None:
    """
    Текущий funding rate в процентах (0.01 = 0.01%).
    ccxt обычно отдаёт долю (0.0001 → 0.01%). None при ошибке — алерт не блокируем.
    """
    try:
        data = exchange.fetch_funding_rate(symbol)
        rate_limit_sleep()
        if not isinstance(data, dict):
            print(f"[warn] fetch_funding_rate: пустой ответ {symbol}")
            return None
        rate = data.get("fundingRate")
        if rate is None:
            info = data.get("info") or {}
            if isinstance(info, dict):
                rate = info.get("lastFundingRate") or info.get("fundingRate")
        if rate is None:
            print(f"[warn] fetch_funding_rate: нет rate {symbol}")
            return None
        return float(rate) * 100.0
    except Exception as exc:
        print(f"[warn] fetch_funding_rate ошибка: {symbol}: {exc}")
        return None


def _fmt_funding_pct(value) -> str:
    """Человекочитаемый funding, напр. +0.0100% / −0.0123%."""
    try:
        v = float(value)
    except (TypeError, ValueError):
        return "n/a"
    sign = "+" if v >= 0 else "−"
    return f"{sign}{abs(v):.4f}%"


def normalize_alert_filter(
    value=None,
    *,
    sniper_sms_only: bool | None = None,
) -> str:
    """
    Нормализация типа алертов.
    Если alert_filter нет — миграция со старого sniper_sms_only.
    """
    raw = str(value or "").strip().lower().replace("-", "_").replace(" ", "_")
    aliases = {
        "sniper": ALERT_FILTER_SNIPER,
        "sniper_only": ALERT_FILTER_SNIPER,
        "sniper_sms_only": ALERT_FILTER_SNIPER,
        "ordinary": ALERT_FILTER_ORDINARY,
        "ordinary_only": ALERT_FILTER_ORDINARY,
        "normal": ALERT_FILTER_ORDINARY,
        "normal_sms": ALERT_FILTER_ORDINARY,
        "sms": ALERT_FILTER_ALL_SMS,
        "all_sms": ALERT_FILTER_ALL_SMS,
        "sms_all": ALERT_FILTER_ALL_SMS,
        "breakout": ALERT_FILTER_ALL,
        "sms_breakout": ALERT_FILTER_ALL,
        "everything": ALERT_FILTER_ALL,
    }
    if raw in ALERT_FILTERS:
        return raw
    if raw in aliases:
        return aliases[raw]
    if sniper_sms_only is not None:
        return ALERT_FILTER_SNIPER if bool(sniper_sms_only) else ALERT_FILTER_ALL
    return str(DEFAULT_BOT_SETTINGS["alert_filter"])


def alert_filter_label(filter_key: str) -> str:
    key = normalize_alert_filter(filter_key)
    return ALERT_FILTER_LABELS.get(key, key)


def signal_passes_alert_filter(signal: dict, alert_filter: str) -> bool:
    """Пропуск сигнала в алерт по выбранному типу фильтров."""
    key = normalize_alert_filter(alert_filter)
    stype = str(signal.get("signal_type", ""))
    is_sniper = bool(signal.get("is_sniper"))
    if key == ALERT_FILTER_SNIPER:
        return stype == "SMS" and is_sniper
    if key == ALERT_FILTER_ORDINARY:
        return stype == "SMS" and not is_sniper
    if key == ALERT_FILTER_ALL_SMS:
        return stype == "SMS"
    if key == ALERT_FILTER_ALL:
        return stype in ("SMS", "Breakout")
    return False


def _fmt_price(value) -> str:
    """Читаемый формат цены (мелкие монеты — больше знаков)."""
    try:
        x = float(value)
    except (TypeError, ValueError):
        return "n/a"
    ax = abs(x)
    if ax >= 100:
        return f"{x:.2f}"
    if ax >= 1:
        return f"{x:.4f}"
    if ax >= 0.01:
        return f"{x:.5f}"
    if ax >= 0.0001:
        return f"{x:.6f}"
    return f"{x:.8f}"


def _default_settings() -> dict:
    alert_filter = normalize_alert_filter(DEFAULT_BOT_SETTINGS["alert_filter"])
    return {
        "paused": bool(DEFAULT_BOT_SETTINGS["paused"]),
        "signal_tfs": list(DEFAULT_BOT_SETTINGS["signal_tfs"]),
        "pivot_left": int(DEFAULT_BOT_SETTINGS["pivot_left"]),
        "pivot_right": int(DEFAULT_BOT_SETTINGS["pivot_right"]),
        "alert_filter": alert_filter,
        "sniper_sms_only": alert_filter == ALERT_FILTER_SNIPER,
        "max_entry_deviation": float(
            normalize_max_entry_deviation_pct(
                DEFAULT_BOT_SETTINGS["max_entry_deviation"]
            )
        ),
        "tp_rr": float(normalize_tp_rr(DEFAULT_BOT_SETTINGS["tp_rr"])),
        "stop_buffer_pct": float(
            normalize_stop_buffer_pct(DEFAULT_BOT_SETTINGS["stop_buffer_pct"])
        ),
        "wick_vol_min": float(
            normalize_wick_vol_min(DEFAULT_BOT_SETTINGS["wick_vol_min"])
        ),
        "wick_vol_strong": float(
            normalize_wick_vol_strong(DEFAULT_BOT_SETTINGS["wick_vol_strong"])
        ),
        "min_rr_fact": float(
            normalize_min_rr_fact(DEFAULT_BOT_SETTINGS["min_rr_fact"])
        ),
        "tp_barrier_buffer": float(
            normalize_tp_barrier_buffer(DEFAULT_BOT_SETTINGS["tp_barrier_buffer"])
        ),
        "use_tp_barriers": bool(
            normalize_use_tp_barriers(DEFAULT_BOT_SETTINGS["use_tp_barriers"])
        ),
        "use_day_open_barrier": bool(
            normalize_use_day_open_barrier(
                DEFAULT_BOT_SETTINGS["use_day_open_barrier"]
            )
        ),
        "universe_mode": normalize_universe_mode(
            DEFAULT_BOT_SETTINGS["universe_mode"]
        ),
    }


def load_bot_settings() -> dict:
    """Читает data/bot_settings.json; при ошибке — дефолт."""
    with _settings_lock:
        try:
            if SETTINGS_PATH.exists():
                raw = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    has_filter = "alert_filter" in raw and raw.get("alert_filter") not in (
                        None,
                        "",
                    )
                    alert_filter = normalize_alert_filter(
                        raw.get("alert_filter") if has_filter else None,
                        sniper_sms_only=(
                            None
                            if has_filter
                            else bool(
                                raw.get(
                                    "sniper_sms_only",
                                    DEFAULT_BOT_SETTINGS["sniper_sms_only"],
                                )
                            )
                        ),
                    )
                    return {
                        "paused": bool(raw.get("paused", False)),
                        "signal_tfs": normalize_signal_tfs(raw.get("signal_tfs")),
                        "pivot_left": normalize_pivot_left(
                            raw.get("pivot_left", DEFAULT_PIVOT_LEFT)
                        ),
                        "pivot_right": normalize_pivot_right(
                            raw.get("pivot_right", DEFAULT_PIVOT_RIGHT)
                        ),
                        "alert_filter": alert_filter,
                        "sniper_sms_only": alert_filter == ALERT_FILTER_SNIPER,
                        "max_entry_deviation": normalize_max_entry_deviation_pct(
                            raw.get(
                                "max_entry_deviation",
                                DEFAULT_BOT_SETTINGS["max_entry_deviation"],
                            )
                        ),
                        "tp_rr": normalize_tp_rr(
                            raw.get("tp_rr", DEFAULT_BOT_SETTINGS["tp_rr"])
                        ),
                        "stop_buffer_pct": normalize_stop_buffer_pct(
                            raw.get(
                                "stop_buffer_pct",
                                DEFAULT_BOT_SETTINGS["stop_buffer_pct"],
                            )
                        ),
                        "wick_vol_min": normalize_wick_vol_min(
                            raw.get(
                                "wick_vol_min",
                                DEFAULT_BOT_SETTINGS["wick_vol_min"],
                            )
                        ),
                        "wick_vol_strong": normalize_wick_vol_strong(
                            raw.get(
                                "wick_vol_strong",
                                DEFAULT_BOT_SETTINGS["wick_vol_strong"],
                            )
                        ),
                        "min_rr_fact": normalize_min_rr_fact(
                            raw.get(
                                "min_rr_fact",
                                DEFAULT_BOT_SETTINGS["min_rr_fact"],
                            )
                        ),
                        "tp_barrier_buffer": normalize_tp_barrier_buffer(
                            raw.get(
                                "tp_barrier_buffer",
                                DEFAULT_BOT_SETTINGS["tp_barrier_buffer"],
                            )
                        ),
                        "use_tp_barriers": normalize_use_tp_barriers(
                            raw.get(
                                "use_tp_barriers",
                                DEFAULT_BOT_SETTINGS["use_tp_barriers"],
                            )
                        ),
                        "use_day_open_barrier": normalize_use_day_open_barrier(
                            raw.get(
                                "use_day_open_barrier",
                                DEFAULT_BOT_SETTINGS["use_day_open_barrier"],
                            )
                        ),
                        "universe_mode": normalize_universe_mode(
                            raw.get(
                                "universe_mode",
                                DEFAULT_BOT_SETTINGS["universe_mode"],
                            )
                        ),
                    }
        except Exception as exc:
            print(f"[warn] load_bot_settings: {exc}")
        return _default_settings()


def save_bot_settings(settings: dict) -> dict:
    """Сохраняет настройки атомарно и возвращает нормализованную копию."""
    has_filter = "alert_filter" in settings and settings.get("alert_filter") not in (
        None,
        "",
    )
    alert_filter = normalize_alert_filter(
        settings.get("alert_filter") if has_filter else None,
        sniper_sms_only=(
            None
            if has_filter
            else bool(
                settings.get(
                    "sniper_sms_only",
                    DEFAULT_BOT_SETTINGS["sniper_sms_only"],
                )
            )
        ),
    )
    normalized = {
        "paused": bool(settings.get("paused", False)),
        "signal_tfs": normalize_signal_tfs(settings.get("signal_tfs")),
        "pivot_left": normalize_pivot_left(
            settings.get("pivot_left", DEFAULT_PIVOT_LEFT)
        ),
        "pivot_right": normalize_pivot_right(
            settings.get("pivot_right", DEFAULT_PIVOT_RIGHT)
        ),
        "alert_filter": alert_filter,
        "sniper_sms_only": alert_filter == ALERT_FILTER_SNIPER,
        "max_entry_deviation": normalize_max_entry_deviation_pct(
            settings.get(
                "max_entry_deviation",
                DEFAULT_BOT_SETTINGS["max_entry_deviation"],
            )
        ),
        "tp_rr": normalize_tp_rr(
            settings.get("tp_rr", DEFAULT_BOT_SETTINGS["tp_rr"])
        ),
        "stop_buffer_pct": normalize_stop_buffer_pct(
            settings.get(
                "stop_buffer_pct",
                DEFAULT_BOT_SETTINGS["stop_buffer_pct"],
            )
        ),
        "wick_vol_min": normalize_wick_vol_min(
            settings.get(
                "wick_vol_min",
                DEFAULT_BOT_SETTINGS["wick_vol_min"],
            )
        ),
        "wick_vol_strong": normalize_wick_vol_strong(
            settings.get(
                "wick_vol_strong",
                DEFAULT_BOT_SETTINGS["wick_vol_strong"],
            )
        ),
        "min_rr_fact": normalize_min_rr_fact(
            settings.get(
                "min_rr_fact",
                DEFAULT_BOT_SETTINGS["min_rr_fact"],
            )
        ),
        "tp_barrier_buffer": normalize_tp_barrier_buffer(
            settings.get(
                "tp_barrier_buffer",
                DEFAULT_BOT_SETTINGS["tp_barrier_buffer"],
            )
        ),
        "use_tp_barriers": normalize_use_tp_barriers(
            settings.get(
                "use_tp_barriers",
                DEFAULT_BOT_SETTINGS["use_tp_barriers"],
            )
        ),
        "use_day_open_barrier": normalize_use_day_open_barrier(
            settings.get(
                "use_day_open_barrier",
                DEFAULT_BOT_SETTINGS["use_day_open_barrier"],
            )
        ),
        "universe_mode": normalize_universe_mode(
            settings.get(
                "universe_mode",
                DEFAULT_BOT_SETTINGS["universe_mode"],
            )
        ),
    }
    with _settings_lock:
        try:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            tmp = SETTINGS_PATH.with_suffix(".tmp")
            tmp.write_text(
                json.dumps(normalized, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            tmp.replace(SETTINGS_PATH)
        except Exception as exc:
            print(f"[ошибка] save_bot_settings: {exc}")
    return normalized


def request_wake() -> None:
    """Пробуждает главный цикл (после паузы/смены режима)."""
    _wake_event.set()


def interruptible_sleep(total_seconds: float, chunk: float = 5.0) -> None:
    """Сон кусками; прерывается request_wake()."""
    _wake_event.clear()
    end = time.time() + max(float(total_seconds), 0.0)
    while time.time() < end:
        if _wake_event.wait(timeout=min(chunk, max(end - time.time(), 0.05))):
            _wake_event.clear()
            return


def is_sniper_signal(
    signal_tf: str,
    direction: str,
    trend_1h: str,
    trend_4h: str,
    trend_1d: str,
) -> bool:
    """
    Снайпер по старшим ТФ:
    - 1h → направление = 4h и 1d
    - 4h → направление = 1d
    - 1d → без старшего фильтра (всегда обычный)
    """
    direction = str(direction).lower()
    if signal_tf == "1h":
        return direction == str(trend_4h).lower() and direction == str(trend_1d).lower()
    if signal_tf == "4h":
        return direction == str(trend_1d).lower()
    return False


def _floor_to_tf(dt: datetime, timeframe: str) -> datetime:
    """Округление вниз до границы свечи ТФ (локальное время сервера)."""
    if timeframe == "1h":
        return dt.replace(minute=0, second=0, microsecond=0)
    if timeframe == "4h":
        hour = (dt.hour // 4) * 4
        return dt.replace(hour=hour, minute=0, second=0, microsecond=0)
    if timeframe == "1d":
        return dt.replace(hour=0, minute=0, second=0, microsecond=0)
    raise ValueError(f"unknown timeframe: {timeframe}")


def seconds_until_next_tf_candle(
    timeframe: str,
    now: datetime | None = None,
    buffer_seconds: int = 60,
) -> float:
    """Сон до следующей свечи ТФ + buffer (минимум 1 сек)."""
    if timeframe not in TF_PERIOD:
        raise ValueError(f"unknown timeframe: {timeframe}")
    if now is None:
        now = datetime.now()
    period = TF_PERIOD[timeframe]
    target = _floor_to_tf(now + period, timeframe) + timedelta(seconds=buffer_seconds)
    sleep_seconds = (target - now).total_seconds()
    if sleep_seconds <= 0:
        target = _floor_to_tf(now + period + period, timeframe) + timedelta(
            seconds=buffer_seconds
        )
        sleep_seconds = (target - now).total_seconds()
    return max(float(sleep_seconds), 1.0)


def scan_cadence_tf(
    timeframes: list[str] | tuple[str, ...] | None = None,
) -> str:
    """
    ТФ, который задаёт частоту полного скана/скачивания.
    Берём самый короткий среди выбранных: 1h → каждый час, 4h → раз в 4ч, 1d → раз в сутки.
    """
    tfs = normalize_signal_tfs(list(timeframes) if timeframes is not None else None)
    for tf in ("1h", "4h", "1d"):
        if tf in tfs:
            return tf
    return "1h"


def data_tfs_needed(
    signal_tfs: list[str] | tuple[str, ...] | None = None,
) -> list[str]:
    """
    Какие CSV качать в скане.
    Всегда — ТФ поиска; плюс старшие для снайпера/трендов:
    1h → +4h+1d; 4h → +1d; 1d → только 1d.
    """
    selected = normalize_signal_tfs(list(signal_tfs) if signal_tfs is not None else None)
    need: set[str] = set(selected)
    if "1h" in need:
        need.update(("4h", "1d"))
    if "4h" in need:
        need.add("1d")
    return [tf for tf in ("1h", "4h", "1d") if tf in need]


def seconds_until_next_selected_candles(
    timeframes: list[str] | tuple[str, ...] | None = None,
    now: datetime | None = None,
    buffer_seconds: int = 60,
) -> float:
    """Сон до следующей свечи по каденсу выбранного режима (самый короткий ТФ)."""
    cadence = scan_cadence_tf(timeframes)
    return seconds_until_next_tf_candle(
        cadence, now=now, buffer_seconds=buffer_seconds
    )


def _filter_scan_universe(
    symbols: list[str], settings: dict
) -> tuple[list[str], str]:
    """Фильтр top200 до цикла по монетам. Режим читается один раз на скан."""
    mode = normalize_universe_mode(settings.get("universe_mode"))
    if mode != UNIVERSE_MODE_TOP200:
        return symbols, "universe: all"
    top_symbols = _universe.get_top200_bingx_symbols(set(symbols))
    if top_symbols is None:
        return symbols, "universe: all"
    allowed = set(top_symbols)
    filtered = [sym for sym in symbols if sym in allowed]
    return filtered, f"universe: top200, {len(top_symbols)} монет, без стейблов"


def scan_all_markets(exchange: ccxt.bingx | None = None) -> None:
    """SMS/Breakout на выбранных ТФ; CSV качаются только нужные, скан — по каденсу режима."""
    settings = load_bot_settings()
    if settings.get("paused"):
        print("[scan] пропуск: бот на паузе (Telegram /pause)")
        return

    # Убрать протухшие pause_until (не в load_pause_cache)
    _pause_cache.prune_expired()
    _alert_memory.prune_expired()

    ex = exchange or _make_exchange()

    # Live stats: исходы open-алертов по CSV (до цикла по монетам)
    try:
        stats_res = _alert_stats.update_outcomes(
            refresh_fn=lambda sym, tf: update_data(sym, timeframe=tf, exchange=ex)
        )
        print(
            f"[info] stats: updated {stats_res['updated']} open "
            f"({stats_res['tp']} TP, {stats_res['sl']} SL, "
            f"{stats_res['expired']} expired, "
            f"{int(stats_res.get('no_fill', 0))} no_fill)"
        )
    except Exception as exc:
        print(f"[warn] stats update_outcomes: {exc}")

    symbols = get_all_usdt_futures(ex)
    global _bingx_universe_pair_count
    _bingx_universe_pair_count = len(symbols)
    symbols, universe_label = _filter_scan_universe(symbols, settings)
    total = len(symbols)
    boot_tfs = effective_signal_tfs(settings.get("signal_tfs"))
    boot_data_tfs = data_tfs_needed(boot_tfs)
    boot_cadence = scan_cadence_tf(boot_tfs)
    boot_left = normalize_pivot_left(settings.get("pivot_left", DEFAULT_PIVOT_LEFT))
    boot_right = normalize_pivot_right(settings.get("pivot_right", DEFAULT_PIVOT_RIGHT))
    print(
        f"[scan] старт, пар: {total} ({universe_label}), "
        f"поиск: {', '.join(boot_tfs)}, "
        f"скачивание: {', '.join(boot_data_tfs)}, каденс: {boot_cadence}, "
        f"Pivot L={boot_left} R={boot_right}"
    )

    for i, symbol in enumerate(symbols, 1):
        try:
            # Настройки читаем на КАЖДОЙ монете: пауза/режим с Telegram
            # должны применяться сразу, а не после конца скана (~все пары).
            live = load_bot_settings()
            if live.get("paused"):
                print("[scan] остановлен паузой mid-scan")
                break

            signal_tfs = effective_signal_tfs(live.get("signal_tfs"))
            pivot_left = normalize_pivot_left(
                live.get("pivot_left", DEFAULT_PIVOT_LEFT)
            )
            pivot_right = normalize_pivot_right(
                live.get("pivot_right", DEFAULT_PIVOT_RIGHT)
            )
            alert_filter = normalize_alert_filter(
                live.get("alert_filter"),
                sniper_sms_only=live.get("sniper_sms_only"),
            )
            include_breakout = alert_filter == ALERT_FILTER_ALL
            max_dev_pct = normalize_max_entry_deviation_pct(
                live.get(
                    "max_entry_deviation",
                    DEFAULT_BOT_SETTINGS["max_entry_deviation"],
                )
            )
            tp_rr = normalize_tp_rr(live.get("tp_rr", DEFAULT_TP_RR))
            stop_buffer_pct = normalize_stop_buffer_pct(
                live.get("stop_buffer_pct", DEFAULT_STOP_BUFFER_PCT)
            )
            wick_vol_min = normalize_wick_vol_min(
                live.get("wick_vol_min", DEFAULT_WICK_VOL_MIN)
            )
            wick_vol_strong = normalize_wick_vol_strong(
                live.get("wick_vol_strong", DEFAULT_WICK_VOL_STRONG)
            )
            use_tp_barriers = normalize_use_tp_barriers(
                live.get("use_tp_barriers", DEFAULT_USE_TP_BARRIERS)
            )
            if sniper_quality_enabled():
                # Бэктест 4h sniper TP-барьеры не использовал.
                use_tp_barriers = False
            use_day_open_barrier = normalize_use_day_open_barrier(
                live.get("use_day_open_barrier", DEFAULT_USE_DAY_OPEN_BARRIER)
            )
            min_rr_fact = normalize_min_rr_fact(
                live.get("min_rr_fact", DEFAULT_MIN_RR_FACT)
            )
            tp_barrier_buffer = normalize_tp_barrier_buffer(
                live.get("tp_barrier_buffer", DEFAULT_TP_BARRIER_BUFFER)
            )
            scan_tfs_label = ", ".join(signal_tfs)
            need_tfs = data_tfs_needed(signal_tfs)
            if use_tp_barriers and "1d" not in need_tfs:
                need_tfs = [*need_tfs, "1d"]
            cadence_tf = scan_cadence_tf(signal_tfs)

            print(
                f"[{i}/{total}] {symbol} | поиск={scan_tfs_label} | "
                f"CSV={', '.join(need_tfs)} | каденс={cadence_tf}"
            )

            if not _alert_memory.can_send_alert(symbol):
                age = _alert_memory.format_antispam_age(symbol)
                print(f"[skip] alert anti-spam ({age}): {symbol}")
                rate_limit_sleep()
                continue

            # 109415 pause-кэш — до цикла TF / сети
            if _pause_cache.is_paused(symbol):
                _log_skip_pause_cache(symbol)
                continue

            dfs: dict[str, pd.DataFrame | None] = {"1h": None, "4h": None, "1d": None}
            try:
                for tf in need_tfs:
                    dfs[tf] = update_data(symbol, timeframe=tf, exchange=ex)
            except MarketPausedError as exc:
                until = _pause_cache.parse_pause_until(exc)
                # set_paused сам логирует; CSV не чистим
                _pause_cache.set_paused(
                    symbol,
                    pause_until_ms=until,
                    body=str(exc)[:200],
                )
                rate_limit_sleep()
                continue

            if any(dfs[tf] is None or dfs[tf].empty for tf in need_tfs):
                # Временный сбой/пустые данные / pause-guard → None — CSV НЕ трогаем
                print(f"[skip] неполные данные (CSV сохранены): {symbol}")
                rate_limit_sleep()
                continue

            # Пауза могла прийти во время download — не ищем сигналы
            if load_bot_settings().get("paused"):
                print("[scan] остановлен паузой после download")
                break

            def _trend_for(tf: str) -> str:
                frame = dfs.get(tf)
                if frame is None or frame.empty:
                    return "neutral"
                return get_trend(frame, left=pivot_left, right=pivot_right)

            trend_1h = _trend_for("1h")
            trend_4h = _trend_for("4h")
            trend_1d = _trend_for("1d")

            signals: list[dict] = []
            for tf in signal_tfs:
                df_tf = dfs[tf]
                if df_tf is None or df_tf.empty:
                    continue
                sms = find_sms_signals(
                    df_tf,
                    symbol=symbol,
                    only_last=True,
                    left=pivot_left,
                    right=pivot_right,
                    stop_buffer_pct=stop_buffer_pct,
                    tp_rr=tp_rr,
                )
                brk: list[dict] = []
                if include_breakout:
                    brk = find_breaker_signals(
                        df_tf,
                        symbol=symbol,
                        only_last=True,
                        left=pivot_left,
                        right=pivot_right,
                        stop_buffer_pct=stop_buffer_pct,
                        tp_rr=tp_rr,
                    )
                for sig in list(sms) + list(brk):
                    item = dict(sig)
                    item["timeframe"] = tf
                    item["pivot_left"] = pivot_left
                    item["pivot_right"] = pivot_right
                    item["is_sniper"] = is_sniper_signal(
                        tf, item["direction"], trend_1h, trend_4h, trend_1d
                    )
                    item["trend_1d"] = trend_1d
                    item["trend_4h"] = trend_4h
                    item["trend_1h"] = trend_1h
                    if "signal_type" not in item:
                        item["signal_type"] = "SMS"
                    if not signal_passes_alert_filter(item, alert_filter):
                        continue
                    if sniper_quality_enabled():
                        if str(tf) != "4h" or not item.get("is_sniper"):
                            print(
                                f"[skip] фильтр стратегии: нужен 4h sniper: "
                                f"{symbol} {tf}"
                            )
                            continue
                        strength, strength_lbl = trend_strength_1d(
                            dfs.get("1d"),
                            str(item.get("direction", "")),
                            left=pivot_left,
                            right=pivot_right,
                        )
                        item["trend_strength"] = strength
                        item["trend_strength_lbl"] = strength_lbl
                        if strength is None or strength < MIN_1D_TREND_STRENGTH:
                            print(
                                f"[skip] сила 1D < {MIN_1D_TREND_STRENGTH}: "
                                f"{symbol} ({strength_lbl})"
                            )
                            continue
                    # Wick Volume % — только для SMS (не Breakout / OTE).
                    # В бэктесте 4h sniper wick не было: при фильтре стратегии не считаем и не режем.
                    if str(item.get("signal_type", "")) == "SMS" and not sniper_quality_enabled():
                        pidx = item.get("pivot_idx")
                        if pidx is None:
                            pidx = _find_pivot_idx_by_timestamp(
                                df_tf, item.get("timestamp")
                            )
                        wick_pct: float | None = None
                        if pidx is not None:
                            wick_pct = check_wick_volume(
                                ex,
                                symbol,
                                df_tf,
                                int(pidx),
                                str(item.get("direction", "")),
                            )
                        item["wick_vol_pct"] = wick_pct
                        if wick_pct is None:
                            item["wick_vol_tag"] = "n/a"
                            item["wick_vol_note"] = None
                        elif wick_pct < wick_vol_min:
                            print(
                                f"[skip] SMS weak wick: {symbol} ({wick_pct:.1f}%)"
                            )
                            continue
                        elif wick_pct >= wick_vol_strong:
                            item["wick_vol_tag"] = "strong"
                            item["wick_vol_note"] = (
                                f"✅ Сильный объем в тени ({wick_pct:.0f}%)"
                            )
                        else:
                            item["wick_vol_tag"] = "weak"
                            item["wick_vol_note"] = (
                                f"⚠️ Слабый объем в тени ({wick_pct:.0f}%)"
                            )
                    # Дневные препятствия → обрезка TP (SMS и Breakout)
                    entry_v = float(item.get("entry", 0) or 0)
                    stop_v = float(item.get("stop", 0) or 0)
                    tp_v = float(item.get("tp", 0) or 0)
                    risk_v = abs(entry_v - stop_v)
                    rr_plan = normalize_tp_rr(item.get("tp_rr", tp_rr))
                    rr_fact = (
                        (abs(tp_v - entry_v) / risk_v) if risk_v > 0 else rr_plan
                    )
                    item["tp_original"] = tp_v
                    item["rr_fact"] = float(rr_fact)
                    item["tp_barrier"] = None
                    item["tp_barrier_adjusted"] = False
                    item["use_tp_barriers"] = use_tp_barriers
                    if use_tp_barriers:
                        df_1d = dfs.get("1d")
                        barrier = find_tp_barrier(
                            df_1d,
                            str(item.get("direction", "")),
                            entry_v,
                            tp_v,
                            left=pivot_left,
                            right=pivot_right,
                            use_day_open=use_day_open_barrier,
                        )
                        tp_new, rr_new, adjusted = adjust_tp_for_barrier(
                            str(item.get("direction", "")),
                            entry_v,
                            stop_v,
                            tp_v,
                            barrier,
                            buffer_pct=tp_barrier_buffer,
                        )
                        if adjusted:
                            if rr_new < min_rr_fact:
                                st = str(item.get("signal_type", "SMS") or "SMS")
                                print(
                                    f"[skip] {st} RR too low after TP barrier: "
                                    f"{symbol} (rr={rr_new:.2f})"
                                )
                                continue
                            item["tp"] = tp_new
                            item["rr_fact"] = float(rr_new)
                            item["tp_barrier"] = float(barrier) if barrier is not None else None
                            item["tp_barrier_adjusted"] = True
                        else:
                            item["tp_barrier"] = (
                                float(barrier) if barrier is not None else None
                            )
                    item["scan_tfs"] = scan_tfs_label
                    item["alert_filter"] = alert_filter
                    signals.append(item)

            if not signals:
                rate_limit_sleep()
                continue

            # Снайперские — первыми, затем более старший ТФ
            tf_rank = {"1d": 0, "4h": 1, "1h": 2}
            signals.sort(
                key=lambda s: (
                    not s["is_sniper"],
                    tf_rank.get(str(s.get("timeframe", "1h")), 9),
                    str(s["timestamp"]),
                )
            )

            for sig in signals:
                # Пауза прямо перед алертом — иначе mid-scan ещё шлёт
                if load_bot_settings().get("paused"):
                    print("[scan] пауза — алерт не отправляю, выхожу из скана")
                    return

                if not _alert_memory.can_send_alert(symbol):
                    age = _alert_memory.format_antispam_age(symbol)
                    print(f"[skip] alert anti-spam ({age}): {symbol}")
                    break

                stype = sig.get("signal_type", "")
                if stype not in ("SMS", "Breakout"):
                    print(f"[skip] неизвестный тип сигнала: {stype}")
                    continue

                entry = float(sig.get("entry", 0) or 0)
                if entry <= 0:
                    print(f"[skip] нет Entry в сигнале: {symbol}")
                    continue

                live_before_send = load_bot_settings()
                if live_before_send.get("paused"):
                    print("[scan] пауза перед алертом — выхожу из скана")
                    return
                live_filter = normalize_alert_filter(
                    live_before_send.get("alert_filter"),
                    sniper_sms_only=live_before_send.get("sniper_sms_only"),
                )
                if not signal_passes_alert_filter(sig, live_filter):
                    print(
                        f"[skip] фильтр алертов ({live_filter}) отсёк сигнал: {symbol}"
                    )
                    continue

                current_price = fetch_last_price(ex, symbol)
                if current_price is None:
                    print(f"[skip] нет тикера для проверки Entry: {symbol}")
                    continue
                max_dev_frac = max_dev_pct / 100.0
                deviation = abs(current_price - entry) / entry
                if sniper_quality_enabled():
                    if live_deviation_too_small(entry, current_price):
                        print(
                            f"[skip] deviation {deviation * 100:.2f}% ≤ "
                            f"{MIN_LIVE_ENTRY_DEVIATION_PCT:g}%: {symbol}"
                        )
                        continue
                elif deviation > max_dev_frac:
                    print(
                        f"[skip] цена ушла от Entry на {deviation * 100:.2f}%: {symbol}"
                    )
                    continue

                if load_bot_settings().get("paused"):
                    print("[scan] пауза после ticker — алерт не отправляю")
                    return

                sig["price_now"] = current_price
                sig["entry_deviation_pct"] = deviation * 100.0
                sig["max_entry_deviation_pct"] = max_dev_pct
                sig["scan_tfs"] = scan_tfs_label
                funding_pct = fetch_funding_rate_pct(ex, symbol)
                if funding_pct is not None:
                    sig["funding_rate_pct"] = funding_pct
                _print_signal(sig)
                # send_telegram_alert сам ещё раз проверяет паузу
                if send_telegram_alert(sig):
                    _alert_memory.mark_alert_sent(symbol)
                    try:
                        live_settings = load_bot_settings()
                        _alert_stats.log_alert(
                            {
                                "symbol": symbol,
                                "tf": str(sig.get("timeframe") or ""),
                                "direction": str(sig.get("direction") or ""),
                                "entry": float(sig.get("entry") or 0.0),
                                "sl": float(sig.get("stop") or 0.0),
                                "tp": float(sig.get("tp") or 0.0),
                                "created_at_ms": int(time.time() * 1000),
                                "type": str(sig.get("signal_type") or "SMS"),
                                "wick": sig.get("wick_vol_pct"),
                                "funding": sig.get("funding_rate_pct"),
                                "alert_filter": normalize_alert_filter(
                                    live_settings.get("alert_filter"),
                                    sniper_sms_only=live_settings.get(
                                        "sniper_sms_only"
                                    ),
                                ),
                                "universe_mode": normalize_universe_mode(
                                    live_settings.get("universe_mode")
                                ),
                                "is_sniper": bool(sig.get("is_sniper")),
                                "strategy_filter": (
                                    STRATEGY_FILTER_NAME
                                    if sniper_quality_enabled()
                                    else ""
                                ),
                                "entry_deviation_pct": sig.get("entry_deviation_pct"),
                                "trend_strength": sig.get("trend_strength"),
                            }
                        )
                    except Exception as exc:
                        print(f"[warn] stats log_alert: {exc}")
                    rate_limit_sleep()
                    break
                print(f"[warn] алерт не отправлен: {symbol}")

            rate_limit_sleep()
        except (ccxt.RateLimitExceeded, ccxt.DDoSProtection) as exc:
            print(f"[rate limit] {symbol}: {exc}; пауза 5 сек...")
            time.sleep(5)
            continue
        except Exception as exc:
            print(f"[ошибка] пара {symbol}: {exc}")
            rate_limit_sleep()
            continue

    print(
        f"[scan] готово, монет в alert_memory: "
        f"{_alert_memory.prune_expired()}"
    )


def _format_msk_time(ts) -> str:
    """Конвертация timestamp сигнала в МСК: YYYY-MM-DD HH:MM:SS (МСК)."""
    if ts is None or (isinstance(ts, float) and pd.isna(ts)):
        return "n/a"
    if isinstance(ts, pd.Timestamp):
        dt = ts.to_pydatetime()
    elif isinstance(ts, datetime):
        dt = ts
    elif isinstance(ts, (int, float)):
        # ms vs sec
        val = float(ts)
        if val > 1e12:
            val /= 1000.0
        dt = datetime.fromtimestamp(val, tz=timezone.utc)
    else:
        dt = pd.to_datetime(ts).to_pydatetime()

    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(MSK).strftime("%Y-%m-%d %H:%M:%S") + " (МСК)"


def send_telegram_alert(signal: dict) -> bool:
    """Telegram-алерт: SMS / Breakout с HTML-оформлением."""
    try:
        if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID or "ТВОЙ_" in TELEGRAM_TOKEN:
            print("[ошибка] Заполни TELEGRAM_TOKEN и TELEGRAM_CHAT_ID в файле .env")
            return False

        # Строго: на паузе алерты не уходят (даже если скан уже дошёл до send)
        if load_bot_settings().get("paused"):
            print("[scan] пауза — send_telegram_alert отклонён")
            return False

        trend_fmt = {
            "bullish": "🟩 <b><u>Бычий</u></b>",
            "bearish": "🟥 <b><u>Медвежий</u></b>",
            "neutral": "🟨 <b><u>Нейтральный</u></b>",
        }
        direction_fmt = {
            "bullish": "<b><u>Лонг</u></b>",
            "long": "<b><u>Лонг</u></b>",
            "bearish": "<b><u>Шорт</u></b>",
            "short": "<b><u>Шорт</u></b>",
        }

        symbol = str(signal.get("symbol", ""))
        direction = str(signal.get("direction", "")).lower()
        signal_type = str(signal.get("signal_type", "SMS"))
        trend_1d = str(signal.get("trend_1d", "n/a")).lower()
        trend_4h = str(signal.get("trend_4h", "n/a")).lower()
        trend_1h = str(signal.get("trend_1h", "n/a")).lower()
        is_sniper = bool(signal.get("is_sniper", False))

        direction_html = direction_fmt.get(direction, html.escape(direction))
        trend_1d_html = trend_fmt.get(trend_1d, html.escape(trend_1d))
        trend_4h_html = trend_fmt.get(trend_4h, html.escape(trend_4h))
        trend_1h_html = trend_fmt.get(trend_1h, html.escape(trend_1h))
        time_msk = _format_msk_time(signal.get("timestamp"))

        sig_tf = str(signal.get("timeframe", "?"))
        scan_tfs = str(signal.get("scan_tfs") or sig_tf)

        if signal_type == "SMS" and is_sniper:
            header = f"🎯 СНАЙПЕРСКИЙ СИГНАЛ (SMS) · <b>{html.escape(sig_tf)}</b>"
            description = "<i>🎯 Снайперский вход. Ложный слом по тренду.</i>"
        elif signal_type == "SMS":
            header = f"⚠️ ОБЫЧНЫЙ СИГНАЛ (SMS) · <b>{html.escape(sig_tf)}</b>"
            description = "<i>⚠️ Ложный слом против тренда/флэта.</i>"
        elif signal_type == "Breakout":
            header = f"🚀 СИГНАЛ BREAKOUT (Пробой) · <b>{html.escape(sig_tf)}</b>"
            if trend_1h == trend_1d == trend_4h:
                comment = "🔥 Идеальный пробой по тренду (1Д, 4Ч, 1Ч совпадают)."
            elif trend_1d == trend_4h and trend_1h != trend_1d:
                comment = "⚡ Пробой по старшему тренду. 1Ч в откате."
            elif trend_1d == "neutral" or trend_4h == "neutral":
                comment = "⚠️ Пробой во флэте. Тренды старших ТФ не определены."
            else:
                comment = "⚠️ Смешанный пробой. Будь осторожен."
            description = f"<i>{comment}</i>"
        else:
            header = (
                f"⚠️ СИГНАЛ ({html.escape(signal_type)}) · "
                f"<b>{html.escape(sig_tf)}</b>"
            )
            description = ""

        tv_url = _tradingview_bingx_url(symbol)

        lines = [
            header,
            description,
            "",
            f"Монета: <b>{html.escape(symbol)}</b>",
            f"Таймфрейм сигнала: <b>{html.escape(sig_tf)}</b>",
            f"Режим поиска бота: <b>{html.escape(scan_tfs)}</b>",
            f"Pivot: L={html.escape(str(signal.get('pivot_left', DEFAULT_PIVOT_LEFT)))} "
            f"R={html.escape(str(signal.get('pivot_right', DEFAULT_PIVOT_RIGHT)))}",
            f"Тип сигнала: {html.escape(signal_type)}",
            f"Направление: {direction_html}",
            f"Тренд 1Д: {trend_1d_html} | Тренд 4Ч: {trend_4h_html}",
            f"Тренд 1Ч: {trend_1h_html}",
            f"Вход (Entry): {_fmt_price(signal['entry'])}",
        ]
        if signal.get("tp_rr") is not None or signal.get("stop_buffer_pct") is not None:
            rr_v = normalize_tp_rr(signal.get("tp_rr", DEFAULT_TP_RR))
            buf_v = normalize_stop_buffer_pct(
                signal.get("stop_buffer_pct", DEFAULT_STOP_BUFFER_PCT)
            )
            if signal.get("rr_fact") is not None:
                try:
                    rr_show = float(signal["rr_fact"])
                except (TypeError, ValueError):
                    rr_show = rr_v
                lines.append(
                    f"Риск/прибыль: RR факт 1:{rr_show:g}, буфер стопа {buf_v:g}%"
                )
            else:
                lines.append(
                    f"Риск/прибыль: RR 1:{rr_v:g}, буфер стопа {buf_v:g}%"
                )
        if signal.get("price_now") is not None:
            price_now = float(signal["price_now"])
            dev_pct = float(signal.get("entry_deviation_pct", 0.0))
            if sniper_quality_enabled():
                lines.append(
                    f"Цена сейчас: {_fmt_price(price_now)} "
                    f"(откл. {dev_pct:.2f}% > {MIN_LIVE_ENTRY_DEVIATION_PCT:g}%)"
                )
            else:
                lim_pct = float(
                    signal.get("max_entry_deviation_pct", DEFAULT_MAX_ENTRY_DEVIATION_PCT)
                )
                lines.append(
                    f"Цена сейчас: {_fmt_price(price_now)} "
                    f"(откл. {dev_pct:.2f}% ≤ {lim_pct:.1f}%)"
                )
        if "funding_rate_pct" in signal and signal.get("funding_rate_pct") is not None:
            lines.append(
                f"Funding сейчас: <b>{html.escape(_fmt_funding_pct(signal['funding_rate_pct']))}</b>"
            )
        else:
            lines.append("Funding сейчас: n/a")
        if signal_type == "SMS" and not sniper_quality_enabled():
            wick_pct = signal.get("wick_vol_pct")
            if wick_pct is None:
                lines.append("Объем в тени: n/a")
            else:
                tag = str(signal.get("wick_vol_tag") or "n/a")
                lines.append(
                    f"Объем в тени: {float(wick_pct):.1f}% ({html.escape(tag)})"
                )
            note = signal.get("wick_vol_note")
            if note:
                lines.append(html.escape(str(note)))
        lines.extend(
            [
                f"Стоп-Лосс (SL): {_fmt_price(signal['stop'])}",
                f"Тейк-Профит (TP): {_fmt_price(signal['tp'])}",
            ]
        )
        if signal.get("use_tp_barriers"):
            if signal.get("tp_barrier_adjusted"):
                tp_was = signal.get("tp_original", signal.get("tp"))
                tp_now = signal.get("tp")
                rr_f = signal.get("rr_fact")
                try:
                    rr_txt = f"{float(rr_f):g}" if rr_f is not None else "?"
                except (TypeError, ValueError):
                    rr_txt = "?"
                lines.append(
                    "⚠️ TP скорректирован до дневного препятствия "
                    f"(было {_fmt_price(tp_was)}, стало {_fmt_price(tp_now)}), "
                    f"RR факт 1:{rr_txt}"
                )
            else:
                lines.append("✅ TP свободен (препятствий нет)")
        lines.append(f"Время свечи сигнала: {html.escape(time_msk)}")
        text = "\n".join(lines)

        url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
        resp = requests.post(
            url,
            json={
                "chat_id": TELEGRAM_CHAT_ID,
                "text": text,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
                "reply_markup": {
                    "inline_keyboard": [
                        [{"text": "📈 BingX · TradingView", "url": tv_url}],
                    ]
                },
            },
            timeout=15,
        )
        rate_limit_sleep()

        if not resp.ok:
            print(f"[ошибка] Telegram HTTP {resp.status_code}: {resp.text}")
            return False
        data = resp.json()
        if not data.get("ok"):
            print(f"[ошибка] Telegram API: {data}")
            return False

        print("[ok] Telegram-алерт отправлен")
        return True
    except Exception as exc:
        print(f"[ошибка] send_telegram_alert: {exc}")
        return False


def seconds_until_next_hourly_candle(
    now: datetime | None = None,
    buffer_seconds: int = 60,
) -> float:
    """Сон до следующей 1h-свечи + buffer (обёртка над seconds_until_next_tf_candle)."""
    return seconds_until_next_tf_candle("1h", now=now, buffer_seconds=buffer_seconds)


# ---------------------------------------------------------------------------
# Telegram-управление (двойное подтверждение)
# ---------------------------------------------------------------------------

_MODE_PRESETS: dict[str, list[str]] = {
    "1h": ["1h"],
    "4h": ["4h"],
    "1d": ["1d"],
    "1h4h": ["1h", "4h"],
    "4h1d": ["4h", "1d"],
    "all": ["1h", "4h", "1d"],
}

# Команды кнопки «Меню» слева внизу (description ≤ 256; слева подсказка, справа /cmd)
BOT_MENU_COMMANDS: list[dict[str, str]] = [
    {"command": "status", "description": "📊 Статус — пауза, ТФ, тип алертов"},
    {"command": "stats", "description": "📈 Статистика алертов (WR / R)"},
    {"command": "pause", "description": "⏸ Пауза сканов (процесс жив)"},
    {"command": "resume", "description": "▶️ Снять паузу и сканировать"},
    {"command": "mode_1h", "description": "⏱ Поиск на 1h"},
    {"command": "mode_4h", "description": "⏱ Поиск на 4h"},
    {"command": "mode_1d", "description": "⏱ Поиск на 1d"},
    {"command": "mode_1h4h", "description": "⏱ Поиск на 1h + 4h (дефолт ТФ)"},
    {"command": "mode_4h1d", "description": "⏱ Поиск на 4h + 1d"},
    {"command": "mode_all", "description": "⏱ Поиск на всех ТФ: 1h+4h+1d"},
    {"command": "alerts", "description": "🎯 Тип алертов: снайпер / обычные / все"},
    {"command": "alerts_sniper", "description": "🎯 Только снайпер SMS"},
    {"command": "alerts_ordinary", "description": "⚠️ Только обычные SMS"},
    {"command": "alerts_sms", "description": "📨 Все SMS (снайпер+обычные)"},
    {"command": "alerts_all", "description": "🚀 SMS + Breakout"},
    {"command": "pivots", "description": "📐 Пивоты Left/Right (дефолт 10/1)"},
    {"command": "rr", "description": "💰 Прибыль RR 1:N (TP = N×риск)"},
    {"command": "stop_buf", "description": "🛡 Буфер стопа за пивотом (%)"},
    {"command": "min_rr", "description": "⚖️ Мин. факт. RR после барьера TP"},
    {"command": "tp_buf", "description": "🧱 Буфер TP от дневного препятствия (%)"},
    {"command": "tp_barriers", "description": "🚧 Учёт дневных барьеров TP вкл/выкл"},
    {"command": "day_open_barrier", "description": "🌅 Day Open как барьер TP вкл/выкл"},
    {"command": "deviation", "description": "📏 Отклонение от Entry (макс. %)"},
    {"command": "wick_vol", "description": "🔥 Wick Volume % (SMS)"},
    {"command": "universe", "description": "🌐 Вселенная скана: all / top200"},
    {"command": "help", "description": "❓ Справка по командам и подтверждению"},
]


def _authorized_chat(chat_id) -> bool:
    return str(chat_id) == str(TELEGRAM_CHAT_ID)


def _normalize_command(text: str) -> str:
    """'/status@MyBingXBot args' → '/status'; иначе lower-текст."""
    raw = str(text or "").strip()
    if not raw:
        return ""
    first = raw.split()[0]
    if first.startswith("/"):
        return first.split("@", 1)[0].lower()
    return raw.lower()


def set_bot_menu_commands() -> bool:
    """Сбрасывает старое меню и регистрирует команды (default + private + chat)."""
    _tg_api("deleteMyCommands", {})
    _tg_api("deleteMyCommands", {"scope": {"type": "all_private_chats"}})
    scopes: list[dict | None] = [
        None,
        {"type": "all_private_chats"},
    ]
    chat_id = str(TELEGRAM_CHAT_ID or "").strip()
    if chat_id.lstrip("-").isdigit():
        scopes.append({"type": "chat", "chat_id": int(chat_id)})
        _tg_api(
            "deleteMyCommands",
            {"scope": {"type": "chat", "chat_id": int(chat_id)}},
        )

    ok_any = False
    for scope in scopes:
        payload: dict = {"commands": BOT_MENU_COMMANDS}
        if scope is not None:
            payload["scope"] = scope
        data = _tg_api("setMyCommands", payload)
        if data:
            ok_any = True
    if ok_any:
        print("[tg] меню команд обновлено (кнопка «Меню»)")
        return True
    print("[tg] не удалось setMyCommands")
    return False


def _tg_api(method: str, payload: dict | None = None) -> dict | None:
    if not TELEGRAM_TOKEN or "ТВОЙ_" in TELEGRAM_TOKEN:
        return None
    try:
        resp = requests.post(
            f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/{method}",
            json=payload or {},
            timeout=35,
        )
        if not resp.ok:
            print(f"[tg] HTTP {resp.status_code}: {resp.text[:300]}")
            return None
        data = resp.json()
        if not data.get("ok"):
            print(f"[tg] API error: {data}")
            return None
        return data
    except Exception as exc:
        print(f"[tg] {method}: {exc}")
        return None


def _tg_send(chat_id, text: str, reply_markup: dict | None = None) -> None:
    payload: dict = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    if reply_markup is not None:
        payload["reply_markup"] = reply_markup
    _tg_api("sendMessage", payload)


def _tg_edit(chat_id, message_id: int, text: str, reply_markup: dict | None = None) -> None:
    payload: dict = {
        "chat_id": chat_id,
        "message_id": message_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    if reply_markup is not None:
        payload["reply_markup"] = reply_markup
    _tg_api("editMessageText", payload)


def _tg_answer_callback(callback_id: str, text: str = "") -> None:
    _tg_api("answerCallbackQuery", {"callback_query_id": callback_id, "text": text})


def _remove_reply_keyboard() -> dict:
    """Убирает старую reply-клавиатуру — управление только через «Меню»."""
    return {"remove_keyboard": True}


def _confirm_keyboard(token: str) -> dict:
    return {
        "inline_keyboard": [
            [
                {"text": "✅ Подтвердить", "callback_data": f"yes:{token}"},
                {"text": "❌ Отмена", "callback_data": f"no:{token}"},
            ]
        ]
    }


def _mode_pick_keyboard() -> dict:
    return {
        "inline_keyboard": [
            [
                {"text": "1h", "callback_data": "pick:1h"},
                {"text": "4h", "callback_data": "pick:4h"},
                {"text": "1d", "callback_data": "pick:1d"},
            ],
            [
                {"text": "1h + 4h", "callback_data": "pick:1h4h"},
                {"text": "4h + 1d", "callback_data": "pick:4h1d"},
                {"text": "все", "callback_data": "pick:all"},
            ],
            [{"text": "❌ Закрыть", "callback_data": "pick:cancel"}],
        ]
    }


def _alerts_pick_keyboard() -> dict:
    return {
        "inline_keyboard": [
            [
                {
                    "text": "🎯 Снайпер SMS",
                    "callback_data": f"af:{ALERT_FILTER_SNIPER}",
                }
            ],
            [
                {
                    "text": "⚠️ Обычные SMS",
                    "callback_data": f"af:{ALERT_FILTER_ORDINARY}",
                }
            ],
            [
                {
                    "text": "📨 Все SMS",
                    "callback_data": f"af:{ALERT_FILTER_ALL_SMS}",
                }
            ],
            [
                {
                    "text": "🚀 SMS + Breakout",
                    "callback_data": f"af:{ALERT_FILTER_ALL}",
                }
            ],
            [{"text": "❌ Закрыть", "callback_data": "af:cancel"}],
        ]
    }


def _pivot_left_keyboard() -> dict:
    vals = (3, 4, 5, 6, 7, 8, 10, 12)
    row1 = [{"text": str(v), "callback_data": f"pl:{v}"} for v in vals[:4]]
    row2 = [{"text": str(v), "callback_data": f"pl:{v}"} for v in vals[4:]]
    return {
        "inline_keyboard": [
            row1,
            row2,
            [{"text": "❌ Закрыть", "callback_data": "pl:cancel"}],
        ]
    }


def _pivot_right_keyboard() -> dict:
    vals = (1, 2, 3, 4, 5)
    row = [{"text": str(v), "callback_data": f"pr:{v}"} for v in vals]
    return {
        "inline_keyboard": [
            row,
            [{"text": "❌ Закрыть", "callback_data": "pr:cancel"}],
        ]
    }


def _settings_status_text() -> str:
    s = load_bot_settings()
    state = "⏸ на паузе" if s.get("paused") else "▶️ сканирует"
    signal_tfs = effective_signal_tfs(s.get("signal_tfs"))
    tfs = ", ".join(signal_tfs)
    data_tfs = data_tfs_needed(signal_tfs)
    cadence = scan_cadence_tf(signal_tfs)
    left = normalize_pivot_left(s.get("pivot_left", DEFAULT_PIVOT_LEFT))
    right = normalize_pivot_right(s.get("pivot_right", DEFAULT_PIVOT_RIGHT))
    alert_mode = alert_filter_label(
        normalize_alert_filter(
            s.get("alert_filter"),
            sniper_sms_only=s.get("sniper_sms_only"),
        )
    )
    max_dev = normalize_max_entry_deviation_pct(
        s.get("max_entry_deviation", DEFAULT_MAX_ENTRY_DEVIATION_PCT)
    )
    tp_rr = normalize_tp_rr(s.get("tp_rr", DEFAULT_TP_RR))
    stop_buf = normalize_stop_buffer_pct(
        s.get("stop_buffer_pct", DEFAULT_STOP_BUFFER_PCT)
    )
    wick_min = normalize_wick_vol_min(
        s.get("wick_vol_min", DEFAULT_WICK_VOL_MIN)
    )
    wick_strong = normalize_wick_vol_strong(
        s.get("wick_vol_strong", DEFAULT_WICK_VOL_STRONG)
    )
    min_rr = normalize_min_rr_fact(s.get("min_rr_fact", DEFAULT_MIN_RR_FACT))
    tp_buf = normalize_tp_barrier_buffer(
        s.get("tp_barrier_buffer", DEFAULT_TP_BARRIER_BUFFER)
    )
    use_barriers = normalize_use_tp_barriers(
        s.get("use_tp_barriers", DEFAULT_USE_TP_BARRIERS)
    )
    use_day_open = normalize_use_day_open_barrier(
        s.get("use_day_open_barrier", DEFAULT_USE_DAY_OPEN_BARRIER)
    )
    barriers_label = "вкл" if use_barriers else "выкл"
    day_open_label = "ON" if use_day_open else "OFF"
    sleep_s = seconds_until_next_selected_candles(signal_tfs)
    try:
        pause_line = _pause_cache.status_pause_cache_line()
    except Exception:
        pause_line = "Pause cache: 0"
    try:
        alert_mem_line = _alert_memory.status_alert_memory_line()
    except Exception:
        alert_mem_line = "Alert memory: 0"
    universe_line = _universe_status_line(s)
    return (
        f"<b>Статус бота</b>\n"
        f"Состояние: {state}\n"
        f"Поиск сигналов: <b>{html.escape(tfs)}</b>\n"
        f"Тип алертов: <b>{html.escape(alert_mode)}</b>\n"
        f"Скачивание CSV: <b>{html.escape(', '.join(data_tfs))}</b>\n"
        f"Каденс скана: <b>{html.escape(cadence)}</b> "
        f"(1h≈час, 4h≈4ч, 1d≈сутки)\n"
        f"Pivot: Left=<b>{left}</b> Right=<b>{right}</b>\n"
        f"Риск/прибыль: RR <b>1:{tp_rr:g}</b>, "
        f"буфер стопа <b>{stop_buf:g}%</b>\n"
        + (
            ""
            if sniper_quality_enabled()
            else (
                f"TP-барьеры: <b>{barriers_label}</b>, "
                f"min RR факт <b>{min_rr:g}</b>, "
                f"буфер TP <b>{tp_buf:g}%</b>\n"
                f"Day Open barrier: <b>{day_open_label}</b>\n"
            )
        )
        + f"{html.escape(pause_line)}\n"
        f"{html.escape(alert_mem_line)}\n"
        f"{html.escape(universe_line)}\n"
        + (
            f"Фильтр стратегии: <b>{html.escape(STRATEGY_FILTER_LABEL)}</b>\n"
            f"Отклонение от Entry: <b>> {MIN_LIVE_ENTRY_DEVIATION_PCT:g}%</b> "
            f"(тикер; бэктест был по close алерта)\n"
            if sniper_quality_enabled()
            else f"Отклонение от Entry: <b>{max_dev:.1f}%</b>\n"
        )
        + (
            ""
            if sniper_quality_enabled()
            else (
                f"Wick Volume: min=<b>{wick_min:g}%</b> / "
                f"strong=<b>{wick_strong:g}%</b>\n"
            )
        )
        + f"До следующего скана: ~{sleep_s / 60:.0f} мин\n"
        f"Снайпер: 1h→4h+1d; 4h→1d; 1d→снайпера нет\n"
        f"ТФ и тип алертов — отдельно (/mode_* и /alerts_*)"
    )


def _universe_status_line(settings: dict | None = None) -> str:
    s = settings if settings is not None else load_bot_settings()
    mode = normalize_universe_mode(s.get("universe_mode"))
    if mode == UNIVERSE_MODE_TOP200:
        cache = _universe.load_universe_cache()
        symbols = cache.get("symbols") if isinstance(cache, dict) else None
        n = len(symbols) if isinstance(symbols, list) else 0
        if n <= 0:
            return "Universe: top200 (0 монет, кэш пуст)"
        return f"Universe: top200 ({n} монет, без стейблов)"
    if _bingx_universe_pair_count is None:
        return "Universe: all"
    return f"Universe: all ({_bingx_universe_pair_count} пар)"


def _stats_with_strategy(text: str) -> str:
    if not sniper_quality_enabled():
        return text
    return (
        f"Фильтр стратегии: <b>{html.escape(STRATEGY_FILTER_LABEL)}</b>\n"
        + text
    )


def _stats_command_reply(text: str) -> str:
    """
    /stats — сводка; /stats 7d|30d — период; /stats last 10 — последние N.
    Неизвестный аргумент → сводка + подсказка. Без confirm.
    """
    parts = str(text or "").strip().split()
    hint = "Доступно: /stats, /stats 7d, /stats 30d, /stats last 10"
    try:
        if len(parts) == 1:
            return _stats_with_strategy(_alert_stats.format_stats())
        if len(parts) == 2 and parts[1].lower() in {"7d", "30d"}:
            return _stats_with_strategy(
                _alert_stats.format_stats(period=parts[1].lower())
            )
        if (
            len(parts) >= 3
            and parts[1].lower() == "last"
            and str(parts[2]).isdigit()
        ):
            n = max(1, min(50, int(parts[2])))
            return _stats_with_strategy(_alert_stats.format_stats_last(n))
        return _stats_with_strategy(_alert_stats.format_stats()) + "\n\n" + html.escape(hint)
    except Exception as exc:
        print(f"[warn] /stats: {exc}")
        return "Не удалось посчитать статистику. Попробуй позже."


def _help_text() -> str:
    return (
        "<b>📡 SMS / Breakout — управление</b>\n\n"
        "Открой <b>☰ Меню</b> слева внизу — слева подсказка, справа команда.\n\n"
        "<b>Основные</b>\n"
        "📊 /status — пауза, ТФ, тип алертов, пивоты\n"
        "📈 /stats — live-статистика алертов (WR%, R gross)\n"
        "   /stats 7d · /stats 30d · /stats last 10\n"
        "⏸ /pause — остановить сканы\n"
        "▶️ /resume — снова сканировать\n"
        "❓ /help — эта справка\n\n"
        "<b>Таймфрейм поиска</b> (где искать)\n"
        "⏱ /mode_1h — только 1h\n"
        "⏱ /mode_4h — только 4h\n"
        "⏱ /mode_1d — только 1d\n"
        "⏱ /mode_1h4h — 1h + 4h (дефолт)\n"
        "⏱ /mode_4h1d — 4h + 1d\n"
        "⏱ /mode_all — 1h + 4h + 1d\n\n"
        "<b>Тип алертов</b> (что слать — отдельно от ТФ)\n"
        "🎯 /alerts — меню выбора\n"
        "🎯 /alerts_sniper — только снайпер SMS (дефолт)\n"
        "⚠️ /alerts_ordinary — только обычные SMS\n"
        "📨 /alerts_sms — все SMS (снайпер + обычные)\n"
        "🚀 /alerts_all — SMS + Breakout\n\n"
        "<b>Пивоты</b>\n"
        "📐 /pivots — мастер Left → Right\n"
        "   или сразу: <code>/pivots 10 1</code> (дефолт бота)\n\n"
        "<b>Риск и прибыль</b>\n"
        "💰 /rr — TP как N×риск (RR 1:N), дефолт 2\n"
        "   пример: <code>/rr 2</code> или <code>/rr 1.5</code> (0.5…10)\n"
        "🛡 /stop_buf — буфер стопа за пивотом %\n"
        "   пример: <code>/stop_buf 0.2</code> (0.05…2.0)\n"
        "⚖️ /min_rr — мин. факт. RR после обрезки TP барьером\n"
        "   пример: <code>/min_rr 1.0</code> (0.5…5.0)\n"
        "🧱 /tp_buf — буфер TP от дневного препятствия %\n"
        "   пример: <code>/tp_buf 0.1</code> (0.05…2.0)\n"
        "🚧 /tp_barriers — учёт дневных барьеров TP вкл/выкл\n"
        "   пример: <code>/tp_barriers on</code> / "
        "<code>/tp_barriers off</code>\n"
        "🌅 /day_open_barrier — Day Open как барьер TP (дефолт выкл)\n"
        "   пример: <code>/day_open_barrier on</code> / "
        "<code>/day_open_barrier off</code>\n\n"
        "<b>Entry</b>\n"
        "📏 /deviation — макс. отклонение цены от Entry\n"
        "   пример: <code>/deviation 1.5</code> (0.1…5.0%)\n\n"
        "<b>Wick Volume (SMS)</b>\n"
        "🔥 /wick_vol — пороги объёма в тени (min / strong)\n"
        "   пример: <code>/wick_vol 15 50</code> или <code>/wick_vol 15</code> "
        "(только min; 0 &lt; min &lt; strong ≤ 100)\n"
        "   алиас: /wick\n\n"
        "<b>Вселенная скана</b>\n"
        "🌐 /universe — текущий режим\n"
        "🌐 /universe top200 — топ CMC без стейблов (со следующего скана)\n"
        "🌐 /universe all — все пары BingX (со следующего скана)\n"
        "🌐 /universe refresh — обновить кэш CMC, режим не меняет\n\n"
        "⚠️ Смена настроек — только после «✅ Подтвердить» (60 сек).\n"
        "💾 CSV качаются по каденсу режима; поиск и алерты — из меню."
    )


def _new_confirm_token(action: str, payload: dict | None = None) -> str:
    token = f"{int(time.time() * 1000) % 10_000_000:07d}"
    _pending_confirm[token] = {
        "action": action,
        "payload": payload or {},
        "expires": time.time() + CONFIRM_TTL_SEC,
    }
    # чистка просроченных
    now = time.time()
    for key in list(_pending_confirm):
        if _pending_confirm[key]["expires"] < now:
            _pending_confirm.pop(key, None)
    return token


def _ask_confirm(chat_id, action: str, title: str, payload: dict | None = None) -> None:
    token = _new_confirm_token(action, payload)
    _tg_send(
        chat_id,
        f"⚠️ <b>Подтверждение</b>\n{title}\n\n"
        f"Нажми «Подтвердить» в течение {CONFIRM_TTL_SEC} сек, иначе отменится.",
        reply_markup=_confirm_keyboard(token),
    )


def _apply_confirmed_action(action: str, payload: dict) -> str:
    settings = load_bot_settings()
    if action == "pause":
        settings["paused"] = True
        save_bot_settings(settings)
        request_wake()
        return "⏸ Сканирование на паузе."
    if action == "resume":
        settings["paused"] = False
        save_bot_settings(settings)
        request_wake()
        return "▶️ Сканирование возобновлено (или начнётся после текущего сна)."
    if action == "mode":
        tfs = normalize_signal_tfs(payload.get("tfs"))
        settings["signal_tfs"] = tfs
        save_bot_settings(settings)
        request_wake()
        return f"⏱ Режим поиска: <b>{html.escape(', '.join(tfs))}</b>"
    if action == "alerts":
        filt = normalize_alert_filter(payload.get("alert_filter"))
        settings["alert_filter"] = filt
        settings["sniper_sms_only"] = filt == ALERT_FILTER_SNIPER
        save_bot_settings(settings)
        request_wake()
        return (
            f"🎯 Тип алертов: <b>{html.escape(alert_filter_label(filt))}</b>"
        )
    if action == "pivots":
        left = normalize_pivot_left(payload.get("left", DEFAULT_PIVOT_LEFT))
        right = normalize_pivot_right(payload.get("right", DEFAULT_PIVOT_RIGHT))
        settings["pivot_left"] = left
        settings["pivot_right"] = right
        save_bot_settings(settings)
        request_wake()
        return f"📐 Pivot Left=<b>{left}</b> Right=<b>{right}</b>"
    if action == "deviation":
        pct = normalize_max_entry_deviation_pct(
            payload.get("max_entry_deviation", DEFAULT_MAX_ENTRY_DEVIATION_PCT)
        )
        settings["max_entry_deviation"] = pct
        save_bot_settings(settings)
        request_wake()
        return f"📏 Отклонение от Entry: <b>{pct:.1f}%</b>"
    if action == "rr":
        rr = normalize_tp_rr(payload.get("tp_rr", DEFAULT_TP_RR))
        settings["tp_rr"] = rr
        save_bot_settings(settings)
        request_wake()
        return f"💰 Прибыль RR: <b>1:{rr:g}</b> (TP = {rr:g}×риск)"
    if action == "stop_buf":
        buf = normalize_stop_buffer_pct(
            payload.get("stop_buffer_pct", DEFAULT_STOP_BUFFER_PCT)
        )
        settings["stop_buffer_pct"] = buf
        save_bot_settings(settings)
        request_wake()
        return f"🛡 Буфер стопа: <b>{buf:g}%</b> за пивотом/блоком"
    if action == "wick_vol":
        wmin = normalize_wick_vol_min(
            payload.get("wick_vol_min", DEFAULT_WICK_VOL_MIN)
        )
        wstrong = normalize_wick_vol_strong(
            payload.get("wick_vol_strong", DEFAULT_WICK_VOL_STRONG)
        )
        if not wick_vol_pair_valid(wmin, wstrong):
            return (
                "❌ Wick Volume: нужно <b>0 &lt; min &lt; strong ≤ 100</b>."
            )
        settings["wick_vol_min"] = wmin
        settings["wick_vol_strong"] = wstrong
        save_bot_settings(settings)
        request_wake()
        return (
            f"🔥 Wick Volume: min=<b>{wmin:g}%</b> / "
            f"strong=<b>{wstrong:g}%</b>"
        )
    if action == "min_rr":
        v = normalize_min_rr_fact(
            payload.get("min_rr_fact", DEFAULT_MIN_RR_FACT)
        )
        settings["min_rr_fact"] = v
        save_bot_settings(settings)
        request_wake()
        return f"⚖️ Мин. факт. RR после барьера: <b>{v:g}</b>"
    if action == "tp_buf":
        v = normalize_tp_barrier_buffer(
            payload.get("tp_barrier_buffer", DEFAULT_TP_BARRIER_BUFFER)
        )
        settings["tp_barrier_buffer"] = v
        save_bot_settings(settings)
        request_wake()
        return f"🧱 Буфер TP от препятствия: <b>{v:g}%</b>"
    if action == "tp_barriers":
        on = normalize_use_tp_barriers(
            payload.get("use_tp_barriers", DEFAULT_USE_TP_BARRIERS)
        )
        settings["use_tp_barriers"] = on
        save_bot_settings(settings)
        request_wake()
        state = "вкл" if on else "выкл"
        return f"🚧 Учёт дневных барьеров TP: <b>{state}</b>"
    if action == "day_open_barrier":
        on = normalize_use_day_open_barrier(
            payload.get("use_day_open_barrier", DEFAULT_USE_DAY_OPEN_BARRIER)
        )
        settings["use_day_open_barrier"] = on
        save_bot_settings(settings)
        request_wake()
        state = "ON" if on else "OFF"
        return f"🌅 Day Open barrier: <b>{state}</b>"
    if action == "universe":
        mode = normalize_universe_mode(payload.get("universe_mode"))
        if mode == UNIVERSE_MODE_ALL:
            settings["universe_mode"] = UNIVERSE_MODE_ALL
            save_bot_settings(settings)
            return (
                "🌐 Universe: <b>all</b>. "
                "Применится со следующего скана."
            )
        return _enable_universe_top200(settings)
    return "Неизвестное действие."


def _start_pivots_setup(chat_id) -> None:
    s = load_bot_settings()
    _pivot_draft.pop(str(chat_id), None)
    _tg_send(
        chat_id,
        f"📐 Сейчас Pivot Left=<b>{s['pivot_left']}</b> "
        f"Right=<b>{s['pivot_right']}</b>\n"
        f"По умолчанию: {DEFAULT_PIVOT_LEFT} / {DEFAULT_PIVOT_RIGHT}\n\n"
        "Шаг 1/2 — выбери <b>Pivot Left</b>:",
        reply_markup=_pivot_left_keyboard(),
    )


def _ask_pivots_confirm(chat_id, left: int, right: int) -> None:
    _ask_confirm(
        chat_id,
        "pivots",
        f"Установить Pivot Left=<b>{left}</b> Right=<b>{right}</b>?",
        payload={"left": left, "right": right},
    )


def _enable_universe_top200(settings: dict) -> str:
    if not _universe.cmc_api_key_set():
        return "❌ CMC_API_KEY не задан в .env"
    bingx = set(get_all_usdt_futures())
    top_symbols = _universe.get_top200_bingx_symbols(bingx)
    if top_symbols is None:
        return "❌ CMC недоступен, кэша нет — режим не изменён"
    settings["universe_mode"] = UNIVERSE_MODE_TOP200
    save_bot_settings(settings)
    return (
        f"🌐 Universe: <b>top200</b> ({len(top_symbols)} монет, без стейблов). "
        "Применится со следующего скана."
    )


def _universe_command_text() -> str:
    s = load_bot_settings()
    return (
        f"{_universe_status_line(s)}\n"
        "Смена режима применится со следующего скана.\n"
        "Команды: <code>/universe top200</code>, "
        "<code>/universe all</code>, <code>/universe refresh</code>"
    )


def _refresh_universe_command() -> str:
    bingx = set(get_all_usdt_futures())
    refreshed = _universe.refresh_universe_from_cmc(bingx)
    if refreshed is None:
        return "⚠️ CMC недоступен, кэш universe не изменён."
    cache = _universe.load_universe_cache()
    updated = cache.get("updated_at_ms")
    when = ""
    if updated is not None:
        when = _universe._format_cache_date(int(updated))
    stables = _universe.last_stable_filtered_count()
    print(
        f"[info] universe refresh: {len(refreshed)} монет, "
        f"стейблов отфильтровано {stables}, {when}"
    )
    return (
        f"🌐 Кэш universe обновлён: <b>{len(refreshed)}</b> монет, "
        f"стейблов отфильтровано <b>{stables}</b>"
        + (f", {html.escape(when)}" if when else "")
        + ". Режим не изменён."
    )


def handle_telegram_message(msg: dict) -> None:
    """Обработка команд из кнопки «Меню» / текста."""
    chat = msg.get("chat") or {}
    chat_id = chat.get("id")
    if not _authorized_chat(chat_id):
        return
    text = str(msg.get("text") or "").strip()
    cmd = _normalize_command(text)

    if cmd in ("/start", "/help"):
        _tg_send(chat_id, _help_text(), reply_markup=_remove_reply_keyboard())
        return
    if cmd == "/status":
        _tg_send(chat_id, _settings_status_text())
        return
    if cmd == "/stats":
        _tg_send(chat_id, _stats_command_reply(text))
        return
    if cmd == "/pause":
        _ask_confirm(chat_id, "pause", "Поставить бота на <b>паузу</b>?")
        return
    if cmd in ("/resume", "/start_scan"):
        _ask_confirm(chat_id, "resume", "Снять паузу и <b>возобновить</b> сканы?")
        return
    if cmd == "/mode":
        _tg_send(
            chat_id,
            "Выбери таймфрейм(ы) поиска сигналов:\n"
            "(потом потребуется подтверждение)",
            reply_markup=_mode_pick_keyboard(),
        )
        return

    if cmd == "/pivots":
        parts = text.split()
        # /pivots 10 1 — сразу к подтверждению
        if len(parts) >= 3:
            left = normalize_pivot_left(parts[1])
            right = normalize_pivot_right(parts[2])
            _ask_pivots_confirm(chat_id, left, right)
            return
        _start_pivots_setup(chat_id)
        return

    if cmd in ("/deviation", "/entry_dev"):
        parts = text.split()
        s = load_bot_settings()
        current = normalize_max_entry_deviation_pct(
            s.get("max_entry_deviation", DEFAULT_MAX_ENTRY_DEVIATION_PCT)
        )
        if len(parts) < 2:
            _tg_send(
                chat_id,
                f"Текущее отклонение от Entry: <b>{current:.1f}%</b>.\n"
                f"Чтобы изменить, отправь: <code>/deviation 1.5</code>\n"
                f"(допустимо {MAX_ENTRY_DEVIATION_PCT_MIN}…{MAX_ENTRY_DEVIATION_PCT_MAX})",
            )
            return
        try:
            raw_pct = float(parts[1].replace(",", "."))
        except ValueError:
            _tg_send(
                chat_id,
                "Нужно число, например <code>/deviation 1.5</code> "
                f"(от {MAX_ENTRY_DEVIATION_PCT_MIN} до {MAX_ENTRY_DEVIATION_PCT_MAX}).",
            )
            return
        if not (
            MAX_ENTRY_DEVIATION_PCT_MIN <= raw_pct <= MAX_ENTRY_DEVIATION_PCT_MAX
        ):
            _tg_send(
                chat_id,
                f"Значение вне диапазона: нужно "
                f"{MAX_ENTRY_DEVIATION_PCT_MIN}…{MAX_ENTRY_DEVIATION_PCT_MAX}%.",
            )
            return
        pct = normalize_max_entry_deviation_pct(raw_pct)
        _ask_confirm(
            chat_id,
            "deviation",
            f"Установить отклонение от Entry: <b>{pct:.1f}%</b>?",
            payload={"max_entry_deviation": pct},
        )
        return

    if cmd in ("/rr", "/profit", "/tp_rr"):
        parts = text.split()
        s = load_bot_settings()
        current = normalize_tp_rr(s.get("tp_rr", DEFAULT_TP_RR))
        if len(parts) < 2:
            _tg_send(
                chat_id,
                f"Текущая прибыль RR: <b>1:{current:g}</b> "
                f"(TP = {current:g}×риск от стопа).\n"
                f"Изменить: <code>/rr 2</code> или <code>/rr 1.5</code>\n"
                f"(допустимо {TP_RR_MIN}…{TP_RR_MAX})",
            )
            return
        try:
            raw_rr = float(parts[1].replace(",", "."))
        except ValueError:
            _tg_send(
                chat_id,
                "Нужно число, например <code>/rr 2</code> "
                f"(от {TP_RR_MIN} до {TP_RR_MAX}).",
            )
            return
        if not (TP_RR_MIN <= raw_rr <= TP_RR_MAX):
            _tg_send(
                chat_id,
                f"Значение вне диапазона: нужно {TP_RR_MIN}…{TP_RR_MAX}.",
            )
            return
        rr = normalize_tp_rr(raw_rr)
        _ask_confirm(
            chat_id,
            "rr",
            f"Установить прибыль RR <b>1:{rr:g}</b> (TP = {rr:g}×риск)?",
            payload={"tp_rr": rr},
        )
        return

    if cmd in ("/stop_buf", "/risk", "/stop_buffer"):
        parts = text.split()
        s = load_bot_settings()
        current = normalize_stop_buffer_pct(
            s.get("stop_buffer_pct", DEFAULT_STOP_BUFFER_PCT)
        )
        if len(parts) < 2:
            _tg_send(
                chat_id,
                f"Текущий буфер стопа: <b>{current:g}%</b> за пивотом/блоком.\n"
                f"Изменить: <code>/stop_buf 0.2</code>\n"
                f"(допустимо {STOP_BUFFER_PCT_MIN}…{STOP_BUFFER_PCT_MAX})",
            )
            return
        try:
            raw_buf = float(parts[1].replace(",", "."))
        except ValueError:
            _tg_send(
                chat_id,
                "Нужно число, например <code>/stop_buf 0.2</code> "
                f"(от {STOP_BUFFER_PCT_MIN} до {STOP_BUFFER_PCT_MAX}).",
            )
            return
        if not (STOP_BUFFER_PCT_MIN <= raw_buf <= STOP_BUFFER_PCT_MAX):
            _tg_send(
                chat_id,
                f"Значение вне диапазона: нужно "
                f"{STOP_BUFFER_PCT_MIN}…{STOP_BUFFER_PCT_MAX}%.",
            )
            return
        buf = normalize_stop_buffer_pct(raw_buf)
        _ask_confirm(
            chat_id,
            "stop_buf",
            f"Установить буфер стопа: <b>{buf:g}%</b>?",
            payload={"stop_buffer_pct": buf},
        )
        return

    if cmd in ("/wick_vol", "/wick"):
        parts = text.split()
        s = load_bot_settings()
        cur_min = normalize_wick_vol_min(
            s.get("wick_vol_min", DEFAULT_WICK_VOL_MIN)
        )
        cur_strong = normalize_wick_vol_strong(
            s.get("wick_vol_strong", DEFAULT_WICK_VOL_STRONG)
        )
        if len(parts) < 2:
            _tg_send(
                chat_id,
                f"Wick Volume: min=<b>{cur_min:g}%</b>, "
                f"strong=<b>{cur_strong:g}%</b>.\n"
                f"Изменить: <code>/wick_vol 15 50</code> "
                f"или только min: <code>/wick_vol 15</code>\n"
                f"(правило: 0 &lt; min &lt; strong ≤ 100)",
            )
            return
        try:
            new_min = float(parts[1].replace(",", "."))
        except ValueError:
            _tg_send(
                chat_id,
                "Нужны числа, например <code>/wick_vol 15 50</code> "
                "или <code>/wick_vol 15</code>.",
            )
            return
        if len(parts) >= 3:
            try:
                new_strong = float(parts[2].replace(",", "."))
            except ValueError:
                _tg_send(
                    chat_id,
                    "Нужны числа, например <code>/wick_vol 15 50</code>.",
                )
                return
        else:
            new_strong = cur_strong
        if not wick_vol_pair_valid(new_min, new_strong):
            _tg_send(
                chat_id,
                "❌ Неверные пороги: нужно "
                "<b>0 &lt; min &lt; strong ≤ 100</b>.\n"
                f"Сейчас пытались: min={new_min:g}, strong={new_strong:g}.",
            )
            return
        wmin = normalize_wick_vol_min(new_min)
        wstrong = normalize_wick_vol_strong(new_strong)
        if not wick_vol_pair_valid(wmin, wstrong):
            _tg_send(
                chat_id,
                "❌ Неверные пороги после нормализации: "
                "<b>0 &lt; min &lt; strong ≤ 100</b>.",
            )
            return
        _ask_confirm(
            chat_id,
            "wick_vol",
            (
                f"Установить Wick Volume: min=<b>{wmin:g}%</b> / "
                f"strong=<b>{wstrong:g}%</b>?"
            ),
            payload={"wick_vol_min": wmin, "wick_vol_strong": wstrong},
        )
        return

    if cmd in ("/min_rr", "/min_rr_fact"):
        parts = text.split()
        s = load_bot_settings()
        current = normalize_min_rr_fact(
            s.get("min_rr_fact", DEFAULT_MIN_RR_FACT)
        )
        if len(parts) < 2:
            _tg_send(
                chat_id,
                f"Мин. факт. RR после барьера TP: <b>{current:g}</b>.\n"
                f"Изменить: <code>/min_rr 1.0</code>\n"
                f"(допустимо {MIN_RR_FACT_MIN}…{MIN_RR_FACT_MAX})",
            )
            return
        try:
            raw_v = float(parts[1].replace(",", "."))
        except ValueError:
            _tg_send(
                chat_id,
                "Нужно число, например <code>/min_rr 1.0</code> "
                f"(от {MIN_RR_FACT_MIN} до {MIN_RR_FACT_MAX}).",
            )
            return
        if not (MIN_RR_FACT_MIN <= raw_v <= MIN_RR_FACT_MAX):
            _tg_send(
                chat_id,
                f"Значение вне диапазона: нужно "
                f"{MIN_RR_FACT_MIN}…{MIN_RR_FACT_MAX}.",
            )
            return
        v = normalize_min_rr_fact(raw_v)
        _ask_confirm(
            chat_id,
            "min_rr",
            f"Установить мин. факт. RR: <b>{v:g}</b>?",
            payload={"min_rr_fact": v},
        )
        return

    if cmd in ("/tp_buf", "/tp_barrier_buffer"):
        parts = text.split()
        s = load_bot_settings()
        current = normalize_tp_barrier_buffer(
            s.get("tp_barrier_buffer", DEFAULT_TP_BARRIER_BUFFER)
        )
        if len(parts) < 2:
            _tg_send(
                chat_id,
                f"Буфер TP от дневного препятствия: <b>{current:g}%</b>.\n"
                f"Изменить: <code>/tp_buf 0.1</code>\n"
                f"(допустимо {TP_BARRIER_BUFFER_MIN}…{TP_BARRIER_BUFFER_MAX})",
            )
            return
        try:
            raw_v = float(parts[1].replace(",", "."))
        except ValueError:
            _tg_send(
                chat_id,
                "Нужно число, например <code>/tp_buf 0.1</code> "
                f"(от {TP_BARRIER_BUFFER_MIN} до {TP_BARRIER_BUFFER_MAX}).",
            )
            return
        if not (TP_BARRIER_BUFFER_MIN <= raw_v <= TP_BARRIER_BUFFER_MAX):
            _tg_send(
                chat_id,
                f"Значение вне диапазона: нужно "
                f"{TP_BARRIER_BUFFER_MIN}…{TP_BARRIER_BUFFER_MAX}%.",
            )
            return
        v = normalize_tp_barrier_buffer(raw_v)
        _ask_confirm(
            chat_id,
            "tp_buf",
            f"Установить буфер TP от препятствия: <b>{v:g}%</b>?",
            payload={"tp_barrier_buffer": v},
        )
        return

    if cmd in ("/tp_barriers", "/tp_barrier"):
        parts = text.split()
        s = load_bot_settings()
        current = normalize_use_tp_barriers(
            s.get("use_tp_barriers", DEFAULT_USE_TP_BARRIERS)
        )
        cur_label = "вкл" if current else "выкл"
        if len(parts) < 2:
            _tg_send(
                chat_id,
                f"Учёт дневных барьеров TP: <b>{cur_label}</b>.\n"
                f"Изменить: <code>/tp_barriers on</code> или "
                f"<code>/tp_barriers off</code>",
            )
            return
        raw = parts[1].strip().lower()
        if raw in {"1", "true", "on", "yes", "да", "вкл", "enable", "enabled"}:
            new_v = True
        elif raw in {
            "0",
            "false",
            "off",
            "no",
            "нет",
            "выкл",
            "disable",
            "disabled",
        }:
            new_v = False
        else:
            _tg_send(
                chat_id,
                "Нужно <code>on</code>/<code>off</code> "
                "(или вкл/выкл), например "
                "<code>/tp_barriers on</code>.",
            )
            return
        label = "вкл" if new_v else "выкл"
        _ask_confirm(
            chat_id,
            "tp_barriers",
            f"Учёт дневных барьеров TP: <b>{label}</b>?",
            payload={"use_tp_barriers": new_v},
        )
        return

    if cmd in ("/day_open_barrier", "/day_open"):
        parts = text.split()
        s = load_bot_settings()
        current = normalize_use_day_open_barrier(
            s.get("use_day_open_barrier", DEFAULT_USE_DAY_OPEN_BARRIER)
        )
        cur_label = "ON" if current else "OFF"
        if len(parts) < 2:
            _tg_send(
                chat_id,
                f"Day Open barrier: <b>{cur_label}</b> "
                f"(дефолт OFF — только пивоты/EQH·EQL).\n"
                f"Изменить: <code>/day_open_barrier on</code> или "
                f"<code>/day_open_barrier off</code>",
            )
            return
        raw = parts[1].strip().lower()
        if raw in {"1", "true", "on", "yes", "да", "вкл", "enable", "enabled"}:
            new_v = True
        elif raw in {
            "0",
            "false",
            "off",
            "no",
            "нет",
            "выкл",
            "disable",
            "disabled",
        }:
            new_v = False
        else:
            _tg_send(
                chat_id,
                "Нужно <code>on</code>/<code>off</code> "
                "(или вкл/выкл), например "
                "<code>/day_open_barrier on</code>.",
            )
            return
        label = "ON" if new_v else "OFF"
        _ask_confirm(
            chat_id,
            "day_open_barrier",
            f"Day Open barrier: <b>{label}</b>?",
            payload={"use_day_open_barrier": new_v},
        )
        return

    mode_cmds = {
        "/mode_1h": "1h",
        "/mode_4h": "4h",
        "/mode_1d": "1d",
        "/mode_1h4h": "1h4h",
        "/mode_4h1d": "4h1d",
        "/mode_all": "all",
    }
    if cmd in mode_cmds:
        key = mode_cmds[cmd]
        tfs = _MODE_PRESETS[key]
        label = ", ".join(tfs)
        _ask_confirm(
            chat_id,
            "mode",
            f"Включить поиск сигналов на: <b>{html.escape(label)}</b>?",
            payload={"tfs": tfs},
        )
        return

    alert_cmds = {
        "/alerts_sniper": ALERT_FILTER_SNIPER,
        "/alerts_ordinary": ALERT_FILTER_ORDINARY,
        "/alerts_sms": ALERT_FILTER_ALL_SMS,
        "/alerts_all": ALERT_FILTER_ALL,
    }
    if cmd in ("/alerts", "/alert", "/filter"):
        s_now = load_bot_settings()
        cur = alert_filter_label(
            normalize_alert_filter(
                s_now.get("alert_filter"),
                sniper_sms_only=s_now.get("sniper_sms_only"),
            )
        )
        _tg_send(
            chat_id,
            "Выбери <b>тип алертов</b> (ТФ поиска не меняется):\n"
            f"Сейчас: <b>{html.escape(cur)}</b>\n\n"
            "🎯 снайпер SMS — только по тренду старших ТФ\n"
            "⚠️ обычные SMS — ложный слом без снайпер-фильтра\n"
            "📨 все SMS — оба вида\n"
            "🚀 SMS + Breakout — всё подряд",
            reply_markup=_alerts_pick_keyboard(),
        )
        return
    if cmd in alert_cmds:
        filt = alert_cmds[cmd]
        _ask_confirm(
            chat_id,
            "alerts",
            f"Тип алертов: <b>{html.escape(alert_filter_label(filt))}</b>?",
            payload={"alert_filter": filt},
        )
        return

    if cmd == "/universe":
        parts = text.split()
        arg = parts[1].strip().lower() if len(parts) > 1 else ""
        if not arg:
            _tg_send(chat_id, _universe_command_text())
            return
        if arg == "refresh":
            _tg_send(chat_id, _refresh_universe_command())
            return
        if arg in ("top200", "all"):
            label = "top200" if arg == "top200" else "all"
            _ask_confirm(
                chat_id,
                "universe",
                f"Переключить universe на <b>{label}</b>? "
                "Применится со следующего скана.",
                payload={"universe_mode": arg},
            )
            return
        _tg_send(
            chat_id,
            "Использование: <code>/universe</code>, "
            "<code>/universe top200</code>, <code>/universe all</code>, "
            "<code>/universe refresh</code>",
        )
        return

    _tg_send(
        chat_id,
        "Не понял команду. Открой <b>Меню</b> слева внизу или /help",
        reply_markup=_remove_reply_keyboard(),
    )


def handle_telegram_callback(cq: dict) -> None:
    """Inline-кнопки: выбор режима и подтверждение."""
    chat = (cq.get("message") or {}).get("chat") or {}
    chat_id = chat.get("id")
    message_id = (cq.get("message") or {}).get("message_id")
    data = str(cq.get("data") or "")
    callback_id = str(cq.get("id") or "")

    if not _authorized_chat(chat_id):
        _tg_answer_callback(callback_id, "Нет доступа")
        return

    if data.startswith("pick:"):
        key = data.split(":", 1)[1]
        _tg_answer_callback(callback_id)
        if key == "cancel":
            if message_id:
                _tg_edit(chat_id, message_id, "Выбор режима отменён.")
            return
        tfs = _MODE_PRESETS.get(key)
        if not tfs:
            _tg_send(chat_id, "Неизвестный режим.")
            return
        label = ", ".join(tfs)
        _ask_confirm(
            chat_id,
            "mode",
            f"Включить поиск сигналов на: <b>{html.escape(label)}</b>?",
            payload={"tfs": tfs},
        )
        return

    if data.startswith("af:"):
        key = data.split(":", 1)[1]
        _tg_answer_callback(callback_id)
        if key == "cancel":
            if message_id:
                _tg_edit(chat_id, message_id, "Выбор типа алертов отменён.")
            return
        if key not in ALERT_FILTERS:
            _tg_send(chat_id, "Неизвестный тип алертов.")
            return
        label = alert_filter_label(key)
        if message_id:
            _tg_edit(
                chat_id,
                message_id,
                f"Выбрано: <b>{html.escape(label)}</b>. Жди подтверждение…",
            )
        _ask_confirm(
            chat_id,
            "alerts",
            f"Тип алертов: <b>{html.escape(label)}</b>?",
            payload={"alert_filter": key},
        )
        return

    if data.startswith("pl:"):
        key = data.split(":", 1)[1]
        _tg_answer_callback(callback_id)
        if key == "cancel":
            _pivot_draft.pop(str(chat_id), None)
            if message_id:
                _tg_edit(chat_id, message_id, "Настройка пивотов отменена.")
            return
        left = normalize_pivot_left(key)
        _pivot_draft[str(chat_id)] = {"left": left}
        if message_id:
            _tg_edit(
                chat_id,
                message_id,
                f"Pivot Left=<b>{left}</b>\nШаг 2/2 — выбери <b>Pivot Right</b>:",
                reply_markup=_pivot_right_keyboard(),
            )
        else:
            _tg_send(
                chat_id,
                f"Pivot Left=<b>{left}</b>\nШаг 2/2 — выбери <b>Pivot Right</b>:",
                reply_markup=_pivot_right_keyboard(),
            )
        return

    if data.startswith("pr:"):
        key = data.split(":", 1)[1]
        _tg_answer_callback(callback_id)
        if key == "cancel":
            _pivot_draft.pop(str(chat_id), None)
            if message_id:
                _tg_edit(chat_id, message_id, "Настройка пивотов отменена.")
            return
        draft = _pivot_draft.pop(str(chat_id), None) or {}
        left = normalize_pivot_left(draft.get("left", DEFAULT_PIVOT_LEFT))
        right = normalize_pivot_right(key)
        if message_id:
            _tg_edit(
                chat_id,
                message_id,
                f"Выбрано Left=<b>{left}</b> Right=<b>{right}</b>. Жди подтверждение…",
            )
        _ask_pivots_confirm(chat_id, left, right)
        return

    if data.startswith("yes:") or data.startswith("no:"):
        kind, token = data.split(":", 1)
        pending = _pending_confirm.pop(token, None)
        _tg_answer_callback(callback_id)
        if not pending or pending["expires"] < time.time():
            if message_id:
                _tg_edit(chat_id, message_id, "⏳ Подтверждение устарело. Запроси действие снова.")
            return
        if kind == "no":
            if message_id:
                _tg_edit(chat_id, message_id, "❌ Отменено.")
            return
        result = _apply_confirmed_action(pending["action"], pending.get("payload") or {})
        if message_id:
            _tg_edit(chat_id, message_id, f"✅ {result}")
        else:
            _tg_send(chat_id, f"✅ {result}")
        return

    _tg_answer_callback(callback_id, "Неизвестная кнопка")


def process_telegram_updates(updates: list) -> None:
    for upd in updates:
        try:
            if "callback_query" in upd:
                handle_telegram_callback(upd["callback_query"])
            elif "message" in upd:
                handle_telegram_message(upd["message"])
        except Exception as exc:
            print(f"[tg] update error: {exc}")


def telegram_control_loop(stop_event: threading.Event | None = None) -> None:
    """Long-polling getUpdates в фоне."""
    global _tg_offset
    print("[tg] поток управления запущен")
    while stop_event is None or not stop_event.is_set():
        if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID or "ТВОЙ_" in TELEGRAM_TOKEN:
            time.sleep(5)
            continue
        payload: dict = {"timeout": 25, "allowed_updates": ["message", "callback_query"]}
        if _tg_offset is not None:
            payload["offset"] = _tg_offset
        data = _tg_api("getUpdates", payload)
        if not data:
            time.sleep(2)
            continue
        updates = data.get("result") or []
        if updates:
            _tg_offset = int(updates[-1]["update_id"]) + 1
            process_telegram_updates(updates)


def run_bot() -> None:
    """Главный цикл: Telegram-контроль + скан + сон по выбранным ТФ."""
    print("=== BingX бот: SMS + Breakout + Telegram-управление ===")
    # Один раз при старте процесса; повторный вызов load не сбрасывает _state
    _alert_memory.load_alert_memory()
    _alert_stats.load_alert_log()
    settings = load_bot_settings()
    boot_tfs = effective_signal_tfs(settings["signal_tfs"])
    print(
        f"поиск: {', '.join(boot_tfs)} | "
        f"CSV: {', '.join(data_tfs_needed(boot_tfs))} | "
        f"каденс: {scan_cadence_tf(boot_tfs)} | "
        f"RPS: {GLOBAL_RPS_LIMIT} | пауза={settings['paused']}\n"
    )

    tg_thread = threading.Thread(
        target=telegram_control_loop, name="telegram-control", daemon=True
    )
    tg_thread.start()

    if TELEGRAM_TOKEN and TELEGRAM_CHAT_ID and "ТВОЙ_" not in TELEGRAM_TOKEN:
        set_bot_menu_commands()
        _tg_send(
            TELEGRAM_CHAT_ID,
            "✅ Бот запущен.\n"
            "Управление — кнопка <b>Меню</b> слева внизу.\n\n"
            + _settings_status_text(),
            reply_markup=_remove_reply_keyboard(),
        )

    while True:
        try:
            settings = load_bot_settings()
            if settings["paused"]:
                print("[main] пауза — жду /resume (проверка каждые 30 сек)...")
                interruptible_sleep(30)
                continue

            scan_all_markets()
        except Exception as exc:
            print(f"[ошибка] цикл сканирования: {exc}")

        try:
            settings = load_bot_settings()
            if settings["paused"]:
                continue
            sleep_tfs = effective_signal_tfs(settings["signal_tfs"])
            cadence = scan_cadence_tf(sleep_tfs)
            sleep_seconds = seconds_until_next_selected_candles(sleep_tfs)
            print(
                f"\nОжидание {sleep_seconds:.0f} сек до следующей свечи "
                f"(каденс {cadence}; поиск {', '.join(sleep_tfs)})..."
            )
            interruptible_sleep(sleep_seconds)
        except Exception as exc:
            print(f"[ошибка] умный сон: {exc}; пауза 60 сек")
            interruptible_sleep(60)


if __name__ == "__main__":
    run_bot()
