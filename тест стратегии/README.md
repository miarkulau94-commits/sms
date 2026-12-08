# Тест стратегии

Бэктест SMS + Breakout на исторических CSV из `data/`.

## Запуск

```bash
python "тест стратегии/backtest.py"              # 1h (по умолчанию)
python "тест стратегии/backtest.py" --tf 4h
python "тест стратегии/backtest.py" --tf 1d
python "тест стратегии/backtest.py" --tf 4h --top 50

# топ CMC → BingX, фикс. позиция $200 + fee/slip → *_fixed.txt
python "тест стратегии/backtest.py" --universe cmc200 --tag 200 --file-suffix fixed --top 200 --tf 1d
python "тест стратегии/backtest.py" --universe cmc200 --tag 200 --file-suffix fixed --top 200 --tf 4h
python "тест стратегии/backtest.py" --universe cmc200 --tag 200 --file-suffix fixed --top 200 --tf 1h

# как дефолт бота: только SMS + снайпер, реалистичный вход после алерта
python "тест стратегии/backtest.py" --tf 4h --universe cmc200 --tag 50 --top 50 --sms-only --sniper-only --entry-delay 1 --limit-entry --pivot-left 10 --pivot-right 1 --file-suffix sniper_sms_limit_lag1_p10
```

`--progress-every 20` (по умолчанию) пишет прогресс каждые N монет.

**Сайзинг:** фикс. `POSITION_SIZE_USD=200` (не % от депозита). PnL = % движения цены × $200 − fee 0.05% RT; вход со slip 0.1%. В отчёте: общая прибыль $, средняя сделка, WR, PF, Max DD $.

**Алерт / лимит / фильтры:**
- `--entry-delay N` — алерт через N свечей после SMS; до алерта не входим.
- `--limit-entry` — после алерта вход **только лимитом** по Entry бота (long: low≤Entry, short: high≥Entry). Если лимит не взяли / цена ушла в TP/SL без fill — сделки нет.
- `--sms-only` — без Breakout; `--sniper-only` — только снайпер (на 1d снайпера нет → 0 сделок).
- `--pivot-left` / `--pivot-right` — пивоты (дефолт бота 10/1).

## Логика ТФ (как у бота)

| `--tf` | Сигналы | Снайпер (старшие тренды) | max hold |
|--------|---------|---------------------------|----------|
| `1h` | `*_1h.csv` | 4h **и** 1d | 24 свечи (~24ч) |
| `4h` | `*_4h.csv` | только **1d** | 18 свечей (~72ч) |
| `1d` | `*_1d.csv` | без старшего фильтра | 10 свечей (~10д) |

Размер позиции: **$200** фикс. Пивоты: **10 / 1**. Fee RT **0.05%**, slip входа **0.1%**.

В сделку по умолчанию идут **все** SMS/Breakout; флаги `--sms-only` и `--sniper-only` сужают до снайперского SMS. В CSV есть колонка `is_sniper`.

## Результаты

Файлы отчётов **локальные** (в `.gitignore`): не коммитить / не пушить без явной команды.

| ТФ | Файлы |
|----|--------|
| 1h | `backtest_results.txt`, `backtest_trades.csv` |
| 4h | `backtest_results_4h.txt`, `backtest_trades_4h.csv` |
| 1d | `backtest_results_1d.txt`, `backtest_trades_1d.csv` |
| CMC200 fixed | `backtest_results_200_{tf}_fixed.txt`, `backtest_trades_200_{tf}_fixed.csv` |

Universe `cmc200`: снимок топ CMC (`cmc_universe.py`) → пары BingX (алиасы 1000PEPE и т.п.), стейблы/фонды пропускаются; до `--top` добираем по среднему volume CSV.

В конце в консоль — сводка: сделки, Winrate, PF, Max DD $, общая прибыль, средняя сделка.

## Юнит-тесты

```bash
pytest tests/test_backtest.py -q
```
