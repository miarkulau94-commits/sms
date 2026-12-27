"""
Глобальные юнит-тесты / smoke по всему проекту.
Проверяют импорты, публичный API и сквозные сценарии с моками.
"""

from __future__ import annotations

import inspect
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import ccxt
import pandas as pd
import pytest

import alert_memory as am
import bingx_scanner as bs
import send_history
import test_history
from tests.conftest import make_ohlcv


# ---------------------------------------------------------------------------
# Модули и публичный API
# ---------------------------------------------------------------------------

REQUIRED_SCANNER_FUNCS = [
    "rate_limit_sleep",
    "_make_exchange",
    "_is_pause_error",
    "_is_retryable_api_error",
    "_is_too_many_requests_error",
    "_retry_sleep_seconds",
    "_fetch_ohlcv_with_retry",
    "_env_int",
    "_symbol_to_filename",
    "_csv_path",
    "_ohlcv_to_dataframe",
    "_normalize_ts",
    "get_all_usdt_futures",
    "download_initial_data",
    "update_data",
    "_delete_symbol_csvs",
    "find_pivots",
    "get_trend",
    "find_sms_signals",
    "find_ote_signals",
    "find_breaker_signals",
    "check_wick_volume",
    "_timestamp_to_ms",
    "_find_pivot_idx_by_timestamp",
    "_print_signal",
    "_pair_from_symbol",
    "_tradingview_bingx_url",
    "scan_all_markets",
    "_format_msk_time",
    "send_telegram_alert",
    "_fmt_price",
    "_fmt_funding_pct",
    "seconds_until_next_hourly_candle",
    "seconds_until_next_tf_candle",
    "seconds_until_next_selected_candles",
    "_floor_to_tf",
    "normalize_signal_tfs",
    "normalize_pivot_left",
    "normalize_pivot_right",
    "normalize_max_entry_deviation_pct",
    "normalize_alert_filter",
    "alert_filter_label",
    "signal_passes_alert_filter",
    "scan_cadence_tf",
    "data_tfs_needed",
    "normalize_tp_rr",
    "normalize_stop_buffer_pct",
    "normalize_wick_vol_min",
    "normalize_wick_vol_strong",
    "wick_vol_pair_valid",
    "normalize_min_rr_fact",
    "normalize_tp_barrier_buffer",
    "normalize_use_tp_barriers",
    "normalize_use_day_open_barrier",
    "find_tp_barrier",
    "adjust_tp_for_barrier",
    "_env_float",
    "levels_from_structure",
    "entry_deviation_exceeded",
    "sniper_quality_enabled",
    "effective_signal_tfs",
    "trend_strength_1d",
    "entry_deviation_pct",
    "live_deviation_too_small",
    "fetch_last_price",
    "fetch_funding_rate_pct",
    "_default_settings",
    "_default_max_entry_deviation_pct",
    "_env_max_entry_deviation_frac",
    "load_bot_settings",
    "save_bot_settings",
    "is_sniper_signal",
    "interruptible_sleep",
    "request_wake",
    "_authorized_chat",
    "_normalize_command",
    "set_bot_menu_commands",
    "_tg_api",
    "_tg_send",
    "_tg_edit",
    "_tg_answer_callback",
    "_remove_reply_keyboard",
    "_confirm_keyboard",
    "_mode_pick_keyboard",
    "_alerts_pick_keyboard",
    "_pivot_left_keyboard",
    "_pivot_right_keyboard",
    "_settings_status_text",
    "_help_text",
    "_new_confirm_token",
    "_ask_confirm",
    "_ask_pivots_confirm",
    "_start_pivots_setup",
    "_apply_confirmed_action",
    "handle_telegram_message",
    "handle_telegram_callback",
    "process_telegram_updates",
    "telegram_control_loop",
    "run_bot",
]


def test_all_modules_importable():
    assert bs is not None
    assert send_history is not None
    assert test_history is not None


def test_scanner_public_api_complete():
    missing = [n for n in REQUIRED_SCANNER_FUNCS if not callable(getattr(bs, n, None))]
    assert missing == [], f"Нет функций: {missing}"


def test_market_paused_error_is_exception():
    with pytest.raises(bs.MarketPausedError):
        raise bs.MarketPausedError("paused")


