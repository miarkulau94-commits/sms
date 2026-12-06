"""
Бэктест SMS + Breakout на CSV из data/.

Запуск:
  python "тест стратегии/backtest.py"
  python "тест стратегии/backtest.py" --tf 4h --top 50
  python "тест стратегии/backtest.py" --tf 1d

Сигнал — на выбранном ТФ.
Снайпер (как бот):
  1h → тренд 4h и 1d
  4h → тренд 1d
  1d → без старшего фильтра
Сделки: все сигналы (обычные + снайпер), флаг is_sniper в отчёте.
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import bingx_scanner as bs  # noqa: E402

DATA_DIR = ROOT / "data"
OUT_DIR = Path(__file__).resolve().parent

INITIAL_DEPOSIT = 100.0
RISK_PCT = 0.02
TOP_N = 50
PIVOT_LEFT = bs.DEFAULT_PIVOT_LEFT
PIVOT_RIGHT = bs.DEFAULT_PIVOT_RIGHT
DEFAULT_TF = "1h"

# max_hold в свечах сигнала; для 4h ≈ 72ч, для 1d ≈ 10 дней
TF_CONFIG: dict[str, dict] = {
    "1h": {
        "max_hold_bars": 24,
        "min_bars": 50,
        "higher": ("4h", "1d"),
        "tol": pd.Timedelta(hours=2),
    },
    "4h": {
        "max_hold_bars": 18,
        "min_bars": 40,
        "higher": ("1d",),
        "tol": pd.Timedelta(hours=5),
    },
    "1d": {
        "max_hold_bars": 10,
        "min_bars": 30,
        "higher": (),
        "tol": pd.Timedelta(hours=30),
    },
}

SEED_TICKERS = [
    "BTC", "ETH", "SOL", "BNB", "XRP", "DOGE", "ADA", "AVAX", "LINK", "DOT",
    "MATIC", "POL", "LTC", "UNI", "ATOM", "NEAR", "APT", "ARB", "OP", "SUI",
    "PEPE", "WIF", "FIL", "AAVE", "RENDER", "INJ", "TIA", "SEI", "TRX", "TON",
]


@dataclass
class Trade:
    symbol: str
    signal_type: str
    direction: str
    entry_time: object
    exit_time: object
    entry: float
    stop: float
    tp: float
    exit_price: float
    qty: float
    pnl: float
    result: str
    deposit_after: float
    is_sniper: bool = False
    timeframe: str = "1h"


@dataclass
class BacktestStats:
    trades: list[Trade] = field(default_factory=list)
    initial_deposit: float = INITIAL_DEPOSIT
    final_deposit: float = INITIAL_DEPOSIT
    max_drawdown_pct: float = 0.0
    top_n: int = TOP_N
    timeframe: str = DEFAULT_TF
    max_hold_bars: int = 24


def results_paths(tf: str) -> tuple[Path, Path]:
    if tf == "1h":
        # совместимость со старым именем + явный alias
        return OUT_DIR / "backtest_results.txt", OUT_DIR / "backtest_trades.csv"
    return (
        OUT_DIR / f"backtest_results_{tf}.txt",
        OUT_DIR / f"backtest_trades_{tf}.csv",
    )


def csv_path_for(symbol: str, tf: str) -> Path:
    return DATA_DIR / f"{bs._symbol_to_filename(symbol, tf)}.csv"


def load_ohlcv_csv(path: Path, min_bars: int, max_hold: int) -> pd.DataFrame | None:
    try:
        df = pd.read_csv(path)
        need = {"timestamp", "open", "high", "low", "close", "volume"}
        if not need.issubset(df.columns):
            return None
        df = df.copy()
        df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True, errors="coerce")
        df = df.dropna(subset=["timestamp"]).sort_values("timestamp").reset_index(drop=True)
        if len(df) < min_bars + max(1, max_hold // 4):
            return None
        return df
    except Exception as exc:
        print(f"[skip] {path.name}: {exc}")
        return None


def symbol_from_tf_path(path: Path, tf: str) -> str:
    suffix = f"_{tf}.csv"
    name = path.name
    if name.endswith(suffix):
        name = name[: -len(suffix)]
    parts = name.split("_")
    if len(parts) >= 3:
        return f"{parts[0]}/{parts[1]}:{parts[2]}"
    return name


def base_from_symbol(symbol: str) -> str:
    return symbol.split("/")[0] if "/" in symbol else symbol


def list_tf_files(tf: str) -> list[Path]:
    if not DATA_DIR.is_dir():
        return []
    return sorted(DATA_DIR.glob(f"*_{tf}.csv"))


def select_top_symbols(tf: str, n: int = TOP_N) -> list[tuple[str, Path]]:
    files = list_tf_files(tf)
    by_base: dict[str, Path] = {}
    for p in files:
        sym = symbol_from_tf_path(p, tf)
        by_base[base_from_symbol(sym).upper()] = p

    chosen: list[tuple[str, Path]] = []
    seen: set[str] = set()
    for tick in SEED_TICKERS:
        path = by_base.get(tick.upper())
        if path is None:
            continue
        sym = symbol_from_tf_path(path, tf)
        chosen.append((sym, path))
        seen.add(tick.upper())
        if len(chosen) >= n:
            return chosen

    scored: list[tuple[float, str, Path]] = []
    for p in files:
        sym = symbol_from_tf_path(p, tf)
        base = base_from_symbol(sym).upper()
        if base in seen:
            continue
        try:
            vol = float(pd.read_csv(p, usecols=["volume"])["volume"].mean())
        except Exception:
            continue
        scored.append((vol, sym, p))
    scored.sort(key=lambda x: x[0], reverse=True)
    for _vol, sym, path in scored:
        chosen.append((sym, path))
        if len(chosen) >= n:
            break
    return chosen


def position_qty(deposit: float, entry: float, stop: float, risk_pct: float = RISK_PCT) -> float:
    dist = abs(float(entry) - float(stop))
    if dist <= 0 or deposit <= 0:
        return 0.0
    return (deposit * risk_pct) / dist


def simulate_exit(
    df: pd.DataFrame,
    entry_idx: int,
    direction: str,
    entry: float,
    stop: float,
    tp: float,
    max_hold: int,
) -> tuple[float, object, str, int]:
    n = len(df)
    start = entry_idx + 1
    end = min(n, entry_idx + 1 + max_hold)
    if start >= n:
        row = df.iloc[entry_idx]
        return float(row["close"]), row["timestamp"], "timeout", entry_idx

    for i in range(start, end):
        row = df.iloc[i]
        hi = float(row["high"])
        lo = float(row["low"])
        if direction == "bullish":
            hit_sl = lo <= stop
            hit_tp = hi >= tp
            if hit_sl:
                return stop, row["timestamp"], "loss", i
            if hit_tp:
                return tp, row["timestamp"], "win", i
        else:
            hit_sl = hi >= stop
            hit_tp = lo <= tp
            if hit_sl:
                return stop, row["timestamp"], "loss", i
            if hit_tp:
                return tp, row["timestamp"], "win", i

    last_i = end - 1
    row = df.iloc[last_i]
    return float(row["close"]), row["timestamp"], "timeout", last_i


def pnl_for_trade(direction: str, entry: float, exit_price: float, qty: float) -> float:
    if qty <= 0:
        return 0.0
    if direction == "bullish":
        return qty * (exit_price - entry)
    return qty * (entry - exit_price)


def _signal_bar_index(df: pd.DataFrame, ts, tol: pd.Timedelta) -> int | None:
    ts = pd.Timestamp(ts)
    if ts.tzinfo is None:
        ts = ts.tz_localize("UTC")
    else:
        ts = ts.tz_convert("UTC")
    matches = df.index[df["timestamp"] == ts].tolist()
    if matches:
        return int(matches[0])
    diffs = (df["timestamp"] - ts).abs()
    i = int(diffs.idxmin())
    if diffs.iloc[i] > tol:
        return None
    return i


def trend_asof(
    df_htf: pd.DataFrame | None,
    asof: object,
    left: int,
    right: int,
    min_bars: int,
) -> str:
    if df_htf is None or df_htf.empty:
        return "neutral"
    ts = pd.Timestamp(asof)
    if ts.tzinfo is None:
        ts = ts.tz_localize("UTC")
    else:
        ts = ts.tz_convert("UTC")
    sub = df_htf[df_htf["timestamp"] <= ts].reset_index(drop=True)
    if len(sub) < min_bars:
        return "neutral"
    return bs.get_trend(sub, left=left, right=right)


def collect_signals(
    df: pd.DataFrame,
    symbol: str,
    left: int = PIVOT_LEFT,
    right: int = PIVOT_RIGHT,
    min_bars: int = 50,
) -> list[dict]:
    out: list[dict] = []
    out.extend(
        bs.find_sms_signals(df, symbol=symbol, left=left, right=right, only_last=False)
    )
    start = max(min_bars, left + right + 20)
    seen: set[tuple] = set()
    for i in range(start, len(df)):
        window = df.iloc[: i + 1].reset_index(drop=True)
        for sig in bs.find_breaker_signals(
            window, symbol=symbol, left=left, right=right, only_last=True
        ):
            key = (sig["signal_type"], sig["direction"], str(sig["timestamp"]))
            if key in seen:
                continue
            seen.add(key)
            out.append(sig)
    out.sort(key=lambda s: pd.Timestamp(s["timestamp"]))
    return out


def enrich_sniper(
    sig: dict,
    signal_tf: str,
    dfs: dict[str, pd.DataFrame | None],
    left: int,
    right: int,
    min_bars: int,
) -> bool:
    ts = sig["timestamp"]
    direction = str(sig["direction"])
    t1h = trend_asof(dfs.get("1h"), ts, left, right, min_bars)
    t4h = trend_asof(dfs.get("4h"), ts, left, right, min_bars)
    t1d = trend_asof(dfs.get("1d"), ts, left, right, min_bars)
    return bs.is_sniper_signal(signal_tf, direction, t1h, t4h, t1d)


def run_symbol_backtest(
    df_signal: pd.DataFrame,
    symbol: str,
    deposit: float,
    signal_tf: str,
    dfs_htf: dict[str, pd.DataFrame | None],
    max_hold: int,
    min_bars: int,
    tol: pd.Timedelta,
    left: int = PIVOT_LEFT,
    right: int = PIVOT_RIGHT,
) -> tuple[list[Trade], float]:
    signals = collect_signals(df_signal, symbol, left=left, right=right, min_bars=min_bars)
    trades: list[Trade] = []
    busy_until = -1
    equity = deposit
    dfs_all = dict(dfs_htf)
    dfs_all[signal_tf] = df_signal

    for sig in signals:
        idx = _signal_bar_index(df_signal, sig["timestamp"], tol)
        if idx is None or idx < min_bars:
            continue
        if idx <= busy_until:
            continue

        entry = float(sig["entry"])
        stop = float(sig["stop"])
        tp = float(sig["tp"])
        direction = str(sig["direction"])
        qty = position_qty(equity, entry, stop)
        if qty <= 0:
            continue

        is_sniper = enrich_sniper(sig, signal_tf, dfs_all, left, right, min_bars)
        exit_price, exit_time, result, exit_idx = simulate_exit(
            df_signal, idx, direction, entry, stop, tp, max_hold
        )
        pnl = pnl_for_trade(direction, entry, exit_price, qty)
        equity += pnl
        busy_until = exit_idx
        trades.append(
            Trade(
                symbol=symbol,
                signal_type=str(sig.get("signal_type", "SMS")),
                direction=direction,
                entry_time=sig["timestamp"],
                exit_time=exit_time,
                entry=entry,
                stop=stop,
                tp=tp,
                exit_price=exit_price,
                qty=qty,
                pnl=pnl,
                result=result,
                deposit_after=equity,
                is_sniper=is_sniper,
                timeframe=signal_tf,
            )
        )
    return trades, equity


def max_drawdown_pct(equity_curve: list[float]) -> float:
    if not equity_curve:
        return 0.0
    peak = equity_curve[0]
    max_dd = 0.0
    for x in equity_curve:
        peak = max(peak, x)
        if peak > 0:
            max_dd = max(max_dd, (peak - x) / peak * 100.0)
    return max_dd


def summarize(trades: list[Trade], initial: float, final: float) -> dict:
    wins = [t for t in trades if t.pnl > 0]
    losses = [t for t in trades if t.pnl < 0]
    flat = [t for t in trades if t.pnl == 0]
    gross_profit = sum(t.pnl for t in wins)
    gross_loss = abs(sum(t.pnl for t in losses))
    pf = (
        (gross_profit / gross_loss)
        if gross_loss > 0
        else (float("inf") if gross_profit > 0 else 0.0)
    )
    winrate = (len(wins) / len(trades) * 100.0) if trades else 0.0
    curve = [initial] + [t.deposit_after for t in trades]
    snipers = [t for t in trades if t.is_sniper]
    return {
        "total": len(trades),
        "wins": len(wins),
        "losses": len(losses),
        "flat": len(flat),
        "winrate": winrate,
        "initial": initial,
        "final": final,
        "net_pnl": final - initial,
        "gross_profit": gross_profit,
        "gross_loss": gross_loss,
        "profit_factor": pf,
        "max_drawdown_pct": max_drawdown_pct(curve),
        "snipers": len(snipers),
    }


def summarize_by_type(trades: list[Trade], signal_type: str, initial: float) -> dict:
    subset = [t for t in trades if t.signal_type == signal_type]
    if not subset:
        return summarize([], initial, initial)
    eq = initial
    virtual: list[Trade] = []
    for t in subset:
        eq += t.pnl
        virtual.append(
            Trade(
                symbol=t.symbol,
                signal_type=t.signal_type,
                direction=t.direction,
                entry_time=t.entry_time,
                exit_time=t.exit_time,
                entry=t.entry,
                stop=t.stop,
                tp=t.tp,
                exit_price=t.exit_price,
                qty=t.qty,
                pnl=t.pnl,
                result=t.result,
                deposit_after=eq,
                is_sniper=t.is_sniper,
                timeframe=t.timeframe,
            )
        )
    return summarize(virtual, initial, eq)


def format_report(
    stats: dict,
    by_sms: dict,
    by_brk: dict,
    trades: list[Trade],
    *,
    top_n: int,
    timeframe: str,
    max_hold: int,
) -> str:
    higher = ", ".join(TF_CONFIG[timeframe]["higher"]) or "—"
    lines = [
        "=" * 60,
        f"BACKTEST SMS + Breakout | TF={timeframe}",
        f"Pivot L/R = {PIVOT_LEFT}/{PIVOT_RIGHT} | risk = {RISK_PCT*100:.0f}% | "
        f"max hold = {max_hold} bars | top = {top_n}",
        f"Сигнал: {timeframe} | старшие тренды (снайпер): {higher}",
        "=" * 60,
        "",
        "--- Общая статистика ---",
        f"Сделок:           {stats['total']} (снайпер: {stats['snipers']})",
        f"Прибыльных:       {stats['wins']}",
        f"Убыточных:        {stats['losses']}",
        f"В ноль:           {stats['flat']}",
        f"Winrate:          {stats['winrate']:.2f}%",
        "",
        "--- Финансы ---",
        f"Старт:            ${stats['initial']:.2f}",
        f"Финиш:            ${stats['final']:.2f}",
        f"Net PnL:          ${stats['net_pnl']:.2f}",
        f"Profit Factor:    {stats['profit_factor']:.3f}",
        f"Max Drawdown:     {stats['max_drawdown_pct']:.2f}%",
        "",
        "--- SMS ---",
        f"Сделок: {by_sms['total']} | WR {by_sms['winrate']:.2f}% | "
        f"Net ${by_sms['net_pnl']:.2f} | PF {by_sms['profit_factor']:.3f}",
        "",
        "--- Breakout ---",
        f"Сделок: {by_brk['total']} | WR {by_brk['winrate']:.2f}% | "
        f"Net ${by_brk['net_pnl']:.2f} | PF {by_brk['profit_factor']:.3f}",
        "",
        "--- Сделки ---",
        f"{'time':<22} {'tf':<3} {'type':<9} {'dir':<8} {'snip':<5} "
        f"{'symbol':<22} {'pnl':>10} {'res':<8}",
    ]
    for t in trades:
        ts = str(pd.Timestamp(t.entry_time))[:19]
        sn = "Y" if t.is_sniper else "N"
        lines.append(
            f"{ts:<22} {t.timeframe:<3} {t.signal_type:<9} {t.direction:<8} {sn:<5} "
            f"{t.symbol:<22} {t.pnl:>10.4f} {t.result:<8}"
        )
    lines.append("")
    lines.append("=" * 60)
    return "\n".join(lines)


def print_short_summary(stats: dict, timeframe: str) -> None:
    print()
    print(f"=== Сводка TF={timeframe} ===")
    print(f"Winrate:       {stats['winrate']:.2f}%")
    print(f"Net PnL:       ${stats['net_pnl']:.2f}")
    print(f"Profit Factor: {stats['profit_factor']:.3f}")
    print(f"Max Drawdown:  {stats['max_drawdown_pct']:.2f}%")
    print(f"Сделок:        {stats['total']} (снайпер {stats['snipers']})")
    print(f"Финиш депозит: ${stats['final']:.2f}")


def run_backtest(
    timeframe: str = DEFAULT_TF,
    top_n: int = TOP_N,
    initial: float = INITIAL_DEPOSIT,
) -> BacktestStats:
    if timeframe not in TF_CONFIG:
        raise ValueError(f"tf must be one of {list(TF_CONFIG)}")
    cfg = TF_CONFIG[timeframe]
    max_hold = int(cfg["max_hold_bars"])
    min_bars = int(cfg["min_bars"])
    tol = cfg["tol"]
    higher = tuple(cfg["higher"])

    pairs = select_top_symbols(timeframe, top_n)
    if not pairs:
        print(f"[ошибка] нет CSV *_{timeframe}.csv в {DATA_DIR}")
        return BacktestStats(timeframe=timeframe, max_hold_bars=max_hold)

    print(
        f"[backtest] TF={timeframe} монет={len(pairs)} "
        f"max_hold={max_hold} higher={higher or '—'} data={DATA_DIR}"
    )
    all_trades: list[Trade] = []
    equity = initial

    for i, (symbol, path) in enumerate(pairs, 1):
        df_sig = load_ohlcv_csv(path, min_bars=min_bars, max_hold=max_hold)
        if df_sig is None:
            print(f"[{i}/{len(pairs)}] skip {symbol}")
            continue

        # старшие ТФ для снайпера (как у бота)
        dfs_htf: dict[str, pd.DataFrame | None] = {}
        for htf in higher:
            hpath = csv_path_for(symbol, htf)
            dfs_htf[htf] = (
                load_ohlcv_csv(hpath, min_bars=20, max_hold=1) if hpath.exists() else None
            )

        print(f"[{i}/{len(pairs)}] {symbol} bars={len(df_sig)} equity=${equity:.2f}")
        trades, equity = run_symbol_backtest(
            df_sig,
            symbol,
            equity,
            signal_tf=timeframe,
            dfs_htf=dfs_htf,
            max_hold=max_hold,
            min_bars=min_bars,
            tol=tol,
        )
        all_trades.extend(trades)
        print(f"         +{len(trades)} сделок → equity=${equity:.2f}")

    return BacktestStats(
        trades=all_trades,
        initial_deposit=initial,
        final_deposit=equity if pairs else initial,
        top_n=top_n,
        timeframe=timeframe,
        max_hold_bars=max_hold,
    )


def save_results(stats_obj: BacktestStats) -> dict:
    trades = stats_obj.trades
    overall = summarize(trades, stats_obj.initial_deposit, stats_obj.final_deposit)
    by_sms = summarize_by_type(trades, "SMS", stats_obj.initial_deposit)
    by_brk = summarize_by_type(trades, "Breakout", stats_obj.initial_deposit)
    log_trades = sorted(trades, key=lambda t: pd.Timestamp(t.entry_time))
    report = format_report(
        overall,
        by_sms,
        by_brk,
        log_trades,
        top_n=stats_obj.top_n,
        timeframe=stats_obj.timeframe,
        max_hold=stats_obj.max_hold_bars,
    )
    txt_path, csv_path = results_paths(stats_obj.timeframe)
    txt_path.write_text(report, encoding="utf-8")
    print(report)
    print_short_summary(overall, stats_obj.timeframe)
    print(f"[ok] отчёт: {txt_path}")

    if trades:
        rows = [
            {
                "symbol": t.symbol,
                "timeframe": t.timeframe,
                "signal_type": t.signal_type,
                "direction": t.direction,
                "is_sniper": t.is_sniper,
                "entry_time": t.entry_time,
                "exit_time": t.exit_time,
                "entry": t.entry,
                "stop": t.stop,
                "tp": t.tp,
                "exit_price": t.exit_price,
                "qty": t.qty,
                "pnl": t.pnl,
                "result": t.result,
                "deposit_after": t.deposit_after,
            }
            for t in trades
        ]
        pd.DataFrame(rows).to_csv(csv_path, index=False)
        print(f"[ok] сделки: {csv_path}")
    return overall


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Backtest SMS + Breakout")
    parser.add_argument(
        "--tf",
        choices=sorted(TF_CONFIG.keys()),
        default=DEFAULT_TF,
        help="таймфрейм поиска сигналов (default: 1h)",
    )
    parser.add_argument("--top", type=int, default=TOP_N, help="сколько монет")
    parser.add_argument("--deposit", type=float, default=INITIAL_DEPOSIT)
    args = parser.parse_args()

    print(f"=== Backtest SMS + Breakout | TF={args.tf} ===")
    result = run_backtest(timeframe=args.tf, top_n=args.top, initial=args.deposit)
    save_results(result)
