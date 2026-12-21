"""Юнит-тесты alert_stats (Шаг 1 — без интеграции в bingx_scanner)."""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pytest

import alert_stats as astats


@pytest.fixture(autouse=True)
def _isolate_log(tmp_path, monkeypatch):
    path = tmp_path / "alert_log.json"
    monkeypatch.setattr(astats, "ALERT_LOG_PATH", path)
    monkeypatch.setattr(astats, "DATA_DIR", tmp_path)
    astats.reset_alert_log_for_tests()
    yield path
    astats.reset_alert_log_for_tests()


def _write_csv(path: Path, rows: list[dict]) -> None:
    pd.DataFrame(rows).to_csv(path, index=False)


def _bar(ts_ms: int, high: float, low: float, close: float, open_: float | None = None) -> dict:
    ts = pd.Timestamp(ts_ms, unit="ms", tz="UTC")
    o = open_ if open_ is not None else close
    return {
        "timestamp": ts.isoformat(),
        "open": o,
        "high": high,
        "low": low,
        "close": close,
        "volume": 1.0,
    }


def test_load_save_roundtrip_and_atomic(_isolate_log):
    path = _isolate_log
    rec = astats.log_alert(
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
        path=path,
    )
    assert path.exists()
    assert not path.with_suffix(".tmp").exists()
    assert rec["status"] == "open"
    assert rec["alert_filter"] == "sniper_sms"
    assert rec["universe_mode"] == "all"
    astats.reset_alert_log_for_tests()
    loaded = astats.load_alert_log(path)
    assert len(loaded) == 1
    assert loaded[0]["symbol"] == "BTC/USDT:USDT"
    assert loaded[0]["alert_filter"] == "sniper_sms"


def test_load_broken_json_returns_empty(_isolate_log):
    path = _isolate_log
    path.write_text("{not-json", encoding="utf-8")
    astats.reset_alert_log_for_tests()
    assert astats.load_alert_log(path) == []


def test_prune_keeps_open_and_limit(_isolate_log, monkeypatch):
    path = _isolate_log
    monkeypatch.setattr(astats, "MAX_ALERT_LOG", 5)
    # 4 closed + 3 open = 7 → keep all 3 open + 2 newest closed
    for i in range(4):
        astats.log_alert(
            {
                "symbol": f"C{i}/USDT:USDT",
                "tf": "1h",
                "direction": "bullish",
                "entry": 10.0,
                "sl": 9.0,
                "tp": 12.0,
                "created_at_ms": 1_000 + i,
                "type": "SMS",
                "alert_filter": "all_sms",
                "universe_mode": "all",
            },
            path=path,
        )
    with astats._lock:
        for rec in astats._state:
            if rec["symbol"].startswith("C"):
                rec["status"] = "hit_tp"
                rec["r_multiple"] = 1.0
                rec["exit_price"] = 12.0
                rec["closed_at_ms"] = rec["created_at_ms"] + 1
        snap = [dict(r) for r in astats._state]
    astats.save_alert_log(snap, path=path)
    for i in range(3):
        astats.log_alert(
            {
                "symbol": f"O{i}/USDT:USDT",
                "tf": "1h",
                "direction": "bullish",
                "entry": 10.0,
                "sl": 9.0,
                "tp": 12.0,
                "created_at_ms": 2_000 + i,
                "type": "SMS",
                "alert_filter": "all_sms",
                "universe_mode": "all",
            },
            path=path,
        )
    loaded = astats.load_alert_log(path, force=True)
    assert len(loaded) == 5
    opens = [r for r in loaded if r["status"] == "open"]
    assert len(opens) == 3
    assert all(r["symbol"].startswith("O") for r in opens)


def test_update_outcomes_long_tp(_isolate_log, tmp_path):
    path = _isolate_log
    created = 1_700_000_000_000
    astats.log_alert(
        {
            "symbol": "BTC/USDT:USDT",
            "tf": "1h",
            "direction": "bullish",
            "entry": 100.0,
            "sl": 90.0,
            "tp": 120.0,
            "created_at_ms": created,
            "type": "SMS",
            "alert_filter": "sniper_sms",
            "universe_mode": "all",
        },
        path=path,
    )
    csv_path = tmp_path / "BTC_USDT_USDT_1h.csv"
    _write_csv(
        csv_path,
        [
            _bar(created - 3_600_000, 101, 99, 100),
            _bar(created + 3_600_000, 121, 100, 120),
        ],
    )
    stats = astats.update_outcomes(
        path=path,
        csv_path_fn=lambda _s, _t: csv_path,
    )
    assert stats["updated"] == 1
    assert stats["tp"] == 1
    rec = astats.load_alert_log(path, force=True)[0]
    assert rec["status"] == "hit_tp"
    assert rec["r_multiple"] == pytest.approx(2.0)


