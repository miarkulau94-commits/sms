"""Тесты вселенной top200: CMC → BingX, стейблы, кэш."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import requests

import universe as uni


def _cmc_response(rows, status=200):
    resp = MagicMock()
    resp.status_code = status
    resp.json.return_value = {"data": rows}
    return resp


def test_load_save_roundtrip_and_atomic(tmp_path):
    path = tmp_path / "universe_cache.json"
    saved = uni.save_universe_cache(
        ["BTC/USDT:USDT", "ETH/USDT:USDT"],
        updated_at_ms=1_700_000_000_000,
        path=path,
    )
    assert saved["symbols"] == ["BTC/USDT:USDT", "ETH/USDT:USDT"]
    assert path.exists()
    assert not path.with_suffix(".tmp").exists()
    loaded = uni.load_universe_cache(path)
    assert loaded == saved


def test_load_broken_json_returns_empty(tmp_path):
    path = tmp_path / "universe_cache.json"
    path.write_text("{not-json", encoding="utf-8")
    assert uni.load_universe_cache(path) == {}


def test_fetch_top200_success_and_filters_stables(monkeypatch, capsys):
    monkeypatch.setenv("CMC_API_KEY", "test-key")
    rows = [
        {"symbol": "BTC", "tags": ["mineable"]},
        {"symbol": "ETH", "tags": []},
        {"symbol": "USDT", "tags": ["stablecoin"]},
        {"symbol": "USDC", "tags": ["stablecoin", "asset-backed-stablecoin"]},
        {"symbol": "DAI", "tags": ["stablecoin"]},
        {"symbol": "SOL", "tags": ["pos"]},
    ]
    with patch("universe.requests.get", return_value=_cmc_response(rows)) as get:
        out = uni.fetch_top200_symbols()
    assert out == ["BTC", "ETH", "SOL"]
    assert get.call_args.kwargs["headers"]["X-CMC_PRO_API_KEY"] == "test-key"
    assert get.call_args.kwargs["params"]["limit"] == 200
    log = capsys.readouterr().out
    assert "[info] universe: отфильтровано 3 стейблкоинов" in log
    assert "USDT" in log and "USDC" in log and "DAI" in log


def test_fetch_top200_fallback_stable_list_without_tags(monkeypatch):
    monkeypatch.setenv("CMC_API_KEY", "test-key")
    rows = [
        {"symbol": "BTC"},
        {"symbol": "USDT"},
        {"symbol": "ETH"},
    ]
    with patch("universe.requests.get", return_value=_cmc_response(rows)):
        out = uni.fetch_top200_symbols()
    assert out == ["BTC", "ETH"]


def test_fetch_top200_missing_key_returns_none(monkeypatch):
    monkeypatch.delenv("CMC_API_KEY", raising=False)
    with patch("universe.requests.get") as get:
        assert uni.fetch_top200_symbols() is None
    get.assert_not_called()


def test_fetch_top200_network_error_returns_none(monkeypatch):
    monkeypatch.setenv("CMC_API_KEY", "test-key")
    with patch(
        "universe.requests.get",
        side_effect=requests.RequestException("timeout"),
    ):
        assert uni.fetch_top200_symbols() is None


def test_fetch_top200_non_200_returns_none(monkeypatch):
    monkeypatch.setenv("CMC_API_KEY", "test-key")
    with patch("universe.requests.get", return_value=_cmc_response([], status=401)):
        assert uni.fetch_top200_symbols() is None


def test_map_cmc_to_bingx_aliases_and_skips():
    bingx = {
        "BTC/USDT:USDT",
        "1000PEPE/USDT:USDT",
        "POL/USDT:USDT",
        "USDT/USDT:USDT",
        "USDC/USDT:USDT",
        "DAI/USDT:USDT",
    }
    out = uni.map_cmc_to_bingx(
        ["BTC", "PEPE", "MATIC", "NOPE", "USDT", "USDC", "DAI"],
        bingx,
    )
    assert out == ["BTC/USDT:USDT", "1000PEPE/USDT:USDT", "POL/USDT:USDT"]


def test_map_cmc_to_bingx_1000_fallback_without_alias():
    bingx = {"1000FOO/USDT:USDT"}
    assert uni.map_cmc_to_bingx(["FOO"], bingx) == ["1000FOO/USDT:USDT"]


def test_get_top200_fresh_cache_skips_cmc(tmp_path, monkeypatch):
    path = tmp_path / "universe_cache.json"
    now = 1_800_000_000_000
    uni.save_universe_cache(
        ["BTC/USDT:USDT"],
        updated_at_ms=now - 1000,
        path=path,
    )
    fetch = MagicMock(side_effect=AssertionError("CMC не должен вызываться"))
    monkeypatch.setattr(uni, "fetch_top200_symbols", fetch)
    out = uni.get_top200_bingx_symbols(
        {"BTC/USDT:USDT"},
        path=path,
        now_ms=now,
    )
    assert out == ["BTC/USDT:USDT"]
    fetch.assert_not_called()


def test_get_top200_expired_cache_fetches_and_saves(tmp_path, monkeypatch):
    path = tmp_path / "universe_cache.json"
    now = 1_800_000_000_000
    ttl_ms = uni.universe_cache_ttl_ms()
    uni.save_universe_cache(
        ["OLD/USDT:USDT"],
        updated_at_ms=now - ttl_ms - 1,
        path=path,
    )
    monkeypatch.setattr(uni, "fetch_top200_symbols", lambda: ["BTC", "ETH"])
    out = uni.get_top200_bingx_symbols(
        {"BTC/USDT:USDT", "ETH/USDT:USDT"},
        path=path,
        now_ms=now,
    )
    assert out == ["BTC/USDT:USDT", "ETH/USDT:USDT"]
    loaded = uni.load_universe_cache(path)
    assert loaded["symbols"] == out
    assert loaded["updated_at_ms"] == now


def test_get_top200_fetch_fail_uses_stale_cache(tmp_path, monkeypatch, capsys):
    path = tmp_path / "universe_cache.json"
    now = 1_800_000_000_000
    updated = now - uni.universe_cache_ttl_ms() - 5
    uni.save_universe_cache(["ETH/USDT:USDT"], updated_at_ms=updated, path=path)
    monkeypatch.setattr(uni, "fetch_top200_symbols", lambda: None)
    out = uni.get_top200_bingx_symbols({"ETH/USDT:USDT"}, path=path, now_ms=now)
    assert out == ["ETH/USDT:USDT"]
    log = capsys.readouterr().out
    assert "[warn] universe: CMC недоступен, использую кэш от " in log
    assert uni.load_universe_cache(path)["updated_at_ms"] == updated


def test_get_top200_fetch_fail_without_cache_returns_none(tmp_path, monkeypatch, capsys):
    path = tmp_path / "universe_cache.json"
    monkeypatch.setattr(uni, "fetch_top200_symbols", lambda: None)
    out = uni.get_top200_bingx_symbols({"BTC/USDT:USDT"}, path=path, now_ms=1)
    assert out is None
    log = capsys.readouterr().out
    assert "[warn] universe: CMC недоступен, кэша нет — работаю в all" in log


def test_clear_universe_cache(tmp_path):
    path = tmp_path / "universe_cache.json"
    uni.save_universe_cache(["BTC/USDT:USDT"], updated_at_ms=1, path=path)
    uni.clear_universe_cache(path)
    assert not path.exists()
    assert uni.load_universe_cache(path) == {}


def _isolate_scan(monkeypatch, tmp_path, mode: str):
    import bingx_scanner as bs
    import pause_cache as pc

    monkeypatch.setattr(pc, "PAUSE_CACHE_PATH", tmp_path / "pause_cache.json")
    monkeypatch.setattr(uni, "UNIVERSE_CACHE_PATH", tmp_path / "universe_cache.json")
    monkeypatch.setattr(
        bs,
        "load_bot_settings",
        lambda: {
            "paused": False,
            "signal_tfs": ["1h"],
            "universe_mode": mode,
            "alert_filter": bs.ALERT_FILTER_ALL,
        },
    )
    return bs


def test_scan_top200_filters_symbols(monkeypatch, tmp_path, capsys):
    bs = _isolate_scan(monkeypatch, tmp_path, "top200")
    uni.save_universe_cache(
        ["BTC/USDT:USDT", "ETH/USDT:USDT"],
        updated_at_ms=int(uni.time.time() * 1000),
    )
    seen = []

    def fake_update(symbol, timeframe="1h", exchange=None):
        seen.append(symbol)
        return None

    with patch(
        "bingx_scanner.get_all_usdt_futures",
        return_value=["BTC/USDT:USDT", "DOGE/USDT:USDT", "ETH/USDT:USDT"],
    ), patch("bingx_scanner.update_data", side_effect=fake_update), patch(
        "bingx_scanner.rate_limit_sleep"
    ):
        bs.scan_all_markets(MagicMock())
    assert "BTC/USDT:USDT" in seen and "ETH/USDT:USDT" in seen
    assert "DOGE/USDT:USDT" not in seen
    out = capsys.readouterr().out
    assert "[scan] старт, пар: 2 (universe: top200, 2 монет, без стейблов)" in out


def test_scan_all_keeps_every_pair(monkeypatch, tmp_path, capsys):
    bs = _isolate_scan(monkeypatch, tmp_path, "all")
    seen = []

    def fake_update(symbol, timeframe="1h", exchange=None):
        seen.append(symbol)
        return None

    with patch(
        "bingx_scanner.get_all_usdt_futures",
        return_value=["BTC/USDT:USDT", "DOGE/USDT:USDT"],
    ), patch("bingx_scanner.update_data", side_effect=fake_update), patch(
        "bingx_scanner.rate_limit_sleep"
    ):
        bs.scan_all_markets(MagicMock())
    assert "BTC/USDT:USDT" in seen and "DOGE/USDT:USDT" in seen
    out = capsys.readouterr().out
    assert "[scan] старт, пар: 2 (universe: all)" in out


def test_scan_top200_cmc_fail_uses_cache(monkeypatch, tmp_path, capsys):
    bs = _isolate_scan(monkeypatch, tmp_path, "top200")
    uni.save_universe_cache(["BTC/USDT:USDT"], updated_at_ms=1)
    monkeypatch.setattr(uni, "fetch_top200_symbols", lambda: None)
    seen = []

    def fake_update(symbol, timeframe="1h", exchange=None):
        seen.append(symbol)
        return None

    with patch(
        "bingx_scanner.get_all_usdt_futures",
        return_value=["BTC/USDT:USDT", "DOGE/USDT:USDT"],
    ), patch("bingx_scanner.update_data", side_effect=fake_update), patch(
        "bingx_scanner.rate_limit_sleep"
    ):
        bs.scan_all_markets(MagicMock())
    assert "BTC/USDT:USDT" in seen
    assert "DOGE/USDT:USDT" not in seen
    out = capsys.readouterr().out
    assert "использую кэш от" in out
    assert "universe: top200, 1 монет, без стейблов" in out


def test_scan_top200_cmc_fail_without_cache_falls_back_to_all(
    monkeypatch, tmp_path, capsys
):
    bs = _isolate_scan(monkeypatch, tmp_path, "top200")
    monkeypatch.setattr(uni, "fetch_top200_symbols", lambda: None)
    seen = []

    def fake_update(symbol, timeframe="1h", exchange=None):
        seen.append(symbol)
        return None

    with patch(
        "bingx_scanner.get_all_usdt_futures",
        return_value=["BTC/USDT:USDT", "DOGE/USDT:USDT"],
    ), patch("bingx_scanner.update_data", side_effect=fake_update), patch(
        "bingx_scanner.rate_limit_sleep"
    ):
        bs.scan_all_markets(MagicMock())
    assert "BTC/USDT:USDT" in seen and "DOGE/USDT:USDT" in seen
    out = capsys.readouterr().out
    assert "[warn] universe: CMC недоступен, кэша нет — работаю в all" in out
    assert "[scan] старт, пар: 2 (universe: all)" in out


def test_pause_save_keeps_universe_mode(tmp_path, monkeypatch):
    import bingx_scanner as bs

    monkeypatch.setattr(bs, "DATA_DIR", tmp_path)
    monkeypatch.setattr(bs, "SETTINGS_PATH", tmp_path / "bot_settings.json")
    monkeypatch.setattr(bs, "request_wake", lambda: None)
    bs.save_bot_settings({"paused": False, "universe_mode": "top200"})
    bs._apply_confirmed_action("pause", {})
    loaded = bs.load_bot_settings()
    assert loaded["paused"] is True
    assert loaded["universe_mode"] == "top200"


def test_status_universe_lines(monkeypatch, tmp_path):
    import bingx_scanner as bs

    monkeypatch.setattr(uni, "UNIVERSE_CACHE_PATH", tmp_path / "universe_cache.json")
    monkeypatch.setattr(bs, "seconds_until_next_selected_candles", lambda *_a, **_k: 60.0)
    monkeypatch.setattr(bs, "_bingx_universe_pair_count", None)
    monkeypatch.setattr(
        bs,
        "load_bot_settings",
        lambda: {"paused": False, "signal_tfs": ["1h"], "universe_mode": "all"},
    )
    st = bs._settings_status_text()
    assert "Universe: all" in st
    assert "Universe: all (" not in st

    monkeypatch.setattr(bs, "_bingx_universe_pair_count", 1168)
    st_all = bs._settings_status_text()
    assert "Universe: all (1168 пар)" in st_all

    uni.save_universe_cache(
        ["BTC/USDT:USDT", "ETH/USDT:USDT"],
        updated_at_ms=1,
    )
    monkeypatch.setattr(
        bs,
        "load_bot_settings",
        lambda: {"paused": False, "signal_tfs": ["1h"], "universe_mode": "top200"},
    )
    st_top = bs._settings_status_text()
    assert "Universe: top200 (2 монет, без стейблов)" in st_top


def test_universe_commands(monkeypatch, tmp_path):
    import bingx_scanner as bs

    monkeypatch.setattr(bs, "TELEGRAM_CHAT_ID", "42")
    monkeypatch.setattr(bs, "DATA_DIR", tmp_path)
    monkeypatch.setattr(bs, "SETTINGS_PATH", tmp_path / "bot_settings.json")
    monkeypatch.setattr(uni, "UNIVERSE_CACHE_PATH", tmp_path / "universe_cache.json")
    monkeypatch.setattr(bs, "_pending_confirm", {})
    bs.save_bot_settings({"paused": False, "universe_mode": "all"})
    sent = []
    asked = []
    monkeypatch.setattr(bs, "_tg_send", lambda chat_id, text, **_k: sent.append(text))
    monkeypatch.setattr(
        bs,
        "_ask_confirm",
        lambda chat_id, action, title, payload=None: asked.append(
            (action, title, payload)
        ),
    )

    bs.handle_telegram_message({"chat": {"id": "42"}, "text": "/universe"})
    assert sent and "Universe: all" in sent[-1]
    assert asked == []

    bs.handle_telegram_message({"chat": {"id": "42"}, "text": "/universe top200"})
    bs.handle_telegram_message({"chat": {"id": "42"}, "text": "/universe all"})
    assert asked[0][0] == "universe" and asked[0][2] == {"universe_mode": "top200"}
    assert asked[1][2] == {"universe_mode": "all"}
    assert "следующего скана" in asked[0][1]


def test_universe_top200_without_key_keeps_mode(monkeypatch, tmp_path):
    import bingx_scanner as bs

    monkeypatch.setattr(bs, "DATA_DIR", tmp_path)
    monkeypatch.setattr(bs, "SETTINGS_PATH", tmp_path / "bot_settings.json")
    monkeypatch.delenv("CMC_API_KEY", raising=False)
    bs.save_bot_settings({"paused": False, "universe_mode": "all"})
    msg = bs._apply_confirmed_action("universe", {"universe_mode": "top200"})
    assert "CMC_API_KEY не задан в .env" in msg
    assert bs.load_bot_settings()["universe_mode"] == "all"


def test_universe_top200_cmc_down_without_cache_keeps_mode(monkeypatch, tmp_path):
    import bingx_scanner as bs

    monkeypatch.setattr(bs, "DATA_DIR", tmp_path)
    monkeypatch.setattr(bs, "SETTINGS_PATH", tmp_path / "bot_settings.json")
    monkeypatch.setattr(uni, "UNIVERSE_CACHE_PATH", tmp_path / "universe_cache.json")
    monkeypatch.setenv("CMC_API_KEY", "test-key")
    monkeypatch.setattr(uni, "fetch_top200_symbols", lambda: None)
    bs.save_bot_settings({"paused": False, "universe_mode": "all"})
    with patch("bingx_scanner.get_all_usdt_futures", return_value=["BTC/USDT:USDT"]):
        msg = bs._apply_confirmed_action("universe", {"universe_mode": "top200"})
    assert "CMC недоступен, кэша нет — режим не изменён" in msg
    assert bs.load_bot_settings()["universe_mode"] == "all"


def test_universe_top200_cmc_down_with_cache_switches(monkeypatch, tmp_path, capsys):
    import bingx_scanner as bs

    monkeypatch.setattr(bs, "DATA_DIR", tmp_path)
    monkeypatch.setattr(bs, "SETTINGS_PATH", tmp_path / "bot_settings.json")
    monkeypatch.setattr(uni, "UNIVERSE_CACHE_PATH", tmp_path / "universe_cache.json")
    monkeypatch.setenv("CMC_API_KEY", "test-key")
    uni.save_universe_cache(["BTC/USDT:USDT"], updated_at_ms=1)
    monkeypatch.setattr(uni, "fetch_top200_symbols", lambda: None)
    bs.save_bot_settings({"paused": False, "universe_mode": "all"})
    with patch("bingx_scanner.get_all_usdt_futures", return_value=["BTC/USDT:USDT"]):
        msg = bs._apply_confirmed_action("universe", {"universe_mode": "top200"})
    assert "top200" in msg
    assert bs.load_bot_settings()["universe_mode"] == "top200"
    assert "использую кэш от" in capsys.readouterr().out


def test_universe_refresh_updates_cache_not_mode(monkeypatch, tmp_path, capsys):
    import bingx_scanner as bs

    monkeypatch.setattr(bs, "TELEGRAM_CHAT_ID", "42")
    monkeypatch.setattr(bs, "DATA_DIR", tmp_path)
    monkeypatch.setattr(bs, "SETTINGS_PATH", tmp_path / "bot_settings.json")
    monkeypatch.setattr(uni, "UNIVERSE_CACHE_PATH", tmp_path / "universe_cache.json")
    bs.save_bot_settings({"paused": False, "universe_mode": "all"})
    sent = []
    monkeypatch.setattr(bs, "_tg_send", lambda chat_id, text, **_k: sent.append(text))
    monkeypatch.setattr(uni, "fetch_top200_symbols", lambda: ["BTC", "USDT"])
    monkeypatch.setattr(uni, "last_stable_filtered_count", lambda: 1)
    with patch(
        "bingx_scanner.get_all_usdt_futures",
        return_value=["BTC/USDT:USDT", "USDT/USDT:USDT"],
    ):
        bs.handle_telegram_message({"chat": {"id": "42"}, "text": "/universe refresh"})
    assert uni.load_universe_cache()["symbols"] == ["BTC/USDT:USDT"]
    assert bs.load_bot_settings()["universe_mode"] == "all"
    assert "1" in sent[-1]
    log = capsys.readouterr().out
    assert "[info] universe refresh:" in log


def test_universe_refresh_cmc_down_keeps_cache(monkeypatch, tmp_path, capsys):
    import bingx_scanner as bs

    monkeypatch.setattr(bs, "TELEGRAM_CHAT_ID", "42")
    monkeypatch.setattr(uni, "UNIVERSE_CACHE_PATH", tmp_path / "universe_cache.json")
    uni.save_universe_cache(["ETH/USDT:USDT"], updated_at_ms=123)
    monkeypatch.setattr(uni, "fetch_top200_symbols", lambda: None)
    sent = []
    monkeypatch.setattr(bs, "TELEGRAM_CHAT_ID", "42")
    monkeypatch.setattr(bs, "_tg_send", lambda chat_id, text, **_k: sent.append(text))
    with patch("bingx_scanner.get_all_usdt_futures", return_value=["ETH/USDT:USDT"]):
        bs.handle_telegram_message({"chat": {"id": "42"}, "text": "/universe refresh"})
    assert uni.load_universe_cache()["symbols"] == ["ETH/USDT:USDT"]
    assert uni.load_universe_cache()["updated_at_ms"] == 123
    assert "не изменён" in sent[-1]
    assert "кэш не изменён" in capsys.readouterr().out


def test_menu_includes_universe():
    import bingx_scanner as bs

    names = [c["command"] for c in bs.BOT_MENU_COMMANDS]
    assert "universe" in names
    desc = {c["command"]: c["description"] for c in bs.BOT_MENU_COMMANDS}
    assert "🌐" in desc["universe"]
