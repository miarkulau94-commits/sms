"""
Матрица покрытия: все ключевые API модулей проекта должны
существовать и быть smoke-проверяемыми юнит-тестами.
"""

from __future__ import annotations

import inspect
from datetime import datetime
from unittest.mock import MagicMock, patch

import pytest

import bingx_scanner as bs
import send_history
import test_history
from tests.conftest import make_ohlcv


# Полный список «боевых» callables bingx_scanner (без stdlib-реэкспортов)
PROJECT_SCANNER_API = [
    # ядро API / данные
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
    # сигналы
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
    # сон / настройки / снайпер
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
    # Telegram control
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


def test_all_project_scanner_api_exists():
    missing = [n for n in PROJECT_SCANNER_API if not callable(getattr(bs, n, None))]
    assert missing == [], f"Нет API: {missing}"


def test_history_modules_api_exists():
    assert callable(send_history._symbol_from_csv)
    assert callable(send_history.send_all_history_signals)
    assert callable(test_history._symbol_from_csv)
    assert callable(test_history.main)


def test_default_pivots_are_10_and_1():
    assert bs.DEFAULT_PIVOT_LEFT == 10
    assert bs.DEFAULT_PIVOT_RIGHT == 1
    assert bs._default_settings()["pivot_left"] == 10
    assert bs._default_settings()["pivot_right"] == 1
    for name in (
        "find_pivots",
        "get_trend",
        "find_sms_signals",
        "find_ote_signals",
        "find_breaker_signals",
    ):
        params = inspect.signature(getattr(bs, name)).parameters
        assert params["left"].default == 10, name
        assert params["right"].default == 1, name


def test_find_pivots_default_args_need_enough_bars():
    # L=10 R=1 → нужно минимум 12 баров; короткий df → пусто
    df = make_ohlcv(n=11)
    highs, lows = bs.find_pivots(df)  # defaults 10/1
    assert highs == [] and lows == []
    df2 = make_ohlcv(n=40)
    h, l = bs.find_pivots(df2)
    assert isinstance(h, list) and isinstance(l, list)


def test_pivot_keyboards_and_helpers():
    left_kb = bs._pivot_left_keyboard()
    right_kb = bs._pivot_right_keyboard()
    assert any("pl:6" in str(b) for row in left_kb["inline_keyboard"] for b in row)
    assert any("pr:1" in str(b) for row in right_kb["inline_keyboard"] for b in row)
    assert bs._remove_reply_keyboard()["remove_keyboard"] is True
    assert "yes:tok" in str(bs._confirm_keyboard("tok"))


def test_alerts_keyboard_and_wick_helpers_smoke():
    kb = bs._alerts_pick_keyboard()
    flat = str(kb["inline_keyboard"])
    assert f"af:{bs.ALERT_FILTER_SNIPER}" in flat
    assert bs.alert_filter_label(bs.ALERT_FILTER_SNIPER)
    assert bs.normalize_wick_vol_min(20) == pytest.approx(20.0)
    assert bs.normalize_wick_vol_strong(40) == pytest.approx(40.0)
    assert bs._default_settings()["wick_vol_min"] == pytest.approx(bs.DEFAULT_WICK_VOL_MIN)
    assert bs._env_float("__no_such_env__", 7.5) == pytest.approx(7.5)
    assert bs._timestamp_to_ms(1_700_000_000_000) == 1_700_000_000_000


def test_start_pivots_setup_sends_keyboard(monkeypatch):
    monkeypatch.setattr(
        bs,
        "load_bot_settings",
        lambda: {"paused": False, "signal_tfs": ["1h"], "pivot_left": 6, "pivot_right": 1},
    )
    sent = []
    monkeypatch.setattr(
        bs,
        "_tg_send",
        lambda chat_id, text, reply_markup=None: sent.append((text, reply_markup)),
    )
    monkeypatch.setattr(bs, "_pivot_draft", {"99": {"left": 3}})
    bs._start_pivots_setup("99")
    assert "99" not in bs._pivot_draft
    assert "Pivot Left" in sent[0][0]
    assert sent[0][1] is not None


def test_ask_pivots_confirm_uses_confirm(monkeypatch):
    asked = []
    monkeypatch.setattr(
        bs,
        "_ask_confirm",
        lambda chat_id, action, title, payload=None: asked.append((action, payload)),
    )
    bs._ask_pivots_confirm("1", 6, 1)
    assert asked == [("pivots", {"left": 6, "right": 1})]


def test_pivot_cancel_callbacks(monkeypatch):
    monkeypatch.setattr(bs, "TELEGRAM_CHAT_ID", "5")
    monkeypatch.setattr(bs, "_pivot_draft", {"5": {"left": 8}})
    monkeypatch.setattr(bs, "_tg_answer_callback", lambda *a, **k: None)
    edited = []
    monkeypatch.setattr(bs, "_tg_edit", lambda *a, **k: edited.append(a))
    bs.handle_telegram_callback(
        {
            "id": "c",
            "data": "pl:cancel",
            "message": {"chat": {"id": "5"}, "message_id": 1},
        }
    )
    assert "5" not in bs._pivot_draft
    assert edited and "отменена" in str(edited[0][2]).lower()

    monkeypatch.setattr(bs, "_pivot_draft", {"5": {"left": 8}})
    bs.handle_telegram_callback(
        {
            "id": "c2",
            "data": "pr:cancel",
            "message": {"chat": {"id": "5"}, "message_id": 2},
        }
    )
    assert "5" not in bs._pivot_draft


def test_tg_send_edit_answer_call_api(monkeypatch):
    calls = []
    monkeypatch.setattr(bs, "_tg_api", lambda method, payload=None: calls.append((method, payload)) or {"ok": True})
    bs._tg_send(1, "hi", reply_markup={"a": 1})
    bs._tg_edit(1, 2, "bye")
    bs._tg_answer_callback("cid", "ok")
    assert calls[0][0] == "sendMessage"
    assert calls[1][0] == "editMessageText"
    assert calls[2][0] == "answerCallbackQuery"


def test_send_telegram_includes_pivot_line(monkeypatch):
    monkeypatch.setattr(bs, "TELEGRAM_TOKEN", "tok")
    monkeypatch.setattr(bs, "TELEGRAM_CHAT_ID", "1")
    resp = MagicMock()
    resp.ok = True
    resp.json.return_value = {"ok": True}
    sig = {
        "symbol": "BTC/USDT:USDT",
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
        "timeframe": "1h",
        "pivot_left": 6,
        "pivot_right": 1,
    }
    with patch("bingx_scanner.requests.post", return_value=resp) as post, patch(
        "bingx_scanner.rate_limit_sleep"
    ):
        assert bs.send_telegram_alert(sig) is True
    text = post.call_args.kwargs["json"]["text"]
    assert "Pivot: L=6 R=1" in text


def test_bot_menu_commands_include_pivots_and_modes():
    cmds = {c["command"] for c in bs.BOT_MENU_COMMANDS}
    assert {
        "status",
        "stats",
        "pause",
        "resume",
        "mode_1h",
        "mode_4h",
        "mode_1d",
        "mode_1h4h",
        "mode_4h1d",
        "mode_all",
        "alerts",
        "alerts_sniper",
        "alerts_ordinary",
        "alerts_sms",
        "alerts_all",
        "pivots",
        "rr",
        "stop_buf",
        "min_rr",
        "tp_buf",
        "tp_barriers",
        "day_open_barrier",
        "deviation",
        "wick_vol",
        "universe",
        "help",
    } <= cmds
    # визуальные подсказки в description
    assert all(
        any(ch in c["description"] for ch in "📊📈⏸▶️⏱🎯⚠️📨🚀📐💰🛡⚖️🧱🚧🌅📏🔥🌐❓")
        for c in bs.BOT_MENU_COMMANDS
    )


def test_set_bot_menu_refreshes_scopes(monkeypatch):
    monkeypatch.setattr(bs, "TELEGRAM_TOKEN", "tok")
    monkeypatch.setattr(bs, "TELEGRAM_CHAT_ID", "100")
    calls = []
    monkeypatch.setattr(
        bs,
        "_tg_api",
        lambda method, payload=None: calls.append((method, payload or {})) or {"ok": True},
    )
    assert bs.set_bot_menu_commands() is True
    assert any(m == "deleteMyCommands" for m, _ in calls)
    set_calls = [p for m, p in calls if m == "setMyCommands"]
    assert any("scope" not in p for p in set_calls)
    assert any(p.get("scope", {}).get("type") == "all_private_chats" for p in set_calls)
    assert any(p.get("scope", {}).get("chat_id") == 100 for p in set_calls)


def test_constants_cover_runtime_settings():
    assert bs.TIMEFRAMES == ("1h", "4h", "1d")
    assert set(bs.TF_PERIOD) == set(bs.TIMEFRAMES)
    assert bs.CONFIRM_TTL_SEC == 60
    assert bs.SETTINGS_PATH.name == "bot_settings.json"
    assert bs.PIVOT_LEFT_MIN == 1 and bs.PIVOT_LEFT_MAX == 20
    assert bs.PIVOT_RIGHT_MIN == 1 and bs.PIVOT_RIGHT_MAX == 10


def test_run_bot_paused_loop_then_exit(monkeypatch):
    monkeypatch.setattr(bs, "TELEGRAM_TOKEN", "tok")
    monkeypatch.setattr(bs, "TELEGRAM_CHAT_ID", "42")
    monkeypatch.setattr(bs, "set_bot_menu_commands", lambda: True)
    monkeypatch.setattr(bs, "_tg_send", lambda *a, **k: None)
    monkeypatch.setattr(
        bs,
        "load_bot_settings",
        lambda: {
            "paused": True,
            "signal_tfs": ["1h"],
            "pivot_left": 6,
            "pivot_right": 1,
        },
    )
    n = {"i": 0}

    def sleep(_s, chunk=5.0):
        n["i"] += 1
        if n["i"] >= 2:
            raise SystemExit("stop-test")

    monkeypatch.setattr(bs, "interruptible_sleep", sleep)
    with patch("bingx_scanner.threading.Thread") as th:
        th.return_value.start = lambda: None
        with pytest.raises(SystemExit, match="stop-test"):
            bs.run_bot()
    th.assert_called_once()


def test_selected_sleep_uses_settings_tfs():
    now = datetime(2026, 12, 6, 10, 30, 0)
    s = bs.seconds_until_next_selected_candles(["1d"], now=now, buffer_seconds=60)
    only = bs.seconds_until_next_tf_candle("1d", now=now, buffer_seconds=60)
    assert abs(s - only) < 1e-6
