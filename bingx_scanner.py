"""Сканер фьючерсов BingX: SMS на 1h + снайперский фильтр по тренду 4h/1d."""

from __future__ import annotations

import html
import os
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import ccxt
import pandas as pd
import requests
from dotenv import load_dotenv

MSK = ZoneInfo("Europe/Moscow")

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

DATA_DIR = BASE_DIR / "data"
TIMEFRAMES = ("1h", "4h", "1d")
TIMEFRAME_MS = {
    "1h": 60 * 60 * 1000,
    "4h": 4 * 60 * 60 * 1000,
    "1d": 24 * 60 * 60 * 1000,
}
BOOTSTRAP_DAYS = {
    "1h": 14,
    "4h": 30,
    "1d": 120,
}
GLOBAL_RPS_LIMIT = 10
SCAN_INTERVAL = 60 * 60  # 1 час

TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

# Время последнего сигнала по монете (unix ts) — не чаще 1 раза за 24ч
last_signal_time: dict[str, float] = {}
# Монеты на паузе BingX — не дергаем API, иначе лимит 109429
paused_symbols: dict[str, float] = {}


class MarketPausedError(Exception):
    """Рынок на паузе у BingX (код 109415 / is pause)."""


def rate_limit_sleep() -> None:
    """Пауза между запросами к BingX (~0.1 с при GLOBAL_RPS_LIMIT=10)."""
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


def _is_retryable_api_error(exc: Exception) -> bool:
    """Временные ошибки BingX: 100410, 109429 (слишком много pause-запросов)."""
    text = str(exc)
    return (
        "100410" in text
        or "请稍后重试" in text
        or "109429" in text
        or "over 10 error" in text.lower()
    )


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


def _fetch_ohlcv_with_retry(
    exchange: ccxt.bingx,
    symbol: str,
    timeframe: str,
    since: int | None = None,
    limit: int = 500,
) -> list:
    """OHLCV с retry. При pause (109415) — MarketPausedError."""
    while True:
        try:
            batch = exchange.fetch_ohlcv(symbol, timeframe, since=since, limit=limit)
            rate_limit_sleep()
            return batch or []
        except (ccxt.RateLimitExceeded, ccxt.DDoSProtection) as exc:
            print(f"[rate limit] {symbol} {timeframe}: {exc}; пауза 5 сек, повтор...")
            time.sleep(5)
        except ccxt.ExchangeError as exc:
            if _is_pause_error(exc):
                raise MarketPausedError(f"{symbol} {timeframe}: {exc}") from exc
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


def download_initial_data(
    symbol: str,
    timeframe: str = "1h",
    days: int | None = None,
    exchange: ccxt.bingx | None = None,
) -> pd.DataFrame | None:
    """Скачивает свечи и сохраняет в data/*_{timeframe}.csv."""
    if timeframe not in TIMEFRAME_MS:
        raise ValueError(f"Неизвестный таймфрейм: {timeframe}")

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

    ex = exchange or _make_exchange()
    path = _csv_path(symbol, timeframe)
    tf_ms = TIMEFRAME_MS[timeframe]

    if not path.exists():
        print(f"[info] CSV {symbol} {timeframe} не найден — первичная загрузка")
        return download_initial_data(symbol, timeframe=timeframe, exchange=ex)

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
        print(f"[ошибка] update_data({symbol}, {timeframe}): {exc}")
        return None


def _delete_symbol_csvs(symbol: str) -> None:
    """Удаляет CSV всех ТФ по монете (только при подтверждённом pause)."""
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
    left: int = 5,
    right: int = 5,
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
        if h > high[i - left : i].max() and h > high[i + 1 : i + right + 1].max():
            highs.append({"index": i, "price": float(h), "timestamp": ts.iloc[i]})
        l = low[i]
        if l < low[i - left : i].min() and l < low[i + 1 : i + right + 1].min():
            lows.append({"index": i, "price": float(l), "timestamp": ts.iloc[i]})

    return highs, lows


