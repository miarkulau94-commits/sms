"""Тесты scan_all_markets."""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import alert_memory as am
import pause_cache as pc
import bingx_scanner as bs
from tests.conftest import make_ohlcv


def test_scan_skips_recent_signal(monkeypatch, capsys):
    am.mark_alert_sent("BTC/USDT:USDT")
    ex = MagicMock()
    with patch("bingx_scanner.get_all_usdt_futures", return_value=["BTC/USDT:USDT"]), patch(
        "bingx_scanner.rate_limit_sleep"
    ), patch("bingx_scanner.update_data") as upd:
        bs.scan_all_markets(ex)
    upd.assert_not_called()
    out = capsys.readouterr().out
    assert "[skip] alert anti-spam" in out
    assert "BTC/USDT:USDT" in out


def test_scan_skips_paused(monkeypatch, tmp_path, capsys):
    """Символ в pause_cache.json → [skip] pause cache, update_data не вызван."""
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
    path = tmp_path / "pause_cache.json"
    monkeypatch.setattr(pc, "PAUSE_CACHE_PATH", path)
    until = 1797619499000
    # Фикстура 2026-12-18 18:44 UTC уже в прошлом: второй scan иначе prune + fetch.
    frozen_now = until - 10 * 60 * 1000
    monkeypatch.setattr(
        pc, "_now_ms", lambda now_ms=None: frozen_now if now_ms is None else int(now_ms)
    )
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


def test_scan_pause_parse_failed_fallback_60m(monkeypatch, tmp_path, capsys):
    """parse failed → fallback now+60m, CSV не удалены."""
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
    assert got == now + 60 * 60 * 1000
    out = capsys.readouterr().out
    assert "parse failed, fallback 60m" in out
    assert "body:" in out
    assert "is pause 109415 without schedule" in out


def test_scan_sends_sms_and_sets_cooldown(monkeypatch):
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
    assert am.can_send_alert("BTC/USDT:USDT") is False
    saved = json.loads(am.ALERT_MEMORY_PATH.read_text(encoding="utf-8"))
    assert "BTC/USDT:USDT" in saved
    assert isinstance(saved["BTC/USDT:USDT"], int)


def test_scan_incomplete_data_keeps_csv(monkeypatch):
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


def _btc_sms_scan_patches(df, sig, send_ok=True):
    px = float(df["close"].iloc[-1])
    return (
        patch("bingx_scanner.get_all_usdt_futures", return_value=["BTC/USDT:USDT"]),
        patch("bingx_scanner.update_data", return_value=df),
        patch("bingx_scanner.find_sms_signals", return_value=[sig]),
        patch("bingx_scanner.find_breaker_signals", return_value=[]),
        patch("bingx_scanner.get_trend", return_value="bullish"),
        patch("bingx_scanner.fetch_last_price", return_value=px),
        patch("bingx_scanner.send_telegram_alert", return_value=send_ok),
        patch("bingx_scanner.rate_limit_sleep"),
    )


def test_scan_telegram_fail_does_not_mark_alert(monkeypatch):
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
    p = _btc_sms_scan_patches(df, sig, send_ok=False)
    with p[0], p[1], p[2], p[3], p[4], p[5], p[6] as send, p[7]:
        bs.scan_all_markets(MagicMock())
    assert send.called
    assert am.can_send_alert("BTC/USDT:USDT") is True
    if am.ALERT_MEMORY_PATH.exists():
        saved = json.loads(am.ALERT_MEMORY_PATH.read_text(encoding="utf-8") or "{}")
        assert "BTC/USDT:USDT" not in saved


def test_scan_expired_alert_memory_sends(monkeypatch):
    now = int(bs.time.time() * 1000)
    am.mark_alert_sent("BTC/USDT:USDT", now_ms=now - am.ANTISPAM_MS)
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
    p = _btc_sms_scan_patches(df, sig, send_ok=True)
    with p[0], p[1], p[2], p[3], p[4], p[5], p[6] as send, p[7]:
        bs.scan_all_markets(MagicMock())
    send.assert_called_once()
    assert am.can_send_alert("BTC/USDT:USDT") is False


