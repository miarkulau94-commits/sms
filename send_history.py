"""Отправка всех исторических SMS-сигналов из data/ в Telegram."""

from __future__ import annotations

import time
from pathlib import Path

import pandas as pd

from bingx_scanner import DATA_DIR, find_sms_signals, send_telegram_alert


def _symbol_from_csv(path: Path) -> str:
    """BTC_USDT_USDT.csv -> BTC/USDT:USDT"""
    parts = path.stem.split("_")
    if len(parts) >= 3:
        return f"{parts[0]}/{parts[1]}:{parts[2]}"
    if len(parts) == 2:
        return f"{parts[0]}/{parts[1]}"
    return path.stem


def send_all_history_signals() -> None:
    """Читает все CSV, находит SMS (only_last=False) и шлёт в Telegram."""
    csv_files = sorted(DATA_DIR.glob("*.csv"))
    if not csv_files:
        print(f"CSV не найдены в {DATA_DIR}")
        return

    print(f"Файлов CSV: {len(csv_files)}")
    sent = 0
    skipped = 0
    errors = 0

    for path in csv_files:
        symbol = _symbol_from_csv(path)
        try:
            df = pd.read_csv(path, parse_dates=["timestamp"])
            if df.empty:
                continue
            if df["timestamp"].dt.tz is None:
                df["timestamp"] = df["timestamp"].dt.tz_localize("UTC")

            signals = find_sms_signals(df, symbol=symbol, only_last=False)
            for sig in signals:
                print(
                    f"-> {symbol} | {sig['direction']} | {sig['timestamp']}"
                )
                if send_telegram_alert(sig):
                    sent += 1
                else:
                    errors += 1
                # 0.5 с между сообщениями — защита от лимитов Telegram
                time.sleep(0.5)
        except Exception as exc:
            print(f"[ошибка] {path.name}: {exc}")
            skipped += 1

    print(f"\nГотово. Отправлено: {sent}, ошибок отправки: {errors}, файлов с ошибкой: {skipped}")


if __name__ == "__main__":
    print("=== Отправка исторических SMS в Telegram ===\n")
    send_all_history_signals()
