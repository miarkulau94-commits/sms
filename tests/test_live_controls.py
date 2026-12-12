"""Юнит-тесты: пауза/режим mid-scan, сон по ТФ, Entry deviation, текст алерта."""

from __future__ import annotations

from datetime import datetime
from unittest.mock import MagicMock, patch

import pytest

import bingx_scanner as bs
from tests.conftest import make_ohlcv


def _sms(symbol: str, entry: float, ts) -> dict:
    return {
        "symbol": symbol,
        "signal_type": "SMS",
        "direction": "bullish",
        "entry": entry,
        "stop": entry * 0.99,
        "tp": entry * 1.01,
        "timestamp": ts,
        "volume": 1.0,
    }


# ---------------------------------------------------------------------------
# Сон: выбранный ТФ определяет период, а не всегда 1h
# ---------------------------------------------------------------------------

def test_scan_cadence_and_data_tfs_by_mode():
    assert bs.scan_cadence_tf(["1h"]) == "1h"
    assert bs.scan_cadence_tf(["4h"]) == "4h"
    assert bs.scan_cadence_tf(["1d"]) == "1d"
    assert bs.scan_cadence_tf(["1h", "4h"]) == "1h"
    assert bs.scan_cadence_tf(["4h", "1d"]) == "4h"
    assert bs.data_tfs_needed(["1h"]) == ["1h", "4h", "1d"]
    assert bs.data_tfs_needed(["4h"]) == ["4h", "1d"]
    assert bs.data_tfs_needed(["1d"]) == ["1d"]
    assert bs.data_tfs_needed(["1h", "4h"]) == ["1h", "4h", "1d"]
    assert bs.data_tfs_needed(["4h", "1d"]) == ["4h", "1d"]
    assert bs.data_tfs_needed(["1h", "4h", "1d"]) == ["1h", "4h", "1d"]


def test_sleep_follows_scan_cadence_not_extra_htf():
    """Сон по каденсу режима: 4h+1d → как 4h; 1d → как 1d; не как 1h."""
    now = datetime(2026, 12, 6, 12, 0, 0)
    sleep_4h1d = bs.seconds_until_next_selected_candles(
        ["4h", "1d"], now=now, buffer_seconds=60
    )
    sleep_4h = bs.seconds_until_next_tf_candle("4h", now=now, buffer_seconds=60)
    sleep_1d = bs.seconds_until_next_selected_candles(["1d"], now=now, buffer_seconds=60)
    assert abs(sleep_4h1d - sleep_4h) < 1e-6
    assert sleep_1d > 11 * 3600
    assert sleep_4h1d < sleep_1d


def test_scan_1d_mode_downloads_only_1d(monkeypatch):
    monkeypatch.setattr(bs, "last_signal_time", {})
    monkeypatch.setattr(bs, "paused_symbols", {})
    monkeypatch.setattr(
        bs,
        "load_bot_settings",
        lambda: {
            "paused": False,
            "signal_tfs": ["1d"],
            "alert_filter": bs.ALERT_FILTER_ORDINARY,
            "max_entry_deviation": 5.0,
        },
    )
    df = make_ohlcv(n=50)
    downloaded: list[str] = []

    def fake_update(symbol, timeframe="1h", exchange=None):
        downloaded.append(timeframe)
        return df

    with patch("bingx_scanner.get_all_usdt_futures", return_value=["X/USDT:USDT"]), patch(
        "bingx_scanner.update_data", side_effect=fake_update
    ), patch("bingx_scanner.find_sms_signals", return_value=[]), patch(
        "bingx_scanner.find_breaker_signals", return_value=[]
    ), patch("bingx_scanner.rate_limit_sleep"):
        bs.scan_all_markets(MagicMock())
    assert downloaded == ["1d"]


