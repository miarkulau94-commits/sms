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


def test_position_qty_risk_2pct(bt):
    # deposit 100, risk 2% = 2; stop 1$ away → qty = 2
    qty = bt.position_qty(100.0, entry=50.0, stop=49.0, risk_pct=0.02)
    assert abs(qty - 2.0) < 1e-9


def test_position_qty_zero_distance(bt):
    assert bt.position_qty(100.0, 10.0, 10.0) == 0.0


def test_pnl_long_short(bt):
    assert abs(bt.pnl_for_trade("bullish", 100.0, 110.0, 1.0) - 10.0) < 1e-9
    assert abs(bt.pnl_for_trade("bearish", 100.0, 90.0, 1.0) - 10.0) < 1e-9
    assert abs(bt.pnl_for_trade("bearish", 100.0, 110.0, 1.0) - (-10.0)) < 1e-9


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
        bt.Trade("A", "SMS", "bullish", 0, 0, 1, 0.9, 1.1, 1.1, 1, 10.0, "win", 110),
        bt.Trade("B", "SMS", "bullish", 0, 0, 1, 0.9, 1.1, 0.9, 1, -5.0, "loss", 105),
    ]
    s = bt.summarize(trades, 100.0, 105.0)
    assert s["wins"] == 1 and s["losses"] == 1
    assert abs(s["winrate"] - 50.0) < 1e-9
    assert abs(s["profit_factor"] - 2.0) < 1e-9


def test_symbol_from_tf_path(bt):
    assert bt.symbol_from_tf_path(Path("BTC_USDT_USDT_1h.csv"), "1h") == "BTC/USDT:USDT"
    assert bt.symbol_from_tf_path(Path("ETH_USDT_USDT_4h.csv"), "4h") == "ETH/USDT:USDT"
    assert bt.symbol_from_tf_path(Path("SOL_USDT_USDT_1d.csv"), "1d") == "SOL/USDT:USDT"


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
