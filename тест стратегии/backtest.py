"""
Бэктест SMS + Breakout на CSV из data/ (1h).

Запуск из корня проекта или из этой папки:
  python "тест стратегии/backtest.py"
  python backtest.py
"""

from __future__ import annotations

import sys
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

# корень проекта → импорт bingx_scanner
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import bingx_scanner as bs  # noqa: E402

DATA_DIR = ROOT / "data"
OUT_DIR = Path(__file__).resolve().parent
RESULTS_TXT = OUT_DIR / "backtest_results.txt"
RESULTS_CSV = OUT_DIR / "backtest_trades.csv"

INITIAL_DEPOSIT = 100.0
RISK_PCT = 0.02
MAX_HOLD_BARS = 24  # 24 × 1h
MIN_BARS = 50
TOP_N = 50
PIVOT_LEFT = bs.DEFAULT_PIVOT_LEFT
PIVOT_RIGHT = bs.DEFAULT_PIVOT_RIGHT

# Популярные базы; остаток доберём по среднему объёму 1h
SEED_TICKERS = [
    "BTC",
    "ETH",
    "SOL",
    "BNB",
    "XRP",
    "DOGE",
    "ADA",
    "AVAX",
    "LINK",
    "DOT",
    "MATIC",
    "POL",
    "LTC",
    "UNI",
    "ATOM",
    "NEAR",
    "APT",
    "ARB",
    "OP",
    "SUI",
    "PEPE",
    "WIF",
    "FIL",
    "AAVE",
    "RENDER",
    "INJ",
    "TIA",
    "SEI",
    "TRX",
    "TON",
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
    result: str  # win / loss / timeout
    deposit_after: float


@dataclass
class BacktestStats:
    trades: list[Trade] = field(default_factory=list)
    initial_deposit: float = INITIAL_DEPOSIT
    final_deposit: float = INITIAL_DEPOSIT
    max_drawdown_pct: float = 0.0
    top_n: int = TOP_N


def load_1h_csv(path: Path) -> pd.DataFrame | None:
    try:
        df = pd.read_csv(path)
        need = {"timestamp", "open", "high", "low", "close", "volume"}
        if not need.issubset(df.columns):
            return None
        df = df.copy()
        df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True, errors="coerce")
        df = df.dropna(subset=["timestamp"]).sort_values("timestamp").reset_index(drop=True)
        if len(df) < MIN_BARS + MAX_HOLD_BARS:
            return None
        return df
    except Exception as exc:
        print(f"[skip] {path.name}: {exc}")
        return None


def symbol_from_1h_path(path: Path) -> str:
    # BTC_USDT_USDT_1h.csv → BTC/USDT:USDT
    name = path.name.replace("_1h.csv", "")
    parts = name.split("_")
    if len(parts) >= 3:
        base = parts[0]
        quote = parts[1]
        return f"{base}/{quote}:{parts[2]}"
    return name


def base_from_symbol(symbol: str) -> str:
    return symbol.split("/")[0] if "/" in symbol else symbol


def list_1h_files() -> list[Path]:
    if not DATA_DIR.is_dir():
        return []
    return sorted(DATA_DIR.glob("*_1h.csv"))


def select_top_symbols(n: int = TOP_N) -> list[tuple[str, Path]]:
    """Сначала SEED_TICKERS (если есть CSV), затем по среднему volume."""
    files = list_1h_files()
    by_base: dict[str, Path] = {}
    for p in files:
        sym = symbol_from_1h_path(p)
        by_base[base_from_symbol(sym).upper()] = p

    chosen: list[tuple[str, Path]] = []
    seen: set[str] = set()
    for tick in SEED_TICKERS:
        path = by_base.get(tick.upper())
        if path is None:
            continue
        sym = symbol_from_1h_path(path)
        chosen.append((sym, path))
        seen.add(tick.upper())
        if len(chosen) >= n:
            return chosen

    scored: list[tuple[float, str, Path]] = []
    for p in files:
        sym = symbol_from_1h_path(p)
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
    """Размер позиции: убыток на стопе ≈ risk_pct * deposit."""
    dist = abs(float(entry) - float(stop))
    if dist <= 0 or deposit <= 0:
        return 0.0
    risk_cash = deposit * risk_pct
    return risk_cash / dist


