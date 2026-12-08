"""Юнит-тесты бэктеста (тест стратегии/backtest.py)."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pandas as pd
import pytest

from tests.conftest import make_ohlcv

ROOT = Path(__file__).resolve().parents[1]
BT_PATH = ROOT / "тест стратегии" / "backtest.py"


def _load_bt():
    import sys

    spec = importlib.util.spec_from_file_location("strategy_backtest", BT_PATH)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules["strategy_backtest"] = mod  # нужно для @dataclass
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def bt():
    return _load_bt()


def test_position_qty_fixed_size(bt):
    # $200 / $50 = 4 монеты
    qty = bt.position_qty(entry=50.0, position_size=200.0)
    assert abs(qty - 4.0) < 1e-9


def test_position_qty_zero_entry(bt):
    assert bt.position_qty(0.0, 200.0) == 0.0


def test_apply_entry_slippage(bt):
    assert abs(bt.apply_entry_slippage("bullish", 100.0, 0.001) - 100.1) < 1e-9
    assert abs(bt.apply_entry_slippage("bearish", 100.0, 0.001) - 99.9) < 1e-9


def test_pnl_long_short_fixed(bt):
    # long +10% на $200, fee 0.05% RT → 20 - 0.1 = 19.9
    long_pnl = bt.pnl_for_trade("bullish", 100.0, 110.0, 200.0, fee_rate=0.0005)
    assert abs(long_pnl - 19.9) < 1e-9
    short_pnl = bt.pnl_for_trade("bearish", 100.0, 90.0, 200.0, fee_rate=0.0005)
    assert abs(short_pnl - 19.9) < 1e-9
    short_loss = bt.pnl_for_trade("bearish", 100.0, 110.0, 200.0, fee_rate=0.0005)
    assert abs(short_loss - (-20.1)) < 1e-9


def test_simulate_exit_hit_tp_long(bt):
    df = make_ohlcv(n=40, start_price=100.0, seed=1)
    # форсируем путь: entry at 0, then raise highs
    df = df.copy()
    df.loc[5, ["open", "high", "low", "close"]] = [100, 105, 99, 104]
    exit_p, _ts, result, idx = bt.simulate_exit(
        df, entry_idx=4, direction="bullish", entry=100.0, stop=95.0, tp=103.0, max_hold=24
    )
    assert result == "win"
    assert exit_p == 103.0
    assert idx == 5


def test_simulate_exit_hit_sl_short(bt):
    df = make_ohlcv(n=40, seed=2)
    df = df.copy()
    df.loc[6, ["open", "high", "low", "close"]] = [100, 108, 99, 107]
    exit_p, _ts, result, idx = bt.simulate_exit(
        df, entry_idx=5, direction="bearish", entry=100.0, stop=105.0, tp=90.0, max_hold=24
    )
    assert result == "loss"
    assert exit_p == 105.0


def test_simulate_exit_timeout(bt):
    df = make_ohlcv(n=30, seed=3)
    # узкий диапазон — не заденем далёкие уровни
    df[["high", "low", "close", "open"]] = 100.0, 99.0, 99.5, 99.2
    exit_p, _ts, result, idx = bt.simulate_exit(
        df, entry_idx=5, direction="bullish", entry=99.5, stop=50.0, tp=200.0, max_hold=3
    )
    assert result == "timeout"
    assert idx == 8


def test_max_drawdown_pct(bt):
    assert abs(bt.max_drawdown_pct([100, 120, 90, 100]) - 25.0) < 1e-9
    assert bt.max_drawdown_pct([]) == 0.0


def test_summarize_empty(bt):
    s = bt.summarize([], 100.0, 100.0)
    assert s["total"] == 0
    assert s["winrate"] == 0.0


def test_summarize_winrate_and_pf(bt):
    trades = [
        bt.Trade("A", "SMS", "bullish", 0, 0, 1, 0.9, 1.1, 1.1, 1, 10.0, "win", 10),
        bt.Trade("B", "SMS", "bullish", 0, 0, 1, 0.9, 1.1, 0.9, 1, -5.0, "loss", 5),
    ]
    s = bt.summarize(trades, 0.0, 5.0)
    assert s["wins"] == 1 and s["losses"] == 1
    assert abs(s["winrate"] - 50.0) < 1e-9
    assert abs(s["profit_factor"] - 2.0) < 1e-9
    assert abs(s["avg_pnl"] - 2.5) < 1e-9
    assert abs(s["max_drawdown_usd"] - 5.0) < 1e-9


def test_max_drawdown_usd(bt):
    assert abs(bt.max_drawdown_usd([0, 10, 4, 12]) - 6.0) < 1e-9
    assert bt.max_drawdown_usd([]) == 0.0


def test_symbol_from_tf_path(bt):
    assert bt.symbol_from_tf_path(Path("BTC_USDT_USDT_1h.csv"), "1h") == "BTC/USDT:USDT"
    assert bt.symbol_from_tf_path(Path("ETH_USDT_USDT_4h.csv"), "4h") == "ETH/USDT:USDT"
    assert bt.symbol_from_tf_path(Path("SOL_USDT_USDT_1d.csv"), "1d") == "SOL/USDT:USDT"


def test_csv_path_for_no_double_csv(bt):
    p = bt.csv_path_for("BTC/USDT:USDT", "1d")
    assert p.name == "BTC_USDT_USDT_1d.csv"
    assert not str(p).endswith(".csv.csv")


def test_path_invalidated_before_entry(bt):
    df = make_ohlcv(n=20, start_price=100.0, seed=1)
    df = df.copy()
    # bar 5: пробой стопа long
    df.loc[5, ["open", "high", "low", "close"]] = [100, 101, 90, 95]
    why = bt.path_invalidated_before_entry(
        df, signal_idx=3, entry_idx=6, direction="bullish", stop=94.0, tp=120.0
    )
    assert why == "stop_before_entry"
    ok = bt.path_invalidated_before_entry(
        df, signal_idx=3, entry_idx=4, direction="bullish", stop=50.0, tp=200.0
    )
    assert ok is None


def test_find_limit_fill_long(bt):
    df = make_ohlcv(n=20, start_price=100.0, seed=2)
    df = df.copy()
    # держим цену выше лимита 99 до бара 7
    for i in range(5, 8):
        df.loc[i, ["open", "high", "low", "close"]] = [101, 102, 100.5, 101]
    df.loc[7, ["open", "high", "low", "close"]] = [100, 100.5, 98.5, 99.2]
    fill = bt.find_limit_fill(
        df, alert_idx=5, direction="bullish", limit_price=99.0, stop=95.0, tp=110.0, max_wait=10
    )
    assert fill == 7
    # TP раньше лимита — пропускаем
    df2 = df.copy()
    df2.loc[6, ["open", "high", "low", "close"]] = [100, 111, 100, 110]
    miss = bt.find_limit_fill(
        df2, alert_idx=5, direction="bullish", limit_price=99.0, stop=95.0, tp=110.0, max_wait=10
    )
    assert miss is None


def test_tf_config_and_results_paths(bt):
    assert set(bt.TF_CONFIG) == {"1h", "4h", "1d"}
    assert bt.TF_CONFIG["4h"]["higher"] == ("1d",)
    assert bt.TF_CONFIG["1h"]["higher"] == ("4h", "1d")
    assert bt.TF_CONFIG["1d"]["higher"] == ()
    assert bt.TF_CONFIG["4h"]["max_hold_bars"] == 18
    assert bt.TF_CONFIG["1d"]["max_hold_bars"] == 10
    p4, c4 = bt.results_paths("4h")
    assert p4.name == "backtest_results_4h.txt"
    assert c4.name == "backtest_trades_4h.csv"
    p1, _ = bt.results_paths("1h")
    assert p1.name == "backtest_results.txt"
    p200, c200 = bt.results_paths("1d", tag="200", file_suffix="fixed")
    assert p200.name == "backtest_results_200_1d_fixed.txt"
    assert c200.name == "backtest_trades_200_1d_fixed.csv"
    assert bt.POSITION_SIZE_USD == 200.0


def test_cmc_resolve_and_select(bt):
    from cmc_universe import resolve_bingx_base

    avail = {"BTC", "ETH", "1000PEPE", "FLOKI"}
    assert resolve_bingx_base("BTC", avail) == "BTC"
    assert resolve_bingx_base("PEPE", avail) == "1000PEPE"
    assert resolve_bingx_base("FLOKI", avail) == "FLOKI"
    assert resolve_bingx_base("NOPE", avail) is None
    # select_cmc_symbols работает на реальных data/ если есть CSV
    pairs = bt.select_cmc_symbols("1h", n=5)
    assert 1 <= len(pairs) <= 5
    assert all("/" in s for s, _ in pairs)


def test_enrich_sniper_calls_bot_logic(bt, monkeypatch):
    import bingx_scanner as bs

    sig = {"timestamp": pd.Timestamp("2024-01-10", tz="UTC"), "direction": "bullish"}
    monkeypatch.setattr(bt, "trend_asof", lambda *a, **k: "bullish")
    called = []

    def fake_sniper(signal_tf, direction, t1h, t4h, t1d):
        called.append(signal_tf)
        return signal_tf == "4h" and t1d == "bullish"

    monkeypatch.setattr(bs, "is_sniper_signal", fake_sniper)
    assert bt.enrich_sniper(sig, "4h", {"1d": None}, 6, 1, 30) is True
    assert called == ["4h"]


def test_collect_signals_runs_on_synthetic(bt):
    df = make_ohlcv(n=120, seed=7)
    sigs = bt.collect_signals(df, "TEST/USDT:USDT", left=2, right=2, min_bars=40)
    assert isinstance(sigs, list)


def test_run_symbol_backtest_returns_equity(bt):
    df = make_ohlcv(n=120, seed=9)
    trades, equity = bt.run_symbol_backtest(
        df,
        "T/USDT:USDT",
        deposit=100.0,
        signal_tf="1h",
        dfs_htf={},
        max_hold=24,
        min_bars=40,
        tol=pd.Timedelta(hours=2),
        left=2,
        right=2,
    )
    assert isinstance(trades, list)
    assert equity > 0


def test_sniper_only_skips_non_sniper(bt, monkeypatch):
    df = make_ohlcv(n=120, seed=11)
    monkeypatch.setattr(bt, "enrich_sniper", lambda *a, **k: False)
    trades, _ = bt.run_symbol_backtest(
        df,
        "T/USDT:USDT",
        deposit=0.0,
        signal_tf="1h",
        dfs_htf={},
        max_hold=24,
        min_bars=40,
        tol=pd.Timedelta(hours=2),
        left=2,
        right=2,
        sms_only=True,
        sniper_only=True,
    )
    assert trades == []


def test_collect_signals_sms_only_skips_breakout(bt, monkeypatch):
    df = make_ohlcv(n=80, seed=3)

    def fake_sms(*_a, **_k):
        return [
            {
                "signal_type": "SMS",
                "direction": "bullish",
                "entry": 1.0,
                "stop": 0.9,
                "tp": 1.1,
                "timestamp": df["timestamp"].iloc[50],
                "symbol": "X/USDT:USDT",
                "volume": 1.0,
            }
        ]

    def boom_brk(*_a, **_k):
        raise AssertionError("breakout must not be called when sms_only")

    monkeypatch.setattr(bt.bs, "find_sms_signals", fake_sms)
    monkeypatch.setattr(bt.bs, "find_breaker_signals", boom_brk)
    sigs = bt.collect_signals(df, "X/USDT:USDT", left=2, right=2, min_bars=40, sms_only=True)
    assert len(sigs) == 1
    assert sigs[0]["signal_type"] == "SMS"
