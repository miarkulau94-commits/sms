"""Юнит-тесты умного сна до следующей 1h-свечи."""

from __future__ import annotations

from datetime import datetime

import bingx_scanner as bs


def test_sleep_from_mid_hour_to_next_hour_plus_buffer():
    # 09:35 → цель 10:00 + 60с = 10:01 → 26 минут
    now = datetime(2026, 12, 6, 9, 35, 0)
    got = bs.seconds_until_next_hourly_candle(now=now, buffer_seconds=60)
    assert abs(got - (26 * 60)) < 1e-6


def test_sleep_just_after_hour():
    # 10:00:30 → (11:00:30→11:00) + 60 = 11:01 → ~60.5 мин
    now = datetime(2026, 12, 6, 10, 0, 30)
    got = bs.seconds_until_next_hourly_candle(now=now, buffer_seconds=60)
    expected = (datetime(2026, 12, 6, 11, 1, 0) - now).total_seconds()
    assert abs(got - expected) < 1e-6


def test_sleep_near_end_of_hour_is_short():
    # 09:59:00 → 10:00 + 60 = 10:01 → 2 минуты
    now = datetime(2026, 12, 6, 9, 59, 0)
    got = bs.seconds_until_next_hourly_candle(now=now, buffer_seconds=60)
    assert abs(got - 120.0) < 1e-6


def test_negative_sleep_rolls_to_next_hour():
    # Искусственно: now уже после «следующий час + buffer» относительно формулы
    # Мокаем через now очень близкий к границе с buffer=0 и проверяем clamp
    now = datetime(2026, 12, 6, 10, 0, 0)
    # target = 11:00 + 0 = 11:00 → положительно; для отрицательного сдвинем buffer в прошлое
    # Эмулируем отрицательный результат через buffer_seconds отрицательный большой
    got = bs.seconds_until_next_hourly_candle(now=now, buffer_seconds=-3700)
    assert got >= 1.0
    # после отката на +1 час цель снова в будущем
    assert got > 0


def test_sleep_never_zero_or_negative():
    for minute in (0, 15, 30, 45, 59):
        now = datetime(2026, 12, 6, 12, minute, 5)
        got = bs.seconds_until_next_hourly_candle(now=now, buffer_seconds=60)
        assert got >= 1.0


def test_default_now_returns_positive():
    got = bs.seconds_until_next_hourly_candle(buffer_seconds=60)
    assert got >= 1.0
    assert got <= 3600 + 60 + 1


def test_custom_buffer():
    now = datetime(2026, 12, 6, 9, 0, 0)
    # цель 10:00 + 90с
    got = bs.seconds_until_next_hourly_candle(now=now, buffer_seconds=90)
    assert abs(got - (3600 + 90)) < 1e-6


def test_midnight_rollover():
    now = datetime(2026, 12, 6, 23, 50, 0)
    got = bs.seconds_until_next_hourly_candle(now=now, buffer_seconds=60)
    expected = (datetime(2026, 12, 7, 0, 1, 0) - now).total_seconds()
    assert abs(got - expected) < 1e-6


def test_selected_4h_1d_soonest_is_4h_afternoon():
    now = datetime(2026, 12, 6, 13, 0, 0)
    # каденс = 4h → 16:01; не 1d
    got = bs.seconds_until_next_selected_candles(["4h", "1d"], now=now, buffer_seconds=60)
    only_4h = bs.seconds_until_next_tf_candle("4h", now=now, buffer_seconds=60)
    assert abs(got - only_4h) < 1e-6
    assert bs.scan_cadence_tf(["4h", "1d"]) == "4h"


def test_selected_1d_only_sleeps_until_next_day():
    now = datetime(2026, 12, 6, 13, 0, 0)
    got = bs.seconds_until_next_selected_candles(["1d"], now=now, buffer_seconds=60)
    only_1d = bs.seconds_until_next_tf_candle("1d", now=now, buffer_seconds=60)
    assert abs(got - only_1d) < 1e-6
    assert got > 10 * 3600


def test_tf_candle_positive_default_now():
    assert bs.seconds_until_next_tf_candle("4h") >= 1.0
    assert bs.seconds_until_next_tf_candle("1d") >= 1.0
