"""Тесты scan_all_markets."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pandas as pd

import bingx_scanner as bs
from tests.conftest import make_ohlcv


def test_scan_skips_recent_signal(monkeypatch):
    monkeypatch.setattr(bs, "last_signal_time", {"BTC/USDT:USDT": bs.time.time()})
    monkeypatch.setattr(bs, "paused_symbols", {})
    ex = MagicMock()
    with patch("bingx_scanner.get_all_usdt_futures", return_value=["BTC/USDT:USDT"]), patch(
        "bingx_scanner.rate_limit_sleep"
    ), patch("bingx_scanner.update_data") as upd:
        bs.scan_all_markets(ex)
    upd.assert_not_called()


def test_scan_skips_paused(monkeypatch):
    monkeypatch.setattr(bs, "last_signal_time", {})
    monkeypatch.setattr(bs, "paused_symbols", {"X/USDT:USDT": bs.time.time()})
    ex = MagicMock()
    with patch("bingx_scanner.get_all_usdt_futures", return_value=["X/USDT:USDT"]), patch(
        "bingx_scanner.update_data"
    ) as upd:
        bs.scan_all_markets(ex)
    upd.assert_not_called()


def test_scan_pause_deletes_csv(monkeypatch):
    monkeypatch.setattr(bs, "last_signal_time", {})
    monkeypatch.setattr(bs, "paused_symbols", {})
    ex = MagicMock()

    def boom(*_a, **_k):
        raise bs.MarketPausedError("paused")

    with patch("bingx_scanner.get_all_usdt_futures", return_value=["Z/USDT:USDT"]), patch(
        "bingx_scanner.update_data", side_effect=boom
    ), patch("bingx_scanner._delete_symbol_csvs") as clean, patch(
        "bingx_scanner.rate_limit_sleep"
    ):
        bs.scan_all_markets(ex)
    clean.assert_called_once_with("Z/USDT:USDT")
    assert "Z/USDT:USDT" in bs.paused_symbols


def test_scan_sends_sms_and_sets_cooldown(monkeypatch):
    monkeypatch.setattr(bs, "last_signal_time", {})
    monkeypatch.setattr(bs, "paused_symbols", {})
    df = make_ohlcv(n=60)
    px = float(df["close"].iloc[-1])
    sig = {
        "symbol": "BTC/USDT:USDT",
        "signal_type": "SMS",
        "direction": "bullish",
        "entry": px,
        "stop": px * 0.99,
        "tp": px * 1.01,
        "timestamp": df["timestamp"].iloc[-1],
        "volume": 1.0,
    }
    ex = MagicMock()
    with patch("bingx_scanner.get_all_usdt_futures", return_value=["BTC/USDT:USDT"]), patch(
        "bingx_scanner.update_data", return_value=df
    ), patch("bingx_scanner.find_sms_signals", return_value=[sig]), patch(
        "bingx_scanner.find_breaker_signals", return_value=[]
    ), patch("bingx_scanner.get_trend", return_value="bullish"), patch(
        "bingx_scanner.fetch_last_price", return_value=px
    ), patch(
        "bingx_scanner.send_telegram_alert", return_value=True
    ) as send, patch("bingx_scanner.rate_limit_sleep"):
        bs.scan_all_markets(ex)
    send.assert_called_once()
    assert "BTC/USDT:USDT" in bs.last_signal_time


def test_scan_incomplete_data_keeps_csv(monkeypatch):
    monkeypatch.setattr(bs, "last_signal_time", {})
    monkeypatch.setattr(bs, "paused_symbols", {})
    ex = MagicMock()
    with patch("bingx_scanner.get_all_usdt_futures", return_value=["A/USDT:USDT"]), patch(
        "bingx_scanner.update_data",
        side_effect=[make_ohlcv(30), None, make_ohlcv(30)],
    ), patch("bingx_scanner._delete_symbol_csvs") as clean, patch(
        "bingx_scanner.rate_limit_sleep"
    ):
        bs.scan_all_markets(ex)
    clean.assert_not_called()


def test_scan_default_settings_uses_1h(monkeypatch):
    monkeypatch.setattr(bs, "last_signal_time", {})
    monkeypatch.setattr(bs, "paused_symbols", {})
    monkeypatch.setattr(
        bs,
        "load_bot_settings",
        lambda: {"paused": False, "signal_tfs": ["1h"]},
    )
    df = make_ohlcv(n=60)
    px = float(df["close"].iloc[-1])
    sig = {
        "symbol": "BTC/USDT:USDT",
        "signal_type": "SMS",
        "direction": "bullish",
        "entry": px,
        "stop": px * 0.99,
        "tp": px * 1.01,
        "timestamp": df["timestamp"].iloc[-1],
        "volume": 1.0,
    }
    with patch("bingx_scanner.get_all_usdt_futures", return_value=["BTC/USDT:USDT"]), patch(
        "bingx_scanner.update_data", return_value=df
    ), patch("bingx_scanner.find_sms_signals", return_value=[sig]) as sms, patch(
        "bingx_scanner.find_breaker_signals", return_value=[]
    ), patch("bingx_scanner.get_trend", return_value="bullish"), patch(
        "bingx_scanner.fetch_last_price", return_value=px
    ), patch(
        "bingx_scanner.send_telegram_alert", return_value=True
    ) as send, patch("bingx_scanner.rate_limit_sleep"):
        bs.scan_all_markets(MagicMock())
    assert sms.call_count == 1
    assert send.call_args[0][0]["timeframe"] == "1h"
