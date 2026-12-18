"""Юнит-тесты вспомогательных функций bingx_scanner."""

from __future__ import annotations

import os
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import ccxt
import pandas as pd
import pytest

import bingx_scanner as bs

_OHLCV_OK = [[1, 1, 1, 1, 1, 1]]
_ERR_100410 = ccxt.ExchangeError("100410 Too many requests")
_ERR_100410_OP = ccxt.OperationFailed(
    'bingx {"code":100410,"msg":"Too many requests, please retry later"}'
)


def test_rate_limit_sleep():
    with patch("bingx_scanner.time.sleep") as sleep:
        bs.rate_limit_sleep()
        sleep.assert_called_once()
        expected = 1.0 / bs.GLOBAL_RPS_LIMIT
        assert abs(sleep.call_args[0][0] - expected) < 1e-9
        if bs.GLOBAL_RPS_LIMIT == 4:
            assert abs(sleep.call_args[0][0] - 0.25) < 1e-9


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
    with patch("bingx_scanner.rate_limit_sleep") as rls, patch(
        "bingx_scanner.time.sleep"
    ) as slept:
        out = bs._fetch_ohlcv_with_retry(ex, "BTC/USDT:USDT", "1h")
    assert out == [[1, 1, 1, 1, 1, 1]]
    rls.assert_called_once()
    slept.assert_not_called()


def test_fetch_ohlcv_pause_raises():
    ex = MagicMock()
    ex.fetch_ohlcv.side_effect = ccxt.ExchangeError("is pause 109415")
    with pytest.raises(bs.MarketPausedError):
        bs._fetch_ohlcv_with_retry(ex, "X/USDT:USDT", "1h")


def test_fetch_ohlcv_100410_twice_then_ok():
    """100410 ×2 + успех → данные, sleep 2 раза (2+jitter, 4+jitter)."""
    ex = MagicMock()
    ok = [[2, 2, 2, 2, 2, 2]]
    ex.fetch_ohlcv.side_effect = [
        ccxt.ExchangeError('{"code":100410,"msg":"请稍后重试"}'),
        _ERR_100410,
        ok,
    ]
    with patch("bingx_scanner.rate_limit_sleep"), patch(
        "bingx_scanner.time.sleep"
    ) as slept:
        out = bs._fetch_ohlcv_with_retry(ex, "BTC/USDT:USDT", "1h")
    assert out == ok
    assert ex.fetch_ohlcv.call_count == 3
    assert slept.call_count == 2
    s1, s2 = (c[0][0] for c in slept.call_args_list)
    assert 2.0 <= s1 <= 3.0
    assert 4.0 <= s2 <= 5.0


def test_fetch_ohlcv_100410_four_times_returns_none(capsys):
    """100410 ×4 → None, 3 sleep (2+jitter, 4+jitter, 8+jitter)."""
    ex = MagicMock()
    ex.fetch_ohlcv.side_effect = [_ERR_100410, _ERR_100410, _ERR_100410, _ERR_100410]
    with patch("bingx_scanner.rate_limit_sleep"), patch(
        "bingx_scanner.time.sleep"
    ) as slept:
        out = bs._fetch_ohlcv_with_retry(ex, "ETH/USDT:USDT", "4h")
    assert out is None
    assert ex.fetch_ohlcv.call_count == 4
    assert slept.call_count == 3
    s1, s2, s3 = (c[0][0] for c in slept.call_args_list)
    assert 2.0 <= s1 <= 3.0
    assert 4.0 <= s2 <= 5.0
    assert 8.0 <= s3 <= 9.0
    out_log = capsys.readouterr().out
    assert "[info] rate limit retry 1/3 sleep " in out_log
    assert "[info] rate limit retry 2/3 sleep " in out_log
    assert "[info] rate limit retry 3/3 sleep " in out_log
    assert "[warn] rate limit retry failed after 3 retries: ETH/USDT:USDT 4h" in out_log
    assert "повтор 1/1" not in out_log
    assert "пауза 2 сек" not in out_log


def test_fetch_ohlcv_100410_operation_failed_backoff(capsys):
    """VPS: BingX 100410 приходит как OperationFailed → тот же backoff 2→4→8."""
    assert bs._is_too_many_requests_error(_ERR_100410_OP) is True
    ex = MagicMock()
    ex.fetch_ohlcv.side_effect = [
        _ERR_100410_OP,
        _ERR_100410_OP,
        _ERR_100410_OP,
        _ERR_100410_OP,
    ]
    with patch("bingx_scanner.rate_limit_sleep"), patch(
        "bingx_scanner.time.sleep"
    ) as slept:
        out = bs._fetch_ohlcv_with_retry(ex, "ATOM/USDT:USDT", "1h")
    assert out is None
    assert ex.fetch_ohlcv.call_count == 4
    assert slept.call_count == 3
    s1, s2, s3 = (c[0][0] for c in slept.call_args_list)
    assert 2.0 <= s1 <= 3.0
    assert 4.0 <= s2 <= 5.0
    assert 8.0 <= s3 <= 9.0
    out_log = capsys.readouterr().out
    assert "[info] rate limit retry 1/3 sleep " in out_log
    assert "[info] rate limit retry 2/3 sleep " in out_log
    assert "[info] rate limit retry 3/3 sleep " in out_log
    assert (
        "[warn] rate limit retry failed after 3 retries: ATOM/USDT:USDT 1h"
        in out_log
    )
    assert "[debug]" not in out_log