def test_update_outcomes_long_sl(_isolate_log, tmp_path):
    path = _isolate_log
    created = 1_700_000_000_000
    astats.log_alert(
        {
            "symbol": "ETH/USDT:USDT",
            "tf": "1h",
            "direction": "bullish",
            "entry": 100.0,
            "sl": 90.0,
            "tp": 120.0,
            "created_at_ms": created,
            "type": "SMS",
            "alert_filter": "all_sms",
            "universe_mode": "top200",
        },
        path=path,
    )
    csv_path = tmp_path / "ETH_USDT_USDT_1h.csv"
    _write_csv(
        csv_path,
        [
            _bar(created + 3_600_000, 105, 89, 91),
        ],
    )
    astats.update_outcomes(path=path, csv_path_fn=lambda _s, _t: csv_path)
    rec = astats.load_alert_log(path, force=True)[0]
    assert rec["status"] == "hit_sl"
    assert rec["r_multiple"] == pytest.approx(-1.0)


def test_update_outcomes_short_tp_and_same_bar_prefers_sl(_isolate_log, tmp_path):
    path = _isolate_log
    created = 1_700_000_000_000
    # short TP
    astats.log_alert(
        {
            "symbol": "AAA/USDT:USDT",
            "tf": "4h",
            "direction": "bearish",
            "entry": 100.0,
            "sl": 110.0,
            "tp": 80.0,
            "created_at_ms": created,
            "type": "Breakout",
            "alert_filter": "all",
            "universe_mode": "all",
        },
        path=path,
    )
    csv_a = tmp_path / "AAA_USDT_USDT_4h.csv"
    _write_csv(csv_a, [_bar(created + 4 * 3_600_000, 99, 79, 81)])
    astats.update_outcomes(
        path=path,
        csv_path_fn=lambda s, t: csv_a if "AAA" in s else tmp_path / "x.csv",
    )
    rec = next(r for r in astats.load_alert_log(path, force=True) if "AAA" in r["symbol"])
    assert rec["status"] == "hit_tp"
    assert rec["r_multiple"] == pytest.approx(2.0)

    # same bar TP+SL → SL
    astats.log_alert(
        {
            "symbol": "BBB/USDT:USDT",
            "tf": "1h",
            "direction": "bullish",
            "entry": 100.0,
            "sl": 90.0,
            "tp": 120.0,
            "created_at_ms": created + 10,
            "type": "SMS",
            "alert_filter": "all_sms",
            "universe_mode": "all",
        },
        path=path,
    )
    csv_b = tmp_path / "BBB_USDT_USDT_1h.csv"
    _write_csv(csv_b, [_bar(created + 3_600_000, 130, 80, 100)])

    def csv_fn(symbol: str, tf: str) -> Path:
        if "BBB" in symbol:
            return csv_b
        if "AAA" in symbol:
            return csv_a
        return tmp_path / "missing.csv"

    astats.update_outcomes(path=path, csv_path_fn=csv_fn)
    rec_b = next(r for r in astats.load_alert_log(path, force=True) if "BBB" in r["symbol"])
    assert rec_b["status"] == "hit_sl"
    assert rec_b["r_multiple"] == pytest.approx(-1.0)


def test_update_outcomes_expired_signed_r(_isolate_log, tmp_path, monkeypatch):
    path = _isolate_log
    monkeypatch.setitem(astats.STATS_EXPIRY_BARS, "1h", 2)
    created = 1_700_000_000_000
    astats.log_alert(
        {
            "symbol": "SOL/USDT:USDT",
            "tf": "1h",
            "direction": "bullish",
            "entry": 100.0,
            "sl": 90.0,
            "tp": 150.0,
            "created_at_ms": created,
            "type": "SMS",
            "alert_filter": "sniper_sms",
            "universe_mode": "all",
        },
        path=path,
    )
    csv_path = tmp_path / "SOL_USDT_USDT_1h.csv"
    _write_csv(
        csv_path,
        [
            _bar(created + 3_600_000, 105, 95, 102),
            _bar(created + 2 * 3_600_000, 108, 96, 104),
        ],
    )
    stats = astats.update_outcomes(path=path, csv_path_fn=lambda _s, _t: csv_path)
    assert stats["expired"] == 1
    rec = astats.load_alert_log(path, force=True)[0]
    assert rec["status"] == "expired"
    # (104 - 100) / 10 = 0.4
    assert rec["r_multiple"] == pytest.approx(0.4)


