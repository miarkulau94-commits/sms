"""Юнит-тесты pause_cache (Шаг 1 — без интеграции в bingx_scanner)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import pause_cache as pc


# Реальные фрагменты из логов BingX 109415
MSG_ALUMINIUM = (
    'NCCOALUMINIUM2USD-USDT is currently paused for trading. '
    "Next trading session: 2026-12-18 01:10:00 UTC (1797556200000) "
    "to 2026-12-18 18:44:59 UTC (1797619499000)."
)
MSG_HEATING = (
    "NCCOHEATINGOIL2USD-USDT is currently paused for trading. "
    "Next trading session: 2026-12-17 23:10:00 UTC (1797549000000) "
    "to 2026-12-18 21:49:59 UTC (1797630599000)."
)
MSG_XAUINR = (
    "NCCOXAUINR2USD-USDT is currently paused for trading. "
    "Next trading session: 2026-12-18 01:00:00 UTC (1797555600000) "
    "to 2026-12-18 02:00:00 UTC (1797559200000)."
)
MSG_CB = (
    "NCSKCB2USD-USDT is currently paused for trading. "
    "Next trading session: 2026-12-18 14:30:00 UTC (1797604200000) "
    "to 2026-12-18 21:00:00 UTC (1797627600000)."
)


@pytest.mark.parametrize(
    "msg, expected",
    [
        (MSG_ALUMINIUM, 1797619499000),
        (MSG_HEATING, 1797630599000),
        (MSG_XAUINR, 1797559200000),
        (MSG_CB, 1797627600000),
        ("no next trading session here", None),
        ("is pause 109415", None),
        (
            {"code": 109415, "msg": MSG_ALUMINIUM},
            1797619499000,
        ),
        (
            {"msg": {"msg": MSG_HEATING}},
            1797630599000,
        ),
    ],
)
def test_parse_pause_until(msg, expected):
    assert pc.parse_pause_until(msg) == expected


def test_is_paused_before_during_after_margin(tmp_path, monkeypatch):
    path = tmp_path / "pause_cache.json"
    until = 2_000_000_000_000  # фиксированный ms для границ
    margin = 5 * 60 * 1000
    monkeypatch.setattr(pc, "SAFETY_MARGIN_MS", margin)
    pc.save_pause_cache({"BTC/USDT:USDT": until}, path=path)

    # до границы: now < until - margin → paused
    assert pc.is_paused(
        "BTC/USDT:USDT", now_ms=until - margin - 1, path=path
    ) is True
    # ровно на границе until - margin → не paused
    assert pc.is_paused(
        "BTC/USDT:USDT", now_ms=until - margin, path=path
    ) is False
    # после → не paused
    assert pc.is_paused(
        "BTC/USDT:USDT", now_ms=until + 1, path=path
    ) is False
    # нет в кэше
    assert pc.is_paused("ETH/USDT:USDT", now_ms=until - margin - 1, path=path) is False


def test_set_paused_with_until_and_fallback(tmp_path, capsys):
    path = tmp_path / "pause_cache.json"
    until = 1797619499000
    got = pc.set_paused("NCCO/USDT:USDT", pause_until_ms=until, path=path)
    assert got == until
    assert pc.load_pause_cache(path)["NCCO/USDT:USDT"] == until
    out = capsys.readouterr().out
    assert "[pause] NCCO/USDT:USDT: до" in out
    assert "UTC, кэш" in out

    now = 1_700_000_000_000
    prefix = "PARSE_FAIL_HEAD_"
    body = prefix + ("A" * (200 - len(prefix))) + "TAIL_SHOULD_NOT_LOG"
    got2 = pc.set_paused(
        "X/USDT:USDT", pause_until_ms=None, now_ms=now, body=body, path=path
    )
    assert got2 == now + 60 * 60 * 1000
    assert pc.load_pause_cache(path)["X/USDT:USDT"] == got2
    out2 = capsys.readouterr().out
    assert "parse failed, fallback 60m" in out2
    assert "body:" in out2
    assert body[:200] in out2
    assert "TAIL_SHOULD_NOT_LOG" not in out2


def test_load_save_roundtrip_and_atomic(tmp_path):
    path = tmp_path / "pause_cache.json"
    data = {"A/USDT:USDT": 111, "B/USDT:USDT": 222}
    pc.save_pause_cache(data, path=path)
    assert path.exists()
    assert not path.with_suffix(".tmp").exists()
    assert pc.load_pause_cache(path) == data


def test_load_broken_json_returns_empty(tmp_path):
    path = tmp_path / "pause_cache.json"
    path.write_text("{not-json", encoding="utf-8")
    assert pc.load_pause_cache(path) == {}


def test_load_does_not_prune(tmp_path, monkeypatch):
    path = tmp_path / "pause_cache.json"
    now = 1_700_000_000_000
    margin = 5 * 60 * 1000
    monkeypatch.setattr(pc, "SAFETY_MARGIN_MS", margin)
    # протухшая запись
    pc.save_pause_cache({"OLD/USDT:USDT": now - 1}, path=path)
    loaded = pc.load_pause_cache(path)
    assert "OLD/USDT:USDT" in loaded  # load без prune


def test_prune_expired(tmp_path, monkeypatch):
    path = tmp_path / "pause_cache.json"
    now = 1_700_000_000_000
    margin = 5 * 60 * 1000
    monkeypatch.setattr(pc, "SAFETY_MARGIN_MS", margin)
    pc.save_pause_cache(
        {
            "ACTIVE/USDT:USDT": now + margin + 60_000,
            "DEAD/USDT:USDT": now,  # now >= until - margin
        },
        path=path,
    )
    left = pc.prune_expired(now, path=path)
    assert left == 1
    cache = pc.load_pause_cache(path)
    assert "ACTIVE/USDT:USDT" in cache
    assert "DEAD/USDT:USDT" not in cache


def test_status_pause_cache_line(tmp_path, monkeypatch):
    path = tmp_path / "pause_cache.json"
    now = 1_700_000_000_000
    margin = 5 * 60 * 1000
    monkeypatch.setattr(pc, "SAFETY_MARGIN_MS", margin)

    assert pc.status_pause_cache_line(now, path=path) == "Pause cache: 0"

    # ближайшее через 1ч 30м
    until = now + (90 * 60 * 1000)
    pc.save_pause_cache({"A/USDT:USDT": until, "B/USDT:USDT": until + 3600_000}, path=path)
    line = pc.status_pause_cache_line(now, path=path)
    assert line.startswith("Pause cache: 2 монет")
    assert "через 1ч 30м" in line

    # «через 0ч 5м»: margin=0, иначе prune съест until=now+5m
    monkeypatch.setattr(pc, "SAFETY_MARGIN_MS", 0)
    pc.save_pause_cache({"Z/USDT:USDT": now + 5 * 60 * 1000}, path=path)
    line2 = pc.status_pause_cache_line(now, path=path)
    assert "Pause cache: 1 монет" in line2
    assert "через 0ч 5м" in line2

    # delta == 0 → «открывается сейчас»
    # (prune при until==now удаляет запись — подменяем prune, оставляем кэш)
    pc.save_pause_cache({"Z/USDT:USDT": now}, path=path)
    monkeypatch.setattr(pc, "prune_expired", lambda *a, **k: 1)
    line3 = pc.status_pause_cache_line(now, path=path)
    assert "открывается сейчас" in line3


def test_format_pause_until_utc():
    # 1797619499000 → 2026-12-18 18:44:59 UTC → HH:MM UTC
    assert pc.format_pause_until_utc(1797619499000) == "18:44 UTC"
