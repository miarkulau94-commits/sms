"""
Бэктест SMS + Breakout на CSV из data/.

Запуск:
  python "тест стратегии/backtest.py"
  python "тест стратегии/backtest.py" --tf 4h --top 50
  python "тест стратегии/backtest.py" --tf 1d
  python "тест стратегии/backtest.py" --universe cmc200 --tag 200 --file-suffix fixed --tf 1d --top 200

Сигнал — на выбранном ТФ.
Снайпер (как бот):
  1h → тренд 4h и 1d
  4h → тренд 1d
  1d → без старшего фильтра
Сделки: по умолчанию все сигналы; фильтры --sms-only / --sniper-only.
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
_STRATEGY_DIR = Path(__file__).resolve().parent
if str(_STRATEGY_DIR) not in sys.path:
    sys.path.insert(0, str(_STRATEGY_DIR))

import bingx_scanner as bs  # noqa: E402
from cmc_universe import cmc_bases_for_bingx, resolve_bingx_base  # noqa: E402

DATA_DIR = ROOT / "data"
OUT_DIR = Path(__file__).resolve().parent

INITIAL_DEPOSIT = 0.0  # кумулятивный PnL стартует с нуля (фикс. размер позиции)
POSITION_SIZE_USD = 200.0
FEE_RATE_ROUNDTRIP = 0.0005  # 0.05% туда-обратно от размера позиции
SLIPPAGE_PCT = 0.001  # 0.1% сдвиг входа против позиции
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
    tag: str | None = None
    universe: str = "seed"
    file_suffix: str | None = None
    position_size: float = POSITION_SIZE_USD
    entry_delay_bars: int = 0
    limit_entry: bool = False
    compound: bool = False
    position_pct: float = 1.0
    pivot_left: int = PIVOT_LEFT
    pivot_right: int = PIVOT_RIGHT
    sms_only: bool = False
    sniper_only: bool = False


def results_paths(
    tf: str, tag: str | None = None, file_suffix: str | None = None
) -> tuple[Path, Path]:
    extra = f"_{file_suffix}" if file_suffix else ""
    if tag:
        return (
            OUT_DIR / f"backtest_results_{tag}_{tf}{extra}.txt",
            OUT_DIR / f"backtest_trades_{tag}_{tf}{extra}.csv",
        )
    if tf == "1h" and not file_suffix:
        # совместимость со старым именем + явный alias
        return OUT_DIR / "backtest_results.txt", OUT_DIR / "backtest_trades.csv"
    return (
        OUT_DIR / f"backtest_results_{tf}{extra}.txt",
        OUT_DIR / f"backtest_trades_{tf}{extra}.csv",
    )


def csv_path_for(symbol: str, tf: str) -> Path:
    # _symbol_to_filename уже возвращает имя с .csv
    return DATA_DIR / bs._symbol_to_filename(symbol, tf)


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


def _index_tf_files(tf: str) -> dict[str, Path]:
    by_base: dict[str, Path] = {}
    for p in list_tf_files(tf):
        sym = symbol_from_tf_path(p, tf)
        by_base[base_from_symbol(sym).upper()] = p
    return by_base


def _pad_by_volume(
    by_base: dict[str, Path],
    chosen: list[tuple[str, Path]],
    seen: set[str],
    n: int,
    tf: str,
) -> list[tuple[str, Path]]:
    if len(chosen) >= n:
        return chosen
    scored: list[tuple[float, str, Path]] = []
    for base, path in by_base.items():
        if base in seen:
            continue
        try:
            vol = float(pd.read_csv(path, usecols=["volume"])["volume"].mean())
        except Exception:
            continue
        sym = symbol_from_tf_path(path, tf)
        scored.append((vol, sym, path))
    scored.sort(key=lambda x: x[0], reverse=True)
    for _vol, sym, path in scored:
        chosen.append((sym, path))
        if len(chosen) >= n:
            break
    return chosen


def select_top_symbols(tf: str, n: int = TOP_N) -> list[tuple[str, Path]]:
    by_base = _index_tf_files(tf)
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
    return _pad_by_volume(by_base, chosen, seen, n, tf)


def select_cmc_symbols(tf: str, n: int = 200) -> list[tuple[str, Path]]:
    """Топ CMC → пары BingX; недостающее до n добиваем по среднему volume CSV."""
    by_base = _index_tf_files(tf)
    available = set(by_base.keys())
    chosen: list[tuple[str, Path]] = []
    seen: set[str] = set()
    cmc_hit = 0
    for tick in cmc_bases_for_bingx():
        base = resolve_bingx_base(tick, available)
        if base is None or base in seen:
            continue
        path = by_base[base]
        sym = symbol_from_tf_path(path, tf)
        chosen.append((sym, path))
        seen.add(base)
        cmc_hit += 1
        if len(chosen) >= n:
            break
    before_pad = len(chosen)
    chosen = _pad_by_volume(by_base, chosen, seen, n, tf)
    print(
        f"[universe cmc200] CMC↔BingX={cmc_hit}, "
        f"после pad={len(chosen)} (pad +{len(chosen) - before_pad}), target={n}"
    )
    return chosen


def select_symbols(tf: str, n: int, universe: str = "seed") -> list[tuple[str, Path]]:
    if universe == "cmc200":
        return select_cmc_symbols(tf, n)
    return select_top_symbols(tf, n)


def apply_entry_slippage(direction: str, entry: float, slippage_pct: float = SLIPPAGE_PCT) -> float:
    """Сдвиг цены входа против позиции (long дороже, short дешевле)."""
    e = float(entry)
    if e <= 0:
        return 0.0
    if direction == "bullish":
        return e * (1.0 + slippage_pct)
    return e * (1.0 - slippage_pct)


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


def pnl_for_trade(
    direction: str,
    entry: float,
    exit_price: float,
    position_size: float = POSITION_SIZE_USD,
    fee_rate: float = FEE_RATE_ROUNDTRIP,
) -> float:
    """PnL при фикс. нотионале: % движения цены × size − round-trip fee."""
    e = float(entry)
    x = float(exit_price)
    size = float(position_size)
    if e <= 0 or size <= 0:
        return 0.0
    if direction == "bullish":
        gross = (x - e) / e * size
    else:
        gross = (e - x) / e * size
    fee = size * fee_rate
    return gross - fee


def position_qty(entry: float, position_size: float = POSITION_SIZE_USD) -> float:
    """Кол-во монет при фикс. нотионале (для CSV)."""
    e = float(entry)
    if e <= 0 or position_size <= 0:
        return 0.0
    return position_size / e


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
    sms_only: bool = False,
) -> list[dict]:
    out: list[dict] = []
    out.extend(
        bs.find_sms_signals(df, symbol=symbol, left=left, right=right, only_last=False)
    )
    if not sms_only:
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


def path_invalidated_before_entry(
    df: pd.DataFrame,
    signal_idx: int,
    entry_idx: int,
    direction: str,
    stop: float,
    tp: float,
) -> str | None:
    """
    Пока алерт ещё не пришёл (свечи после SMS до entry_idx исключительно),
    если уже задели SL/TP — входить поздно, сделку пропускаем.
    Свеча entry_idx = момент получения сигнала, её не считаем «до входа».
    """
    if entry_idx <= signal_idx + 1:
        return None
    for i in range(signal_idx + 1, entry_idx):
        hi = float(df.iloc[i]["high"])
        lo = float(df.iloc[i]["low"])
        if direction == "bullish":
            if lo <= stop:
                return "stop_before_entry"
            if hi >= tp:
                return "tp_before_entry"
        else:
            if hi >= stop:
                return "stop_before_entry"
            if lo <= tp:
                return "tp_before_entry"
    return None


def find_limit_fill(
    df: pd.DataFrame,
    alert_idx: int,
    direction: str,
    limit_price: float,
    stop: float,
    tp: float,
    max_wait: int,
) -> int | None:
    """
    После алерта — только лимитный вход по цене сигнала бота.

    Long: fill если low <= limit (и стоп ещё не убил сценарий до касания).
    Short: fill если high >= limit.
    Если за max_wait лимит не взяли / цена ушла в TP без fill — None.
    """
    n = len(df)
    end = min(n, alert_idx + max(1, max_wait))
    for i in range(alert_idx, end):
        hi = float(df.iloc[i]["high"])
        lo = float(df.iloc[i]["low"])
        if direction == "bullish":
            # стоп ниже лимита: касание стопа на баре без fill возможно при гэпе
            touched_limit = lo <= limit_price
            hit_stop = lo <= stop
            hit_tp = hi >= tp
            if hit_stop and not touched_limit:
                return None
            if hit_tp and not touched_limit:
                return None
            if touched_limit:
                return i
        else:
            touched_limit = hi >= limit_price
            hit_stop = hi >= stop
            hit_tp = lo <= tp
            if hit_stop and not touched_limit:
                return None
            if hit_tp and not touched_limit:
                return None
            if touched_limit:
                return i
    return None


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
    position_size: float = POSITION_SIZE_USD,
    entry_delay_bars: int = 0,
    limit_entry: bool = False,
    compound: bool = False,
    position_pct: float = 1.0,
    sms_only: bool = False,
    sniper_only: bool = False,
) -> tuple[list[Trade], float]:
    """
    entry_delay_bars: алерт через N свечей после SMS/Breakout.
    limit_entry: после алерта вход ТОЛЬКО лимитом по Entry бота (без маркета).
    compound: сложный % — размер = equity * position_pct (1.0 = 100% депозита).
    sms_only / sniper_only: фильтры сделок (как режим бота «только снайпер SMS»).
    """
    signals = collect_signals(
        df_signal,
        symbol,
        left=left,
        right=right,
        min_bars=min_bars,
        sms_only=sms_only,
    )
    trades: list[Trade] = []
    busy_until = -1
    equity = deposit  # fixed: кумулятивный PnL; compound: депозит
    dfs_all = dict(dfs_htf)
    dfs_all[signal_tf] = df_signal
    delay = max(0, int(entry_delay_bars))
    pct = max(0.0, float(position_pct))

    for sig in signals:
        if compound and equity <= 0:
            break
        idx = _signal_bar_index(df_signal, sig["timestamp"], tol)
        if idx is None or idx < min_bars:
            continue

        # j = свеча SMS; алерт на j+delay
        alert_idx = idx + delay
        if alert_idx >= len(df_signal):
            continue
        if alert_idx <= busy_until:
            continue

        # уровни строго как в Telegram-сигнале
        raw_entry = float(sig["entry"])
        stop = float(sig["stop"])
        tp = float(sig["tp"])
        direction = str(sig["direction"])
        if sms_only and str(sig.get("signal_type", "SMS")) != "SMS":
            continue
        is_sniper = enrich_sniper(sig, signal_tf, dfs_all, left, right, min_bars)
        if sniper_only and not is_sniper:
            continue

        if delay > 0:
            why = path_invalidated_before_entry(
                df_signal, idx, alert_idx, direction, stop, tp
            )
            if why:
                continue

        if limit_entry:
            # условие: вход только лимитом и только после алерта
            fill_idx = find_limit_fill(
                df_signal,
                alert_idx=alert_idx,
                direction=direction,
                limit_price=raw_entry,
                stop=stop,
                tp=tp,
                max_wait=max_hold,
            )
            if fill_idx is None:
                continue
            entry_idx = fill_idx
            entry = raw_entry  # лимит без рыночного slip
        else:
            entry_idx = alert_idx
            entry = apply_entry_slippage(direction, raw_entry)

        size = (equity * pct) if compound else position_size
        if size <= 0:
            continue
        qty = position_qty(entry, size)
        if qty <= 0:
            continue

        exit_price, exit_time, result, exit_idx = simulate_exit(
            df_signal, entry_idx, direction, entry, stop, tp, max_hold
        )
        pnl = pnl_for_trade(direction, entry, exit_price, size)
        equity += pnl
        busy_until = exit_idx
        entry_time = df_signal.iloc[entry_idx]["timestamp"]
        trades.append(
            Trade(
                symbol=symbol,
                signal_type=str(sig.get("signal_type", "SMS")),
                direction=direction,
                entry_time=entry_time,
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


def max_drawdown_usd(equity_curve: list[float]) -> float:
    """Макс. просадка кумулятивного PnL в долларах (peak → trough)."""
    if not equity_curve:
        return 0.0
    peak = equity_curve[0]
    max_dd = 0.0
    for x in equity_curve:
        peak = max(peak, x)
        max_dd = max(max_dd, peak - x)
    return max_dd


def max_drawdown_pct(equity_curve: list[float]) -> float:
    """Оставлено для совместимости тестов: DD в % от пика (если peak>0)."""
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
    net_pnl = final - initial
    avg_pnl = (net_pnl / len(trades)) if trades else 0.0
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
        "net_pnl": net_pnl,
        "avg_pnl": avg_pnl,
        "gross_profit": gross_profit,
        "gross_loss": gross_loss,
        "profit_factor": pf,
        "max_drawdown_usd": max_drawdown_usd(curve),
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
    position_size: float = POSITION_SIZE_USD,
    entry_delay_bars: int = 0,
    limit_entry: bool = False,
    compound: bool = False,
    position_pct: float = 1.0,
    pivot_left: int = PIVOT_LEFT,
    pivot_right: int = PIVOT_RIGHT,
    sms_only: bool = False,
    sniper_only: bool = False,
) -> str:
    higher = ", ".join(TF_CONFIG[timeframe]["higher"]) or "—"
    fee_pct = FEE_RATE_ROUNDTRIP * 100.0
    slip_pct = SLIPPAGE_PCT * 100.0
    delay_note = (
        f"alert delay = {entry_delay_bars} bars (Entry/SL/TP как в боте)"
        if entry_delay_bars > 0
        else "alert delay = 0 (вход сразу на свече сигнала)"
    )
    entry_mode = (
        "вход: ЛИМИТ по Entry бота только ПОСЛЕ алерта"
        if limit_entry
        else "вход: по цене сигнала (+slip) после алерта"
    )
    filter_bits = []
    if sms_only:
        filter_bits.append("SMS only")
    if sniper_only:
        filter_bits.append("sniper only")
    filter_note = (
        "фильтр: " + " + ".join(filter_bits)
        if filter_bits
        else "фильтр: все сигналы (SMS+Breakout, обычные+снайпер)"
    )
    if compound:
        mode_title = "COMPOUND"
        size_line = (
            f"Pivot L/R = {pivot_left}/{pivot_right} | "
            f"compound {position_pct*100:.0f}% equity | "
            f"fee RT = {fee_pct:.2f}% | slip = {slip_pct:.2f}% | "
            f"max hold = {max_hold} bars | top = {top_n}"
        )
        finance = [
            "--- Финансы (сложный %, 100% депозита в сделку) ---",
            f"Старт депозит:    ${stats['initial']:.2f}",
            f"Финиш депозит:    ${stats['final']:.2f}",
            f"Общая прибыль:    ${stats['net_pnl']:.2f}",
            f"Средняя сделка:   ${stats['avg_pnl']:.2f}",
            f"Profit Factor:    {stats['profit_factor']:.3f}",
            f"Max Drawdown:     ${stats['max_drawdown_usd']:.2f}",
        ]
    else:
        mode_title = "FIXED SIZE"
        size_line = (
            f"Pivot L/R = {pivot_left}/{pivot_right} | position = ${position_size:.0f} | "
            f"fee RT = {fee_pct:.2f}% | slip = {slip_pct:.2f}% | "
            f"max hold = {max_hold} bars | top = {top_n}"
        )
        finance = [
            "--- Финансы (фикс. размер) ---",
            f"Размер позиции:   ${position_size:.2f}",
            f"Общая прибыль:    ${stats['net_pnl']:.2f}",
            f"Средняя сделка:   ${stats['avg_pnl']:.2f}",
            f"Profit Factor:    {stats['profit_factor']:.3f}",
            f"Max Drawdown:     ${stats['max_drawdown_usd']:.2f}",
        ]
    lines = [
        "=" * 60,
        f"BACKTEST SMS + Breakout | TF={timeframe} | {mode_title}",
        size_line,
        f"Сигнал: {timeframe} | старшие тренды (снайпер): {higher}",
        f"{filter_note}",
        f"{delay_note}",
        f"{entry_mode}",
        "=" * 60,
        "",
        "--- Общая статистика ---",
        f"Сделок:           {stats['total']} (снайпер: {stats['snipers']})",
        f"Прибыльных:       {stats['wins']}",
        f"Убыточных:        {stats['losses']}",
        f"В ноль:           {stats['flat']}",
        f"Winrate:          {stats['winrate']:.2f}%",
        "",
        *finance,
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


def print_short_summary(
    stats: dict, timeframe: str, *, compound: bool = False
) -> None:
    print()
    mode = "compound 100%" if compound else f"fixed ${POSITION_SIZE_USD:.0f}"
    print(f"=== Сводка TF={timeframe} ({mode}) ===")
    print(f"Сделок:         {stats['total']} (снайпер {stats['snipers']})")
    print(f"Winrate:        {stats['winrate']:.2f}%")
    print(f"Profit Factor:  {stats['profit_factor']:.3f}")
    print(f"Max Drawdown:   ${stats['max_drawdown_usd']:.2f}")
    print(f"Общая прибыль:  ${stats['net_pnl']:.2f}")
    if compound:
        print(f"Старт → финиш:  ${stats['initial']:.2f} → ${stats['final']:.2f}")
    print(f"Средняя сделка: ${stats['avg_pnl']:.2f}")


def run_backtest(
    timeframe: str = DEFAULT_TF,
    top_n: int = TOP_N,
    initial: float = INITIAL_DEPOSIT,
    universe: str = "seed",
    tag: str | None = None,
    progress_every: int = 20,
    file_suffix: str | None = None,
    position_size: float = POSITION_SIZE_USD,
    entry_delay_bars: int = 0,
    limit_entry: bool = False,
    compound: bool = False,
    position_pct: float = 1.0,
    pivot_left: int | None = None,
    pivot_right: int | None = None,
    sms_only: bool = False,
    sniper_only: bool = False,
) -> BacktestStats:
    if timeframe not in TF_CONFIG:
        raise ValueError(f"tf must be one of {list(TF_CONFIG)}")
    cfg = TF_CONFIG[timeframe]
    max_hold = int(cfg["max_hold_bars"])
    min_bars = int(cfg["min_bars"])
    tol = cfg["tol"]
    higher = tuple(cfg["higher"])
    left = bs.normalize_pivot_left(PIVOT_LEFT if pivot_left is None else pivot_left)
    right = bs.normalize_pivot_right(PIVOT_RIGHT if pivot_right is None else pivot_right)

    pairs = select_symbols(timeframe, top_n, universe=universe)
    if not pairs:
        print(f"[ошибка] нет CSV *_{timeframe}.csv в {DATA_DIR}")
        return BacktestStats(
            timeframe=timeframe,
            max_hold_bars=max_hold,
            tag=tag,
            universe=universe,
            file_suffix=file_suffix,
            position_size=position_size,
            entry_delay_bars=entry_delay_bars,
            limit_entry=limit_entry,
            compound=compound,
            position_pct=position_pct,
            pivot_left=left,
            pivot_right=right,
            sms_only=sms_only,
            sniper_only=sniper_only,
        )

    print(
        f"[backtest] TF={timeframe} universe={universe} tag={tag or '—'} "
        f"suffix={file_suffix or '—'} pivot={left}/{right} "
        f"{'compound '+str(int(position_pct*100))+'% equity=$'+format(initial,'.0f') if compound else 'size=$'+format(position_size,'.0f')} "
        f"entry_delay={entry_delay_bars} limit_entry={limit_entry} "
        f"sms_only={sms_only} sniper_only={sniper_only} "
        f"монет={len(pairs)} max_hold={max_hold} higher={higher or '—'} data={DATA_DIR}"
    )
    all_trades: list[Trade] = []
    equity = initial
    done = 0

    for i, (symbol, path) in enumerate(pairs, 1):
        if compound and equity <= 0:
            print(f"[stop] депозит обнулён на {symbol}")
            break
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

        trades, equity = run_symbol_backtest(
            df_sig,
            symbol,
            equity,
            signal_tf=timeframe,
            dfs_htf=dfs_htf,
            max_hold=max_hold,
            min_bars=min_bars,
            tol=tol,
            left=left,
            right=right,
            position_size=position_size,
            entry_delay_bars=entry_delay_bars,
            limit_entry=limit_entry,
            compound=compound,
            position_pct=position_pct,
            sms_only=sms_only,
            sniper_only=sniper_only,
        )
        all_trades.extend(trades)
        done += 1
        label = "equity" if compound else "PnL"
        if progress_every > 0 and (done % progress_every == 0 or i == len(pairs)):
            print(
                f"[progress] {done}/{len(pairs)} монет | last={symbol} "
                f"+{len(trades)} | {label}=${equity:.2f} | trades_total={len(all_trades)}"
            )
        else:
            print(
                f"[{i}/{len(pairs)}] {symbol} bars={len(df_sig)} "
                f"+{len(trades)} → {label}=${equity:.2f}"
            )

    return BacktestStats(
        trades=all_trades,
        initial_deposit=initial,
        final_deposit=equity if pairs else initial,
        top_n=top_n,
        timeframe=timeframe,
        max_hold_bars=max_hold,
        tag=tag,
        universe=universe,
        file_suffix=file_suffix,
        position_size=position_size,
        entry_delay_bars=entry_delay_bars,
        limit_entry=limit_entry,
        compound=compound,
        position_pct=position_pct,
        pivot_left=left,
        pivot_right=right,
        sms_only=sms_only,
        sniper_only=sniper_only,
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
        position_size=stats_obj.position_size,
        entry_delay_bars=stats_obj.entry_delay_bars,
        limit_entry=stats_obj.limit_entry,
        compound=stats_obj.compound,
        position_pct=stats_obj.position_pct,
        pivot_left=stats_obj.pivot_left,
        pivot_right=stats_obj.pivot_right,
        sms_only=stats_obj.sms_only,
        sniper_only=stats_obj.sniper_only,
    )
    if (
        stats_obj.tag
        or stats_obj.universe != "seed"
        or stats_obj.entry_delay_bars
        or stats_obj.limit_entry
        or stats_obj.compound
        or stats_obj.sms_only
        or stats_obj.sniper_only
    ):
        header = (
            f"universe={stats_obj.universe} tag={stats_obj.tag or '—'} "
            f"suffix={stats_obj.file_suffix or '—'} top_n={stats_obj.top_n} "
            f"compound={stats_obj.compound} position_pct={stats_obj.position_pct} "
            f"deposit=${stats_obj.initial_deposit:.0f} "
            f"pivot={stats_obj.pivot_left}/{stats_obj.pivot_right} "
            f"entry_delay={stats_obj.entry_delay_bars} "
            f"limit_entry={stats_obj.limit_entry} "
            f"sms_only={stats_obj.sms_only} sniper_only={stats_obj.sniper_only}\n"
        )
        report = header + report
    txt_path, csv_path = results_paths(
        stats_obj.timeframe, tag=stats_obj.tag, file_suffix=stats_obj.file_suffix
    )
    txt_path.write_text(report, encoding="utf-8")
    print(report)
    print_short_summary(overall, stats_obj.timeframe, compound=stats_obj.compound)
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
                "cum_pnl": t.deposit_after,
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
    parser.add_argument(
        "--position-size",
        type=float,
        default=POSITION_SIZE_USD,
        help="фикс. размер позиции в USD (default: 200); игнор при --compound",
    )
    parser.add_argument(
        "--deposit",
        type=float,
        default=None,
        help="стартовый депозит (для --compound, default 100)",
    )
    parser.add_argument(
        "--compound",
        action="store_true",
        help="сложный %: размер сделки = %% текущего депозита",
    )
    parser.add_argument(
        "--position-pct",
        type=float,
        default=1.0,
        help="доля депозита в сделку при --compound (1.0 = 100%)",
    )
    parser.add_argument(
        "--universe",
        choices=("seed", "cmc200"),
        default="seed",
        help="seed = SEED+volume; cmc200 = топ CMC → BingX (+pad volume)",
    )
    parser.add_argument(
        "--tag",
        default=None,
        help="тег в имени: backtest_results_{tag}_{tf}[_suffix].txt",
    )
    parser.add_argument(
        "--file-suffix",
        default=None,
        help="хвост имени файла, напр. fixed → ..._{tf}_fixed.txt",
    )
    parser.add_argument(
        "--progress-every",
        type=int,
        default=20,
        help="лог прогресса каждые N успешно обработанных монет",
    )
    parser.add_argument(
        "--entry-delay",
        type=int,
        default=0,
        help="алерт через N свечей после SMS; Entry/SL/TP всё равно из бота",
    )
    parser.add_argument(
        "--limit-entry",
        action="store_true",
        help="после алерта вход только лимитом по Entry бота (без маркета)",
    )
    parser.add_argument("--pivot-left", type=int, default=None, help="Pivot Left (default 6)")
    parser.add_argument("--pivot-right", type=int, default=None, help="Pivot Right (default 1)")
    parser.add_argument(
        "--sms-only",
        action="store_true",
        help="только SMS (без Breakout)",
    )
    parser.add_argument(
        "--sniper-only",
        action="store_true",
        help="только снайперские сигналы",
    )
    args = parser.parse_args()

    if args.compound:
        initial = float(args.deposit) if args.deposit is not None else 100.0
    else:
        initial = float(args.deposit) if args.deposit is not None else 0.0
    print(
        f"=== Backtest SMS + Breakout | TF={args.tf} universe={args.universe} "
        f"{'compound '+str(int(args.position_pct*100))+'% $'+format(initial,'.0f') if args.compound else 'size=$'+format(args.position_size,'.0f')} "
        f"pivot_right={args.pivot_right} entry_delay={args.entry_delay} "
        f"limit_entry={args.limit_entry} sms_only={args.sms_only} "
        f"sniper_only={args.sniper_only} ==="
    )
    result = run_backtest(
        timeframe=args.tf,
        top_n=args.top,
        initial=initial,
        universe=args.universe,
        tag=args.tag,
        progress_every=args.progress_every,
        file_suffix=args.file_suffix,
        position_size=args.position_size,
        entry_delay_bars=args.entry_delay,
        limit_entry=args.limit_entry,
        compound=args.compound,
        position_pct=args.position_pct,
        pivot_left=args.pivot_left,
        pivot_right=args.pivot_right,
        sms_only=args.sms_only,
        sniper_only=args.sniper_only,
    )
    save_results(result)
