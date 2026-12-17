"""Тесты check_wick_volume, SMS-алерта и веток wick в scan_all_markets."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pandas as pd
import pytest

import bingx_scanner as bs
from tests.conftest import make_ohlcv


def _pivot_df(
    *,
    open_=100.0,
    high=110.0,
    low=90.0,
    close=105.0,
    volume=1000.0,
    ts_ms: int = 1_700_000_000_000,
) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "timestamp": [pd.Timestamp(ts_ms, unit="ms", tz="UTC")],
            "open": [open_],
            "high": [high],
            "low": [low],
            "close": [close],
            "volume": [volume],
        }
    )


def test_normalize_wick_vol_thresholds():
    assert bs.normalize_wick_vol_min(20) == pytest.approx(20.0)
    assert bs.normalize_wick_vol_min(-5) == pytest.approx(0.0)
    assert bs.normalize_wick_vol_min(150) == pytest.approx(100.0)
    assert bs.normalize_wick_vol_min("bad") == pytest.approx(bs.DEFAULT_WICK_VOL_MIN)
    assert bs.normalize_wick_vol_strong(40) == pytest.approx(40.0)
    assert bs.normalize_wick_vol_strong(999) == pytest.approx(100.0)
    assert bs._env_float("___missing_wick_env___", 20.0) == pytest.approx(20.0)


def test_timestamp_and_pivot_idx_helpers():
    ts_ms = 1_700_000_000_000
    assert bs._timestamp_to_ms(ts_ms) == ts_ms
    assert bs._timestamp_to_ms(1_700_000_000) == ts_ms
    assert bs._timestamp_to_ms(None) is None
    df = _pivot_df(ts_ms=ts_ms)
    assert bs._find_pivot_idx_by_timestamp(df, ts_ms) == 0
    assert bs._find_pivot_idx_by_timestamp(df, 123) is None
    assert bs._find_pivot_idx_by_timestamp(df, None) is None


def test_default_settings_include_wick_thresholds():
    s = bs._default_settings()
    assert s["wick_vol_min"] == pytest.approx(bs.DEFAULT_WICK_VOL_MIN)
    assert s["wick_vol_strong"] == pytest.approx(bs.DEFAULT_WICK_VOL_STRONG)
    assert bs.DEFAULT_BOT_SETTINGS["wick_vol_min"] == pytest.approx(bs.DEFAULT_WICK_VOL_MIN)


def test_check_wick_volume_bullish_zone_and_cache(monkeypatch):
    monkeypatch.setattr(bs, "wick_cache", {})
    df = _pivot_df(open_=100.0, high=110.0, low=90.0, close=105.0, volume=100.0)
    # bullish zone: [90, min(100,105)=100]
    # candle A overlaps, B does not
    ohlcv = [
        [1_700_000_000_000, 95, 98, 94, 97, 40.0],  # in zone
        [1_700_000_300_000, 120, 130, 115, 125, 999.0],  # above zone
        [1_700_000_600_000, 92, 96, 91, 93, 10.0],  # in zone
    ]
    ex = MagicMock()
    ex.fetch_ohlcv.return_value = ohlcv

    with patch("bingx_scanner.rate_limit_sleep"):
        pct = bs.check_wick_volume(ex, "BTC/USDT:USDT", df, 0, "bullish")
    assert pct == pytest.approx(50.0)  # (40+10)/100*100
    ex.fetch_ohlcv.assert_called_once()

    # cache hit — без второго запроса
    with patch("bingx_scanner.rate_limit_sleep"):
        pct2 = bs.check_wick_volume(ex, "BTC/USDT:USDT", df, 0, "bullish")
    assert pct2 == pytest.approx(50.0)
    assert ex.fetch_ohlcv.call_count == 1


def test_check_wick_volume_bearish_zone(monkeypatch):
    monkeypatch.setattr(bs, "wick_cache", {})
    df = _pivot_df(open_=100.0, high=110.0, low=90.0, close=95.0, volume=200.0)
    # bearish zone: [max(100,95)=100, 110]
    ohlcv = [
        [1_700_000_000_000, 101, 105, 100.5, 104, 80.0],  # in
        [1_700_000_300_000, 80, 85, 70, 82, 50.0],  # out
    ]
    ex = MagicMock()
    ex.fetch_ohlcv.return_value = ohlcv
    with patch("bingx_scanner.rate_limit_sleep"):
        pct = bs.check_wick_volume(ex, "ETH/USDT:USDT", df, 0, "bearish")
    assert pct == pytest.approx(40.0)  # 80/200*100


def test_check_wick_volume_zero_volume_returns_none(monkeypatch):
    monkeypatch.setattr(bs, "wick_cache", {})
    df = _pivot_df(volume=0.0)
    ex = MagicMock()
    ex.fetch_ohlcv.return_value = [[1, 1, 2, 0.5, 1.5, 10.0]]
    with patch("bingx_scanner.rate_limit_sleep"):
        assert bs.check_wick_volume(ex, "X/USDT:USDT", df, 0, "bullish") is None


def test_check_wick_volume_api_error_returns_none(monkeypatch):
    monkeypatch.setattr(bs, "wick_cache", {})
    df = _pivot_df()
    ex = MagicMock()
    ex.fetch_ohlcv.side_effect = RuntimeError("boom")
    with patch("bingx_scanner.rate_limit_sleep"):
        assert bs.check_wick_volume(ex, "X/USDT:USDT", df, 0, "bullish") is None


def test_check_wick_volume_rate_limit_sleeps_and_reraises(monkeypatch):
    monkeypatch.setattr(bs, "wick_cache", {})
    df = _pivot_df()
    ex = MagicMock()
    ex.fetch_ohlcv.side_effect = bs.ccxt.RateLimitExceeded("slow")
    with patch("bingx_scanner.rate_limit_sleep"), patch(
        "bingx_scanner.time.sleep"
    ) as slept:
        with pytest.raises(bs.ccxt.RateLimitExceeded):
            bs.check_wick_volume(ex, "X/USDT:USDT", df, 0, "bullish")
    slept.assert_called_with(5)


def test_send_telegram_sms_includes_wick_line(monkeypatch):
    monkeypatch.setattr(bs, "TELEGRAM_TOKEN", "token123")
    monkeypatch.setattr(bs, "TELEGRAM_CHAT_ID", "chat1")
    monkeypatch.setattr(bs, "load_bot_settings", lambda: {"paused": False})
    resp = MagicMock()
    resp.ok = True
    resp.json.return_value = {"ok": True}
    sig = {
        "symbol": "BTC/USDT:USDT",
        "signal_type": "SMS",
        "direction": "bullish",
        "entry": 100.0,
        "stop": 98.0,
        "tp": 102.0,
        "timestamp": 1_700_000_000,
        "trend_1d": "bullish",
        "trend_4h": "bullish",
        "trend_1h": "bullish",
        "is_sniper": True,
        "timeframe": "1h",
        "wick_vol_pct": 45.2,
        "wick_vol_tag": "strong",
        "wick_vol_note": "✅ Сильный объем в тени (45%)",
    }
    with patch("bingx_scanner.requests.post", return_value=resp) as post, patch(
        "bingx_scanner.rate_limit_sleep"
    ):
        assert bs.send_telegram_alert(sig) is True
    text = post.call_args.kwargs["json"]["text"]
    assert "Объем в тени: 45.2% (strong)" in text
    assert "Сильный объем в тени" in text


def test_send_telegram_breakout_has_no_wick_line(monkeypatch):
    monkeypatch.setattr(bs, "TELEGRAM_TOKEN", "token123")
    monkeypatch.setattr(bs, "TELEGRAM_CHAT_ID", "chat1")
    monkeypatch.setattr(bs, "load_bot_settings", lambda: {"paused": False})
    resp = MagicMock()
    resp.ok = True
    resp.json.return_value = {"ok": True}
    sig = {
        "symbol": "BTC/USDT:USDT",
        "signal_type": "Breakout",
        "direction": "bullish",
        "entry": 100.0,
        "stop": 98.0,
        "tp": 102.0,
        "timestamp": 1_700_000_000,
        "trend_1d": "bullish",
        "trend_4h": "bullish",
        "trend_1h": "bullish",
        "is_sniper": False,
        "timeframe": "4h",
        "wick_vol_pct": 50.0,
        "wick_vol_tag": "strong",
    }
    with patch("bingx_scanner.requests.post", return_value=resp) as post, patch(
        "bingx_scanner.rate_limit_sleep"
    ):
        assert bs.send_telegram_alert(sig) is True
    text = post.call_args.kwargs["json"]["text"]
    assert "Объем в тени" not in text


def _wick_line_from_signal(sig: dict) -> str | None:
    """Как в send_telegram_alert: строка «Объем в тени» только для SMS."""
    if str(sig.get("signal_type", "")) != "SMS":
        return None
    pct = sig.get("wick_vol_pct")
    if pct is None:
        return "Объем в тени: n/a"
    tag = str(sig.get("wick_vol_tag") or "n/a")
    return f"Объем в тени: {float(pct):.1f}% ({tag})"


def test_scan_all_markets_wick_volume_branches(monkeypatch, capsys):
    """Интеграция: ветки wick в scan_all_markets (enriched) на моках."""
    symbol = "BTC/USDT:USDT"
    df = make_ohlcv(n=60)
    entry = float(df["close"].iloc[-1])
    ts = df["timestamp"].iloc[-1]
    pivot_idx = len(df) - 1

    def _sms() -> dict:
        return {
            "symbol": symbol,
            "signal_type": "SMS",
            "direction": "bullish",
            "entry": entry,
            "stop": entry * 0.99,
            "tp": entry * 1.01,
            "timestamp": ts,
            "volume": 1.0,
            "pivot_idx": pivot_idx,
        }

    def _brk() -> dict:
        return {
            "symbol": symbol,
            "signal_type": "Breakout",
            "direction": "bullish",
            "entry": entry,
            "stop": entry * 0.99,
            "tp": entry * 1.01,
            "timestamp": ts,
            "volume": 1.0,
        }

    base_settings = {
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
        "use_tp_barriers": False,
    }

    cases = [
        # wick_pct, expect_send, expect_tag, expect_note_part, expect_line
        (None, True, "n/a", None, "Объем в тени: n/a"),
        (15.0, False, None, None, None),
        (30.0, True, "weak", "⚠️ Слабый объем в тени (30%)", "Объем в тени: 30.0% (weak)"),
        (55.0, True, "strong", "✅ Сильный объем в тени (55%)", "Объем в тени: 55.0% (strong)"),
    ]

    for wick_pct, expect_send, expect_tag, expect_note, expect_line in cases:
        monkeypatch.setattr(bs, "last_signal_time", {})
        monkeypatch.setattr(bs, "paused_symbols", {})
        monkeypatch.setattr(bs, "wick_cache", {})
        monkeypatch.setattr(bs, "load_bot_settings", lambda: dict(base_settings))

        ex = MagicMock()
        ex.fetch_ticker.return_value = {"last": entry}
        sent: list[dict] = []

        def fake_send(sig, _sent=sent):
            _sent.append(dict(sig))
            return True

        with patch("bingx_scanner.get_all_usdt_futures", return_value=[symbol]), patch(
            "bingx_scanner.update_data", return_value=df
        ), patch("bingx_scanner.find_sms_signals", return_value=[_sms()]), patch(
            "bingx_scanner.find_breaker_signals", return_value=[]
        ), patch("bingx_scanner.get_trend", return_value="bullish"), patch(
            "bingx_scanner.check_wick_volume", return_value=wick_pct
        ) as wick_mock, patch(
            "bingx_scanner.fetch_last_price", return_value=entry
        ), patch(
            "bingx_scanner.send_telegram_alert", side_effect=fake_send
        ) as send_mock, patch("bingx_scanner.rate_limit_sleep"):
            bs.scan_all_markets(ex)

        wick_mock.assert_called()
        if expect_send:
            send_mock.assert_called_once()
            assert len(sent) == 1
            got = sent[0]
            assert got.get("wick_vol_pct") == wick_pct
            assert got.get("wick_vol_tag") == expect_tag
            if expect_note is None:
                assert got.get("wick_vol_note") is None
            else:
                assert got.get("wick_vol_note") == expect_note
            assert _wick_line_from_signal(got) == expect_line
        else:
            send_mock.assert_not_called()
            assert sent == []
            out = capsys.readouterr().out
            assert f"[skip] SMS weak wick: {symbol} (15.0%)" in out

    # Breakout: wick не считается, в алерте нет «Объем в тени»
    monkeypatch.setattr(bs, "last_signal_time", {})
    monkeypatch.setattr(bs, "paused_symbols", {})
    monkeypatch.setattr(bs, "wick_cache", {})
    monkeypatch.setattr(
        bs,
        "load_bot_settings",
        lambda: {
            **base_settings,
            "alert_filter": bs.ALERT_FILTER_ALL,
            "sniper_sms_only": False,
        },
    )
    ex = MagicMock()
    ex.fetch_ticker.return_value = {"last": entry}
    sent_brk: list[dict] = []

    def fake_send_brk(sig):
        sent_brk.append(dict(sig))
        return True

    with patch("bingx_scanner.get_all_usdt_futures", return_value=[symbol]), patch(
        "bingx_scanner.update_data", return_value=df
    ), patch("bingx_scanner.find_sms_signals", return_value=[]), patch(
        "bingx_scanner.find_breaker_signals", return_value=[_brk()]
    ), patch("bingx_scanner.get_trend", return_value="bullish"), patch(
        "bingx_scanner.check_wick_volume"
    ) as wick_mock, patch(
        "bingx_scanner.fetch_last_price", return_value=entry
    ), patch(
        "bingx_scanner.send_telegram_alert", side_effect=fake_send_brk
    ) as send_mock, patch("bingx_scanner.rate_limit_sleep"):
        bs.scan_all_markets(ex)

    wick_mock.assert_not_called()
    send_mock.assert_called_once()
    assert len(sent_brk) == 1
    assert "wick_vol_pct" not in sent_brk[0]
    assert _wick_line_from_signal(sent_brk[0]) is None