def get_trend(df: pd.DataFrame, left: int = 5, right: int = 5) -> str:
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
    left: int = 5,
    right: int = 5,
    only_last: bool = True,
    vol_sma: int = 20,
    vol_mult: float = 1.1,
) -> list[dict]:
    """
    SMS (Failed Swing) — сигнал в момент пивота h2/l2 (без ожидания BOS).
    Entry = close свечи пивота; объём проверяется на этой же свече.
    only_last: паттерн только что подтверждён (confirm bar = last/penultimate).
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
            """Пивот подтверждён на last/penultimate свече (после right баров)."""
            confirm_idx = pivot_idx + right
            return confirm_idx >= n - 2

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
            signals.append(
                {
                    "symbol": symbol,
                    "signal_type": "SMS",
                    "direction": "bearish",
                    "entry": entry,
                    "stop": pivot_high * 1.002,
                    "tp": entry * 0.98,
                    "volume": float(work["volume"].iloc[j]),
                    "timestamp": work["timestamp"].iloc[j],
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
            signals.append(
                {
                    "symbol": symbol,
                    "signal_type": "SMS",
                    "direction": "bullish",
                    "entry": entry,
                    "stop": pivot_low * 0.998,
                    "tp": entry * 1.02,
                    "volume": float(work["volume"].iloc[j]),
                    "timestamp": work["timestamp"].iloc[j],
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
    left: int = 5,
    right: int = 5,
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
    left: int = 5,
    right: int = 5,
    only_last: bool = True,
) -> list[dict]:
    """
    Breakout & Close: пробой блока с закреплением после последнего BOS.
    Медвежий: после нисходящего BOS блок = последняя бычья свеча до BOS;
      сигнал, если close строго ниже Low блока.
    Бычий: после восходящего BOS блок = последняя медвежья свеча до BOS;
      сигнал, если close строго выше High блока.
    only_last: пробой на последней или предпоследней свече.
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
                return [i for i in (n - 1, n - 2) if i >= 0 and i >= bos_idx]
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
                        signals.append(
                            {
                                "symbol": symbol,
                                "signal_type": "Breakout",
                                "direction": "bearish",
                                "entry": entry,
                                "stop": block_high * 1.002,
                                "tp": entry * 0.98,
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
                        signals.append(
                            {
                                "symbol": symbol,
                                "signal_type": "Breakout",
                                "direction": "bullish",
                                "entry": entry,
                                "stop": block_low * 0.998,
                                "tp": entry * 1.02,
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
    print(
        f"  [{tag}] {sig.get('signal_type', '?')} | {sig['symbol']} | {sig['direction']} | "
        f"entry={sig['entry']:.4f} stop={sig['stop']:.4f} tp={sig['tp']:.4f} | "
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


def scan_all_markets(exchange: ccxt.bingx | None = None) -> None:
    """SMS + Breakout на 1h; снайпер если тренд 1d и 4h совпадают с направлением."""
    ex = exchange or _make_exchange()
    symbols = get_all_usdt_futures(ex)
    total = len(symbols)
    print(f"[scan] старт, пар: {total}")

    for i, symbol in enumerate(symbols, 1):
        try:
            print(f"[{i}/{total}] {symbol}")

            if (
                symbol in last_signal_time
                and (time.time() - last_signal_time[symbol]) < 24 * 3600
            ):
                print(f"[skip] уже был сигнал за 24ч: {symbol}")
                rate_limit_sleep()
                continue

            if (
                symbol in paused_symbols
                and (time.time() - paused_symbols[symbol]) < 24 * 3600
            ):
                print(f"[skip] рынок на паузе (кэш 24ч): {symbol}")
                continue

            try:
                df_1h = update_data(symbol, timeframe="1h", exchange=ex)
                df_4h = update_data(symbol, timeframe="4h", exchange=ex)
                df_1d = update_data(symbol, timeframe="1d", exchange=ex)
            except MarketPausedError as exc:
                print(f"[pause] {symbol}: рынок на паузе — чистим CSV ({exc})")
                paused_symbols[symbol] = time.time()
                _delete_symbol_csvs(symbol)
                rate_limit_sleep()
                continue

            if (
                df_1h is None
                or df_1h.empty
                or df_4h is None
                or df_4h.empty
                or df_1d is None
                or df_1d.empty
            ):
                # Временный сбой/пустые данные — CSV НЕ трогаем (иначе цикл скачал→удалил)
                print(f"[skip] неполные данные (CSV сохранены): {symbol}")
                rate_limit_sleep()
                continue

            signals_sms = find_sms_signals(df_1h, symbol=symbol, only_last=True)
            # signals_ote = find_ote_signals(df_1h, symbol=symbol, only_last=True)  # A+ временно отключён
            signals_brk = find_breaker_signals(df_1h, symbol=symbol, only_last=True)
            signals = list(signals_sms) + list(signals_brk)
            if not signals:
                rate_limit_sleep()
                continue

            trend_1h = get_trend(df_1h)
            trend_4h = get_trend(df_4h)
            trend_1d = get_trend(df_1d)

            # Снайперские — первыми
            enriched = []
            for sig in signals:
                direction = sig["direction"]
                is_sniper = direction == trend_1d and direction == trend_4h
                sig = dict(sig)
                sig["is_sniper"] = is_sniper
                sig["trend_1d"] = trend_1d
                sig["trend_4h"] = trend_4h
                sig["trend_1h"] = trend_1h
                if "signal_type" not in sig:
                    sig["signal_type"] = "SMS"
                enriched.append(sig)
            enriched.sort(key=lambda s: (not s["is_sniper"], str(s["timestamp"])))

            for sig in enriched:
                if (
                    symbol in last_signal_time
                    and (time.time() - last_signal_time[symbol]) < 24 * 3600
                ):
                    print(f"[skip] уже был сигнал за 24ч: {symbol}")
                    break

                # SMS и Breakout — всегда (обычные и снайперские)
                stype = sig.get("signal_type", "")
                if stype in ("SMS", "Breakout"):
                    pass
                else:
                    print(f"[skip] неизвестный тип сигнала: {stype}")
                    continue

                _print_signal(sig)
                if send_telegram_alert(sig):
                    last_signal_time[symbol] = time.time()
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

    print(f"[scan] готово, монет с алертами в памяти: {len(last_signal_time)}")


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

        if signal_type == "SMS" and is_sniper:
            header = "🎯 СНАЙПЕРСКИЙ СИГНАЛ (SMS)"
            description = "<i>🎯 Снайперский вход. Ложный слом по тренду.</i>"
        elif signal_type == "SMS":
            header = "⚠️ ОБЫЧНЫЙ СИГНАЛ (SMS)"
            description = "<i>⚠️ Ложный слом против тренда/флэта.</i>"
        elif signal_type == "Breakout":
            header = "🚀 СИГНАЛ BREAKOUT (Пробой)"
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
            header = f"⚠️ СИГНАЛ ({html.escape(signal_type)})"
            description = ""

        tv_url = _tradingview_bingx_url(symbol)

        lines = [
            header,
            description,
            "",
            f"Монета: <b>{html.escape(symbol)}</b>",
            f"Тип сигнала: {html.escape(signal_type)}",
            f"Направление: {direction_html}",
            f"Тренд 1Д: {trend_1d_html} | Тренд 4Ч: {trend_4h_html}",
            f"Тренд 1Ч: {trend_1h_html}",
            f"Вход (Entry): {float(signal['entry']):.4f}",
            f"Стоп-Лосс (SL): {float(signal['stop']):.4f}",
            f"Тейк-Профит (TP): {float(signal['tp']):.4f}",
            f"Время: {html.escape(time_msk)}",
        ]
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
    """
    Сколько секунд спать до следующего часа + buffer_seconds
    (запас, чтобы биржа успела закрыть 1h-свечу).
    Отрицательное/нулевое время → следующий час; минимум 1 сек.
    """
    if now is None:
        now = datetime.now()
    # если сейчас 09:35 → цель 10:00, затем + buffer
    target = (now + timedelta(hours=1)).replace(minute=0, second=0, microsecond=0)
    target += timedelta(seconds=buffer_seconds)
    sleep_seconds = (target - now).total_seconds()
    if sleep_seconds <= 0:
        target += timedelta(hours=1)
        sleep_seconds = (target - now).total_seconds()
    return max(float(sleep_seconds), 1.0)


if __name__ == "__main__":
    print("=== BingX бот: SMS + Breakout, снайпер / обычный ===")
    print(f"TF: 1h/4h/1d | RPS: {GLOBAL_RPS_LIMIT} | умный сон до :00+60с\n")

    while True:
        try:
            scan_all_markets()
        except Exception as exc:
            print(f"[ошибка] цикл сканирования: {exc}")

        try:
            sleep_seconds = seconds_until_next_hourly_candle()
            print(f"\nОжидание {sleep_seconds:.0f} сек до следующей часовой свечи...")
            time.sleep(sleep_seconds)
        except Exception as exc:
            print(f"[ошибка] умный сон: {exc}; пауза 60 сек")
            time.sleep(60)