def simulate_exit(
    df: pd.DataFrame,
    entry_idx: int,
    direction: str,
    entry: float,
    stop: float,
    tp: float,
    max_hold: int = MAX_HOLD_BARS,
) -> tuple[float, object, str, int]:
    """
    Идём вперёд по свечам после входа.
    Возврат: (exit_price, exit_time, result, exit_idx).
    В одной свече и SL и TP → консервативно считаем убыток (SL первым).
    """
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
            if hit_sl and hit_tp:
                return stop, row["timestamp"], "loss", i
            if hit_sl:
                return stop, row["timestamp"], "loss", i
            if hit_tp:
                return tp, row["timestamp"], "win", i
        else:
            hit_sl = hi >= stop
            hit_tp = lo <= tp
            if hit_sl and hit_tp:
                return stop, row["timestamp"], "loss", i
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


def _signal_bar_index(df: pd.DataFrame, ts) -> int | None:
    ts = pd.Timestamp(ts)
    if ts.tzinfo is None:
        ts = ts.tz_localize("UTC")
    else:
        ts = ts.tz_convert("UTC")
    # точное совпадение timestamp
    matches = df.index[df["timestamp"] == ts].tolist()
    if matches:
        return int(matches[0])
    # ближайший
    diffs = (df["timestamp"] - ts).abs()
    i = int(diffs.idxmin())
    if diffs.iloc[i] > pd.Timedelta(hours=2):
        return None
    return i


def collect_signals(
    df: pd.DataFrame,
    symbol: str,
    left: int = PIVOT_LEFT,
    right: int = PIVOT_RIGHT,
) -> list[dict]:
    """
    SMS: все исторические (only_last=False).
    Breakout: на каждой свече окно [:i+1] + only_last=True (как живой бот).
    """
    out: list[dict] = []
    sms = bs.find_sms_signals(
        df, symbol=symbol, left=left, right=right, only_last=False
    )
    out.extend(sms)

    start = max(MIN_BARS, left + right + 20)
    seen: set[tuple] = set()
    for i in range(start, len(df)):
        window = df.iloc[: i + 1].reset_index(drop=True)
        brk = bs.find_breaker_signals(
            window, symbol=symbol, left=left, right=right, only_last=True
        )
        for sig in brk:
            key = (sig["signal_type"], sig["direction"], str(sig["timestamp"]))
            if key in seen:
                continue
            seen.add(key)
            out.append(sig)

    out.sort(key=lambda s: pd.Timestamp(s["timestamp"]))
    return out


def run_symbol_backtest(
    df: pd.DataFrame,
    symbol: str,
    deposit: float,
    left: int = PIVOT_LEFT,
    right: int = PIVOT_RIGHT,
) -> tuple[list[Trade], float]:
    """Сигналы по монете; сделки последовательно (1 позиция за раз на монету)."""
    signals = collect_signals(df, symbol, left=left, right=right)
    trades: list[Trade] = []
    busy_until = -1
    equity = deposit

    for sig in signals:
        idx = _signal_bar_index(df, sig["timestamp"])
        if idx is None or idx < MIN_BARS:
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

        exit_price, exit_time, result, exit_idx = simulate_exit(
            df, idx, direction, entry, stop, tp, MAX_HOLD_BARS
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
            dd = (peak - x) / peak * 100.0
            max_dd = max(max_dd, dd)
    return max_dd


def summarize(trades: list[Trade], initial: float, final: float) -> dict:
    wins = [t for t in trades if t.pnl > 0]
    losses = [t for t in trades if t.pnl < 0]
    flat = [t for t in trades if t.pnl == 0]
    gross_profit = sum(t.pnl for t in wins)
    gross_loss = abs(sum(t.pnl for t in losses))
    pf = (gross_profit / gross_loss) if gross_loss > 0 else float("inf") if gross_profit > 0 else 0.0
    winrate = (len(wins) / len(trades) * 100.0) if trades else 0.0
    curve = [initial] + [t.deposit_after for t in trades]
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
    }


def summarize_by_type(trades: list[Trade], signal_type: str, initial: float) -> dict:
    subset = [t for t in trades if t.signal_type == signal_type]
    if not subset:
        return summarize([], initial, initial)
    # виртуальный финал только по pnl подмножества (отдельный счётчик)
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
            )
        )
    return summarize(virtual, initial, eq)


