"""Юнит-тесты: настройки, снайпер по ТФ, сон, Telegram-управление с подтверждением."""

from __future__ import annotations

import json
import threading
from datetime import datetime
from unittest.mock import MagicMock, patch

import pytest

import alert_memory as am
import bingx_scanner as bs
from tests.conftest import make_ohlcv


# ---------------------------------------------------------------------------
# normalize / settings
# ---------------------------------------------------------------------------

def test_normalize_signal_tfs_order_and_default():
    assert bs.normalize_signal_tfs(["1d", "1h", "4h"]) == ["1h", "4h", "1d"]
    assert bs.normalize_signal_tfs(["nope"]) == ["1h", "4h"]
    assert bs.normalize_signal_tfs(None) == ["1h", "4h"]
    assert bs.normalize_signal_tfs([]) == ["1h", "4h"]
    assert bs.normalize_signal_tfs(("4h",)) == ["4h"]


def test_normalize_dedupes_and_ignores_junk():
    assert bs.normalize_signal_tfs(["1h", "1h", "xyz", "4h"]) == ["1h", "4h"]


def test_settings_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setattr(bs, "DATA_DIR", tmp_path)
    monkeypatch.setattr(bs, "SETTINGS_PATH", tmp_path / "bot_settings.json")
    saved = bs.save_bot_settings(
        {"paused": True, "signal_tfs": ["4h", "1d"], "pivot_left": 8, "pivot_right": 2}
    )
    assert saved["paused"] is True
    assert saved["signal_tfs"] == ["4h", "1d"]
    assert saved["pivot_left"] == 8
    assert saved["pivot_right"] == 2
    loaded = bs.load_bot_settings()
    assert loaded == saved
    raw = json.loads((tmp_path / "bot_settings.json").read_text(encoding="utf-8"))
    assert raw["signal_tfs"] == ["4h", "1d"]


def test_load_settings_default_when_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(bs, "DATA_DIR", tmp_path)
    monkeypatch.setattr(bs, "SETTINGS_PATH", tmp_path / "missing.json")
    got = bs.load_bot_settings()
    assert got["paused"] is False
    assert got["signal_tfs"] == ["1h", "4h"]
    assert got["pivot_left"] == 10
    assert got["pivot_right"] == 1
    assert got["alert_filter"] == bs.ALERT_FILTER_SNIPER
    assert got["sniper_sms_only"] is True
    assert got["max_entry_deviation"] == pytest.approx(1.0)
    assert got["tp_rr"] == pytest.approx(2.0)
    assert got["stop_buffer_pct"] == pytest.approx(0.2)


def test_load_settings_corrupt_json_returns_default(tmp_path, monkeypatch):
    monkeypatch.setattr(bs, "DATA_DIR", tmp_path)
    path = tmp_path / "bot_settings.json"
    path.write_text("{not-json", encoding="utf-8")
    monkeypatch.setattr(bs, "SETTINGS_PATH", path)
    got = bs.load_bot_settings()
    assert got["signal_tfs"] == ["1h", "4h"]
    assert got["paused"] is False
    assert got["pivot_left"] == bs.DEFAULT_PIVOT_LEFT
    assert got["pivot_right"] == bs.DEFAULT_PIVOT_RIGHT
    assert got["alert_filter"] == bs.ALERT_FILTER_SNIPER
    assert got["sniper_sms_only"] is True
    assert got["max_entry_deviation"] == pytest.approx(1.0)


def test_normalize_alert_filter_and_migrate_from_sniper_flag():
    assert bs.normalize_alert_filter("ordinary_sms") == bs.ALERT_FILTER_ORDINARY
    assert bs.normalize_alert_filter("sniper") == bs.ALERT_FILTER_SNIPER
    assert bs.normalize_alert_filter("all_sms") == bs.ALERT_FILTER_ALL_SMS
    assert bs.normalize_alert_filter(None, sniper_sms_only=True) == bs.ALERT_FILTER_SNIPER
    assert bs.normalize_alert_filter(None, sniper_sms_only=False) == bs.ALERT_FILTER_ALL
    assert bs.signal_passes_alert_filter(
        {"signal_type": "SMS", "is_sniper": True}, "sniper_sms"
    )
    assert not bs.signal_passes_alert_filter(
        {"signal_type": "SMS", "is_sniper": False}, "sniper_sms"
    )
    assert bs.signal_passes_alert_filter(
        {"signal_type": "SMS", "is_sniper": False}, "ordinary_sms"
    )
    assert not bs.signal_passes_alert_filter(
        {"signal_type": "SMS", "is_sniper": True}, "ordinary_sms"
    )
    assert bs.signal_passes_alert_filter(
        {"signal_type": "Breakout", "is_sniper": False}, "all"
    )
    assert not bs.signal_passes_alert_filter(
        {"signal_type": "Breakout", "is_sniper": False}, "all_sms"
    )


