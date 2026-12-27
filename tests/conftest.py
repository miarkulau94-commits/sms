"""Общие фикстуры для юнит-тестов BingX-сканера."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest


@pytest.fixture(autouse=True)
def _disable_sniper_quality_outside_dedicated_tests(monkeypatch, request):
    """Старые скан-тесты проверяют прежний вход. Фильтр стратегии — в test_sniper_quality."""
    mod = getattr(request, "module", None)
    name = getattr(mod, "__name__", "") or ""
    if name.endswith("test_sniper_quality"):
        return
    import bingx_scanner as bs

    monkeypatch.setattr(bs, "SNIPER_QUALITY_FILTER", False)


@pytest.fixture(autouse=True)
def _silence_tp_barriers_outside_dedicated_tests(monkeypatch, request):
    """
    В остальных тестах Day Open / случайные пивоты 1D не должны резать TP.
    Модуль tests.test_tp_barriers проверяет барьеры явно.
    """
    mod = getattr(request, "module", None)
    name = getattr(mod, "__name__", "") or ""
    if name.endswith("test_tp_barriers"):
        return
    import bingx_scanner as bs

    monkeypatch.setattr(bs, "find_tp_barrier", lambda *a, **k: None)


@pytest.fixture(autouse=True)
def _isolate_alert_memory(tmp_path, monkeypatch, request):
    """Скан-тесты не пишут в data/alert_memory.json; RAM антиспама пустой."""
    mod = getattr(request, "module", None)
    name = getattr(mod, "__name__", "") or ""
    if name.endswith("test_alert_memory"):
        yield
        return
    import alert_memory as am

    path = tmp_path / "alert_memory.json"
    monkeypatch.setattr(am, "ALERT_MEMORY_PATH", path)
    am.reset_alert_memory_for_tests()
    am.load_alert_memory(path)
    yield
    am.reset_alert_memory_for_tests()


@pytest.fixture(autouse=True)
def _isolate_alert_stats(tmp_path, monkeypatch, request):
    """Скан-тесты не читают/пишут data/alert_log.json."""
    mod = getattr(request, "module", None)
    name = getattr(mod, "__name__", "") or ""
    if name.endswith("test_alert_stats"):
        yield
        return
    import alert_stats as astats

    path = tmp_path / "alert_log.json"
    monkeypatch.setattr(astats, "ALERT_LOG_PATH", path)
    monkeypatch.setattr(astats, "DATA_DIR", tmp_path)
    astats.reset_alert_log_for_tests()
    astats.load_alert_log(path)
    yield
    astats.reset_alert_log_for_tests()


def reset_isolated_alert_memory() -> None:
    """Сброс антиспама между повторными scan в одном тесте."""
    import alert_memory as am

    path = am.ALERT_MEMORY_PATH
    am.reset_alert_memory_for_tests()
    if path.exists():
        path.unlink()
    am.load_alert_memory(path)


def make_ohlcv(
    n: int = 80,
    start_price: float = 100.0,
    seed: int = 42,
    vol: float = 1000.0,
) -> pd.DataFrame:
    """Синтетический OHLCV с достаточным числом баров для SMA(20)."""
    rng = np.random.default_rng(seed)
    ts = pd.date_range("2024-01-01", periods=n, freq="h", tz="UTC")
    noise = rng.normal(0, 0.3, size=n).cumsum()
    close = start_price + noise
    high = close + rng.uniform(0.2, 1.5, size=n)
    low = close - rng.uniform(0.2, 1.5, size=n)
    open_ = close + rng.normal(0, 0.2, size=n)
    volume = rng.uniform(vol * 0.5, vol * 2.0, size=n)
    return pd.DataFrame(
        {
            "timestamp": ts,
            "open": open_,
            "high": high,
            "low": low,
            "close": close,
            "volume": volume,
        }
    )


def make_clear_pivots_df(
    left: int = 2,
    right: int = 2,
) -> pd.DataFrame:
    """
    Короткий ряд с явными пивотами (left=right=2) для тестов find_pivots / get_trend.
    Цены заданы вручную, чтобы HH/HL или LH/LL были однозначны.
    """
    # индексы потенциальных пивотов: 2, 7, 12, 17 ...
    highs = [10, 10, 15, 10, 10, 10, 10, 18, 10, 10, 10, 10, 16, 10, 10, 10, 10, 20, 10, 10, 10]
    lows = [9, 9, 8, 9, 9, 9, 9, 7, 9, 9, 9, 9, 6, 9, 9, 9, 9, 5, 9, 9, 9]
    n = len(highs)
    ts = pd.date_range("2024-01-01", periods=n, freq="h", tz="UTC")
    close = [(h + l) / 2 for h, l in zip(highs, lows)]
    return pd.DataFrame(
        {
            "timestamp": ts,
            "open": close,
            "high": highs,
            "low": lows,
            "close": close,
            "volume": [1000.0] * n,
        }
    )


@pytest.fixture
def ohlcv_df() -> pd.DataFrame:
    return make_ohlcv(n=100)


@pytest.fixture
def pivot_df() -> pd.DataFrame:
    return make_clear_pivots_df()
