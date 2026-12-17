"""Юнит-тесты вспомогательных функций bingx_scanner."""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import ccxt
import pandas as pd
import pytest

import bingx_scanner as bs


def test_rate_limit_sleep():
    with patch("bingx_scanner.time.sleep") as sleep:
        bs.rate_limit_sleep()
        sleep.assert_called_once()
        assert abs(sleep.call_args[0][0] - 1.0 / bs.GLOBAL_RPS_LIMIT) < 1e-9


def test_make_exchange_returns_bingx():
    ex = bs._make_exchange()
    assert isinstance(ex, ccxt.bingx)
    assert ex.options.get("defaultType") == "swap"


@pytest.mark.parametrize(
    "msg, expected",
    [
        ("bingx is pause", True),
        ('{"code":109415,"msg":"is pause"}', True),
        (
            '{"code":109429,"msg":"over 10 error code:109415 requests"}',
            False,
        ),
        ("network timeout", False),
    ],
)
def test_is_pause_error(msg, expected):
    assert bs._is_pause_error(Exception(msg)) is expected


@pytest.mark.parametrize(
    "msg, expected",
    [
        ('{"code":100410,"msg":"请稍后重试"}', False),  # отдельный путь too_many
        ("Too many requests", False),
        ('{"code":109429,"msg":"over 10 error"}', True),
        ("is pause 109415", False),
        ("random", False),
    ],
)
def test_is_retryable_api_error(msg, expected):
    assert bs._is_retryable_api_error(Exception(msg)) is expected


@pytest.mark.parametrize(
    "msg, expected",
    [
        ('{"code":100410,"msg":"请稍后重试"}', True),
        ("Too many requests", True),
        ("100410", True),
        ("109429 over 10 error", False),
        ("random", False),
    ],
)
def test_is_too_many_requests_error(msg, expected):
    assert bs._is_too_many_requests_error(Exception(msg)) is expected


def test_retry_sleep_seconds_default():
    assert bs._retry_sleep_seconds(Exception("other")) == 5.0


def test_retry_sleep_seconds_109429_without_ts():
    assert bs._retry_sleep_seconds(Exception("109429 over 10 error")) == 60.0


def test_retry_sleep_seconds_109429_with_future_ts():
    future_ms = int((bs.time.time() + 120) * 1000)
    wait = bs._retry_sleep_seconds(
        Exception(f"109429 can retry after time: {future_ms}")
    )
    assert 5.0 <= wait <= 15 * 60


def test_fetch_ohlcv_success():
    ex = MagicMock()
    ex.fetch_ohlcv.return_value = [[1, 1, 1, 1, 1, 1]]
    with patch("bingx_scanner.rate_limit_sleep"):
        out = bs._fetch_ohlcv_with_retry(ex, "BTC/USDT:USDT", "1h")
    assert out == [[1, 1, 1, 1, 1, 1]]


def test_fetch_ohlcv_pause_raises():
    ex = MagicMock()
    ex.fetch_ohlcv.side_effect = ccxt.ExchangeError("is pause 109415")
    with pytest.raises(bs.MarketPausedError):
        bs._fetch_ohlcv_with_retry(ex, "X/USDT:USDT", "1h")


def test_fetch_ohlcv_100410_retries_once_then_ok():
    ex = MagicMock()
    ex.fetch_ohlcv.side_effect = [
        ccxt.ExchangeError('{"code":100410,"msg":"请稍后重试"}'),
        [[2, 2, 2, 2, 2, 2]],
    ]
    with patch("bingx_scanner.rate_limit_sleep"), patch(
        "bingx_scanner.time.sleep"
    ) as slept:
        out = bs._fetch_ohlcv_with_retry(ex, "BTC/USDT:USDT", "1h")
    assert out == [[2, 2, 2, 2, 2, 2]]
    assert ex.fetch_ohlcv.call_count == 2
    slept.assert_called_with(2)


