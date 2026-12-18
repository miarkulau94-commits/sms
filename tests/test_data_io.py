"""Тесты загрузки/обновления CSV и списка рынков."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import ccxt
import pandas as pd
import pytest

import bingx_scanner as bs


def test_get_all_usdt_futures_filters():
    ex = MagicMock()
    ex.load_markets.return_value = {
        "BTC/USDT:USDT": {
            "active": True,
            "swap": True,
            "type": "swap",
            "quote": "USDT",
            "linear": True,
        },
        "ETH/USDT:USDT": {
            "active": False,
            "swap": True,
            "quote": "USDT",
            "linear": True,
        },
        "XRP/USD:USD": {
            "active": True,
            "swap": True,
            "quote": "USD",
            "linear": True,
        },
        "SOL/USDT:USDT": {
            "active": True,
            "swap": True,
            "type": "swap",
            "quote": "USDT",
            "linear": True,
        },
    }
    with patch("bingx_scanner.rate_limit_sleep"):
        symbols = bs.get_all_usdt_futures(ex)
    assert symbols == ["BTC/USDT:USDT", "SOL/USDT:USDT"]


def test_get_all_usdt_futures_error():
    ex = MagicMock()
    ex.load_markets.side_effect = RuntimeError("boom")
    assert bs.get_all_usdt_futures(ex) == []


def test_download_initial_data_saves_csv(tmp_path, monkeypatch):
    monkeypatch.setattr(bs, "DATA_DIR", tmp_path)
    ex = MagicMock()
    now = 1_700_000_000_000
    ex.milliseconds.return_value = now
    tf_ms = bs.TIMEFRAME_MS["1h"]
    # закрытые свечи: ts <= now - tf_ms
    closed = now - tf_ms - 1000
    rows = [
        [closed - i * tf_ms, 1, 2, 0.5, 1.5, 10]
        for i in range(5, 0, -1)
    ]
    with patch("bingx_scanner._fetch_ohlcv_with_retry", return_value=rows):
        df = bs.download_initial_data("BTC/USDT:USDT", timeframe="1h", days=1, exchange=ex)
    assert df is not None
    assert not df.empty
    assert (tmp_path / "BTC_USDT_USDT_1h.csv").exists()


def test_download_initial_data_pause_propagates(tmp_path, monkeypatch):
    monkeypatch.setattr(bs, "DATA_DIR", tmp_path)
    ex = MagicMock()
    ex.milliseconds.return_value = 1_700_000_000_000
    with patch(
        "bingx_scanner._fetch_ohlcv_with_retry",
        side_effect=bs.MarketPausedError("paused"),
    ):
        with pytest.raises(bs.MarketPausedError):
            bs.download_initial_data("X/USDT:USDT", timeframe="1h", exchange=ex)


def test_download_invalid_timeframe():
    with pytest.raises(ValueError):
        bs.download_initial_data("BTC/USDT:USDT", timeframe="2h")


def test_update_data_bootstraps_when_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(bs, "DATA_DIR", tmp_path)
    ex = MagicMock()
    fake = pd.DataFrame(
        {
            "timestamp": pd.date_range("2024-01-01", periods=3, freq="h", tz="UTC"),
            "open": [1, 1, 1],
            "high": [2, 2, 2],
            "low": [0.5, 0.5, 0.5],
            "close": [1.5, 1.5, 1.5],
            "volume": [10, 10, 10],
        }
    )
    with patch("bingx_scanner.download_initial_data", return_value=fake) as dl:
        out = bs.update_data("AAA/USDT:USDT", timeframe="1h", exchange=ex)
    assert out is fake
    dl.assert_called_once()


def test_update_data_merges_new_rows(tmp_path, monkeypatch):
    monkeypatch.setattr(bs, "DATA_DIR", tmp_path)
    path = tmp_path / "BTC_USDT_USDT_1h.csv"
    base_ts = pd.Timestamp("2024-01-01", tz="UTC")
    df0 = pd.DataFrame(
        {
            "timestamp": [base_ts, base_ts + pd.Timedelta(hours=1)],
            "open": [1.0, 1.1],
            "high": [1.2, 1.3],
            "low": [0.9, 1.0],
            "close": [1.1, 1.2],
            "volume": [10.0, 11.0],
        }
    )
    df0.to_csv(path, index=False)

    ex = MagicMock()
    # now так, что последняя свеча закрыта
    last_ms = int((base_ts + pd.Timedelta(hours=1)).timestamp() * 1000)
    tf_ms = bs.TIMEFRAME_MS["1h"]
    ex.milliseconds.return_value = last_ms + tf_ms + 10
    new_ts = last_ms + tf_ms
    new_rows = [[new_ts, 1.2, 1.4, 1.1, 1.3, 12.0]]

    with patch("bingx_scanner._fetch_ohlcv_with_retry", return_value=new_rows), patch(
        "bingx_scanner.rate_limit_sleep"
    ):
        out = bs.update_data("BTC/USDT:USDT", timeframe="1h", exchange=ex)
    assert out is not None
    assert len(out) >= 2


def test_delete_symbol_csvs(tmp_path, monkeypatch):
    monkeypatch.setattr(bs, "DATA_DIR", tmp_path)
    for tf in bs.TIMEFRAMES:
        (tmp_path / f"BTC_USDT_USDT_{tf}.csv").write_text("x", encoding="utf-8")
    bs._delete_symbol_csvs("BTC/USDT:USDT")
    assert list(tmp_path.glob("*.csv")) == []


def test_update_data_4h_uses_fresh_csv_cache(tmp_path, monkeypatch):
    """Свежий 4h CSV — без fetch_ohlcv (режет 100410 на часовом скане)."""
    monkeypatch.setattr(bs, "DATA_DIR", tmp_path)
    path = tmp_path / "BTC_USDT_USDT_4h.csv"
    base_ts = pd.Timestamp("2024-01-01", tz="UTC")
    df0 = pd.DataFrame(
        {
            "timestamp": [base_ts, base_ts + pd.Timedelta(hours=4)],
            "open": [1.0, 1.1],
            "high": [1.2, 1.3],
            "low": [0.9, 1.0],
            "close": [1.1, 1.2],
            "volume": [10.0, 11.0],
        }
    )
    df0.to_csv(path, index=False)
    ex = MagicMock()
    with patch("bingx_scanner._fetch_ohlcv_with_retry") as fetch:
        out = bs.update_data("BTC/USDT:USDT", timeframe="4h", exchange=ex)
    assert out is not None
    assert len(out) == 2
    fetch.assert_not_called()


def test_update_data_error_log_includes_exception_type(tmp_path, monkeypatch, capsys):
    """Не-100410 ошибка: [ошибка] update_data содержит type(exc).__name__."""
    monkeypatch.setattr(bs, "DATA_DIR", tmp_path)
    path = tmp_path / "BTC_USDT_USDT_1h.csv"
    base_ts = pd.Timestamp("2024-01-01", tz="UTC")
    df0 = pd.DataFrame(
        {
            "timestamp": [base_ts, base_ts + pd.Timedelta(hours=1)],
            "open": [1.0, 1.1],
            "high": [1.2, 1.3],
            "low": [0.9, 1.0],
            "close": [1.1, 1.2],
            "volume": [10.0, 11.0],
        }
    )
    df0.to_csv(path, index=False)
    last_ms = int((base_ts + pd.Timedelta(hours=1)).timestamp() * 1000)
    tf_ms = bs.TIMEFRAME_MS["1h"]
    ex = MagicMock()
    ex.milliseconds.return_value = last_ms + tf_ms + 10
    # NetworkError без 100410: ловится OperationFailed-веткой и пробрасывается
    ex.fetch_ohlcv.side_effect = ccxt.NetworkError("connection reset")
    with patch("bingx_scanner.rate_limit_sleep"):
        out = bs.update_data("BTC/USDT:USDT", timeframe="1h", exchange=ex)
    assert out is None
    log = capsys.readouterr().out
    assert "[ошибка] update_data(BTC/USDT:USDT, 1h): NetworkError:" in log
    assert "[debug]" not in log


def test_update_data_request_timeout_twice_returns_none(
    tmp_path, monkeypatch, capsys
):
    """2× RequestTimeout через update_data → None и лог RequestTimeout."""
    monkeypatch.setattr(bs, "DATA_DIR", tmp_path)
    path = tmp_path / "BTC_USDT_USDT_1h.csv"
    base_ts = pd.Timestamp("2024-01-01", tz="UTC")
    df0 = pd.DataFrame(
        {
            "timestamp": [base_ts, base_ts + pd.Timedelta(hours=1)],
            "open": [1.0, 1.1],
            "high": [1.2, 1.3],
            "low": [0.9, 1.0],
            "close": [1.1, 1.2],
            "volume": [10.0, 11.0],
        }
    )
    df0.to_csv(path, index=False)
    last_ms = int((base_ts + pd.Timedelta(hours=1)).timestamp() * 1000)
    tf_ms = bs.TIMEFRAME_MS["1h"]
    ex = MagicMock()
    ex.milliseconds.return_value = last_ms + tf_ms + 10
    ex.fetch_ohlcv.side_effect = ccxt.RequestTimeout(
        "bingx GET https://open-api.bingx.com/openApi/swap/v3/quote/klines timeout"
    )
    with patch("bingx_scanner.rate_limit_sleep"), patch("bingx_scanner.time.sleep"):
        out = bs.update_data("BTC/USDT:USDT", timeframe="1h", exchange=ex)
    assert out is None
    assert ex.fetch_ohlcv.call_count == 2
    log = capsys.readouterr().out
    assert "[info] request timeout retry 1/1 sleep 2s: BTC/USDT:USDT 1h" in log
    assert "[ошибка] update_data(BTC/USDT:USDT, 1h): RequestTimeout:" in log
    assert "[info] rate limit retry" not in log

    import pause_cache as pc

    monkeypatch.setattr(pc, "PAUSE_CACHE_PATH", tmp_path / "pause_cache.json")
    with patch(
        "bingx_scanner.get_all_usdt_futures", return_value=["BTC/USDT:USDT"]
    ), patch("bingx_scanner.update_data", return_value=None), patch(
        "bingx_scanner.rate_limit_sleep"
    ), patch("bingx_scanner.load_bot_settings", return_value={
        "paused": False,
        "signal_tfs": ["1h"],
        "pivot_left": 10,
        "pivot_right": 1,
    }):
        bs.scan_all_markets(ex)
    skip_log = capsys.readouterr().out
    assert "[skip] неполные данные (CSV сохранены): BTC/USDT:USDT" in skip_log