def test_update_outcomes_refresh_errors_leave_open(_isolate_log, tmp_path):
    path = _isolate_log
    created = 1_700_000_000_000
    astats.log_alert(
        {
            "symbol": "X/USDT:USDT",
            "tf": "1h",
            "direction": "bullish",
            "entry": 1.0,
            "sl": 0.5,
            "tp": 2.0,
            "created_at_ms": created,
            "type": "SMS",
            "alert_filter": "all_sms",
            "universe_mode": "all",
        },
        path=path,
    )

    def boom(_s, _t):
        raise RuntimeError("network")

    stats = astats.update_outcomes(path=path, refresh_fn=boom)
    assert stats["updated"] == 0
    rec = astats.load_alert_log(path, force=True)[0]
    assert rec["status"] == "open"


def test_get_stats_wr_expectancy_and_breakdowns(_isolate_log):
    path = _isolate_log
    now = 1_700_000_000_000
    samples = [
        ("A", "1h", "SMS", "sniper_sms", "all", "hit_tp", 2.0, now - 1000),
        ("B", "1h", "SMS", "sniper_sms", "all", "hit_sl", -1.0, now - 900),
        ("C", "4h", "Breakout", "all", "top200", "expired", 0.5, now - 800),
        ("D", "1d", "SMS", "all_sms", "all", "open", None, now - 100),
    ]
    for sym, tf, typ, af, um, status, r, created in samples:
        astats.log_alert(
            {
                "symbol": f"{sym}/USDT:USDT",
                "tf": tf,
                "direction": "bullish",
                "entry": 10.0,
                "sl": 9.0,
                "tp": 12.0,
                "created_at_ms": created,
                "type": typ,
                "alert_filter": af,
                "universe_mode": um,
            },
            path=path,
        )
    with astats._lock:
        for rec in astats._state:
            base = rec["symbol"].split("/")[0]
            for sym, _tf, _typ, _af, _um, status, r, created in samples:
                if base == sym:
                    rec["status"] = status
                    rec["r_multiple"] = r
                    if status != "open":
                        rec["closed_at_ms"] = created + 1
                        rec["exit_price"] = 11.0
        snap = [dict(x) for x in astats._state]
    astats.save_alert_log(snap, path=path)

    stats = astats.get_stats(path=path, now_ms=now)
    assert stats["total"] == 4
    assert stats["tp"] == 1
    assert stats["sl"] == 1
    assert stats["expired"] == 1
    assert stats["open"] == 1
    assert stats["wr"] == pytest.approx(50.0)
    # mean R over tp+sl+expired: (2 + -1 + 0.5) / 3
    assert stats["expectancy"] == pytest.approx(0.5)
    assert "1h" in stats["by_tf"]
    assert "SMS" in stats["by_type"]
    assert stats["by_mode"]  # >1 alert_filter and universe_mode

    stats_7d = astats.get_stats(period="7d", path=path, now_ms=now)
    assert stats_7d["total"] == 4
    stats_old = astats.get_stats(
        period="7d", path=path, now_ms=now + 40 * 24 * 60 * 60 * 1000
    )
    assert stats_old["total"] == 0


def test_log_alert_defaults_filter_and_universe(_isolate_log):
    path = _isolate_log
    rec = astats.log_alert(
        {
            "symbol": "BTC/USDT:USDT",
            "tf": "1h",
            "direction": "bullish",
            "entry": 1.0,
            "sl": 0.5,
            "tp": 2.0,
            "created_at_ms": 100,
            "type": "SMS",
        },
        path=path,
    )
    assert rec["alert_filter"] == "sniper_sms"
    assert rec["universe_mode"] == "all"
    assert rec["id"] == "BTC/USDT:USDT_1h_100"