def test_fetch_ohlcv_100410_jitter_uses_uniform(monkeypatch):
    sleeps: list[float] = []
    monkeypatch.setattr(bs.random, "uniform", lambda a, b: 0.73)
    ex = MagicMock()
    ex.fetch_ohlcv.side_effect = [_ERR_100410, _ERR_100410, _ERR_100410, _OHLCV_OK]
    with patch("bingx_scanner.rate_limit_sleep"), patch(
        "bingx_scanner.time.sleep", side_effect=lambda s: sleeps.append(s)
    ):
        out = bs._fetch_ohlcv_with_retry(ex, "BTC/USDT:USDT", "1h")
    assert out == _OHLCV_OK
    assert sleeps == [2.73, 4.73, 8.73]


def test_fetch_ohlcv_109429_keeps_old_retry_path(capsys):
    """109429 — не 100410: старый _retry_sleep_seconds, без backoff 2→4→8."""
    ex = MagicMock()
    ex.fetch_ohlcv.side_effect = [
        ccxt.ExchangeError("109429 over 10 error"),
        _OHLCV_OK,
    ]
    with patch("bingx_scanner.rate_limit_sleep"), patch(
        "bingx_scanner.time.sleep"
    ) as slept, patch("bingx_scanner.random.uniform") as uni:
        out = bs._fetch_ohlcv_with_retry(ex, "BTC/USDT:USDT", "1h")
    assert out == _OHLCV_OK
    uni.assert_not_called()
    slept.assert_called_once_with(60.0)
    log = capsys.readouterr().out
    assert "временная ошибка API" in log
    assert "[info] rate limit retry" not in log


def test_fetch_ohlcv_rate_limit_exceeded_sleeps_five():
    ex = MagicMock()
    ex.fetch_ohlcv.side_effect = [
        ccxt.RateLimitExceeded("slow"),
        _OHLCV_OK,
    ]
    with patch("bingx_scanner.rate_limit_sleep"), patch(
        "bingx_scanner.time.sleep"
    ) as slept:
        out = bs._fetch_ohlcv_with_retry(ex, "BTC/USDT:USDT", "1h")
    assert out == _OHLCV_OK
    slept.assert_called_with(5)


def test_fetch_ohlcv_request_timeout_once_then_ok(capsys):
    """RequestTimeout ×1 + успех → данные, 1 sleep ровно 2.0, без backoff 100410."""
    ex = MagicMock()
    ex.fetch_ohlcv.side_effect = [
        ccxt.RequestTimeout("bingx GET klines timeout"),
        _OHLCV_OK,
    ]
    with patch("bingx_scanner.rate_limit_sleep"), patch(
        "bingx_scanner.time.sleep"
    ) as slept:
        out = bs._fetch_ohlcv_with_retry(ex, "NCSKXLP2USD/USDT:USDT", "1h")
    assert out == _OHLCV_OK
    assert ex.fetch_ohlcv.call_count == 2
    slept.assert_called_once_with(2)
    out_log = capsys.readouterr().out
    assert (
        "[info] request timeout retry 1/1 sleep 2s: NCSKXLP2USD/USDT:USDT 1h"
        in out_log
    )
    assert "[info] rate limit retry" not in out_log


def test_fetch_ohlcv_request_timeout_twice_raises(capsys):
    """RequestTimeout ×2 → raise, 2 fetch, 1 sleep 2s, без backoff."""
    ex = MagicMock()
    err = ccxt.RequestTimeout("bingx GET klines timeout")
    ex.fetch_ohlcv.side_effect = [err, err]
    with patch("bingx_scanner.rate_limit_sleep"), patch(
        "bingx_scanner.time.sleep"
    ) as slept:
        with pytest.raises(ccxt.RequestTimeout):
            bs._fetch_ohlcv_with_retry(ex, "NCSKXLP2USD/USDT:USDT", "1h")
    assert ex.fetch_ohlcv.call_count == 2
    slept.assert_called_once_with(2)
    out_log = capsys.readouterr().out
    assert (
        "[info] request timeout retry 1/1 sleep 2s: NCSKXLP2USD/USDT:USDT 1h"
        in out_log
    )
    assert "[info] rate limit retry" not in out_log


def test_fetch_ohlcv_ddos_protection_sleeps_five():
    ex = MagicMock()
    ex.fetch_ohlcv.side_effect = [
        ccxt.DDoSProtection("ddos"),
        _OHLCV_OK,
    ]
    with patch("bingx_scanner.rate_limit_sleep"), patch(
        "bingx_scanner.time.sleep"
    ) as slept:
        out = bs._fetch_ohlcv_with_retry(ex, "BTC/USDT:USDT", "1h")
    assert out == _OHLCV_OK
    slept.assert_called_with(5)


def test_global_rps_limit_default_is_four():
    raw = os.getenv("GLOBAL_RPS_LIMIT")
    if raw is None or str(raw).strip() == "":
        assert bs.GLOBAL_RPS_LIMIT == 4
    else:
        assert bs.GLOBAL_RPS_LIMIT == max(1, int(str(raw).strip()))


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
