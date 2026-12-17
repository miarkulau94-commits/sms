"""Тесты дневных препятствий TP: find_tp_barrier, adjust, skip по MIN_RR_FACT."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pandas as pd
import pytest

import bingx_scanner as bs
from tests.conftest import make_ohlcv


def _df_1d_flat(
    *,
    n: int = 30,
    base: float = 100.0,
    high_at: int | None = None,
    high_price: float | None = None,
    low_at: int | None = None,
    low_price: float | None = None,
    day_open: float | None = None,
) -> pd.DataFrame:
    """Плоский 1D ряд; опционально один явный high/low пивот при left=right=1."""
    ts = pd.date_range("2024-01-01", periods=n, freq="D", tz="UTC")
    high = [base + 0.5] * n
    low = [base - 0.5] * n
    close = [base] * n
    open_ = [base] * n
    if high_at is not None and high_price is not None:
        high[high_at] = high_price
    if low_at is not None and low_price is not None:
        low[low_at] = low_price
    if day_open is not None:
        open_[-1] = day_open
    return pd.DataFrame(
        {
            "timestamp": ts,
            "open": open_,
            "high": high,
            "low": low,
            "close": close,
            "volume": [1000.0] * n,
        }
    )


def test_normalize_tp_barrier_settings():
    assert bs.normalize_min_rr_fact(1.0) == pytest.approx(1.0)
    assert bs.normalize_min_rr_fact(0.1) == pytest.approx(0.5)
    assert bs.normalize_min_rr_fact(9) == pytest.approx(5.0)
    assert bs.normalize_min_rr_fact("bad") == pytest.approx(bs.DEFAULT_MIN_RR_FACT)
    assert bs.normalize_tp_barrier_buffer(0.1) == pytest.approx(0.1)
    assert bs.normalize_tp_barrier_buffer(0.01) == pytest.approx(0.05)
    assert bs.normalize_tp_barrier_buffer(9) == pytest.approx(2.0)
    assert bs.normalize_use_tp_barriers(True) is True
    assert bs.normalize_use_tp_barriers("off") is False
    assert bs.normalize_use_tp_barriers("вкл") is True


def test_default_settings_include_tp_barriers():
    s = bs._default_settings()
    assert "min_rr_fact" in s
    assert "tp_barrier_buffer" in s
    assert "use_tp_barriers" in s
    assert s["use_tp_barriers"] is True
    assert s["min_rr_fact"] == pytest.approx(bs.DEFAULT_MIN_RR_FACT)
    assert s["tp_barrier_buffer"] == pytest.approx(bs.DEFAULT_TP_BARRIER_BUFFER)


def test_find_tp_barrier_long_pivot_between_entry_and_tp():
    # left=right=1: бар 5 — явный high 110 между entry 100 и tp 120
    df = _df_1d_flat(high_at=5, high_price=110.0, day_open=100.0)
    got = bs.find_tp_barrier(df, "LONG", 100.0, 120.0, left=1, right=1)
    assert got == pytest.approx(110.0)


def test_find_tp_barrier_long_pivot_above_tp_ignored():
    df = _df_1d_flat(high_at=5, high_price=125.0, day_open=100.0)
    got = bs.find_tp_barrier(df, "bullish", 100.0, 120.0, left=1, right=1)
    assert got is None


def test_find_tp_barrier_short_pivot_between_tp_and_entry():
    df = _df_1d_flat(low_at=5, low_price=90.0, day_open=100.0)
    got = bs.find_tp_barrier(df, "SHORT", 100.0, 80.0, left=1, right=1)
    assert got == pytest.approx(90.0)


def test_find_tp_barrier_no_pivots_returns_none():
    df = _df_1d_flat(day_open=100.0)
    assert bs.find_tp_barrier(df, "long", 100.0, 120.0, left=1, right=1) is None
    assert bs.find_tp_barrier(None, "long", 100.0, 120.0) is None
    empty = pd.DataFrame(
        columns=["timestamp", "open", "high", "low", "close", "volume"]
    )
    assert bs.find_tp_barrier(empty, "long", 100.0, 120.0) is None


def test_find_tp_barrier_day_open_off_by_default():
    """use_day_open=False (дефолт): Day Open не барьер — только пивоты/EQ."""
    df = _df_1d_flat(day_open=105.0)
    assert (
        bs.find_tp_barrier(df, "long", 100.0, 120.0, left=1, right=1) is None
    )
    assert (
        bs.find_tp_barrier(
            df, "long", 100.0, 120.0, left=1, right=1, use_day_open=False
        )
        is None
    )


def test_find_tp_barrier_day_open_on_when_enabled():
    df = _df_1d_flat(day_open=105.0)
    got = bs.find_tp_barrier(
        df, "long", 100.0, 120.0, left=1, right=1, use_day_open=True
    )
    assert got == pytest.approx(105.0)


def test_normalize_use_day_open_barrier_default_false():
    assert bs.DEFAULT_USE_DAY_OPEN_BARRIER is False
    assert bs.normalize_use_day_open_barrier(None) is False
    assert bs.normalize_use_day_open_barrier("on") is True
    assert bs.normalize_use_day_open_barrier("off") is False
    assert bs._default_settings()["use_day_open_barrier"] is False


def test_adjust_tp_for_barrier_long_and_short():
    tp_new, rr, adj = bs.adjust_tp_for_barrier(
        "long", 100.0, 98.0, 110.0, 105.0, buffer_pct=0.1
    )
    assert adj is True
    assert tp_new == pytest.approx(105.0 * (1 - 0.001))
    assert rr == pytest.approx(abs(tp_new - 100.0) / 2.0)

    tp2, rr2, adj2 = bs.adjust_tp_for_barrier(
        "short", 100.0, 102.0, 90.0, 95.0, buffer_pct=0.1
    )
    assert adj2 is True
    assert tp2 == pytest.approx(95.0 * (1 + 0.001))
    assert rr2 == pytest.approx(abs(tp2 - 100.0) / 2.0)

    tp3, rr3, adj3 = bs.adjust_tp_for_barrier(
        "long", 100.0, 98.0, 110.0, None, buffer_pct=0.1
    )
    assert adj3 is False
    assert tp3 == pytest.approx(110.0)
    assert rr3 == pytest.approx(5.0)


def test_scan_skips_when_rr_fact_below_min_after_barrier(monkeypatch, capsys):
    symbol = "BTC/USDT:USDT"
    df = make_ohlcv(n=60)
    entry = 100.0
    stop = 99.0
    tp = 102.0  # план RR=2
    ts = df["timestamp"].iloc[-1]
    sig = {
        "symbol": symbol,
        "signal_type": "SMS",
        "direction": "bullish",
        "entry": entry,
        "stop": stop,
        "tp": tp,
        "timestamp": ts,
        "volume": 1.0,
        "pivot_idx": len(df) - 1,
        "tp_rr": 2.0,
    }
    settings = {
        "paused": False,
        "signal_tfs": ["1h"],
        "alert_filter": bs.ALERT_FILTER_ALL_SMS,
        "sniper_sms_only": False,
        "max_entry_deviation": 5.0,
        "pivot_left": 6,
        "pivot_right": 1,
        "wick_vol_min": 20.0,
        "wick_vol_strong": 40.0,
        "tp_rr": 2.0,
        "stop_buffer_pct": 0.2,
        "use_tp_barriers": True,
        "min_rr_fact": 1.0,
        "tp_barrier_buffer": 0.1,
    }
    monkeypatch.setattr(bs, "last_signal_time", {})
    monkeypatch.setattr(bs, "paused_symbols", {})
    monkeypatch.setattr(bs, "wick_cache", {})
    monkeypatch.setattr(bs, "load_bot_settings", lambda: dict(settings))

    # Барьер близко к entry → rr_fact << 1
    with patch("bingx_scanner.get_all_usdt_futures", return_value=[symbol]), patch(
        "bingx_scanner.update_data", return_value=df
    ), patch("bingx_scanner.find_sms_signals", return_value=[sig]), patch(
        "bingx_scanner.find_breaker_signals", return_value=[]
    ), patch("bingx_scanner.get_trend", return_value="bullish"), patch(
        "bingx_scanner.check_wick_volume", return_value=50.0
    ), patch("bingx_scanner.find_tp_barrier", return_value=100.4), patch(
        "bingx_scanner.fetch_last_price", return_value=entry
    ), patch("bingx_scanner.send_telegram_alert") as send, patch(
        "bingx_scanner.rate_limit_sleep"
    ):
        bs.scan_all_markets(MagicMock())

    send.assert_not_called()
    out = capsys.readouterr().out
    assert f"[skip] SMS RR too low after TP barrier: {symbol}" in out
    assert "(rr=" in out


def test_scan_applies_tp_barrier_and_keeps_signal(monkeypatch):
    symbol = "ETH/USDT:USDT"
    df = make_ohlcv(n=60)
    entry = 100.0
    stop = 98.0
    tp = 110.0  # RR план = 5
    ts = df["timestamp"].iloc[-1]
    sig = {
        "symbol": symbol,
        "signal_type": "SMS",
        "direction": "bullish",
        "entry": entry,
        "stop": stop,
        "tp": tp,
        "timestamp": ts,
        "volume": 1.0,
        "pivot_idx": len(df) - 1,
        "tp_rr": 5.0,
    }
    settings = {
        "paused": False,
        "signal_tfs": ["1h"],
        "alert_filter": bs.ALERT_FILTER_ALL_SMS,
        "sniper_sms_only": False,
        "max_entry_deviation": 5.0,
        "pivot_left": 6,
        "pivot_right": 1,
        "wick_vol_min": 20.0,
        "wick_vol_strong": 40.0,
        "tp_rr": 5.0,
        "stop_buffer_pct": 0.2,
        "use_tp_barriers": True,
        "min_rr_fact": 1.0,
        "tp_barrier_buffer": 0.1,
    }
    monkeypatch.setattr(bs, "last_signal_time", {})
    monkeypatch.setattr(bs, "paused_symbols", {})
    monkeypatch.setattr(bs, "wick_cache", {})
    monkeypatch.setattr(bs, "load_bot_settings", lambda: dict(settings))
    sent: list[dict] = []

    def fake_send(s):
        sent.append(dict(s))
        return True

    with patch("bingx_scanner.get_all_usdt_futures", return_value=[symbol]), patch(
        "bingx_scanner.update_data", return_value=df
    ), patch("bingx_scanner.find_sms_signals", return_value=[sig]), patch(
        "bingx_scanner.find_breaker_signals", return_value=[]
    ), patch("bingx_scanner.get_trend", return_value="bullish"), patch(
        "bingx_scanner.check_wick_volume", return_value=55.0
    ), patch("bingx_scanner.find_tp_barrier", return_value=105.0), patch(
        "bingx_scanner.fetch_last_price", return_value=entry
    ), patch("bingx_scanner.send_telegram_alert", side_effect=fake_send), patch(
        "bingx_scanner.rate_limit_sleep"
    ):
        bs.scan_all_markets(MagicMock())

    assert len(sent) == 1
    got = sent[0]
    assert got["tp_barrier_adjusted"] is True
    assert got["tp"] == pytest.approx(105.0 * (1 - 0.001))
    assert got["tp_original"] == pytest.approx(110.0)
    assert got["rr_fact"] >= 1.0
    assert got["use_tp_barriers"] is True


def test_send_telegram_tp_barrier_lines(monkeypatch):
    monkeypatch.setattr(bs, "TELEGRAM_TOKEN", "token123")
    monkeypatch.setattr(bs, "TELEGRAM_CHAT_ID", "chat1")
    monkeypatch.setattr(bs, "load_bot_settings", lambda: {"paused": False})
    resp = MagicMock()
    resp.ok = True
    resp.json.return_value = {"ok": True}

    base = {
        "symbol": "BTC/USDT:USDT",
        "signal_type": "SMS",
        "direction": "bullish",
        "entry": 100.0,
        "stop": 98.0,
        "tp": 104.9,
        "tp_original": 110.0,
        "tp_rr": 2.0,
        "stop_buffer_pct": 0.2,
        "rr_fact": 2.45,
        "timestamp": pd.Timestamp("2024-06-01", tz="UTC"),
        "trend_1d": "bullish",
        "trend_4h": "bullish",
        "trend_1h": "bullish",
        "is_sniper": True,
        "timeframe": "1h",
        "scan_tfs": "1h",
    }

    with patch("bingx_scanner.requests.post", return_value=resp) as post, patch(
        "bingx_scanner.rate_limit_sleep"
    ):
        assert bs.send_telegram_alert(
            {
                **base,
                "use_tp_barriers": True,
                "tp_barrier_adjusted": True,
            }
        )
    text = post.call_args.kwargs["json"]["text"]
    assert "TP скорректирован до дневного препятствия" in text
    assert "RR факт" in text

    with patch("bingx_scanner.requests.post", return_value=resp) as post2, patch(
        "bingx_scanner.rate_limit_sleep"
    ):
        assert bs.send_telegram_alert(
            {
                **base,
                "tp": 110.0,
                "use_tp_barriers": True,
                "tp_barrier_adjusted": False,
                "rr_fact": 5.0,
            }
        )
    text2 = post2.call_args.kwargs["json"]["text"]
    assert "TP свободен" in text2

    with patch("bingx_scanner.requests.post", return_value=resp) as post3, patch(
        "bingx_scanner.rate_limit_sleep"
    ):
        assert bs.send_telegram_alert(
            {**base, "use_tp_barriers": False, "tp_barrier_adjusted": False}
        )
    text3 = post3.call_args.kwargs["json"]["text"]
    assert "TP скорректирован" not in text3
    assert "TP свободен" not in text3
