"""Фильтр стратегии: 4h sniper + deviation > 1% + сила 1D ≥ 4."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pandas as pd

import alert_stats as astats
import bingx_scanner as bs
from tests.conftest import make_ohlcv


def test_live_deviation_must_be_strictly_above_one_percent():
    assert bs.live_deviation_too_small(100.0, 101.0) is True
    assert bs.live_deviation_too_small(100.0, 101.01) is False
    assert bs.live_deviation_too_small(100.0, 98.9) is False
    assert bs.entry_deviation_pct(100.0, 101.5) == 1.5


def test_trend_strength_counts_aligned_steps(monkeypatch):
    highs = [{"price": p} for p in (10, 11, 12, 13)]
    lows = [{"price": p} for p in (1, 2, 3, 4)]
    monkeypatch.setattr(bs, "find_pivots", lambda *a, **k: (highs, lows))
    df = pd.DataFrame({"high": [1.0] * 24, "low": [0.5] * 24})
    score, label = bs.trend_strength_1d(df, "bullish")
    assert score == 6
    assert label == "strong"
    highs_mixed = [{"price": p} for p in (10, 11, 10, 12)]
    lows_mixed = [{"price": p} for p in (1, 2, 1, 3)]
    monkeypatch.setattr(bs, "find_pivots", lambda *a, **k: (highs_mixed, lows_mixed))
    score, label = bs.trend_strength_1d(df, "bullish")
    assert score == 4
    assert label == "mid"
    score, label = bs.trend_strength_1d(df, "bearish")
    assert score is not None and score <= 3
    assert label == "weak"


def test_trend_strength_short_when_few_pivots(monkeypatch):
    monkeypatch.setattr(bs, "find_pivots", lambda *a, **k: ([{"price": 1}], [{"price": 1}]))
    df = pd.DataFrame({"high": [1.0] * 24, "low": [0.5] * 24})
    assert bs.trend_strength_1d(df, "bullish") == (None, "short")


def test_effective_signal_tfs_forces_4h_when_filter_on():
    assert bs.sniper_quality_enabled() is True
    assert bs.effective_signal_tfs(["1h", "4h", "1d"]) == ["4h"]


def _scan_with_price(monkeypatch, price_mult: float, strength: int | None):
    df = make_ohlcv(n=60)
    px = float(df["close"].iloc[-1])
    sig = {
        "symbol": "BTC/USDT:USDT",
        "signal_type": "SMS",
        "direction": "bullish",
        "entry": px,
        "stop": px * 0.99,
        "tp": px * 1.02,
        "timestamp": df["timestamp"].iloc[-1],
        "volume": 1.0,
    }
    monkeypatch.setattr(
        bs,
        "load_bot_settings",
        lambda: {
            "paused": False,
            "signal_tfs": ["1h", "4h"],
            "alert_filter": "sniper_sms",
            "sniper_sms_only": True,
            "max_entry_deviation": 0.5,
            "universe_mode": "all",
        },
    )
    monkeypatch.setattr(bs, "trend_strength_1d", lambda *a, **k: (strength, "mid" if strength else "short"))
    monkeypatch.setattr(
        bs._alert_stats,
        "update_outcomes",
        lambda **_k: {"updated": 0, "tp": 0, "sl": 0, "expired": 0, "no_fill": 0},
    )
    sent = []

    def capture(payload):
        sent.append(payload)
        return True

    with patch("bingx_scanner.get_all_usdt_futures", return_value=["BTC/USDT:USDT"]), patch(
        "bingx_scanner.update_data", return_value=df
    ), patch("bingx_scanner.find_sms_signals", return_value=[sig]), patch(
        "bingx_scanner.find_breaker_signals", return_value=[]
    ), patch("bingx_scanner.get_trend", return_value="bullish"), patch(
        "bingx_scanner.check_wick_volume", return_value=50.0
    ), patch(
        "bingx_scanner.fetch_last_price", return_value=px * price_mult
    ), patch("bingx_scanner.send_telegram_alert", side_effect=capture), patch(
        "bingx_scanner.rate_limit_sleep"
    ):
        bs.scan_all_markets(MagicMock())
    return sent


def test_scan_sends_only_when_deviation_and_strength_pass(monkeypatch):
    sent = _scan_with_price(monkeypatch, 1.02, 4)
    assert len(sent) == 1
    assert sent[0]["timeframe"] == "4h"
    assert sent[0]["is_sniper"] is True
    assert sent[0]["trend_strength"] == 4
    assert sent[0]["entry_deviation_pct"] > 1.0


def test_quality_alert_omits_wick_and_tp_barrier(monkeypatch):
    monkeypatch.setattr(bs, "TELEGRAM_TOKEN", "token")
    monkeypatch.setattr(bs, "TELEGRAM_CHAT_ID", "1")
    monkeypatch.setattr(bs, "load_bot_settings", lambda: {"paused": False})
    captured = {}

    class _Resp:
        ok = True
        status_code = 200
        text = "ok"

        def json(self):
            return {"ok": True}

    def fake_post(_url, json=None, timeout=None):
        captured["text"] = json["text"]
        return _Resp()

    monkeypatch.setattr(bs.requests, "post", fake_post)
    ok = bs.send_telegram_alert(
        {
            "symbol": "OP/USDT:USDT",
            "signal_type": "SMS",
            "direction": "bullish",
            "timeframe": "4h",
            "scan_tfs": "4h",
            "entry": 0.06379,
            "stop": 0.06323,
            "tp": 0.06490,
            "tp_rr": 2.0,
            "stop_buffer_pct": 0.2,
            "rr_fact": 2.0,
            "is_sniper": True,
            "trend_1d": "bullish",
            "trend_4h": "bullish",
            "trend_1h": "neutral",
            "price_now": 0.06470,
            "entry_deviation_pct": 1.43,
            "wick_vol_pct": 24.4,
            "wick_vol_tag": "weak",
            "wick_vol_note": "⚠️ Слабый объем в тени (24%)",
            "use_tp_barriers": False,
            "timestamp": "2026-12-26 08:00:00+00:00",
        }
    )
    assert ok is True
    text = captured["text"]
    assert "Объем в тени" not in text
    assert "Слабый объем" not in text
    assert "TP свободен" not in text
    assert "Стоп-Лосс" in text
    assert "Тейк-Профит" in text
    assert "> 1%" in text


def test_scan_skips_deviation_not_above_one_percent(monkeypatch):
    assert _scan_with_price(monkeypatch, 1.005, 5) == []


def test_scan_skips_weak_daily_strength(monkeypatch):
    assert _scan_with_price(monkeypatch, 1.02, 3) == []


def test_status_shows_strategy_filter(monkeypatch):
    monkeypatch.setattr(
        bs,
        "load_bot_settings",
        lambda: {
            "paused": False,
            "signal_tfs": ["1h", "4h"],
            "pivot_left": 10,
            "pivot_right": 1,
            "max_entry_deviation": 0.5,
        },
    )
    monkeypatch.setattr(bs, "seconds_until_next_selected_candles", lambda *_a, **_k: 120.0)
    text = bs._settings_status_text()
    assert "Фильтр стратегии:" in text
    assert "4h sniper + deviation &gt; 1% + сила 1D ≥ 4" in text
    assert "Поиск сигналов: <b>4h</b>" in text
    assert "Отклонение от Entry: <b>> 1%</b>" in text
    assert "Wick Volume" not in text
    assert "TP-барьеры" not in text
    assert "Day Open" not in text
    stats = bs._stats_with_strategy("📊 Live stats")
    assert stats.startswith("Фильтр стратегии:")
    assert "📊 Live stats" in stats


def test_stats_keeps_deviation_and_strength(_isolate_log=None):
    path = astats.ALERT_LOG_PATH
    rec = astats.log_alert(
        {
            "symbol": "BTC/USDT:USDT",
            "tf": "4h",
            "direction": "bullish",
            "entry": 100.0,
            "sl": 90.0,
            "tp": 120.0,
            "created_at_ms": 1_700_000_000_000,
            "type": "SMS",
            "alert_filter": "sniper_sms",
            "universe_mode": "all",
            "is_sniper": True,
            "strategy_filter": bs.STRATEGY_FILTER_NAME,
            "entry_deviation_pct": 1.4,
            "trend_strength": 5,
        },
        path=path,
    )
    assert rec["strategy_filter"] == "4h_sniper_dev_strength"
    astats.reset_alert_log_for_tests()
    loaded = astats.load_alert_log(path, force=True)
    assert loaded[0]["entry_deviation_pct"] == 1.4
    assert loaded[0]["trend_strength"] == 5
    text = astats.format_stats(path=path, now_ms=1_700_000_100_000)
    assert "По фильтру стратегии" in text
    last = astats.format_stats_last(1, path=path, now_ms=1_700_000_100_000)
    assert "dev 1.40%" in last
    assert "сила 5" in last
