"""Тесты send_telegram_alert."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import bingx_scanner as bs


def _base_signal(**kwargs):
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
    }
    sig.update(kwargs)
    return sig


def test_send_telegram_blocked_when_paused(monkeypatch):
    monkeypatch.setattr(bs, "TELEGRAM_TOKEN", "token123")
    monkeypatch.setattr(bs, "TELEGRAM_CHAT_ID", "chat1")
    monkeypatch.setattr(
        bs,
        "load_bot_settings",
        lambda: {"paused": True, "signal_tfs": ["1h"]},
    )
    with patch("bingx_scanner.requests.post") as post:
        assert bs.send_telegram_alert(_base_signal()) is False
    post.assert_not_called()


def test_send_telegram_missing_credentials(monkeypatch):
    monkeypatch.setattr(bs, "TELEGRAM_TOKEN", "")
    monkeypatch.setattr(bs, "TELEGRAM_CHAT_ID", "")
    assert bs.send_telegram_alert(_base_signal()) is False


def test_send_telegram_placeholder_token(monkeypatch):
    monkeypatch.setattr(bs, "TELEGRAM_TOKEN", "ТВОЙ_ТОКЕН_ЗДЕСЬ")
    monkeypatch.setattr(bs, "TELEGRAM_CHAT_ID", "123")
    assert bs.send_telegram_alert(_base_signal()) is False


def test_send_telegram_includes_timeframe(monkeypatch):
    monkeypatch.setattr(bs, "TELEGRAM_TOKEN", "token123")
    monkeypatch.setattr(bs, "TELEGRAM_CHAT_ID", "chat1")
    monkeypatch.setattr(
        bs, "load_bot_settings", lambda: {"paused": False, "signal_tfs": ["4h"]}
    )
    resp = MagicMock()
    resp.ok = True
    resp.json.return_value = {"ok": True}
    with patch("bingx_scanner.requests.post", return_value=resp) as post, patch(
        "bingx_scanner.rate_limit_sleep"
    ):
        assert bs.send_telegram_alert(
            _base_signal(timeframe="4h", is_sniper=True, scan_tfs="4h")
        ) is True
    text = post.call_args.kwargs["json"]["text"]
    assert "4h" in text
    assert "Таймфрейм сигнала" in text
    assert "Режим поиска бота" in text
    assert "·" in text and "4h" in text.split("·")[-1]


def test_fmt_funding_pct():
    assert bs._fmt_funding_pct(0.01) == "+0.0100%"
    assert bs._fmt_funding_pct(-0.0123) == "−0.0123%"
    assert bs._fmt_funding_pct(None) == "n/a"


def test_send_telegram_includes_funding(monkeypatch):
    monkeypatch.setattr(bs, "TELEGRAM_TOKEN", "token123")
    monkeypatch.setattr(bs, "TELEGRAM_CHAT_ID", "chat1")
    monkeypatch.setattr(bs, "load_bot_settings", lambda: {"paused": False})
    resp = MagicMock()
    resp.ok = True
    resp.json.return_value = {"ok": True}
    with patch("bingx_scanner.requests.post", return_value=resp) as post, patch(
        "bingx_scanner.rate_limit_sleep"
    ):
        assert bs.send_telegram_alert(
            _base_signal(funding_rate_pct=0.0125, timeframe="4h")
        ) is True
    text = post.call_args.kwargs["json"]["text"]
    assert "Funding сейчас" in text
    assert "+0.0125%" in text


def test_send_telegram_includes_rr_line(monkeypatch):
    monkeypatch.setattr(bs, "TELEGRAM_TOKEN", "token123")
    monkeypatch.setattr(bs, "TELEGRAM_CHAT_ID", "chat1")
    monkeypatch.setattr(bs, "load_bot_settings", lambda: {"paused": False})
    resp = MagicMock()
    resp.ok = True
    resp.json.return_value = {"ok": True}
    with patch("bingx_scanner.requests.post", return_value=resp) as post, patch(
        "bingx_scanner.rate_limit_sleep"
    ):
        assert bs.send_telegram_alert(
            _base_signal(tp_rr=2.0, stop_buffer_pct=0.2, timeframe="1h")
        ) is True
    text = post.call_args.kwargs["json"]["text"]
    assert "Риск/прибыль" in text
    assert "1:2" in text


def test_fmt_price_keeps_small_coin_digits():
    assert bs._fmt_price(0.00321) == "0.003210"
    assert "0.0032" in bs._fmt_price(0.00321)
    assert bs._fmt_price(100.5) == "100.50"


def test_send_telegram_sms_sniper_ok(monkeypatch):
    monkeypatch.setattr(bs, "TELEGRAM_TOKEN", "token123")
    monkeypatch.setattr(bs, "TELEGRAM_CHAT_ID", "chat1")
    monkeypatch.setattr(bs, "load_bot_settings", lambda: {"paused": False})
    resp = MagicMock()
    resp.ok = True
    resp.json.return_value = {"ok": True}
    with patch("bingx_scanner.requests.post", return_value=resp) as post, patch(
        "bingx_scanner.rate_limit_sleep"
    ):
        assert bs.send_telegram_alert(
            _base_signal(
                is_sniper=True,
                price_now=100.2,
                entry_deviation_pct=0.2,
                max_entry_deviation_pct=1.0,
            )
        ) is True
    text = post.call_args.kwargs["json"]["text"]
    assert "СНАЙПЕРСКИЙ СИГНАЛ (SMS)" in text
    assert "Снайперский вход" in text
    assert "Цена сейчас" in text
    assert "откл." in text


def test_send_telegram_sms_ordinary(monkeypatch):
    monkeypatch.setattr(bs, "TELEGRAM_TOKEN", "token123")
    monkeypatch.setattr(bs, "TELEGRAM_CHAT_ID", "chat1")
    monkeypatch.setattr(bs, "load_bot_settings", lambda: {"paused": False})
    resp = MagicMock()
    resp.ok = True
    resp.json.return_value = {"ok": True}
    with patch("bingx_scanner.requests.post", return_value=resp) as post, patch(
        "bingx_scanner.rate_limit_sleep"
    ):
        assert bs.send_telegram_alert(_base_signal(is_sniper=False)) is True
    assert "ОБЫЧНЫЙ СИГНАЛ (SMS)" in post.call_args.kwargs["json"]["text"]


def test_send_telegram_breakout_comments(monkeypatch):
    monkeypatch.setattr(bs, "TELEGRAM_TOKEN", "token123")
    monkeypatch.setattr(bs, "TELEGRAM_CHAT_ID", "chat1")
    monkeypatch.setattr(bs, "load_bot_settings", lambda: {"paused": False})
    resp = MagicMock()
    resp.ok = True
    resp.json.return_value = {"ok": True}

    cases = [
        (
            {"trend_1h": "bullish", "trend_1d": "bullish", "trend_4h": "bullish"},
            "Идеальный пробой",
        ),
        (
            {"trend_1h": "bearish", "trend_1d": "bullish", "trend_4h": "bullish"},
            "старшему тренду",
        ),
        (
            {"trend_1h": "bullish", "trend_1d": "neutral", "trend_4h": "bullish"},
            "флэте",
        ),
        (
            {"trend_1h": "bullish", "trend_1d": "bearish", "trend_4h": "bullish"},
            "Смешанный пробой",
        ),
    ]
    for trends, needle in cases:
        with patch("bingx_scanner.requests.post", return_value=resp) as post, patch(
            "bingx_scanner.rate_limit_sleep"
        ):
            ok = bs.send_telegram_alert(
                _base_signal(signal_type="Breakout", is_sniper=False, **trends)
            )
        assert ok is True
        assert needle in post.call_args.kwargs["json"]["text"]


def test_send_telegram_http_error(monkeypatch):
    monkeypatch.setattr(bs, "TELEGRAM_TOKEN", "token123")
    monkeypatch.setattr(bs, "TELEGRAM_CHAT_ID", "chat1")
    monkeypatch.setattr(bs, "load_bot_settings", lambda: {"paused": False})
    resp = MagicMock()
    resp.ok = False
    resp.status_code = 500
    resp.text = "fail"
    with patch("bingx_scanner.requests.post", return_value=resp), patch(
        "bingx_scanner.rate_limit_sleep"
    ):
        assert bs.send_telegram_alert(_base_signal()) is False


def test_send_telegram_api_not_ok(monkeypatch):
    monkeypatch.setattr(bs, "TELEGRAM_TOKEN", "token123")
    monkeypatch.setattr(bs, "TELEGRAM_CHAT_ID", "chat1")
    monkeypatch.setattr(bs, "load_bot_settings", lambda: {"paused": False})
    resp = MagicMock()
    resp.ok = True
    resp.json.return_value = {"ok": False, "description": "bad"}
    with patch("bingx_scanner.requests.post", return_value=resp), patch(
        "bingx_scanner.rate_limit_sleep"
    ):
        assert bs.send_telegram_alert(_base_signal()) is False