def test_update_outcomes_uses_refresh_df_and_skips_none(_isolate_log):
    path = _isolate_log
    created = 1_700_000_000_000
    astats.log_alert(
        {
            "symbol": "AAA/USDT:USDT",
            "tf": "1h",
            "direction": "bullish",
            "entry": 100.0,
            "sl": 90.0,
            "tp": 120.0,
            "created_at_ms": created,
            "type": "SMS",
        },
        path=path,
    )
    astats.log_alert(
        {
            "symbol": "BBB/USDT:USDT",
            "tf": "1h",
            "direction": "bullish",
            "entry": 100.0,
            "sl": 90.0,
            "tp": 120.0,
            "created_at_ms": created + 1,
            "type": "SMS",
        },
        path=path,
    )
    df_ok = pd.DataFrame(
        [
            {
                "timestamp": pd.Timestamp(created + 3_600_000, unit="ms", tz="UTC"),
                "open": 100.0,
                "high": 121.0,
                "low": 99.0,
                "close": 120.0,
                "volume": 1.0,
            }
        ]
    )
    calls = []

    def refresh(symbol, tf):
        calls.append(symbol)
        if "AAA" in symbol:
            return df_ok
        return None

    stats = astats.update_outcomes(path=path, refresh_fn=refresh)
    assert stats["tp"] == 1
    assert len(calls) == 2
    loaded = astats.load_alert_log(path, force=True)
    aaa = next(r for r in loaded if "AAA" in r["symbol"])
    bbb = next(r for r in loaded if "BBB" in r["symbol"])
    assert aaa["status"] == "hit_tp"
    assert bbb["status"] == "open"


def test_update_outcomes_limits_open_refresh(_isolate_log, monkeypatch):
    path = _isolate_log
    monkeypatch.setattr(astats, "MAX_OPEN_REFRESH", 2)
    created = 1_700_000_000_000
    for i in range(3):
        astats.log_alert(
            {
                "symbol": f"S{i}/USDT:USDT",
                "tf": "1h",
                "direction": "bullish",
                "entry": 100.0,
                "sl": 90.0,
                "tp": 120.0,
                "created_at_ms": created + i,
                "type": "SMS",
            },
            path=path,
        )
    seen = []

    def refresh(symbol, tf):
        seen.append(symbol)
        return pd.DataFrame(
            [
                {
                    "timestamp": pd.Timestamp(
                        created + 3_600_000, unit="ms", tz="UTC"
                    ),
                    "open": 100.0,
                    "high": 121.0,
                    "low": 99.0,
                    "close": 120.0,
                    "volume": 1.0,
                }
            ]
        )

    astats.update_outcomes(path=path, refresh_fn=refresh)
    assert len(seen) == 2
    assert seen == ["S0/USDT:USDT", "S1/USDT:USDT"]


def test_format_stats_contains_note_and_breakdowns(_isolate_log):
    path = _isolate_log
    now = 1_700_000_000_000
    for i, (tf, typ, af, um, status, r) in enumerate(
        [
            ("1h", "SMS", "sniper_sms", "all", "hit_tp", 1.0),
            ("4h", "Breakout", "all", "top200", "hit_sl", -1.0),
        ]
    ):
        astats.log_alert(
            {
                "symbol": f"T{i}/USDT:USDT",
                "tf": tf,
                "direction": "bullish",
                "entry": 10.0,
                "sl": 9.0,
                "tp": 12.0,
                "created_at_ms": now - i,
                "type": typ,
                "alert_filter": af,
                "universe_mode": um,
            },
            path=path,
        )
    with astats._lock:
        for rec in astats._state:
            if "T0" in rec["symbol"]:
                rec["status"] = "hit_tp"
                rec["r_multiple"] = 1.0
            else:
                rec["status"] = "hit_sl"
                rec["r_multiple"] = -1.0
            rec["closed_at_ms"] = now
            rec["exit_price"] = 11.0
        snap = [dict(x) for x in astats._state]
    astats.save_alert_log(snap, path=path)

    text = astats.format_stats(path=path, now_ms=now)
    assert "WR:" in text
    assert "Expectancy:" in text
    assert astats.R_GROSS_NOTE in text or "R gross" in text
    assert "By TF" in text
    assert "By type" in text
    assert "By mode" in text

    last = astats.format_stats_last(10, path=path, now_ms=now)
    assert "Last" in last
    assert "T0/USDT:USDT" in last or "T0" in last
