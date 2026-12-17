"""Тесты scan_all_markets."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pause_cache as pc
import bingx_scanner as bs
from tests.conftest import make_ohlcv


def test_scan_skips_recent_signal(monkeypatch):
    monkeypatch.setattr(bs, "last_signal_time", {"BTC/USDT:USDT": bs.time.time()})
    ex = MagicMock()
    with patch("bingx_scanner.get_all_usdt_futures", return_value=["BTC/USDT:USDT"]), patch(
        "bingx_scanner.rate_limit_sleep"
    ), patch("bingx_scanner.update_data") as upd:
        bs.scan_all_markets(ex)
    upd.assert_not_called()


def test_scan_skips_paused(monkeypatch, tmp_path, capsys):
    """Символ в pause_cache.json → [skip] pause cache, update_data не вызван."""
    monkeypatch.setattr(bs, "last_signal_time", {})
    path = tmp_path / "pause_cache.json"
    monkeypatch.setattr(pc, "PAUSE_CACHE_PATH", path)
    now = int(bs.time.time() * 1000)
    until = now + 2 * 3600 * 1000
    pc.save_pause_cache({"X/USDT:USDT": until}, path=path)
    ex = MagicMock()
    with patch("bingx_scanner.get_all_usdt_futures", return_value=["X/USDT:USDT"]), patch(
        "bingx_scanner.update_data"
    ) as upd:
        bs.scan_all_markets(ex)
    upd.assert_not_called()
    out = capsys.readouterr().out
    assert "[skip] pause cache (до" in out
    assert "UTC)" in out


def test_scan_expired_pause_cache_calls_update(monkeypatch, tmp_path):
    """Протухший кэш (now >= until - margin) → update_data вызывается."""
    monkeypatch.setattr(bs, "last_signal_time", {})
    path = tmp_path / "pause_cache.json"
    monkeypatch.setattr(pc, "PAUSE_CACHE_PATH", path)
    monkeypatch.setattr(pc, "SAFETY_MARGIN_MS", 5 * 60 * 1000)
    now = 1_700_000_000_000
    # until такой, что now >= until - margin → не paused
    until = now
    pc.save_pause_cache({"Y/USDT:USDT": until}, path=path)

    def fake_now_ms(now_ms=None):
        return now if now_ms is None else int(now_ms)

    monkeypatch.setattr(pc, "_now_ms", fake_now_ms)
    ex = MagicMock()
    with patch("bingx_scanner.get_all_usdt_futures", return_value=["Y/USDT:USDT"]), patch(
        "bingx_scanner.update_data", return_value=None
    ) as upd, patch("bingx_scanner.rate_limit_sleep"):
        bs.scan_all_markets(ex)
    assert upd.called


def test_scan_pause_writes_cache_no_csv_delete(monkeypatch, tmp_path, capsys):
    """109415 → кэш пишется, CSV не чистятся; следующий скан skip без update."""
    monkeypatch.setattr(bs, "last_signal_time", {})
    path = tmp_path / "pause_cache.json"
    monkeypatch.setattr(pc, "PAUSE_CACHE_PATH", path)
    until = 1797619499000
    msg = (
        "Z/USDT:USDT 1h: bingx "
        '{"code":109415,"msg":"Z-USDT is currently paused for trading. '
        "Next trading session: 2026-12-18 01:10:00 UTC (1797556200000) "
        f'to 2026-12-18 18:44:59 UTC ({until})."}}'
    )

    def boom(*_a, **_k):
        raise bs.MarketPausedError(msg)

    with patch("bingx_scanner.get_all_usdt_futures", return_value=["Z/USDT:USDT"]), patch(
        "bingx_scanner.update_data", side_effect=boom
    ), patch("bingx_scanner._delete_symbol_csvs") as clean, patch(
        "bingx_scanner.rate_limit_sleep"
    ):
        bs.scan_all_markets(MagicMock())

    clean.assert_not_called()
    cache = pc.load_pause_cache(path)
    assert cache.get("Z/USDT:USDT") == until
    assert pc.is_paused("Z/USDT:USDT", now_ms=until - 10 * 60 * 1000, path=path)
    out = capsys.readouterr().out
    assert "[pause] Z/USDT:USDT: до" in out
    assert "кэш" in out
    assert "[clean]" not in out

    # следующий скан — skip без update_data
    with patch("bingx_scanner.get_all_usdt_futures", return_value=["Z/USDT:USDT"]), patch(
        "bingx_scanner.update_data"
    ) as upd2:
        bs.scan_all_markets(MagicMock())
    upd2.assert_not_called()


def test_scan_pause_parse_failed_fallback_30m(monkeypatch, tmp_path, capsys):
    """parse failed → fallback now+30m, CSV не удалены."""
    monkeypatch.setattr(bs, "last_signal_time", {})
    path = tmp_path / "pause_cache.json"
    monkeypatch.setattr(pc, "PAUSE_CACHE_PATH", path)
    now = 1_700_000_000_000
    monkeypatch.setattr(pc, "_now_ms", lambda now_ms=None: now if now_ms is None else int(now_ms))

    def boom(*_a, **_k):
        raise bs.MarketPausedError("is pause 109415 without schedule")

    with patch("bingx_scanner.get_all_usdt_futures", return_value=["W/USDT:USDT"]), patch(
        "bingx_scanner.update_data", side_effect=boom
    ), patch("bingx_scanner._delete_symbol_csvs") as clean, patch(
        "bingx_scanner.rate_limit_sleep"
    ):
        bs.scan_all_markets(MagicMock())

    clean.assert_not_called()
    got = pc.load_pause_cache(path)["W/USDT:USDT"]
    assert got == now + 30 * 60 * 1000
    out = capsys.readouterr().out
    assert "parse failed, fallback 30m" in out


def test_scan_sends_sms_and_sets_cooldown(monkeypatch):
    monkeypatch.setattr(bs, "last_signal_time", {})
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


def test_update_data_guard_returns_none_when_paused(monkeypatch, tmp_path, capsys):
    path = tmp_path / "pause_cache.json"
    monkeypatch.setattr(pc, "PAUSE_CACHE_PATH", path)
    now = int(bs.time.time() * 1000)
    pc.save_pause_cache({"G/USDT:USDT": now + 3600_000}, path=path)
    assert bs.update_data("G/USDT:USDT", timeframe="1h", exchange=MagicMock()) is None
    assert "[skip] pause cache" in capsys.readouterr().out