def test_scan_after_alert_skips_same_coin(monkeypatch, capsys):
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
    p = _btc_sms_scan_patches(df, sig, send_ok=True)
    with p[0], p[1], p[2], p[3], p[4], p[5], p[6], p[7]:
        bs.scan_all_markets(MagicMock())
    capsys.readouterr()
    with patch("bingx_scanner.get_all_usdt_futures", return_value=["BTC/USDT:USDT"]), patch(
        "bingx_scanner.update_data"
    ) as upd, patch("bingx_scanner.rate_limit_sleep"), patch(
        "bingx_scanner.find_sms_signals"
    ) as find_sms:
        bs.scan_all_markets(MagicMock())
    # stats refresh может дернуть update_data для open-алерта;
    # сам поиск по монете не идёт из-за anti-spam
    find_sms.assert_not_called()
    assert "[skip] alert anti-spam" in capsys.readouterr().out
    assert upd.call_count <= 3  # 1h/4h/1d stats refresh max


def test_status_text_survives_broken_alert_memory(monkeypatch):
    am.ALERT_MEMORY_PATH.write_text("{not-json", encoding="utf-8")
    am.reset_alert_memory_for_tests()
    monkeypatch.setattr(
        bs,
        "load_bot_settings",
        lambda: {"paused": False, "signal_tfs": ["1h"]},
    )
    monkeypatch.setattr(bs, "seconds_until_next_selected_candles", lambda *_a, **_k: 120.0)
    st = bs._settings_status_text()
    assert "Alert memory:" in st


def test_scan_calls_update_outcomes_at_start(monkeypatch, capsys):
    called = {}

    def fake_update(**kwargs):
        called["refresh_fn"] = kwargs.get("refresh_fn")
        return {"updated": 0, "tp": 0, "sl": 0, "expired": 0, "no_fill": 0}

    monkeypatch.setattr(bs._alert_stats, "update_outcomes", fake_update)
    with patch("bingx_scanner.get_all_usdt_futures", return_value=[]), patch(
        "bingx_scanner.rate_limit_sleep"
    ):
        bs.scan_all_markets(MagicMock())
    assert callable(called.get("refresh_fn"))
    out = capsys.readouterr().out
    assert "[info] stats: updated 0 open" in out
    assert "0 no_fill" in out


def test_scan_stats_log_includes_no_fill(monkeypatch, capsys):
    monkeypatch.setattr(
        bs._alert_stats,
        "update_outcomes",
        lambda **_k: {"updated": 2, "tp": 1, "sl": 0, "expired": 0, "no_fill": 1},
    )
    with patch("bingx_scanner.get_all_usdt_futures", return_value=[]), patch(
        "bingx_scanner.rate_limit_sleep"
    ):
        bs.scan_all_markets(MagicMock())
    out = capsys.readouterr().out
    assert "[info] stats: updated 2 open (1 TP, 0 SL, 0 expired, 1 no_fill)" in out


def test_scan_logs_alert_after_successful_send(monkeypatch):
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
        "timeframe": "1h",
    }
    monkeypatch.setattr(
        bs,
        "load_bot_settings",
        lambda: {
            "paused": False,
            "signal_tfs": ["1h"],
            "alert_filter": "sniper_sms",
            "universe_mode": "all",
            "sniper_sms_only": True,
        },
    )
    logged = []

    def capture_log(payload, **_k):
        logged.append(payload)
        return {"id": "x", **payload, "status": "open"}

    monkeypatch.setattr(bs._alert_stats, "log_alert", capture_log)
    monkeypatch.setattr(
        bs._alert_stats,
        "update_outcomes",
        lambda **_k: {"updated": 0, "tp": 0, "sl": 0, "expired": 0, "no_fill": 0},
    )
    with patch("bingx_scanner.get_all_usdt_futures", return_value=["BTC/USDT:USDT"]), patch(
        "bingx_scanner.update_data", return_value=df
    ), patch("bingx_scanner.find_sms_signals", return_value=[sig]), patch(
        "bingx_scanner.find_breaker_signals", return_value=[]
    ), patch("bingx_scanner.get_trend", return_value="bullish"), patch(
        "bingx_scanner.fetch_last_price", return_value=px
    ), patch("bingx_scanner.send_telegram_alert", return_value=True), patch(
        "bingx_scanner.rate_limit_sleep"
    ):
        bs.scan_all_markets(MagicMock())
    assert len(logged) == 1
    assert logged[0]["symbol"] == "BTC/USDT:USDT"
    assert logged[0]["tf"] == "1h"
    assert logged[0]["alert_filter"] == "sniper_sms"
    assert logged[0]["universe_mode"] == "all"
    assert logged[0]["entry"] == px
    assert logged[0]["is_sniper"] is True
