# Тест стратегии

Бэктест SMS + Breakout на исторических CSV из `data/`.

## Запуск

```bash
python "тест стратегии/backtest.py"              # 1h (по умолчанию)
python "тест стратегии/backtest.py" --tf 4h
python "тест стратегии/backtest.py" --tf 1d
python "тест стратегии/backtest.py" --tf 4h --top 50
```

## Логика ТФ (как у бота)

| `--tf` | Сигналы | Снайпер (старшие тренды) | max hold |
|--------|---------|---------------------------|----------|
| `1h` | `*_1h.csv` | 4h **и** 1d | 24 свечи (~24ч) |
| `4h` | `*_4h.csv` | только **1d** | 18 свечей (~72ч) |
| `1d` | `*_1d.csv` | без старшего фильтра | 10 свечей (~10д) |

Риск на сделку: **2%** депозита. Пивоты: **6 / 1**.

В сделку идут **все** SMS/Breakout (обычные + снайпер); в CSV есть колонка `is_sniper`.

## Результаты

| ТФ | Файлы |
|----|--------|
| 1h | `backtest_results.txt`, `backtest_trades.csv` |
| 4h | `backtest_results_4h.txt`, `backtest_trades_4h.csv` |
| 1d | `backtest_results_1d.txt`, `backtest_trades_1d.csv` |

В конце в консоль — короткая сводка: Winrate, Net PnL, Profit Factor, Max Drawdown.

## Юнит-тесты

```bash
pytest tests/test_backtest.py -q
```