def test_fetch_ohlcv_100410_twice_returns_none(capsys):
    ex = MagicMock()
    ex.fetch_ohlcv.side_effect = [
        ccxt.ExchangeError("100410 Too many requests"),
        ccxt.ExchangeError("100410 Too many requests"),
    ]
    with patch("bingx_scanner.rate_limit_sleep"), patch("bingx_scanner.time.sleep"):
        out = bs._fetch_ohlcv_with_retry(ex, "ETH/USDT:USDT", "4h")
    assert out is None
    assert ex.fetch_ohlcv.call_count == 2
    err = capsys.readouterr().out
    assert "[warn] rate limit retry failed: ETH/USDT:USDT 4h" in err


def test_global_rps_limit_default_is_five():
    assert bs.GLOBAL_RPS_LIMIT == 5


def test_symbol_to_filename():
    assert bs._symbol_to_filename("BTC/USDT:USDT", "1h") == "BTC_USDT_USDT_1h.csv"


def test_csv_path(tmp_path, monkeypatch):
    monkeypatch.setattr(bs, "DATA_DIR", tmp_path)
    path = bs._csv_path("ETH/USDT:USDT", "4h")
    assert path == tmp_path / "ETH_USDT_USDT_4h.csv"


def test_ohlcv_to_dataframe():
    rows = [[1_700_000_000_000, 1.0, 2.0, 0.5, 1.5, 10.0]]
    df = bs._ohlcv_to_dataframe(rows)
    assert list(df.columns) == ["timestamp", "open", "high", "low", "close", "volume"]
    assert df["close"].iloc[0] == 1.5
    assert df["timestamp"].dt.tz is not None


def test_normalize_ts_naive_and_aware():
    ts = pd.date_range("2024-01-01", periods=2, freq="h")
    df = pd.DataFrame({"timestamp": ts, "close": [1, 2]})
    out = bs._normalize_ts(df)
    assert str(out["timestamp"].dt.tz) == "UTC"

    ts2 = pd.date_range("2024-01-01", periods=2, freq="h", tz="Europe/Moscow")
    df2 = pd.DataFrame({"timestamp": ts2, "close": [1, 2]})
    out2 = bs._normalize_ts(df2)
    assert str(out2["timestamp"].dt.tz) == "UTC"


def test_pair_from_symbol():
    assert bs._pair_from_symbol("BTC/USDT:USDT") == ("BTC", "USDT")
    assert bs._pair_from_symbol("ETH/USDT") == ("ETH", "USDT")


def test_tradingview_bingx_url():
    url = bs._tradingview_bingx_url("EWZS/USDT:USDT")
    assert url == "https://www.tradingview.com/symbols/EWZSUSDT.P/?exchange=BINGX"
    assert "exchange=BINGX" in bs._tradingview_bingx_url("BTC/USDT:USDT")


def test_format_msk_time_variants():
    assert bs._format_msk_time(None) == "n/a"
    assert "(МСК)" in bs._format_msk_time(1_700_000_000)
    assert "(МСК)" in bs._format_msk_time(1_700_000_000_000)
    dt = datetime(2024, 1, 1, 12, 0, tzinfo=timezone.utc)
    assert bs._format_msk_time(dt) == "2024-01-01 15:00:00 (МСК)"
    ts = pd.Timestamp("2024-01-01 12:00:00", tz="UTC")
    assert "15:00:00" in bs._format_msk_time(ts)


def test_print_signal(capsys):
    bs._print_signal(
        {
            "is_sniper": True,
            "signal_type": "SMS",
            "symbol": "BTC/USDT:USDT",
            "direction": "bullish",
            "entry": 1.0,
            "stop": 0.9,
            "tp": 1.1,
            "trend_1d": "bullish",
            "trend_4h": "bullish",
            "trend_1h": "bullish",
            "timestamp": "t",
        }
    )
    assert "СНАЙПЕР" in capsys.readouterr().out