def test_scan_4h_mode_downloads_4h_and_1d(monkeypatch):
    monkeypatch.setattr(bs, "last_signal_time", {})
    monkeypatch.setattr(bs, "paused_symbols", {})
    monkeypatch.setattr(
        bs,
        "load_bot_settings",
        lambda: {
            "paused": False,
            "signal_tfs": ["4h"],
            "alert_filter": bs.ALERT_FILTER_SNIPER,
            "max_entry_deviation": 5.0,
        },
    )
    df = make_ohlcv(n=50)
    downloaded: list[str] = []

    def fake_update(symbol, timeframe="1h", exchange=None):
        downloaded.append(timeframe)
        return df

    with patch("bingx_scanner.get_all_usdt_futures", return_value=["X/USDT:USDT"]), patch(
        "bingx_scanner.update_data", side_effect=fake_update
    ), patch("bingx_scanner.find_sms_signals", return_value=[]), patch(
        "bingx_scanner.find_breaker_signals", return_value=[]
    ), patch("bingx_scanner.rate_limit_sleep"):
        bs.scan_all_markets(MagicMock())
    assert downloaded == ["4h", "1d"]


def test_sleep_only_4h_is_about_four_hours_not_one():
    now = datetime(2026, 12, 6, 12, 0, 0)  # граница 4h → следующая 16:00 + 60с
    got = bs.seconds_until_next_selected_candles(["4h"], now=now, buffer_seconds=60)
    assert abs(got - (4 * 3600 + 60)) < 1e-6
    assert got > 3 * 3600


def test_sleep_only_1d_is_about_half_day_from_noon():
    now = datetime(2026, 12, 6, 12, 0, 0)
    got = bs.seconds_until_next_selected_candles(["1d"], now=now, buffer_seconds=60)
    # до 00:00 следующего дня + 60с ≈ 12ч
    assert 11 * 3600 < got < 13 * 3600


def test_sleep_1h_plus_4h_wakes_on_hourly():
    now = datetime(2026, 12, 6, 13, 30, 0)
    got = bs.seconds_until_next_selected_candles(["1h", "4h"], now=now, buffer_seconds=60)
    only_1h = bs.seconds_until_next_tf_candle("1h", now=now, buffer_seconds=60)
    assert abs(got - only_1h) < 1e-6
    assert got < 3600 + 60 + 1


def test_sleep_only_4h_mid_block_shorter_than_full_period():
    # 14:00 → следующая 4h-свеча 16:00 + 60 ≈ 2ч, не 1ч
    now = datetime(2026, 12, 6, 14, 0, 0)
    got = bs.seconds_until_next_tf_candle("4h", now=now, buffer_seconds=60)
    assert abs(got - (2 * 3600 + 60)) < 1e-6


# ---------------------------------------------------------------------------
# Entry deviation — чистые функции
# ---------------------------------------------------------------------------

def test_entry_deviation_boundary_exact_limit_allowed():
    assert bs.entry_deviation_exceeded(100.0, 101.0, 1.0) is False
    assert bs.entry_deviation_exceeded(100.0, 99.0, 1.0) is False


def test_entry_deviation_just_over_limit_blocks():
    assert bs.entry_deviation_exceeded(100.0, 101.01, 1.0) is True
    assert bs.entry_deviation_exceeded(100.0, 98.99, 1.0) is True


def test_normalize_deviation_keeps_valid_percent():
    assert bs.normalize_max_entry_deviation_pct(0.5) == pytest.approx(0.5)
    assert bs.normalize_max_entry_deviation_pct(2.5) == pytest.approx(2.5)


# ---------------------------------------------------------------------------
# Telegram-алерт: ТФ сигнала, режим поиска, отклонение
# ---------------------------------------------------------------------------

def test_alert_text_shows_signal_tf_scan_mode_and_deviation(monkeypatch):
    monkeypatch.setattr(bs, "TELEGRAM_TOKEN", "token123")
    monkeypatch.setattr(bs, "TELEGRAM_CHAT_ID", "chat1")
    resp = MagicMock()
    resp.ok = True
    resp.json.return_value = {"ok": True}
    sig = {
        "symbol": "ETH/USDT:USDT",
        "signal_type": "SMS",
        "direction": "bullish",
        "entry": 2000.0,
        "stop": 1980.0,
        "tp": 2050.0,
        "timestamp": 1_700_000_000,
        "trend_1d": "bullish",
        "trend_4h": "bullish",
        "trend_1h": "bullish",
        "is_sniper": True,
        "timeframe": "4h",
        "scan_tfs": "4h",
        "price_now": 2004.0,
        "entry_deviation_pct": 0.2,
        "max_entry_deviation_pct": 1.0,
    }
    with patch("bingx_scanner.requests.post", return_value=resp) as post, patch(
        "bingx_scanner.rate_limit_sleep"
    ):
        assert bs.send_telegram_alert(sig) is True
    text = post.call_args.kwargs["json"]["text"]
    assert "Таймфрейм сигнала" in text and "4h" in text
    assert "Режим поиска бота" in text
    assert "Цена сейчас" in text
    assert "откл." in text
    assert "0.20%" in text or "0.2%" in text


