"""Юнит-тесты alert_memory (Шаг 1 — без интеграции в bingx_scanner)."""

from __future__ import annotations

import json

import pytest

import alert_memory as am


@pytest.fixture(autouse=True)
def _isolate_memory(tmp_path, monkeypatch):
    path = tmp_path / "alert_memory.json"
    monkeypatch.setattr(am, "ALERT_MEMORY_PATH", path)
    am.reset_alert_memory_for_tests()
    yield path
    am.reset_alert_memory_for_tests()


def test_load_save_roundtrip_and_atomic(_isolate_memory):
    path = _isolate_memory
    data = {"A/USDT:USDT": 111, "B/USDT:USDT": 222}
    am.save_alert_memory(data, path=path)
    assert path.exists()
    assert not path.with_suffix(".tmp").exists()
    am.reset_alert_memory_for_tests()
    loaded = am.load_alert_memory(path)
    assert loaded == data


def test_load_broken_json_returns_empty(_isolate_memory):
    path = _isolate_memory
    path.write_text("{not-json", encoding="utf-8")
    am.reset_alert_memory_for_tests()
    assert am.load_alert_memory(path) == {}


def test_can_send_alert_rules(monkeypatch, _isolate_memory):
    path = _isolate_memory
    now = 1_700_000_000_000
    window = am.ANTISPAM_HOURS * 3600 * 1000
    am.load_alert_memory(path)

    assert am.can_send_alert("NEW/USDT:USDT", now_ms=now) is True

    am.mark_alert_sent("BTC/USDT:USDT", now_ms=now, path=path)
    # сразу после mark — нельзя
    assert am.can_send_alert("BTC/USDT:USDT", now_ms=now + 1000) is False
    # 30 мин — нельзя
    assert am.can_send_alert(
        "BTC/USDT:USDT", now_ms=now + 30 * 60 * 1000
    ) is False
    # ровно на границе окна — можно
    assert am.can_send_alert("BTC/USDT:USDT", now_ms=now + window) is True
    # после окна — можно
    assert am.can_send_alert(
        "BTC/USDT:USDT", now_ms=now + window + 1
    ) is True


def test_can_send_does_not_read_disk_each_call(_isolate_memory, monkeypatch):
    path = _isolate_memory
    now = 1_700_000_000_000
    am.load_alert_memory(path)
    am.mark_alert_sent("BTC/USDT:USDT", now_ms=now, path=path)
    reads = {"n": 0}
    orig = am._parse_file

    def counting(p):
        reads["n"] += 1
        return orig(p)

    monkeypatch.setattr(am, "_parse_file", counting)
    assert am.can_send_alert("BTC/USDT:USDT", now_ms=now + 1000) is False
    assert reads["n"] == 0


def test_mark_alert_sent_writes_now_and_file(_isolate_memory):
    path = _isolate_memory
    now = 1_700_000_000_000
    am.load_alert_memory(path)
    got = am.mark_alert_sent("ETH/USDT:USDT", now_ms=now, path=path)
    assert got == now
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["ETH/USDT:USDT"] == now


def test_prune_expired(_isolate_memory, monkeypatch):
    path = _isolate_memory
    now = 1_700_000_000_000
    window = am.ANTISPAM_MS
    am.load_alert_memory(path)
    am.mark_alert_sent("FRESH/USDT:USDT", now_ms=now - 1000, path=path)
    am.mark_alert_sent("OLD/USDT:USDT", now_ms=now - window, path=path)
    left = am.prune_expired(now, path=path)
    assert left == 1
    assert "FRESH/USDT:USDT" in am.load_alert_memory(path)
    # prune пишет диск; load без prune ниже уже обновит state
    am.reset_alert_memory_for_tests()
    cache = am.load_alert_memory(path)
    assert "FRESH/USDT:USDT" in cache
    assert "OLD/USDT:USDT" not in cache


def test_load_does_not_prune(_isolate_memory):
    path = _isolate_memory
    now = 1_700_000_000_000
    am.save_alert_memory({"OLD/USDT:USDT": now - am.ANTISPAM_MS - 1}, path=path)
    am.reset_alert_memory_for_tests()
    loaded = am.load_alert_memory(path)
    assert "OLD/USDT:USDT" in loaded


def test_load_repeat_does_not_reset_ram(_isolate_memory):
    """Повторный load_alert_memory() при _loaded не перечитывает диск и не сбрасывает RAM."""
    path = _isolate_memory
    now = 1_700_000_000_000
    am.load_alert_memory(path)
    am.mark_alert_sent("A/USDT:USDT", now_ms=now, path=path)
    am.save_alert_memory({"B/USDT:USDT": now}, path=path)
    again = am.load_alert_memory(path)
    assert "A/USDT:USDT" in again
    assert "B/USDT:USDT" not in again
    forced = am.load_alert_memory(path, force=True)
    assert "B/USDT:USDT" in forced


def test_restart_simulation(_isolate_memory):
    """mark → save → сброс RAM → load как после рестарта → can_send False."""
    path = _isolate_memory
    now = 1_700_000_000_000
    am.load_alert_memory(path)
    am.mark_alert_sent("RARE/USDT:USDT", now_ms=now, path=path)
    am.reset_alert_memory_for_tests()
    am.load_alert_memory(path)
    assert am.can_send_alert("RARE/USDT:USDT", now_ms=now + 60_000) is False


def test_format_antispam_age_minutes_and_hours(_isolate_memory):
    path = _isolate_memory
    now = 1_700_000_000_000
    am.load_alert_memory(path)
    am.mark_alert_sent("X/USDT:USDT", now_ms=now, path=path)
    assert am.format_antispam_age("X/USDT:USDT", now_ms=now + 12 * 60 * 1000) == (
        "был 12м назад"
    )
    assert "0ч" not in am.format_antispam_age(
        "X/USDT:USDT", now_ms=now + 30 * 60 * 1000
    )
    assert am.format_antispam_age(
        "X/USDT:USDT", now_ms=now + 30 * 60 * 1000
    ) == "был 30м назад"
    assert am.format_antispam_age(
        "X/USDT:USDT", now_ms=now + 5 * 3600 * 1000
    ) == "был 5ч назад"
    age = am.format_antispam_age(
        "X/USDT:USDT", now_ms=now + int(5.2 * 3600 * 1000)
    )
    assert age.startswith("был 5.")
    assert age.endswith("ч назад")


def test_status_missing_or_broken_file_is_zero(_isolate_memory):
    path = _isolate_memory
    now = 1_700_000_000_000
    am.reset_alert_memory_for_tests()
    assert not path.exists()
    assert am.status_alert_memory_line(now, path=path) == "Alert memory: 0"
    path.write_text("{not-json", encoding="utf-8")
    am.reset_alert_memory_for_tests()
    assert am.status_alert_memory_line(now, path=path) == "Alert memory: 0"


def test_status_alert_memory_line(_isolate_memory):
    path = _isolate_memory
    now = 1_700_000_000_000
    am.load_alert_memory(path)
    assert am.status_alert_memory_line(now, path=path) == "Alert memory: 0"
    am.mark_alert_sent("A/USDT:USDT", now_ms=now, path=path)
    am.mark_alert_sent("B/USDT:USDT", now_ms=now, path=path)
    assert am.status_alert_memory_line(now, path=path) == "Alert memory: 2 монет"


def test_env_antispam_hours_default():
    assert am.ANTISPAM_HOURS >= 1
    assert am.ANTISPAM_MS == am.ANTISPAM_HOURS * 3600 * 1000
