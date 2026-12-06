"""Сверка Entry/Stop/TP бэктеста с логикой бота (find_sms_signals)."""

from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import backtest as bt  # noqa: E402
import bingx_scanner as bs  # noqa: E402


def main() -> int:
    symbol = "BTC/USDT:USDT"
    tf = "1d"
    path = bt.csv_path_for(symbol, tf)
    df = bt.load_ohlcv_csv(path, min_bars=30, max_hold=10)
    if df is None:
        print(f"[ошибка] нет данных {path}")
        return 1

    sigs = bs.find_sms_signals(
        df,
        symbol=symbol,
        left=bs.DEFAULT_PIVOT_LEFT,
        right=bs.DEFAULT_PIVOT_RIGHT,
        only_last=False,
    )
    if not sigs:
        print("[ошибка] нет SMS по BTC")
        return 1

    sig = sigs[0]
    ts = pd.Timestamp(sig["timestamp"])
    entry_bot = float(sig["entry"])
    stop_bot = float(sig["stop"])
    tp_bot = float(sig["tp"])
    direction = str(sig["direction"])

    matches = df.index[df["timestamp"] == ts].tolist()
    if matches:
        i = int(matches[0])
    else:
        diffs = (df["timestamp"] - ts).abs()
        i = int(diffs.idxmin())

    close_i = float(df.loc[i, "close"])
    high_i = float(df.loc[i, "high"])
    low_i = float(df.loc[i, "low"])
    ts_i = df.loc[i, "timestamp"]
    close_prev = float(df.loc[i - 1, "close"]) if i > 0 else None
    close_next = float(df.loc[i + 1, "close"]) if i + 1 < len(df) else None

    fill = bt.apply_entry_slippage(direction, entry_bot)
    if direction == "bearish":
        stop_re = high_i * 1.002
        tp_re = entry_bot * 0.98
        src = "close[h2]"
    else:
        stop_re = low_i * 0.998
        tp_re = entry_bot * 1.02
        src = "close[l2]"

    print("=== Сделка BTC (первая SMS, TF=1d) ===")
    print(f"Время сигнала:  {ts_i}")
    print(f"Направление:    {direction}")
    print(f"Свеча index:    {i} / {len(df) - 1}")
    print()
    print("--- Бот (как в Telegram) ---")
    print(f"Entry:  {entry_bot:.8f}  (= {src})")
    print(f"Stop:   {stop_bot:.8f}")
    print(f"TP:     {tp_bot:.8f}")
    print()
    print("--- Свеча пивота ---")
    print(f"close[i]:   {close_i:.8f}")
    print(f"high[i]:    {high_i:.8f}")
    print(f"low[i]:     {low_i:.8f}")
    if close_prev is not None:
        print(f"close[i-1]: {close_prev:.8f}")
    if close_next is not None:
        print(f"close[i+1]: {close_next:.8f}")
    print()
    print("--- Бэктест fill (slip 0.1%) ---")
    print(f"Entry fill: {fill:.8f}")
    print()

    mismatches: list[str] = []
    if abs(entry_bot - close_i) >= 1e-9:
        mismatches.append(f"Entry бота {entry_bot} != close пивота {close_i}")
    if close_prev is not None and abs(entry_bot - close_prev) < 1e-9:
        mismatches.append("Entry совпал с close[i-1] — возможен сдвиг свечи")
    if close_next is not None and abs(entry_bot - close_next) < 1e-9:
        mismatches.append("Entry совпал с close[i+1] — возможен сдвиг свечи")
    if abs(stop_bot - stop_re) >= 1e-8:
        mismatches.append(f"Stop бота {stop_bot} != пересчёт {stop_re}")
    if abs(tp_bot - tp_re) >= 1e-8:
        mismatches.append(f"TP бота {tp_bot} != пересчёт {tp_re}")

    csv_path = Path(__file__).resolve().parent / "backtest_trades_200_1d_fixed.csv"
    if csv_path.exists():
        tdf = pd.read_csv(csv_path)
        btc = tdf[(tdf["symbol"] == symbol) & (tdf["signal_type"] == "SMS")].sort_values(
            "entry_time"
        )
        if len(btc):
            row = btc.iloc[0]
            print("--- CSV бэктеста (первая BTC SMS) ---")
            print(f"time:   {row['entry_time']}")
            print(f"dir:    {row['direction']}")
            print(f"entry:  {float(row['entry']):.8f}  (со slip)")
            print(f"stop:   {float(row['stop']):.8f}")
            print(f"tp:     {float(row['tp']):.8f}")
            print()
            if str(row["direction"]) != direction:
                mismatches.append(f"direction CSV {row['direction']} != {direction}")
            if abs(float(row["stop"]) - stop_bot) > 1e-6:
                mismatches.append(f"Stop CSV {row['stop']} != Stop бота {stop_bot}")
            if abs(float(row["tp"]) - tp_bot) > 1e-6:
                mismatches.append(f"TP CSV {row['tp']} != TP бота {tp_bot}")
            if abs(float(row["entry"]) - fill) > 1e-4:
                mismatches.append(f"Entry fill CSV {row['entry']} != ожидаемый {fill}")
            else:
                print(
                    f"Entry fill CSV = сигнал+slip: bot {entry_bot:.4f} → fill {fill:.4f}"
                )
                print()

    print("=== Отчёт валидации ===")
    if not mismatches:
        print("Валидация пройдена")
        print(
            "Entry = close свечи пивота h2/l2; Stop/TP как у бота; "
            "бэктест берёт те же сигналы find_sms_signals "
            "(в PnL entry сдвигается на slip 0.1%)."
        )
        return 0

    print("Расхождения:")
    for m in mismatches:
        print(f" - {m}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