# ---------------------------------------------------------------------------
# scan: пауза / смена режима / deviation в payload
# ---------------------------------------------------------------------------

def test_scan_mode_change_mid_scan_switches_tfs(monkeypatch):
    """После смены режима 1h+4h → только 4h следующая монета ищет один ТФ."""
    monkeypatch.setattr(bs, "last_signal_time", {})
    monkeypatch.setattr(bs, "paused_symbols", {})
    state = {
        "paused": False,
        "signal_tfs": ["1h", "4h"],
        "sniper_sms_only": False,
        "max_entry_deviation": 5.0,
        "pivot_left": 6,
        "pivot_right": 1,
    }
    loads = {"n": 0}

    def load():
        loads["n"] += 1
        # start + live A + pause-after-dl A = 3; на live B (4) уже новый режим
        if loads["n"] >= 4:
            state["signal_tfs"] = ["4h"]
        return dict(state)

    monkeypatch.setattr(bs, "load_bot_settings", load)
    df = make_ohlcv(n=50)
    find_by_symbol: dict[str, int] = {}

    def tracking_sms(df_arg, symbol="", only_last=True, left=6, right=1, **_k):
        find_by_symbol[symbol] = find_by_symbol.get(symbol, 0) + 1
        return []

    with patch(
        "bingx_scanner.get_all_usdt_futures",
        return_value=["A/USDT:USDT", "B/USDT:USDT"],
    ), patch("bingx_scanner.update_data", return_value=df), patch(
        "bingx_scanner.find_sms_signals", side_effect=tracking_sms
    ) as sms, patch(
        "bingx_scanner.find_breaker_signals", return_value=[]
    ), patch("bingx_scanner.get_trend", return_value="neutral"), patch(
        "bingx_scanner.rate_limit_sleep"
    ):
        bs.scan_all_markets(MagicMock())

    # A: 1h+4h → 2 вызова; B: только 4h → 1. Итого 3.
    assert sms.call_count == 3
    assert find_by_symbol == {"A/USDT:USDT": 2, "B/USDT:USDT": 1}


def test_scan_attaches_funding_to_alert(monkeypatch):
    monkeypatch.setattr(bs, "last_signal_time", {})
    monkeypatch.setattr(bs, "paused_symbols", {})
    monkeypatch.setattr(
        bs,
        "load_bot_settings",
        lambda: {
            "paused": False,
            "signal_tfs": ["4h"],
            "sniper_sms_only": False,
            "alert_filter": bs.ALERT_FILTER_ALL_SMS,
            "max_entry_deviation": 1.0,
            "pivot_left": 6,
            "pivot_right": 1,
        },
    )
    df = make_ohlcv(n=60)
    entry = 100.0
    sig = _sms("BTC/USDT:USDT", entry, df["timestamp"].iloc[-1])
    with patch("bingx_scanner.get_all_usdt_futures", return_value=["BTC/USDT:USDT"]), patch(
        "bingx_scanner.update_data", return_value=df
    ), patch("bingx_scanner.find_sms_signals", return_value=[sig]), patch(
        "bingx_scanner.find_breaker_signals", return_value=[]
    ), patch("bingx_scanner.get_trend", return_value="bullish"), patch(
        "bingx_scanner.fetch_last_price", return_value=100.4
    ), patch(
        "bingx_scanner.fetch_funding_rate_pct", return_value=0.015
    ), patch(
        "bingx_scanner.send_telegram_alert", return_value=True
    ) as send, patch("bingx_scanner.rate_limit_sleep"):
        bs.scan_all_markets(MagicMock())
    sent = send.call_args[0][0]
    assert sent["funding_rate_pct"] == pytest.approx(0.015)


