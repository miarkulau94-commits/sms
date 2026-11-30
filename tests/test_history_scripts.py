"""Тесты вспомогательных скриптов send_history / test_history."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pandas as pd

import send_history
import test_history
from tests.conftest import make_ohlcv


def test_send_history_symbol_from_csv():
    assert send_history._symbol_from_csv(Path("BTC_USDT_USDT.csv")) == "BTC/USDT:USDT"
    assert send_history._symbol_from_csv(Path("ETH_USDT.csv")) == "ETH/USDT"
    assert send_history._symbol_from_csv(Path("SOLO.csv")) == "SOLO"


def test_test_history_symbol_from_csv_strips_tf():
    assert (
        test_history._symbol_from_csv(Path("BTC_USDT_USDT_1h.csv")) == "BTC/USDT:USDT"
    )
    assert test_history._symbol_from_csv(Path("ETH_USDT_4h.csv")) == "ETH/USDT"


def test_send_all_history_no_csv(tmp_path, monkeypatch):
    monkeypatch.setattr(send_history, "DATA_DIR", tmp_path)
    send_history.send_all_history_signals()  # не падает


def test_send_all_history_sends(tmp_path, monkeypatch):
    monkeypatch.setattr(send_history, "DATA_DIR", tmp_path)
    df = make_ohlcv(n=40)
    path = tmp_path / "BTC_USDT_USDT_1h.csv"
    df.to_csv(path, index=False)
    sig = {
        "symbol": "BTC/USDT:USDT",
        "signal_type": "SMS",
        "direction": "bullish",
        "entry": 1.0,
        "stop": 0.9,
        "tp": 1.1,
        "timestamp": df["timestamp"].iloc[-1],
        "volume": 1.0,
    }
    with patch("send_history.find_sms_signals", return_value=[sig]), patch(
        "send_history.send_telegram_alert", return_value=True
    ) as send, patch("send_history.time.sleep"):
        send_history.send_all_history_signals()
    send.assert_called()


def test_test_history_main(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(test_history, "DATA_DIR", tmp_path)
    df = make_ohlcv(n=50)
    df.to_csv(tmp_path / "AAA_USDT_USDT_1h.csv", index=False)
    with patch("test_history.find_sms_signals", return_value=[]), patch(
        "test_history.get_trend", return_value="neutral"
    ):
        test_history.main()
    assert "Файлов CSV" in capsys.readouterr().out