def format_report(
    stats: dict,
    by_sms: dict,
    by_brk: dict,
    trades: list[Trade],
    top_n: int = TOP_N,
) -> str:
    lines = [
        "=" * 60,
        "BACKTEST SMS + Breakout",
        f"Pivot L/R = {PIVOT_LEFT}/{PIVOT_RIGHT} | risk = {RISK_PCT*100:.0f}% | "
        f"max hold = {MAX_HOLD_BARS}h | top = {top_n}",
        "=" * 60,
        "",
        "--- Общая статистика ---",
        f"Сделок:           {stats['total']}",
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
        f"{'time':<22} {'type':<9} {'dir':<8} {'symbol':<22} {'pnl':>10} {'res':<8}",
    ]
    for t in trades:
        ts = str(pd.Timestamp(t.entry_time))[:19]
        lines.append(
            f"{ts:<22} {t.signal_type:<9} {t.direction:<8} {t.symbol:<22} "
            f"{t.pnl:>10.4f} {t.result:<8}"
        )
    lines.append("")
    lines.append("=" * 60)
    return "\n".join(lines)


def run_backtest(
    top_n: int = TOP_N,
    initial: float = INITIAL_DEPOSIT,
) -> BacktestStats:
    pairs = select_top_symbols(top_n)
    if not pairs:
        print(f"[ошибка] нет CSV в {DATA_DIR}")
        return BacktestStats()

    print(f"[backtest] монет: {len(pairs)}, data={DATA_DIR}")
    all_trades: list[Trade] = []
    # Глобальный депозит: сделки всех монет в хронологическом порядке
    # Сначала собираем сделки с локальным депозитом-заглушкой, затем пересчёт qty?
    # Проще: один общий equity, монеты по очереди (как портфель без перекрытия между монетами
    # в рамках одной монеты; между монетами — последовательный прогон).
    equity = initial
    for i, (symbol, path) in enumerate(pairs, 1):
        df = load_1h_csv(path)
        if df is None:
            print(f"[{i}/{len(pairs)}] skip {symbol}")
            continue
        print(f"[{i}/{len(pairs)}] {symbol} bars={len(df)} equity=${equity:.2f}")
        trades, equity = run_symbol_backtest(df, symbol, equity)
        all_trades.extend(trades)
        print(f"         +{len(trades)} сделок → equity=${equity:.2f}")

    # порядок исполнения = по монетам (депозит нарастает); лог можно сортировать отдельно
    return BacktestStats(
        trades=all_trades,
        initial_deposit=initial,
        final_deposit=equity if pairs else initial,
        max_drawdown_pct=0.0,
        top_n=top_n,
    )


def save_results(stats_obj: BacktestStats) -> None:
    trades = stats_obj.trades
    overall = summarize(trades, stats_obj.initial_deposit, stats_obj.final_deposit)
    by_sms = summarize_by_type(trades, "SMS", stats_obj.initial_deposit)
    by_brk = summarize_by_type(trades, "Breakout", stats_obj.initial_deposit)
    log_trades = sorted(trades, key=lambda t: pd.Timestamp(t.entry_time))
    report = format_report(
        overall, by_sms, by_brk, log_trades, top_n=stats_obj.top_n
    )
    RESULTS_TXT.write_text(report, encoding="utf-8")
    print(report)
    print(f"[ok] отчёт: {RESULTS_TXT}")

    if trades:
        rows = [
            {
                "symbol": t.symbol,
                "signal_type": t.signal_type,
                "direction": t.direction,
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
        pd.DataFrame(rows).to_csv(RESULTS_CSV, index=False)
        print(f"[ok] сделки: {RESULTS_CSV}")


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Backtest SMS + Breakout")
    parser.add_argument("--top", type=int, default=TOP_N, help="сколько монет (default 50)")
    parser.add_argument(
        "--deposit", type=float, default=INITIAL_DEPOSIT, help="стартовый депозит"
    )
    args = parser.parse_args()
    print("=== Backtest SMS + Breakout ===")
    result = run_backtest(top_n=args.top, initial=args.deposit)
    save_results(result)