def test_scan_attaches_deviation_fields_to_alert(monkeypatch):
    monkeypatch.setattr(bs, "last_signal_time", {})
    monkeypatch.setattr(bs, "paused_symbols", {})
    monkeypatch.setattr(
        bs,
        "load_bot_settings",
        lambda: {
            "paused": False,
            "signal_tfs": ["4h"],
            "sniper_sms_only": False,
            "max_entry_deviation": 1.0,
            "pivot_left": 6,
            "pivot_right": 1,
        },
    )
    df = make_ohlcv(n=60)
    entry = 100.0
    sig = _sms("BTC/USDT:USDT", entry, df["timestamp"].iloc[-1])
    with patch("bingx_scanner.get_all_usdt_futures", return_value=["BTC/USDT:USDT"]), patch(
        "bingx_scanner.update_data", return_value=df
    ), patch("bingx_scanner.find_sms_signals", return_value=[sig]), patch(
        "bingx_scanner.find_breaker_signals", return_value=[]
    ), patch("bingx_scanner.get_trend", return_value="bullish"), patch(
        "bingx_scanner.fetch_last_price", return_value=100.4
    ), patch(
        "bingx_scanner.send_telegram_alert", return_value=True
    ) as send, patch("bingx_scanner.rate_limit_sleep"):
        bs.scan_all_markets(MagicMock())

    sent = send.call_args[0][0]
    assert sent["timeframe"] == "4h"
    assert sent["scan_tfs"] == "4h"
    assert sent["price_now"] == pytest.approx(100.4)
    assert sent["entry_deviation_pct"] == pytest.approx(0.4)
    assert sent["max_entry_deviation_pct"] == pytest.approx(1.0)


def test_scan_blocks_alert_when_paused_right_before_send(monkeypatch):
    monkeypatch.setattr(bs, "last_signal_time", {})
    monkeypatch.setattr(bs, "paused_symbols", {})
    state = {
        "paused": False,
        "signal_tfs": ["4h"],
        "sniper_sms_only": False,
        "max_entry_deviation": 5.0,
        "pivot_left": 6,
        "pivot_right": 1,
    }
    n = {"c": 0}

    def load():
        n["c"] += 1
        if n["c"] >= 4:
            state["paused"] = True
        return dict(state)

    monkeypatch.setattr(bs, "load_bot_settings", load)
    df = make_ohlcv(n=60)
    px = float(df["close"].iloc[-1])
    with patch("bingx_scanner.get_all_usdt_futures", return_value=["BTC/USDT:USDT"]), patch(
        "bingx_scanner.update_data", return_value=df
    ), patch(
        "bingx_scanner.find_sms_signals",
        return_value=[_sms("BTC/USDT:USDT", px, df["timestamp"].iloc[-1])],
    ), patch("bingx_scanner.find_breaker_signals", return_value=[]), patch(
        "bingx_scanner.get_trend", return_value="bullish"
    ), patch("bingx_scanner.fetch_last_price", return_value=px), patch(
        "bingx_scanner.send_telegram_alert", return_value=True
    ) as send, patch("bingx_scanner.rate_limit_sleep"):
        bs.scan_all_markets(MagicMock())
    send.assert_not_called()


def test_scan_skips_signal_when_price_far_from_entry(monkeypatch):
    monkeypatch.setattr(bs, "last_signal_time", {})
    monkeypatch.setattr(bs, "paused_symbols", {})
    monkeypatch.setattr(
        bs,
        "load_bot_settings",
        lambda: {
            "paused": False,
            "signal_tfs": ["1h"],
            "sniper_sms_only": False,
            "max_entry_deviation": 0.5,
        },
    )
    df = make_ohlcv(n=60)
    with patch("bingx_scanner.get_all_usdt_futures", return_value=["X/USDT:USDT"]), patch(
        "bingx_scanner.update_data", return_value=df
    ), patch(
        "bingx_scanner.find_sms_signals",
        return_value=[_sms("X/USDT:USDT", 100.0, df["timestamp"].iloc[-1])],
    ), patch("bingx_scanner.find_breaker_signals", return_value=[]), patch(
        "bingx_scanner.get_trend", return_value="bullish"
    ), patch("bingx_scanner.fetch_last_price", return_value=102.0), patch(
        "bingx_scanner.send_telegram_alert", return_value=True
    ) as send, patch("bingx_scanner.rate_limit_sleep"):
        bs.scan_all_markets(MagicMock())
    send.assert_not_called()
