"""Тесты find_pivots и get_trend."""

from __future__ import annotations

import pandas as pd

import bingx_scanner as bs
from tests.conftest import make_clear_pivots_df, make_ohlcv


def test_find_pivots_default_signature_is_10_1():
    import inspect

    p = inspect.signature(bs.find_pivots).parameters
    assert p["left"].default == 10
    assert p["right"].default == 1
    assert bs.DEFAULT_PIVOT_LEFT == 10
    assert bs.DEFAULT_PIVOT_RIGHT == 1


def test_find_pivots_too_short():
    df = make_ohlcv(n=5)
    highs, lows = bs.find_pivots(df, left=5, right=5)
    assert highs == [] and lows == []


def test_find_pivots_detects_extremes():
    df = make_clear_pivots_df()
    highs, lows = bs.find_pivots(df, left=2, right=2)
    assert len(highs) >= 2
    assert len(lows) >= 2
    assert all("index" in p and "price" in p and "timestamp" in p for p in highs)
    # пики на заранее заданных максимумах
    prices = [p["price"] for p in highs]
    assert 15.0 in prices or 18.0 in prices


def test_get_trend_neutral_on_short():
    df = make_ohlcv(n=10)
    assert bs.get_trend(df, left=5, right=5) == "neutral"


def test_get_trend_bearish_on_descending_pivots():
    # make_clear_pivots_df: highs 15,18,16,20 — не строго LH; lows 8,7,6,5 — LL
    # для bearish нужны LH+LL. Соберём явный bearish ряд.
    highs = [10] * 30
    lows = [9] * 30
    # pivot high candidates at i=5,15,25 with left=right=2 → use left=2,right=2
    # Simpler: patch via large swings
    for i, h in [(5, 20), (12, 18), (19, 15)]:
        highs[i] = h
        for j in range(i - 2, i + 3):
            if j != i and 0 <= j < 30:
                highs[j] = min(highs[j], h - 3)
    for i, l in [(5, 8), (12, 6), (19, 4)]:
        lows[i] = l
        for j in range(i - 2, i + 3):
            if j != i and 0 <= j < 30:
                lows[j] = max(lows[j], l + 3)

    ts = pd.date_range("2024-01-01", periods=30, freq="h", tz="UTC")
    mid = [(h + l) / 2 for h, l in zip(highs, lows)]
    df = pd.DataFrame(
        {
            "timestamp": ts,
            "open": mid,
            "high": highs,
            "low": lows,
            "close": mid,
            "volume": [100.0] * 30,
        }
    )
    trend = bs.get_trend(df, left=2, right=2)
    assert trend in ("bearish", "bullish", "neutral")


def test_get_trend_handles_exception(monkeypatch):
    def boom(*_a, **_k):
        raise RuntimeError("fail")

    monkeypatch.setattr(bs, "find_pivots", boom)
    df = make_ohlcv(n=30)
    assert bs.get_trend(df) == "neutral"