def test_constants_defined():
    assert bs.TIMEFRAMES == ("1h", "4h", "1d")
    assert "1h" in bs.TIMEFRAME_MS
    assert bs.GLOBAL_RPS_LIMIT == 4
    assert bs.BOOTSTRAP_DAYS["1h"] > 0
    assert bs.DEFAULT_PIVOT_LEFT == 10
    assert bs.DEFAULT_PIVOT_RIGHT == 1
    assert bs.DEFAULT_BOT_SETTINGS["signal_tfs"] == ["1h", "4h"]
    assert bs.DEFAULT_BOT_SETTINGS["sniper_sms_only"] is True
    assert bs.DEFAULT_BOT_SETTINGS["alert_filter"] == bs.ALERT_FILTER_SNIPER
    assert bs.DEFAULT_BOT_SETTINGS["pivot_left"] == 10
    assert "pivots" in {c["command"] for c in bs.BOT_MENU_COMMANDS}


# ---------------------------------------------------------------------------
# Сигналы: детерминированные сценарии
# ---------------------------------------------------------------------------

def _wide_range_df(n: int = 60) -> pd.DataFrame:
    """Ряд с широким ренджем (>2.5%) для Breakout-фильтров."""
    ts = pd.date_range("2024-01-01", periods=n, freq="h", tz="UTC")
    # плавный рост ~10% за окно
    close = [100 + i * 0.2 for i in range(n)]
    return pd.DataFrame(
        {
            "timestamp": ts,
            "open": [c - 0.1 for c in close],
            "high": [c + 3.0 for c in close],
            "low": [c - 3.0 for c in close],
            "close": close,
            "volume": [5000.0] * n,
        }
    )


def test_find_sms_only_last_requires_confirm_on_last_bar():
    """only_last=True: confirm на предпоследней свече — сигнала нет."""
    n = 40
    ts = pd.date_range("2024-01-01", periods=n, freq="h", tz="UTC")
    high = [10.0] * n
    low = [9.0] * n
    close = [9.5] * n
    vol = [100.0] * n
    # HH then LH: pivots with left=right=2 → peaks at 10, 18, 26
    for i, h in [(10, 12.0), (18, 14.0), (26, 13.0)]:
        high[i] = h
        for j in range(i - 2, i + 3):
            if 0 <= j < n and j != i:
                high[j] = min(high[j], h - 1.0)
        close[i] = h - 0.2
        vol[i] = 5000.0
    df = pd.DataFrame(
        {
            "timestamp": ts,
            "open": close,
            "high": high,
            "low": low,
            "close": close,
            "volume": vol,
        }
    )
    # обрежем так, чтобы confirm пивота 26 (26+2=28) был penultimate, не last
    cut = df.iloc[:30].reset_index(drop=True)  # last idx=29, confirm=28 → n-2
    assert bs.find_sms_signals(cut, left=2, right=2, only_last=True) == []
    # penultimate всё ещё ловится без only_last (старое поведение «догоняло» 4h каждый час)
    assert bs.find_sms_signals(cut, left=2, right=2, only_last=False)
    # когда confirm == last — сигнал есть
    cut2 = df.iloc[:29].reset_index(drop=True)  # last idx=28 = confirm
    out = bs.find_sms_signals(cut2, left=2, right=2, only_last=True)
    assert len(out) >= 1
    assert out[0]["direction"] == "bearish"


def test_find_sms_bearish_pattern_only_last_false():
    """HH затем LH с высоким объёмом → медвежий SMS при only_last=False."""
    n = 40
    ts = pd.date_range("2024-01-01", periods=n, freq="h", tz="UTC")
    high = [10.0] * n
    low = [9.0] * n
    close = [9.5] * n
    # пивоты left=right=2: кандидаты на i=5,12,19,26,33
    # h0=12, h1=18 (HH), h2=14 (LH)
    for i, h in ((5, 12.0), (12, 18.0), (19, 14.0), (26, 11.0), (33, 10.5)):
        high[i] = h
        for j in range(i - 2, i + 3):
            if 0 <= j < n and j != i:
                high[j] = min(high[j], h - 2)
    vol = [100.0] * n
    vol[19] = 10_000.0  # объём на h2
    df = pd.DataFrame(
        {
            "timestamp": ts,
            "open": close,
            "high": high,
            "low": low,
            "close": close,
            "volume": vol,
        }
    )
    sigs = bs.find_sms_signals(df, symbol="T/USDT:USDT", left=2, right=2, only_last=False)
    bear = [s for s in sigs if s["direction"] == "bearish"]
    assert bear, "ожидался медвежий SMS"
    assert bear[-1]["signal_type"] == "SMS"
    assert bear[-1]["stop"] > bear[-1]["entry"]
    assert bear[-1]["tp"] < bear[-1]["entry"]


