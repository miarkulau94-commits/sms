"""Тесты find_sms_signals, find_ote_signals, find_breaker_signals."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

import bingx_scanner as bs
from tests.conftest import make_ohlcv


def test_find_sms_missing_columns():
    df = pd.DataFrame({"timestamp": [1], "close": [1]})
    with pytest.raises(ValueError, match="колонок"):
        bs.find_sms_signals(df)


def test_find_sms_returns_list(ohlcv_df):
    out = bs.find_sms_signals(ohlcv_df, symbol="BTC/USDT:USDT", only_last=True)
    assert isinstance(out, list)
    for sig in out:
        assert sig["signal_type"] == "SMS"
        assert sig["direction"] in ("bullish", "bearish")
        assert "entry" in sig and "stop" in sig and "tp" in sig


def test_find_sms_only_last_false(ohlcv_df):
    out = bs.find_sms_signals(ohlcv_df, only_last=False, left=3, right=3)
    assert isinstance(out, list)


def test_find_ote_empty_or_list(ohlcv_df):
    out = bs.find_ote_signals(ohlcv_df, symbol="X/USDT:USDT", only_last=True)
    assert isinstance(out, list)
    for sig in out:
        assert sig["signal_type"] == "A+ (OTE)"


def test_find_ote_short_df():
    df = make_ohlcv(n=5)
    assert bs.find_ote_signals(df) == []


def test_find_breaker_narrow_range_skips():
    """range_percent < 2.5 → пустой список."""
    n = 40
    ts = pd.date_range("2024-01-01", periods=n, freq="h", tz="UTC")
    # узкий коридор ~1%
    base = 100.0
    df = pd.DataFrame(
        {
            "timestamp": ts,
            "open": [base] * n,
            "high": [base * 1.004] * n,
            "low": [base * 0.996] * n,
            "close": [base] * n,
            "volume": [2000.0] * n,
        }
    )
    assert bs.find_breaker_signals(df, symbol="N/USDT:USDT") == []


def test_find_breaker_wide_range_returns_list():
    """Широкий рендж — функция отрабатывает без падения."""
    n = 80
    rng = np.random.default_rng(7)
    ts = pd.date_range("2024-01-01", periods=n, freq="h", tz="UTC")
    close = 100 + np.linspace(0, 20, n) + rng.normal(0, 0.5, n)
    df = pd.DataFrame(
        {
            "timestamp": ts,
            "open": close - 0.2,
            "high": close + 2.0,
            "low": close - 2.0,
            "close": close,
            "volume": rng.uniform(2000, 5000, n),
        }
    )
    out = bs.find_breaker_signals(df, symbol="W/USDT:USDT", only_last=True)
    assert isinstance(out, list)
    for sig in out:
        assert sig["signal_type"] == "Breakout"
        assert sig["direction"] in ("bullish", "bearish")


def test_find_breaker_too_short():
    assert bs.find_breaker_signals(make_ohlcv(n=10)) == []
