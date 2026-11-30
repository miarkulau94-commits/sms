"""Историческая проверка SMS по 1h CSV в data/."""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path

import pandas as pd

from bingx_scanner import DATA_DIR, find_sms_signals, get_trend


def _symbol_from_csv(path: Path) -> str:
    stem = path.stem
    for tf in ("_1h", "_4h", "_1d"):
        if stem.endswith(tf):
            stem = stem[: -len(tf)]
            break
    parts = stem.split("_")
    if len(parts) >= 3:
        return f"{parts[0]}/{parts[1]}:{parts[2]}"
    if len(parts) == 2:
        return f"{parts[0]}/{parts[1]}"
    return stem


def main() -> None:
    csv_1h = sorted(DATA_DIR.glob("*_1h.csv"))
    csv_files = csv_1h if csv_1h else [
        p for p in sorted(DATA_DIR.glob("*.csv")) if not p.stem.endswith(("_4h", "_1d"))
    ]
    if not csv_files:
        print(f"CSV не найдены в {DATA_DIR}")
        return

    print(f"Файлов CSV: {len(csv_files)}\n")
    all_signals: list[dict] = []
    by_symbol: dict[str, list[dict]] = defaultdict(list)

    for path in csv_files:
        symbol = _symbol_from_csv(path)
        try:
            df = pd.read_csv(path, parse_dates=["timestamp"])
            if df.empty:
                continue
            if df["timestamp"].dt.tz is None:
                df["timestamp"] = df["timestamp"].dt.tz_localize("UTC")
            for sig in find_sms_signals(df, symbol=symbol, only_last=False):
                all_signals.append(sig)
                by_symbol[symbol].append(sig)
        except Exception as exc:
            print(f"[ошибка] {path.name}: {exc}")

    print(f"1) Всего SMS: {len(all_signals)}\n")
    top = sorted(by_symbol.items(), key=lambda x: len(x[1]), reverse=True)[:5]
    print("2) Топ-5 монет:")
    for rank, (symbol, sigs) in enumerate(top, 1):
        print(f"\n  #{rank} {symbol} — {len(sigs)}")
        for sig in sigs:
            print(f"      {sig['timestamp']} | {sig['direction']}")


if __name__ == "__main__":
    main()