def test_find_sms_bullish_pattern_only_last_false():
    n = 40
    ts = pd.date_range("2024-01-01", periods=n, freq="h", tz="UTC")
    high = [11.0] * n
    low = [10.0] * n
    close = [10.5] * n
    for i, l in ((5, 8.0), (12, 5.0), (19, 7.0), (26, 9.0), (33, 9.5)):
        low[i] = l
        for j in range(i - 2, i + 3):
            if 0 <= j < n and j != i:
                low[j] = max(low[j], l + 2)
    vol = [100.0] * n
    vol[19] = 10_000.0
    df = pd.DataFrame(
        {
            "timestamp": ts,
            "open": close,
            "high": high,
            "low": low,
            "close": close,
            "volume": vol,
        }
    )
    sigs = bs.find_sms_signals(df, symbol="T/USDT:USDT", left=2, right=2, only_last=False)
    bull = [s for s in sigs if s["direction"] == "bullish"]
    assert bull, "ожидался бычий SMS"
    assert bull[-1]["tp"] > bull[-1]["entry"]


def test_find_breaker_returns_structure_when_possible():
    df = _wide_range_df(80)
    out = bs.find_breaker_signals(df, symbol="W/USDT:USDT", only_last=False)
    assert isinstance(out, list)
    for s in out:
        assert s["signal_type"] == "Breakout"
        assert s["direction"] in ("bullish", "bearish")
        assert s["entry"] > 0 and s["stop"] > 0 and s["tp"] > 0


def test_find_ote_only_last_false_on_long_df():
    df = make_ohlcv(n=120, seed=7)
    out = bs.find_ote_signals(df, symbol="O/USDT:USDT", only_last=False, left=3, right=3)
    assert isinstance(out, list)


def test_get_trend_bullish_deterministic():
    n = 30
    highs = [10.0] * n
    lows = [9.0] * n
    for i, h in ((5, 12.0), (12, 15.0), (19, 18.0)):
        highs[i] = h
        for j in range(i - 2, i + 3):
            if 0 <= j < n and j != i:
                highs[j] = min(highs[j], h - 2)
    for i, l in ((5, 7.0), (12, 8.0), (19, 9.0)):
        lows[i] = l
        for j in range(i - 2, i + 3):
            if 0 <= j < n and j != i:
                lows[j] = max(lows[j], l + 2)
    mid = [(h + l) / 2 for h, l in zip(highs, lows)]
    df = pd.DataFrame(
        {
            "timestamp": pd.date_range("2024-01-01", periods=n, freq="h", tz="UTC"),
            "open": mid,
            "high": highs,
            "low": lows,
            "close": mid,
            "volume": [100.0] * n,
        }
    )
    assert bs.get_trend(df, left=2, right=2) == "bullish"


# ---------------------------------------------------------------------------
# API / CSV edge cases
# ---------------------------------------------------------------------------

def test_fetch_ohlcv_rate_limit_then_ok():
    ex = MagicMock()
    ex.fetch_ohlcv.side_effect = [
        ccxt.RateLimitExceeded("slow"),
        [[1, 1, 1, 1, 1, 1]],
    ]
    with patch("bingx_scanner.rate_limit_sleep"), patch(
        "bingx_scanner.time.sleep"
    ) as slept:
        out = bs._fetch_ohlcv_with_retry(ex, "BTC/USDT:USDT", "1h")
    assert out == [[1, 1, 1, 1, 1, 1]]
    assert ex.fetch_ohlcv.call_count == 2
    slept.assert_called_with(5)


def test_download_initial_empty_batch_returns_none(tmp_path, monkeypatch):
    monkeypatch.setattr(bs, "DATA_DIR", tmp_path)
    ex = MagicMock()
    ex.milliseconds.return_value = 1_700_000_000_000
    with patch("bingx_scanner._fetch_ohlcv_with_retry", return_value=[]):
        assert bs.download_initial_data("X/USDT:USDT", timeframe="1h", days=1, exchange=ex) is None


def test_update_data_invalid_timeframe():
    with pytest.raises(ValueError):
        bs.update_data("BTC/USDT:USDT", timeframe="3h")


def test_update_data_no_new_rows_returns_existing(tmp_path, monkeypatch):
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
    last_ms = int((base_ts + pd.Timedelta(hours=1)).timestamp() * 1000)
    tf_ms = bs.TIMEFRAME_MS["1h"]
    ex.milliseconds.return_value = last_ms + tf_ms + 10
    with patch("bingx_scanner._fetch_ohlcv_with_retry", return_value=[]), patch(
        "bingx_scanner.rate_limit_sleep"
    ):
        out = bs.update_data("BTC/USDT:USDT", timeframe="1h", exchange=ex)
    assert out is not None
    assert len(out) == 2


# ---------------------------------------------------------------------------
# Scan / Telegram сквозные
# ---------------------------------------------------------------------------