def test_load_migrates_old_sniper_sms_only_without_alert_filter(tmp_path, monkeypatch):
    monkeypatch.setattr(bs, "DATA_DIR", tmp_path)
    path = tmp_path / "bot_settings.json"
    path.write_text(
        json.dumps(
            {
                "paused": False,
                "signal_tfs": ["1h"],
                "sniper_sms_only": False,
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(bs, "SETTINGS_PATH", path)
    got = bs.load_bot_settings()
    assert got["alert_filter"] == bs.ALERT_FILTER_ALL
    assert got["sniper_sms_only"] is False


def test_save_settings_normalizes_invalid_tfs(tmp_path, monkeypatch):
    monkeypatch.setattr(bs, "DATA_DIR", tmp_path)
    monkeypatch.setattr(bs, "SETTINGS_PATH", tmp_path / "bot_settings.json")
    saved = bs.save_bot_settings({"paused": 1, "signal_tfs": ["bad", "1d"]})
    assert saved["paused"] is True
    assert saved["signal_tfs"] == ["1d"]
    assert saved["pivot_left"] == 10
    assert saved["pivot_right"] == 1


def test_normalize_pivot_clamps():
    assert bs.normalize_pivot_left(0) == 1
    assert bs.normalize_pivot_left(99) == 20
    assert bs.normalize_pivot_left("x") == 10
    assert bs.normalize_pivot_right(0) == 1
    assert bs.normalize_pivot_right(99) == 10
    assert bs.normalize_pivot_right(None) == 1


def test_normalize_max_entry_deviation_pct():
    assert bs.MAX_ENTRY_DEVIATION == pytest.approx(0.01)
    assert bs.normalize_max_entry_deviation_pct(1.5) == pytest.approx(1.5)
    assert bs.normalize_max_entry_deviation_pct(0.01) == pytest.approx(0.1)
    assert bs.normalize_max_entry_deviation_pct(99) == pytest.approx(5.0)
    assert bs.normalize_max_entry_deviation_pct("x") == pytest.approx(1.0)
    assert bs.entry_deviation_exceeded(100.0, 101.0, 1.0) is False
    assert bs.entry_deviation_exceeded(100.0, 102.0, 1.0) is True
    assert bs.entry_deviation_exceeded(100.0, 99.0, 1.0) is False
    assert bs.entry_deviation_exceeded(100.0, 98.0, 1.0) is True


def test_normalize_tp_rr_and_stop_buffer():
    assert bs.normalize_tp_rr(2) == pytest.approx(2.0)
    assert bs.normalize_tp_rr(0.1) == pytest.approx(0.5)
    assert bs.normalize_tp_rr(99) == pytest.approx(10.0)
    assert bs.normalize_tp_rr("x") == pytest.approx(2.0)
    assert bs.normalize_stop_buffer_pct(0.2) == pytest.approx(0.2)
    assert bs.normalize_stop_buffer_pct(0.01) == pytest.approx(0.05)
    assert bs.normalize_stop_buffer_pct(9) == pytest.approx(2.0)


def test_levels_from_structure_rr():
    # long: entry 100, structure low 98 → stop 98*0.998, risk≈2.196, tp=100+2*risk
    stop, tp = bs.levels_from_structure(
        "bullish", 100.0, 98.0, stop_buffer_pct=0.2, tp_rr=2.0
    )
    assert stop < 98.0
    assert tp > 100.0
    risk = abs(100.0 - stop)
    assert abs(tp - (100.0 + risk * 2.0)) < 1e-9
    stop_s, tp_s = bs.levels_from_structure(
        "bearish", 100.0, 102.0, stop_buffer_pct=0.2, tp_rr=1.5
    )
    assert stop_s > 102.0
    assert tp_s < 100.0
    risk_s = abs(100.0 - stop_s)
    assert abs(tp_s - (100.0 - risk_s * 1.5)) < 1e-9


def test_fetch_last_price_ok_and_errors():
    ex = MagicMock()
    ex.fetch_ticker.return_value = {"last": 123.4}
    with patch("bingx_scanner.rate_limit_sleep"):
        assert bs.fetch_last_price(ex, "BTC/USDT:USDT") == pytest.approx(123.4)

    ex.fetch_ticker.side_effect = RuntimeError("down")
    with patch("bingx_scanner.rate_limit_sleep"):
        assert bs.fetch_last_price(ex, "BTC/USDT:USDT") is None

    ex.fetch_ticker.side_effect = None
    ex.fetch_ticker.return_value = {"last": None, "close": None}
    with patch("bingx_scanner.rate_limit_sleep"):
        assert bs.fetch_last_price(ex, "BTC/USDT:USDT") is None


def test_fetch_funding_rate_pct_ok_and_errors():
    ex = MagicMock()
    ex.fetch_funding_rate.return_value = {"fundingRate": 0.0001}
    with patch("bingx_scanner.rate_limit_sleep"):
        assert bs.fetch_funding_rate_pct(ex, "BTC/USDT:USDT") == pytest.approx(0.01)

    ex.fetch_funding_rate.side_effect = RuntimeError("down")
    with patch("bingx_scanner.rate_limit_sleep"):
        assert bs.fetch_funding_rate_pct(ex, "BTC/USDT:USDT") is None


def test_load_old_settings_without_pivots_gets_defaults(tmp_path, monkeypatch):
    monkeypatch.setattr(bs, "DATA_DIR", tmp_path)
    path = tmp_path / "bot_settings.json"
    path.write_text(
        json.dumps({"paused": False, "signal_tfs": ["4h"]}),
        encoding="utf-8",
    )
    monkeypatch.setattr(bs, "SETTINGS_PATH", path)
    got = bs.load_bot_settings()
    assert got["signal_tfs"] == ["4h"]
    assert got["pivot_left"] == 10
    assert got["pivot_right"] == 1


# ---------------------------------------------------------------------------
# sniper
# ---------------------------------------------------------------------------

def test_is_sniper_1h_needs_4h_and_1d():
    assert bs.is_sniper_signal("1h", "bullish", "bearish", "bullish", "bullish") is True
    assert bs.is_sniper_signal("1h", "bullish", "bullish", "bullish", "bearish") is False
    assert bs.is_sniper_signal("1h", "bullish", "bullish", "neutral", "bullish") is False


def test_is_sniper_4h_needs_1d_only():
    assert bs.is_sniper_signal("4h", "bearish", "bullish", "bullish", "bearish") is True
    assert bs.is_sniper_signal("4h", "bearish", "bearish", "bearish", "bullish") is False
    assert bs.is_sniper_signal("4h", "bullish", "neutral", "neutral", "bullish") is True


def test_is_sniper_1d_always_ordinary():
    assert bs.is_sniper_signal("1d", "bullish", "bullish", "bullish", "bullish") is False


def test_is_sniper_case_insensitive():
    assert bs.is_sniper_signal("1h", "BULLISH", "x", "Bullish", "bullish") is True
    assert bs.is_sniper_signal("4h", "BEARISH", "x", "x", "Bearish") is True


def test_is_sniper_unknown_tf_false():
    assert bs.is_sniper_signal("2h", "bullish", "bullish", "bullish", "bullish") is False


# ---------------------------------------------------------------------------
# floor / sleep
# ---------------------------------------------------------------------------

def test_floor_to_tf():
    dt = datetime(2026, 12, 6, 9, 35, 12, 500)
    assert bs._floor_to_tf(dt, "1h") == datetime(2026, 12, 6, 9, 0, 0)
    assert bs._floor_to_tf(dt, "4h") == datetime(2026, 12, 6, 8, 0, 0)
    assert bs._floor_to_tf(dt, "1d") == datetime(2026, 12, 6, 0, 0, 0)


def test_floor_to_tf_unknown_raises():
    with pytest.raises(ValueError):
        bs._floor_to_tf(datetime(2026, 1, 1), "2h")


def test_sleep_4h_from_mid_slot():
    now = datetime(2026, 12, 6, 9, 35, 0)
    got = bs.seconds_until_next_tf_candle("4h", now=now, buffer_seconds=60)
    expected = (datetime(2026, 12, 6, 12, 1, 0) - now).total_seconds()
    assert abs(got - expected) < 1e-6


def test_sleep_4h_on_boundary():
    now = datetime(2026, 12, 6, 12, 0, 0)
    got = bs.seconds_until_next_tf_candle("4h", now=now, buffer_seconds=60)
    expected = (datetime(2026, 12, 6, 16, 1, 0) - now).total_seconds()
    assert abs(got - expected) < 1e-6


def test_sleep_1d_to_next_midnight_plus_buffer():
    now = datetime(2026, 12, 6, 15, 0, 0)
    got = bs.seconds_until_next_tf_candle("1d", now=now, buffer_seconds=60)
    expected = (datetime(2026, 12, 7, 0, 1, 0) - now).total_seconds()
    assert abs(got - expected) < 1e-6


def test_sleep_1d_near_midnight():
    now = datetime(2026, 12, 6, 23, 50, 0)
    got = bs.seconds_until_next_tf_candle("1d", now=now, buffer_seconds=60)
    expected = (datetime(2026, 12, 7, 0, 1, 0) - now).total_seconds()
    assert abs(got - expected) < 1e-6


def test_sleep_selected_picks_soonest():
    now = datetime(2026, 12, 6, 9, 35, 0)
    got = bs.seconds_until_next_selected_candles(["1h", "4h"], now=now, buffer_seconds=60)
    only_1h = bs.seconds_until_next_tf_candle("1h", now=now, buffer_seconds=60)
    assert abs(got - only_1h) < 1e-6


def test_sleep_selected_only_4h():
    now = datetime(2026, 12, 6, 9, 35, 0)
    got = bs.seconds_until_next_selected_candles(["4h"], now=now, buffer_seconds=60)
    only_4h = bs.seconds_until_next_tf_candle("4h", now=now, buffer_seconds=60)
    assert abs(got - only_4h) < 1e-6


def test_sleep_selected_none_defaults_1h():
    now = datetime(2026, 12, 6, 9, 35, 0)
    got = bs.seconds_until_next_selected_candles([], now=now, buffer_seconds=60)
    expect = bs.seconds_until_next_tf_candle("1h", now=now, buffer_seconds=60)
    assert abs(got - expect) < 1e-6


def test_hourly_wrapper_matches_tf():
    now = datetime(2026, 12, 6, 9, 59, 0)
    a = bs.seconds_until_next_hourly_candle(now=now, buffer_seconds=60)
    b = bs.seconds_until_next_tf_candle("1h", now=now, buffer_seconds=60)
    assert abs(a - b) < 1e-6


def test_sleep_unknown_tf_raises():
    with pytest.raises(ValueError):
        bs.seconds_until_next_tf_candle("2h", now=datetime(2026, 1, 1))


def test_sleep_never_below_one_second():
    now = datetime(2026, 12, 6, 10, 0, 0)
    got = bs.seconds_until_next_tf_candle("1h", now=now, buffer_seconds=-4000)
    assert got >= 1.0


# ---------------------------------------------------------------------------
# wake / interruptible sleep
# ---------------------------------------------------------------------------

def test_request_wake_sets_event():
    bs._wake_event.clear()
    bs.request_wake()
    assert bs._wake_event.is_set()


def test_interruptible_sleep_wakes_early():
    t0 = bs.time.time()

    def late_wake():
        bs.time.sleep(0.15)
        bs.request_wake()

    threading.Thread(target=late_wake, daemon=True).start()
    bs.interruptible_sleep(5.0, chunk=0.05)
    assert bs.time.time() - t0 < 2.0


def test_interruptible_sleep_full_duration_when_no_wake():
    t0 = bs.time.time()
    bs._wake_event.clear()
    bs.interruptible_sleep(0.25, chunk=0.05)
    assert bs.time.time() - t0 >= 0.2


# ---------------------------------------------------------------------------
# apply confirmed actions
# ---------------------------------------------------------------------------

def test_apply_alerts_filter(tmp_path, monkeypatch):
    monkeypatch.setattr(bs, "DATA_DIR", tmp_path)
    monkeypatch.setattr(bs, "SETTINGS_PATH", tmp_path / "bot_settings.json")
    monkeypatch.setattr(bs, "request_wake", lambda: None)
    msg = bs._apply_confirmed_action(
        "alerts", {"alert_filter": bs.ALERT_FILTER_ORDINARY}
    )
    assert "обычн" in msg.lower()
    loaded = bs.load_bot_settings()
    assert loaded["alert_filter"] == bs.ALERT_FILTER_ORDINARY
    assert loaded["sniper_sms_only"] is False


def test_apply_rr_and_stop_buf(tmp_path, monkeypatch):
    monkeypatch.setattr(bs, "DATA_DIR", tmp_path)
    monkeypatch.setattr(bs, "SETTINGS_PATH", tmp_path / "bot_settings.json")
    monkeypatch.setattr(bs, "request_wake", lambda: None)
    msg = bs._apply_confirmed_action("rr", {"tp_rr": 3.0})
    assert "1:3" in msg or "3" in msg
    assert bs.load_bot_settings()["tp_rr"] == pytest.approx(3.0)
    msg2 = bs._apply_confirmed_action("stop_buf", {"stop_buffer_pct": 0.5})
    assert "0.5" in msg2
    assert bs.load_bot_settings()["stop_buffer_pct"] == pytest.approx(0.5)


def test_apply_pause_resume_mode_pivots(tmp_path, monkeypatch):
    monkeypatch.setattr(bs, "DATA_DIR", tmp_path)
    monkeypatch.setattr(bs, "SETTINGS_PATH", tmp_path / "bot_settings.json")
    wakes = []
    monkeypatch.setattr(bs, "request_wake", lambda: wakes.append(1))

    msg = bs._apply_confirmed_action("pause", {})
    assert "паузе" in msg.lower() or "⏸" in msg
    assert bs.load_bot_settings()["paused"] is True
    assert wakes

    msg = bs._apply_confirmed_action("resume", {})
    assert bs.load_bot_settings()["paused"] is False

    msg = bs._apply_confirmed_action("mode", {"tfs": ["4h", "1d"]})
    assert "4h" in msg and "1d" in msg
    assert bs.load_bot_settings()["signal_tfs"] == ["4h", "1d"]

    msg = bs._apply_confirmed_action("pivots", {"left": 8, "right": 2})
    assert "8" in msg and "2" in msg
    assert bs.load_bot_settings()["pivot_left"] == 8
    assert bs.load_bot_settings()["pivot_right"] == 2

    msg = bs._apply_confirmed_action("deviation", {"max_entry_deviation": 1.5})
    assert "1.5" in msg
    assert bs.load_bot_settings()["max_entry_deviation"] == pytest.approx(1.5)

    assert "Неизвестное" in bs._apply_confirmed_action("nope", {})


# ---------------------------------------------------------------------------
# Telegram helpers / keyboards
# ---------------------------------------------------------------------------

def test_authorized_chat():
    with patch.object(bs, "TELEGRAM_CHAT_ID", "99"):
        assert bs._authorized_chat("99") is True
        assert bs._authorized_chat(99) is True
        assert bs._authorized_chat("1") is False


def test_keyboards_structure():
    assert bs._remove_reply_keyboard() == {"remove_keyboard": True}
    conf = bs._confirm_keyboard("abc")
    assert conf["inline_keyboard"][0][0]["callback_data"] == "yes:abc"
    assert conf["inline_keyboard"][0][1]["callback_data"] == "no:abc"
    modes = bs._mode_pick_keyboard()
    cbs = [b["callback_data"] for row in modes["inline_keyboard"] for b in row]
    assert "pick:1h" in cbs and "pick:4h1d" in cbs and "pick:all" in cbs


def test_bot_menu_commands_list():
    names = [c["command"] for c in bs.BOT_MENU_COMMANDS]
    assert names == [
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
    ]
    assert bs.DEFAULT_PIVOT_LEFT == 10
    assert bs.DEFAULT_PIVOT_RIGHT == 1
    by_cmd = {c["command"]: c["description"] for c in bs.BOT_MENU_COMMANDS}
    assert by_cmd["stats"].startswith("📈")
    assert names.index("stats") == names.index("status") + 1
    for item in bs.BOT_MENU_COMMANDS:
        assert 3 <= len(item["description"]) <= 256
        assert any(ch in item["description"] for ch in "📊📈⏸▶️⏱🎯⚠️📨🚀📐💰🛡⚖️🧱🚧🌅📏🔥🌐❓")


def test_bot_menu_descriptions_have_hints():
    by_cmd = {c["command"]: c["description"] for c in bs.BOT_MENU_COMMANDS}
    assert "Статус" in by_cmd["status"]
    assert "Пауза" in by_cmd["pause"]
    assert "Снять паузу" in by_cmd["resume"] or "сканир" in by_cmd["resume"].lower()
    assert "1h" in by_cmd["mode_1h"]
    assert "4h" in by_cmd["mode_4h"]
    assert "1d" in by_cmd["mode_1d"]
    assert "1h" in by_cmd["mode_1h4h"] and "4h" in by_cmd["mode_1h4h"]
    assert "4h" in by_cmd["mode_4h1d"] and "1d" in by_cmd["mode_4h1d"]
    assert "1h" in by_cmd["mode_all"]
    assert "снайпер" in by_cmd["alerts_sniper"].lower()
    assert "обычн" in by_cmd["alerts_ordinary"].lower()
    assert "SMS" in by_cmd["alerts_sms"]
    assert "Breakout" in by_cmd["alerts_all"]
    assert "10/1" in by_cmd["pivots"] or "10 / 1" in by_cmd["pivots"]
    assert "RR" in by_cmd["rr"] or "риск" in by_cmd["rr"].lower() or "TP" in by_cmd["rr"]
    assert "стоп" in by_cmd["stop_buf"].lower() or "буфер" in by_cmd["stop_buf"].lower()
    assert "RR" in by_cmd["min_rr"] or "барьер" in by_cmd["min_rr"].lower()
    assert "TP" in by_cmd["tp_buf"] or "буфер" in by_cmd["tp_buf"].lower()
    assert "барьер" in by_cmd["tp_barriers"].lower() or "TP" in by_cmd["tp_barriers"]
    assert (
        "Day Open" in by_cmd["day_open_barrier"]
        or "day" in by_cmd["day_open_barrier"].lower()
    )
    assert "Entry" in by_cmd["deviation"] or "отклон" in by_cmd["deviation"].lower()
    assert "Wick" in by_cmd["wick_vol"] or "wick" in by_cmd["wick_vol"].lower()
    assert "Справка" in by_cmd["help"]
    # чужих команд в меню быть не должно
    assert not {"long", "trap", "fundneg", "fundpos", "set", "reset"} & set(by_cmd)


def test_normalize_command_strips_bot_username():
    assert bs._normalize_command("/status@MyBingXBot") == "/status"
    assert bs._normalize_command("/mode_4h1d@bot extra") == "/mode_4h1d"
    assert bs._normalize_command("Hello") == "hello"


def test_set_bot_menu_commands(monkeypatch):
    monkeypatch.setattr(bs, "TELEGRAM_TOKEN", "tok")
    monkeypatch.setattr(bs, "TELEGRAM_CHAT_ID", "42")
    called = []

    def fake_api(method, payload=None):
        called.append((method, payload or {}))
        return {"ok": True}

    monkeypatch.setattr(bs, "_tg_api", fake_api)
    assert bs.set_bot_menu_commands() is True
    methods = [m for m, _ in called]
    assert methods.count("deleteMyCommands") >= 2
    assert methods.count("setMyCommands") >= 2
    set_payloads = [p for m, p in called if m == "setMyCommands"]
    assert all(p["commands"] == bs.BOT_MENU_COMMANDS for p in set_payloads)


def test_status_and_help_text(monkeypatch):
    monkeypatch.setattr(
        bs,
        "load_bot_settings",
        lambda: {
            "paused": True,
            "signal_tfs": ["4h"],
            "pivot_left": 6,
            "pivot_right": 1,
            "max_entry_deviation": 1.5,
        },
    )
    monkeypatch.setattr(bs, "seconds_until_next_selected_candles", lambda *_a, **_k: 120.0)
    st = bs._settings_status_text()
    assert "паузе" in st.lower() or "⏸" in st
    assert "4h" in st
    assert "Left=<b>6</b>" in st and "Right=<b>1</b>" in st
    assert "Отклонение от Entry: <b>1.5%</b>" in st
    help_t = bs._help_text()
    assert "/pause" in help_t and "Подтвердить" in help_t
    assert "/pivots" in help_t
    assert "/deviation" in help_t
    assert "/wick_vol" in help_t
    assert "/alerts_sniper" in help_t and "/alerts_ordinary" in help_t
    assert "/rr" in help_t and "/stop_buf" in help_t
    assert "/min_rr" in help_t and "/tp_buf" in help_t and "/tp_barriers" in help_t
    assert "/day_open_barrier" in help_t
    assert "/stats" in help_t
    assert "☰ Меню" in help_t or "Меню" in help_t
    assert "Тип алертов" in st
    assert "Каденс скана" in st and "4h" in st
    assert "Скачивание CSV" in st and "1d" in st
    assert "Wick Volume:" in st
    assert "TP-барьеры" in st
    assert "Day Open barrier:" in st
    assert "Pause cache:" in st
    assert "Alert memory:" in st
    # /status не должен тащить live-статистику алертов
    assert "Live stats" not in st
    assert "Expectancy:" not in st

    assert "Риск/прибыль" in st or "RR" in st


def test_new_confirm_token_expires_old(monkeypatch):
    monkeypatch.setattr(bs, "_pending_confirm", {
        "old": {"action": "pause", "payload": {}, "expires": bs.time.time() - 10},
    })
    tok = bs._new_confirm_token("resume", {})
    assert "old" not in bs._pending_confirm
    assert tok in bs._pending_confirm
    assert bs._pending_confirm[tok]["action"] == "resume"


def test_tg_api_missing_token(monkeypatch):
    monkeypatch.setattr(bs, "TELEGRAM_TOKEN", "")
    assert bs._tg_api("getMe") is None
    monkeypatch.setattr(bs, "TELEGRAM_TOKEN", "ТВОЙ_ТОКЕН")
    assert bs._tg_api("getMe") is None


def test_tg_api_ok(monkeypatch):
    monkeypatch.setattr(bs, "TELEGRAM_TOKEN", "tok")
    resp = MagicMock()
    resp.ok = True
    resp.json.return_value = {"ok": True, "result": []}
    with patch("bingx_scanner.requests.post", return_value=resp) as post:
        data = bs._tg_api("getUpdates", {"timeout": 1})
    assert data["ok"] is True
    assert "getUpdates" in post.call_args.args[0]


def test_tg_api_http_error(monkeypatch):
    monkeypatch.setattr(bs, "TELEGRAM_TOKEN", "tok")
    resp = MagicMock()
    resp.ok = False
    resp.status_code = 500
    resp.text = "err"
    with patch("bingx_scanner.requests.post", return_value=resp):
        assert bs._tg_api("getUpdates") is None


# ---------------------------------------------------------------------------
# Telegram message / callback handlers
# ---------------------------------------------------------------------------

def test_messages_status_help_unknown(monkeypatch):
    monkeypatch.setattr(bs, "TELEGRAM_CHAT_ID", "42")
    sent = []
    monkeypatch.setattr(bs, "_tg_send", lambda *a, **k: sent.append(a[1] if len(a) > 1 else a))
    monkeypatch.setattr(
        bs,
        "load_bot_settings",
        lambda: {"paused": False, "signal_tfs": ["1h"]},
    )
    monkeypatch.setattr(bs, "seconds_until_next_selected_candles", lambda *_a, **_k: 60.0)

    bs.handle_telegram_message({"chat": {"id": "42"}, "text": "/status"})
    bs.handle_telegram_message({"chat": {"id": "42"}, "text": "/help"})
    bs.handle_telegram_message({"chat": {"id": "42"}, "text": "foobar"})
    assert len(sent) == 3
    assert "Статус" in sent[0] or "статус" in sent[0].lower()
    assert "Управление" in sent[1] or "/pause" in sent[1]
    assert "Не понял" in sent[2]


def test_stats_commands_no_confirm(monkeypatch, tmp_path):
    monkeypatch.setattr(bs, "TELEGRAM_CHAT_ID", "42")
    sent = []
    monkeypatch.setattr(bs, "_tg_send", lambda *a, **k: sent.append(a[1]))
    log_path = tmp_path / "alert_log.json"
    monkeypatch.setattr(bs._alert_stats, "ALERT_LOG_PATH", log_path)
    bs._alert_stats.reset_alert_log_for_tests()
    bs._alert_stats.log_alert(
        {
            "symbol": "BTC/USDT:USDT",
            "tf": "1h",
            "direction": "bullish",
            "entry": 100.0,
            "sl": 90.0,
            "tp": 120.0,
            "created_at_ms": 1_700_000_000_000,
            "type": "SMS",
            "alert_filter": "sniper_sms",
            "universe_mode": "all",
        },
        path=log_path,
    )
    bs.handle_telegram_message({"chat": {"id": "42"}, "text": "/stats"})
    bs.handle_telegram_message({"chat": {"id": "42"}, "text": "/stats 7d"})
    bs.handle_telegram_message({"chat": {"id": "42"}, "text": "/stats 30d"})
    bs.handle_telegram_message({"chat": {"id": "42"}, "text": "/stats last 10"})
    bs.handle_telegram_message({"chat": {"id": "42"}, "text": "/stats foo"})
    assert len(sent) == 5
    assert any("Live stats" in t or "Сигналов:" in t for t in sent[:4])
    assert "Fill:" in sent[0]
    assert "всё время" in sent[0]
    assert "7 дней" in sent[1]
    assert "30 дней" in sent[2]
    assert "Доступно:" in sent[-1]
    assert "R gross" in sent[0]
    assert all(
        (not isinstance(v, dict)) or v.get("action") != "stats"
        for v in bs._pending_confirm.values()
    )


def test_menu_mode_commands_ask_confirm(monkeypatch):
    monkeypatch.setattr(bs, "TELEGRAM_CHAT_ID", "42")
    monkeypatch.setattr(bs, "_pending_confirm", {})
    asked = []

    def capture(chat_id, action, title, payload=None):
        asked.append((action, payload))

    monkeypatch.setattr(bs, "_ask_confirm", capture)
    bs.handle_telegram_message({"chat": {"id": "42"}, "text": "/pause@MyBingXBot"})
    bs.handle_telegram_message({"chat": {"id": "42"}, "text": "/resume"})
    bs.handle_telegram_message({"chat": {"id": "42"}, "text": "/mode_4h1d"})
    bs.handle_telegram_message({"chat": {"id": "42"}, "text": "/pivots 8 2"})
    assert asked[0][0] == "pause"
    assert asked[1][0] == "resume"
    assert asked[2] == ("mode", {"tfs": ["4h", "1d"]})
    assert asked[3] == ("pivots", {"left": 8, "right": 2})


def test_deviation_command_show_and_confirm(monkeypatch):
    monkeypatch.setattr(bs, "TELEGRAM_CHAT_ID", "42")
    monkeypatch.setattr(bs, "_pending_confirm", {})
    sent = []
    asked = []
    monkeypatch.setattr(
        bs,
        "load_bot_settings",
        lambda: {
            "paused": False,
            "signal_tfs": ["1h", "4h"],
            "max_entry_deviation": 1.0,
        },
    )
    monkeypatch.setattr(bs, "_tg_send", lambda *a, **k: sent.append(a[1]))
    monkeypatch.setattr(
        bs,
        "_ask_confirm",
        lambda chat_id, action, title, payload=None: asked.append((action, payload)),
    )

    bs.handle_telegram_message({"chat": {"id": "42"}, "text": "/deviation"})
    assert sent and "1.0%" in sent[0]
    assert "/deviation 1.5" in sent[0]

    bs.handle_telegram_message({"chat": {"id": "42"}, "text": "/deviation 1.5"})
    assert asked == [("deviation", {"max_entry_deviation": 1.5})]

    bs.handle_telegram_message({"chat": {"id": "42"}, "text": "/entry_dev 0.05"})
    assert "вне диапазона" in sent[-1].lower() or "диапазон" in sent[-1].lower()


def test_wick_vol_pair_valid():
    assert bs.wick_vol_pair_valid(20, 40) is True
    assert bs.wick_vol_pair_valid(15, 50) is True
    assert bs.wick_vol_pair_valid(0, 40) is False
    assert bs.wick_vol_pair_valid(20, 20) is False
    assert bs.wick_vol_pair_valid(50, 40) is False
    assert bs.wick_vol_pair_valid(20, 100) is True
    assert bs.wick_vol_pair_valid(20, 100.1) is False


def test_wick_vol_command_show_one_two_args_and_validation(monkeypatch):
    monkeypatch.setattr(bs, "TELEGRAM_CHAT_ID", "42")
    monkeypatch.setattr(bs, "_pending_confirm", {})
    sent = []
    asked = []
    settings = {
        "paused": False,
        "signal_tfs": ["1h", "4h"],
        "wick_vol_min": 20.0,
        "wick_vol_strong": 40.0,
    }
    monkeypatch.setattr(bs, "load_bot_settings", lambda: dict(settings))
    monkeypatch.setattr(bs, "_tg_send", lambda *a, **k: sent.append(a[1]))
    monkeypatch.setattr(
        bs,
        "_ask_confirm",
        lambda chat_id, action, title, payload=None: asked.append((action, payload)),
    )

    # 0 args — показать текущие
    bs.handle_telegram_message({"chat": {"id": "42"}, "text": "/wick_vol"})
    assert sent and "min=<b>20%</b>" in sent[0] and "strong=<b>40%</b>" in sent[0]

    # 1 arg — только min, strong как есть
    bs.handle_telegram_message({"chat": {"id": "42"}, "text": "/wick_vol 15"})
    assert asked[-1] == (
        "wick_vol",
        {"wick_vol_min": 15.0, "wick_vol_strong": 40.0},
    )

    # 2 args
    bs.handle_telegram_message({"chat": {"id": "42"}, "text": "/wick_vol 15 50"})
    assert asked[-1] == (
        "wick_vol",
        {"wick_vol_min": 15.0, "wick_vol_strong": 50.0},
    )

    # алиас /wick
    bs.handle_telegram_message({"chat": {"id": "42"}, "text": "/wick 10 60"})
    assert asked[-1][0] == "wick_vol"
    assert asked[-1][1]["wick_vol_min"] == pytest.approx(10.0)
    assert asked[-1][1]["wick_vol_strong"] == pytest.approx(60.0)

    # invalid: min >= strong
    n_asked = len(asked)
    bs.handle_telegram_message({"chat": {"id": "42"}, "text": "/wick_vol 50 40"})
    assert len(asked) == n_asked
    assert "0" in sent[-1] and "min" in sent[-1].lower()

    # invalid: min=0
    bs.handle_telegram_message({"chat": {"id": "42"}, "text": "/wick_vol 0 40"})
    assert len(asked) == n_asked


def test_apply_wick_vol(tmp_path, monkeypatch):
    monkeypatch.setattr(bs, "DATA_DIR", tmp_path)
    monkeypatch.setattr(bs, "SETTINGS_PATH", tmp_path / "bot_settings.json")
    monkeypatch.setattr(bs, "request_wake", lambda: None)
    msg = bs._apply_confirmed_action(
        "wick_vol", {"wick_vol_min": 15.0, "wick_vol_strong": 50.0}
    )
    assert "15" in msg and "50" in msg
    loaded = bs.load_bot_settings()
    assert loaded["wick_vol_min"] == pytest.approx(15.0)
    assert loaded["wick_vol_strong"] == pytest.approx(50.0)
    bad = bs._apply_confirmed_action(
        "wick_vol", {"wick_vol_min": 60.0, "wick_vol_strong": 40.0}
    )
    assert "❌" in bad or "нужно" in bad.lower()
    assert bs.load_bot_settings()["wick_vol_min"] == pytest.approx(15.0)


def test_tp_barrier_commands_show_and_confirm(monkeypatch):
    monkeypatch.setattr(bs, "TELEGRAM_CHAT_ID", "42")
    sent: list[str] = []
    asked: list[tuple] = []
    monkeypatch.setattr(
        bs, "_tg_send", lambda _cid, text, **_k: sent.append(text)
    )
    monkeypatch.setattr(
        bs,
        "_ask_confirm",
        lambda _cid, action, _title, payload=None: asked.append(
            (action, payload or {})
        ),
    )
    monkeypatch.setattr(
        bs,
        "load_bot_settings",
        lambda: {
            "min_rr_fact": 1.0,
            "tp_barrier_buffer": 0.1,
            "use_tp_barriers": True,
        },
    )

    bs.handle_telegram_message({"chat": {"id": "42"}, "text": "/min_rr"})
    assert "1" in sent[-1]
    bs.handle_telegram_message({"chat": {"id": "42"}, "text": "/min_rr 1.5"})
    assert asked[-1] == ("min_rr", {"min_rr_fact": 1.5})

    bs.handle_telegram_message({"chat": {"id": "42"}, "text": "/tp_buf"})
    assert "0.1" in sent[-1]
    bs.handle_telegram_message({"chat": {"id": "42"}, "text": "/tp_buf 0.2"})
    assert asked[-1] == ("tp_buf", {"tp_barrier_buffer": 0.2})

    bs.handle_telegram_message({"chat": {"id": "42"}, "text": "/tp_barriers"})
    assert "вкл" in sent[-1].lower()
    bs.handle_telegram_message({"chat": {"id": "42"}, "text": "/tp_barriers off"})
    assert asked[-1] == ("tp_barriers", {"use_tp_barriers": False})


def test_apply_tp_barrier_settings(tmp_path, monkeypatch):
    monkeypatch.setattr(bs, "DATA_DIR", tmp_path)
    monkeypatch.setattr(bs, "SETTINGS_PATH", tmp_path / "bot_settings.json")
    monkeypatch.setattr(bs, "request_wake", lambda: None)
    bs.save_bot_settings(bs._default_settings())

    msg = bs._apply_confirmed_action("min_rr", {"min_rr_fact": 1.2})
    assert "1.2" in msg
    assert bs.load_bot_settings()["min_rr_fact"] == pytest.approx(1.2)
    msg2 = bs._apply_confirmed_action("tp_buf", {"tp_barrier_buffer": 0.3})
    assert "0.3" in msg2
    assert bs.load_bot_settings()["tp_barrier_buffer"] == pytest.approx(0.3)
    msg3 = bs._apply_confirmed_action("tp_barriers", {"use_tp_barriers": False})
    assert "выкл" in msg3.lower()
    assert bs.load_bot_settings()["use_tp_barriers"] is False
    msg4 = bs._apply_confirmed_action(
        "day_open_barrier", {"use_day_open_barrier": True}
    )
    assert "ON" in msg4
    assert bs.load_bot_settings()["use_day_open_barrier"] is True


def test_day_open_barrier_command(monkeypatch):
    monkeypatch.setattr(bs, "TELEGRAM_CHAT_ID", "42")
    sent: list[str] = []
    asked: list[tuple] = []
    monkeypatch.setattr(
        bs, "_tg_send", lambda _cid, text, **_k: sent.append(text)
    )
    monkeypatch.setattr(
        bs,
        "_ask_confirm",
        lambda _cid, action, _title, payload=None: asked.append(
            (action, payload or {})
        ),
    )
    monkeypatch.setattr(
        bs,
        "load_bot_settings",
        lambda: {"use_day_open_barrier": False},
    )
    bs.handle_telegram_message({"chat": {"id": "42"}, "text": "/day_open_barrier"})
    assert "OFF" in sent[-1]
    bs.handle_telegram_message(
        {"chat": {"id": "42"}, "text": "/day_open_barrier on"}
    )
    assert asked[-1] == ("day_open_barrier", {"use_day_open_barrier": True})


def test_pivots_wizard_left_then_right(monkeypatch):
    monkeypatch.setattr(bs, "TELEGRAM_CHAT_ID", "42")
    monkeypatch.setattr(bs, "_pending_confirm", {})
    monkeypatch.setattr(bs, "_pivot_draft", {})
    monkeypatch.setattr(
        bs,
        "load_bot_settings",
        lambda: {"paused": False, "signal_tfs": ["1h"], "pivot_left": 6, "pivot_right": 1},
    )
    monkeypatch.setattr(bs, "_tg_send", lambda *a, **k: None)
    monkeypatch.setattr(bs, "_tg_edit", lambda *a, **k: None)
    monkeypatch.setattr(bs, "_tg_answer_callback", lambda *a, **k: None)
    asked = []
    monkeypatch.setattr(
        bs,
        "_ask_confirm",
        lambda chat_id, action, title, payload=None: asked.append((action, payload)),
    )

    bs.handle_telegram_message({"chat": {"id": "42"}, "text": "/pivots"})
    bs.handle_telegram_callback(
        {
            "id": "1",
            "data": "pl:8",
            "message": {"chat": {"id": "42"}, "message_id": 1},
        }
    )
    assert bs._pivot_draft["42"]["left"] == 8
    bs.handle_telegram_callback(
        {
            "id": "2",
            "data": "pr:2",
            "message": {"chat": {"id": "42"}, "message_id": 1},
        }
    )
    assert asked == [("pivots", {"left": 8, "right": 2})]
    assert "42" not in bs._pivot_draft


def test_ask_confirm_and_yes_applies_pause(monkeypatch):
    monkeypatch.setattr(bs, "TELEGRAM_CHAT_ID", "42")
    monkeypatch.setattr(bs, "_pending_confirm", {})
    monkeypatch.setattr(bs, "_tg_send", lambda *a, **k: None)
    monkeypatch.setattr(bs, "_tg_edit", lambda *a, **k: None)
    monkeypatch.setattr(bs, "_tg_answer_callback", lambda *a, **k: None)
    monkeypatch.setattr(bs, "save_bot_settings", lambda s: s)
    monkeypatch.setattr(
        bs,
        "load_bot_settings",
        lambda: {"paused": False, "signal_tfs": ["1h"]},
    )
    wakes = []
    monkeypatch.setattr(bs, "request_wake", lambda: wakes.append(1))

    bs.handle_telegram_message({"chat": {"id": "42"}, "text": "/pause"})
    token = next(iter(bs._pending_confirm))
    bs.handle_telegram_callback(
        {
            "id": "cq1",
            "data": f"yes:{token}",
            "message": {"chat": {"id": "42"}, "message_id": 7},
        }
    )
    assert wakes == [1]
    assert token not in bs._pending_confirm


def test_callback_no_cancels(monkeypatch):
    monkeypatch.setattr(bs, "TELEGRAM_CHAT_ID", "42")
    monkeypatch.setattr(
        bs,
        "_pending_confirm",
        {"tok": {"action": "pause", "payload": {}, "expires": bs.time.time() + 30}},
    )
    edited = []
    monkeypatch.setattr(bs, "_tg_edit", lambda *a, **k: edited.append(a))
    monkeypatch.setattr(bs, "_tg_answer_callback", lambda *a, **k: None)
    bs.handle_telegram_callback(
        {
            "id": "cq",
            "data": "no:tok",
            "message": {"chat": {"id": "42"}, "message_id": 1},
        }
    )
    assert "tok" not in bs._pending_confirm
    assert edited and "Отменено" in str(edited[0][2])


def test_callback_expired_confirm(monkeypatch):
    monkeypatch.setattr(bs, "TELEGRAM_CHAT_ID", "42")
    monkeypatch.setattr(
        bs,
        "_pending_confirm",
        {"tok": {"action": "pause", "payload": {}, "expires": bs.time.time() - 1}},
    )
    edited = []
    monkeypatch.setattr(bs, "_tg_edit", lambda *a, **k: edited.append(a))
    monkeypatch.setattr(bs, "_tg_answer_callback", lambda *a, **k: None)
    bs.handle_telegram_callback(
        {
            "id": "cq",
            "data": "yes:tok",
            "message": {"chat": {"id": "42"}, "message_id": 1},
        }
    )
    assert edited and "устарело" in str(edited[0][2]).lower()


def test_mode_pick_then_confirm(monkeypatch):
    monkeypatch.setattr(bs, "TELEGRAM_CHAT_ID", "7")
    monkeypatch.setattr(bs, "_pending_confirm", {})
    saved = []
    monkeypatch.setattr(bs, "_tg_send", lambda *a, **k: None)
    monkeypatch.setattr(bs, "_tg_edit", lambda *a, **k: None)
    monkeypatch.setattr(bs, "_tg_answer_callback", lambda *a, **k: None)
    monkeypatch.setattr(bs, "save_bot_settings", lambda s: saved.append(s) or s)
    monkeypatch.setattr(
        bs,
        "load_bot_settings",
        lambda: {"paused": False, "signal_tfs": ["1h"]},
    )
    monkeypatch.setattr(bs, "request_wake", lambda: None)

    bs.handle_telegram_callback(
        {
            "id": "1",
            "data": "pick:4h1d",
            "message": {"chat": {"id": "7"}, "message_id": 2},
        }
    )
    token = next(iter(bs._pending_confirm))
    assert bs._pending_confirm[token]["payload"]["tfs"] == ["4h", "1d"]

    bs.handle_telegram_callback(
        {
            "id": "2",
            "data": f"yes:{token}",
            "message": {"chat": {"id": "7"}, "message_id": 3},
        }
    )
    assert saved and saved[-1]["signal_tfs"] == ["4h", "1d"]


def test_mode_pick_all_and_cancel(monkeypatch):
    monkeypatch.setattr(bs, "TELEGRAM_CHAT_ID", "7")
    monkeypatch.setattr(bs, "_pending_confirm", {})
    monkeypatch.setattr(bs, "_tg_send", lambda *a, **k: None)
    monkeypatch.setattr(bs, "_tg_answer_callback", lambda *a, **k: None)
    edited = []
    monkeypatch.setattr(bs, "_tg_edit", lambda *a, **k: edited.append(a))

    bs.handle_telegram_callback(
        {
            "id": "1",
            "data": "pick:all",
            "message": {"chat": {"id": "7"}, "message_id": 2},
        }
    )
    assert bs._pending_confirm
    assert next(iter(bs._pending_confirm.values()))["payload"]["tfs"] == ["1h", "4h", "1d"]

    bs.handle_telegram_callback(
        {
            "id": "2",
            "data": "pick:cancel",
            "message": {"chat": {"id": "7"}, "message_id": 9},
        }
    )
    assert edited and "отменён" in str(edited[-1][2]).lower()


def test_unauthorized_ignored(monkeypatch):
    monkeypatch.setattr(bs, "TELEGRAM_CHAT_ID", "1")
    with patch("bingx_scanner._tg_send") as send:
        bs.handle_telegram_message({"chat": {"id": "999"}, "text": "/pause"})
    send.assert_not_called()


def test_unauthorized_callback(monkeypatch):
    monkeypatch.setattr(bs, "TELEGRAM_CHAT_ID", "1")
    answers = []
    monkeypatch.setattr(bs, "_tg_answer_callback", lambda *a, **k: answers.append(a))
    bs.handle_telegram_callback(
        {
            "id": "cq",
            "data": "pick:1h",
            "message": {"chat": {"id": "999"}, "message_id": 1},
        }
    )
    assert answers and "Нет доступа" in str(answers[0])


def test_process_telegram_updates_routes(monkeypatch):
    msgs = []
    cbs = []
    monkeypatch.setattr(bs, "handle_telegram_message", lambda m: msgs.append(m))
    monkeypatch.setattr(bs, "handle_telegram_callback", lambda c: cbs.append(c))
    bs.process_telegram_updates(
        [
            {"message": {"text": "/status"}},
            {"callback_query": {"data": "pick:1h"}},
        ]
    )
    assert len(msgs) == 1 and len(cbs) == 1


def test_telegram_control_loop_one_iteration(monkeypatch):
    monkeypatch.setattr(bs, "TELEGRAM_TOKEN", "tok")
    monkeypatch.setattr(bs, "TELEGRAM_CHAT_ID", "1")
    monkeypatch.setattr(bs, "_tg_offset", None)
    stop = threading.Event()
    calls = {"n": 0}

    def fake_api(method, payload=None):
        calls["n"] += 1
        if calls["n"] == 1:
            return {
                "ok": True,
                "result": [{"update_id": 10, "message": {"text": "x", "chat": {"id": "1"}}}],
            }
        stop.set()
        return {"ok": True, "result": []}

    processed = []
    monkeypatch.setattr(bs, "_tg_api", fake_api)
    monkeypatch.setattr(bs, "process_telegram_updates", lambda u: processed.append(u))
    bs.telegram_control_loop(stop_event=stop)
    assert processed and processed[0][0]["update_id"] == 10
    assert bs._tg_offset == 11


# ---------------------------------------------------------------------------
# scan: pause / multi-TF
# ---------------------------------------------------------------------------

def test_scan_skips_when_paused(monkeypatch):
    monkeypatch.setattr(
        bs,
        "load_bot_settings",
        lambda: {"paused": True, "signal_tfs": ["1h"]},
    )
    with patch("bingx_scanner.get_all_usdt_futures") as get_syms:
        bs.scan_all_markets(MagicMock())
    get_syms.assert_not_called()


def test_scan_skips_when_entry_deviation_too_large(monkeypatch):
    monkeypatch.setattr(
        bs,
        "load_bot_settings",
        lambda: {
            "paused": False,
            "signal_tfs": ["4h"],
            "pivot_left": 6,
            "pivot_right": 1,
            "sniper_sms_only": False,
            "max_entry_deviation": 1.0,
        },
    )
    df = make_ohlcv(n=60)
    sig = {
        "symbol": "BTC/USDT:USDT",
        "signal_type": "SMS",
        "direction": "bullish",
        "entry": 100.0,
        "stop": 95.0,
        "tp": 110.0,
        "timestamp": df["timestamp"].iloc[-1],
        "volume": 1.0,
    }
    with patch("bingx_scanner.get_all_usdt_futures", return_value=["BTC/USDT:USDT"]), patch(
        "bingx_scanner.update_data", return_value=df
    ), patch("bingx_scanner.find_sms_signals", return_value=[sig]), patch(
        "bingx_scanner.find_breaker_signals", return_value=[]
    ), patch("bingx_scanner.get_trend", return_value="bullish"), patch(
        "bingx_scanner.fetch_last_price", return_value=120.0
    ), patch(
        "bingx_scanner.send_telegram_alert", return_value=True
    ) as send, patch("bingx_scanner.rate_limit_sleep"):
        bs.scan_all_markets(MagicMock())
    send.assert_not_called()
    assert am.can_send_alert("BTC/USDT:USDT") is True


def test_scan_stops_alert_when_paused_before_send(monkeypatch):
    """Пауза mid-scan должна блокировать отправку алерта."""
    state = {
        "paused": False,
        "signal_tfs": ["4h"],
        "sniper_sms_only": False,
        "max_entry_deviation": 5.0,
        "pivot_left": 6,
        "pivot_right": 1,
    }
    calls = {"n": 0}

    def load():
        calls["n"] += 1
        # после начала обработки монеты включаем паузу
        if calls["n"] >= 4:
            state["paused"] = True
        return dict(state)

    monkeypatch.setattr(bs, "load_bot_settings", load)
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
    ), patch("bingx_scanner.find_sms_signals", return_value=[sig]), patch(
        "bingx_scanner.find_breaker_signals", return_value=[]
    ), patch("bingx_scanner.get_trend", return_value="bullish"), patch(
        "bingx_scanner.fetch_last_price", return_value=px
    ), patch(
        "bingx_scanner.send_telegram_alert", return_value=True
    ) as send, patch("bingx_scanner.rate_limit_sleep"):
        bs.scan_all_markets(MagicMock())
    send.assert_not_called()


def test_scan_skips_when_ticker_fails(monkeypatch):
    monkeypatch.setattr(
        bs,
        "load_bot_settings",
        lambda: {
            "paused": False,
            "signal_tfs": ["4h"],
            "sniper_sms_only": False,
            "max_entry_deviation": 1.0,
        },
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
    ), patch("bingx_scanner.find_sms_signals", return_value=[sig]), patch(
        "bingx_scanner.find_breaker_signals", return_value=[]
    ), patch("bingx_scanner.get_trend", return_value="bullish"), patch(
        "bingx_scanner.fetch_last_price", return_value=None
    ), patch(
        "bingx_scanner.send_telegram_alert", return_value=True
    ) as send, patch("bingx_scanner.rate_limit_sleep"):
        bs.scan_all_markets(MagicMock())
    send.assert_not_called()


def test_scan_sends_when_price_near_entry(monkeypatch):
    monkeypatch.setattr(
        bs,
        "load_bot_settings",
        lambda: {
            "paused": False,
            "signal_tfs": ["4h"],
            "sniper_sms_only": False,
            "max_entry_deviation": 1.0,
        },
    )
    df = make_ohlcv(n=60)
    entry = 100.0
    sig = {
        "symbol": "BTC/USDT:USDT",
        "signal_type": "SMS",
        "direction": "bullish",
        "entry": entry,
        "stop": 95.0,
        "tp": 110.0,
        "timestamp": df["timestamp"].iloc[-1],
        "volume": 1.0,
    }
    with patch("bingx_scanner.get_all_usdt_futures", return_value=["BTC/USDT:USDT"]), patch(
        "bingx_scanner.update_data", return_value=df
    ), patch("bingx_scanner.find_sms_signals", return_value=[sig]), patch(
        "bingx_scanner.find_breaker_signals", return_value=[]
    ), patch("bingx_scanner.get_trend", return_value="bullish"), patch(
        "bingx_scanner.fetch_last_price", return_value=100.5
    ), patch(
        "bingx_scanner.send_telegram_alert", return_value=True
    ) as send, patch("bingx_scanner.rate_limit_sleep"):
        bs.scan_all_markets(MagicMock())
    send.assert_called_once()
    assert am.can_send_alert("BTC/USDT:USDT") is False


def test_scan_ordinary_filter_skips_sniper(monkeypatch):
    monkeypatch.setattr(
        bs,
        "load_bot_settings",
        lambda: {
            "paused": False,
            "signal_tfs": ["1h"],
            "alert_filter": bs.ALERT_FILTER_ORDINARY,
            "max_entry_deviation": 5.0,
        },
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
    # trends match → sniper → ordinary filter drops
    with patch("bingx_scanner.get_all_usdt_futures", return_value=["BTC/USDT:USDT"]), patch(
        "bingx_scanner.update_data", return_value=df
    ), patch("bingx_scanner.find_sms_signals", return_value=[sig]), patch(
        "bingx_scanner.find_breaker_signals", return_value=[]
    ), patch("bingx_scanner.get_trend", return_value="bullish"), patch(
        "bingx_scanner.fetch_last_price", return_value=px
    ), patch(
        "bingx_scanner.send_telegram_alert", return_value=True
    ) as send, patch("bingx_scanner.rate_limit_sleep"):
        bs.scan_all_markets(MagicMock())
    send.assert_not_called()


def test_scan_sniper_sms_only_skips_ordinary(monkeypatch):
    monkeypatch.setattr(
        bs,
        "load_bot_settings",
        lambda: {
            "paused": False,
            "signal_tfs": ["1h"],
            "alert_filter": bs.ALERT_FILTER_SNIPER,
            "sniper_sms_only": True,
            "max_entry_deviation": 5.0,
        },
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
    # 1h sniper needs 4h+1d match; mismatch → ordinary → filter drops
    trends = iter(["bullish", "bearish", "bullish"])
    with patch("bingx_scanner.get_all_usdt_futures", return_value=["BTC/USDT:USDT"]), patch(
        "bingx_scanner.update_data", return_value=df
    ), patch("bingx_scanner.find_sms_signals", return_value=[sig]), patch(
        "bingx_scanner.find_breaker_signals", return_value=[]
    ), patch("bingx_scanner.get_trend", side_effect=lambda *_a, **_k: next(trends)), patch(
        "bingx_scanner.fetch_last_price", return_value=px
    ), patch(
        "bingx_scanner.send_telegram_alert", return_value=True
    ) as send, patch("bingx_scanner.rate_limit_sleep"):
        bs.scan_all_markets(MagicMock())
    send.assert_not_called()


def test_scan_searches_selected_4h_only(monkeypatch):
    monkeypatch.setattr(
        bs,
        "load_bot_settings",
        lambda: {
            "paused": False,
            "signal_tfs": ["4h"],
            "pivot_left": 6,
            "pivot_right": 1,
        },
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

    def fake_sms(df_arg, symbol="", **_k):
        return [dict(sig)]

    with patch("bingx_scanner.get_all_usdt_futures", return_value=["BTC/USDT:USDT"]), patch(
        "bingx_scanner.update_data", return_value=df
    ), patch("bingx_scanner.find_sms_signals", side_effect=fake_sms) as sms, patch(
        "bingx_scanner.find_breaker_signals", return_value=[]
    ), patch("bingx_scanner.get_trend", return_value="bullish"), patch(
        "bingx_scanner.fetch_last_price", return_value=px
    ), patch(
        "bingx_scanner.send_telegram_alert", return_value=True
    ) as send, patch("bingx_scanner.rate_limit_sleep"):
        bs.scan_all_markets(MagicMock())

    assert sms.call_count == 1  # только 4h
    assert sms.call_args.kwargs["left"] == 6
    assert sms.call_args.kwargs["right"] == 1
    sent = send.call_args[0][0]
    assert sent["timeframe"] == "4h"
    assert sent["is_sniper"] is True  # 4h sniper = match 1d (bullish)
    assert sent["pivot_left"] == 6 and sent["pivot_right"] == 1


def test_scan_uses_custom_pivots(monkeypatch):
    monkeypatch.setattr(
        bs,
        "load_bot_settings",
        lambda: {
            "paused": False,
            "signal_tfs": ["1h"],
            "pivot_left": 8,
            "pivot_right": 2,
            "sniper_sms_only": False,
        },
    )
    df = make_ohlcv(n=60)
    with patch("bingx_scanner.get_all_usdt_futures", return_value=["BTC/USDT:USDT"]), patch(
        "bingx_scanner.update_data", return_value=df
    ), patch("bingx_scanner.find_sms_signals", return_value=[]) as sms, patch(
        "bingx_scanner.find_breaker_signals", return_value=[]
    ) as brk, patch("bingx_scanner.get_trend", return_value="neutral") as trend, patch(
        "bingx_scanner.rate_limit_sleep"
    ):
        bs.scan_all_markets(MagicMock())
    assert sms.call_args.kwargs["left"] == 8
    assert sms.call_args.kwargs["right"] == 2
    assert brk.call_args.kwargs["left"] == 8
    assert trend.call_args.kwargs["left"] == 8
    assert trend.call_args.kwargs["right"] == 2


def test_scan_1h_sniper_false_when_4h_mismatch(monkeypatch):
    monkeypatch.setattr(
        bs,
        "load_bot_settings",
        lambda: {"paused": False, "signal_tfs": ["1h"], "sniper_sms_only": False},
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
    trends = iter(["bullish", "bearish", "bullish"])  # 1h, 4h, 1d

    with patch("bingx_scanner.get_all_usdt_futures", return_value=["BTC/USDT:USDT"]), patch(
        "bingx_scanner.update_data", return_value=df
    ), patch("bingx_scanner.find_sms_signals", return_value=[sig]), patch(
        "bingx_scanner.find_breaker_signals", return_value=[]
    ), patch("bingx_scanner.get_trend", side_effect=lambda *_a, **_k: next(trends)), patch(
        "bingx_scanner.fetch_last_price", return_value=px
    ), patch(
        "bingx_scanner.send_telegram_alert", return_value=True
    ) as send, patch("bingx_scanner.rate_limit_sleep"):
        bs.scan_all_markets(MagicMock())

    assert send.call_args[0][0]["is_sniper"] is False
    assert send.call_args[0][0]["timeframe"] == "1h"


def test_scan_multi_tf_prefers_sniper(monkeypatch):
    monkeypatch.setattr(
        bs,
        "load_bot_settings",
        lambda: {
            "paused": False,
            "signal_tfs": ["1h", "4h"],
            "sniper_sms_only": True,
        },
    )
    df = make_ohlcv(n=60)
    px = float(df["close"].iloc[-1])
    calls = {"n": 0}

    def sms(df_arg, symbol="", **_k):
        calls["n"] += 1
        if calls["n"] == 1:
            # 1h ordinary SMS (не снайпер при 4h mismatch) — фильтр отбросит
            return [{
                "symbol": symbol,
                "signal_type": "SMS",
                "direction": "bullish",
                "entry": px,
                "stop": px * 0.99,
                "tp": px * 1.01,
                "timestamp": df["timestamp"].iloc[-2],
                "volume": 1.0,
            }]
        # 4h sniper SMS
        return [{
            "symbol": symbol,
            "signal_type": "SMS",
            "direction": "bearish",
            "entry": px,
            "stop": px * 1.01,
            "tp": px * 0.99,
            "timestamp": df["timestamp"].iloc[-1],
            "volume": 1.0,
        }]

    # trends: 1h bullish, 4h bearish, 1d bearish → 4h bearish = sniper
    trends = iter(["bullish", "bearish", "bearish"])

    with patch("bingx_scanner.get_all_usdt_futures", return_value=["X/USDT:USDT"]), patch(
        "bingx_scanner.update_data", return_value=df
    ), patch("bingx_scanner.find_sms_signals", side_effect=sms), patch(
        "bingx_scanner.find_breaker_signals", return_value=[]
    ), patch("bingx_scanner.get_trend", side_effect=lambda *_a, **_k: next(trends)), patch(
        "bingx_scanner.fetch_last_price", return_value=px
    ), patch(
        "bingx_scanner.send_telegram_alert", return_value=True
    ) as send, patch("bingx_scanner.rate_limit_sleep"):
        bs.scan_all_markets(MagicMock())

    sent = send.call_args[0][0]
    assert sent["is_sniper"] is True
    assert sent["timeframe"] == "4h"
    assert sent["direction"] == "bearish"
    assert sent["signal_type"] == "SMS"


def test_scan_stops_mid_loop_on_pause(monkeypatch):
    state = {"paused": False, "signal_tfs": ["1h"]}
    checks = {"n": 0}

    def load():
        checks["n"] += 1
        # после старта скана (первый load) на второй проверке в цикле — пауза
        if checks["n"] >= 2:
            state["paused"] = True
        return dict(state)

    monkeypatch.setattr(bs, "load_bot_settings", load)
    upd = MagicMock(return_value=make_ohlcv(40))
    with patch(
        "bingx_scanner.get_all_usdt_futures",
        return_value=["A/USDT:USDT", "B/USDT:USDT"],
    ), patch("bingx_scanner.update_data", upd), patch(
        "bingx_scanner.find_sms_signals", return_value=[]
    ), patch("bingx_scanner.find_breaker_signals", return_value=[]), patch(
        "bingx_scanner.rate_limit_sleep"
    ):
        bs.scan_all_markets(MagicMock())
    # пауза на первой итерации — до update_data не доходим
    assert upd.call_count == 0