def test_scan_sends_breakout(monkeypatch):
    monkeypatch.setattr(
        bs,
        "load_bot_settings",
        lambda: {
            "paused": False,
            "signal_tfs": ["1h", "4h"],
            "sniper_sms_only": False,
        },
    )
    df = make_ohlcv(n=60)
    px = float(df["close"].iloc[-1])
    sig = {
        "symbol": "ETH/USDT:USDT",
        "signal_type": "Breakout",
        "direction": "bearish",
        "entry": px,
        "stop": px * 1.01,
        "tp": px * 0.98,
        "timestamp": df["timestamp"].iloc[-1],
        "volume": 1.0,
    }
    with patch("bingx_scanner.get_all_usdt_futures", return_value=["ETH/USDT:USDT"]), patch(
        "bingx_scanner.update_data", return_value=df
    ), patch("bingx_scanner.find_sms_signals", return_value=[]), patch(
        "bingx_scanner.find_breaker_signals", return_value=[sig]
    ), patch("bingx_scanner.get_trend", return_value="bearish"), patch(
        "bingx_scanner.fetch_last_price", return_value=px
    ), patch(
        "bingx_scanner.send_telegram_alert", return_value=True
    ) as send, patch("bingx_scanner.rate_limit_sleep"):
        bs.scan_all_markets(MagicMock())
    send.assert_called_once()
    assert send.call_args[0][0]["signal_type"] == "Breakout"
    assert am.can_send_alert("ETH/USDT:USDT") is False


def test_scan_handles_rate_limit_and_continues(monkeypatch):
    calls = {"n": 0}

    def upd(*_a, **_k):
        calls["n"] += 1
        if calls["n"] == 1:
            raise ccxt.RateLimitExceeded("rl")
        return make_ohlcv(40)

    with patch(
        "bingx_scanner.get_all_usdt_futures",
        return_value=["A/USDT:USDT", "B/USDT:USDT"],
    ), patch("bingx_scanner.update_data", side_effect=upd), patch(
        "bingx_scanner.find_sms_signals", return_value=[]
    ), patch("bingx_scanner.find_breaker_signals", return_value=[]), patch(
        "bingx_scanner.rate_limit_sleep"
    ), patch("bingx_scanner.time.sleep"):
        bs.scan_all_markets(MagicMock())
    assert calls["n"] >= 2


def test_telegram_uses_bingx_url(monkeypatch):
    monkeypatch.setattr(bs, "TELEGRAM_TOKEN", "token")
    monkeypatch.setattr(bs, "TELEGRAM_CHAT_ID", "1")
    resp = MagicMock()
    resp.ok = True
    resp.json.return_value = {"ok": True}
    sig = {
        "symbol": "EWZS/USDT:USDT",
        "signal_type": "SMS",
        "direction": "bullish",
        "entry": 1.0,
        "stop": 0.9,
        "tp": 1.1,
        "timestamp": 1_700_000_000,
        "trend_1d": "bullish",
        "trend_4h": "bullish",
        "trend_1h": "bullish",
        "is_sniper": True,
    }
    with patch("bingx_scanner.requests.post", return_value=resp) as post, patch(
        "bingx_scanner.rate_limit_sleep"
    ):
        assert bs.send_telegram_alert(sig) is True
    url = post.call_args.kwargs["json"]["reply_markup"]["inline_keyboard"][0][0]["url"]
    assert url == "https://www.tradingview.com/symbols/EWZSUSDT.P/?exchange=BINGX"


def test_format_msk_and_sleep_pipeline():
    ts = datetime(2024, 6, 1, 12, 0, tzinfo=timezone.utc)
    assert "15:00:00" in bs._format_msk_time(ts)
    sleep_s = bs.seconds_until_next_hourly_candle(
        now=datetime(2026, 12, 6, 9, 35, 0), buffer_seconds=60
    )
    assert abs(sleep_s - 26 * 60) < 1e-6


# ---------------------------------------------------------------------------
# History scripts API
# ---------------------------------------------------------------------------

def test_history_modules_have_expected_callables():
    assert callable(send_history._symbol_from_csv)
    assert callable(send_history.send_all_history_signals)
    assert callable(test_history._symbol_from_csv)
    assert callable(test_history.main)


def test_scanner_functions_have_doc_or_annotations():
    """Smoke: ключевые функции — callable и принимают ожидаемые kwargs."""
    sig = inspect.signature(bs.find_sms_signals)
    assert "only_last" in sig.parameters
    sig2 = inspect.signature(bs.find_breaker_signals)
    assert "only_last" in sig2.parameters
    sig3 = inspect.signature(bs.seconds_until_next_hourly_candle)
    assert "buffer_seconds" in sig3.parameters
