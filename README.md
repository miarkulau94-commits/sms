# BingX SMS / Breakout Scanner

Telegram-бот для сканирования USDT-M perpetual фьючерсов **BingX**. Ищет торговые сетапы на таймфрейме **1H**, фильтрует по тренду **4H/1D** и отправляет алерты в Telegram.

## Что делает бот

| Сигнал | Суть |
|--------|------|
| **SMS** (Failed Swing) | Ложный слом: паттерн HH→LH (шорт) или LL→HL (лонг) в момент подтверждения пивота |
| **Breakout** | Пробой блока с ретестом после BOS (Breakout & Close) |
| **A+ (OTE)** | Временно отключён в сканере (код сохранён) |

**Снайперский** сигнал — направление совпадает с трендом 1D и 4H.  
**Обычный** — без полного совпадения старших ТФ.

## Стек

- Python 3.10+
- [ccxt](https://github.com/ccxt/ccxt) — BingX API
- pandas — OHLCV и индикаторы
- requests + python-dotenv — Telegram и конфиг

## Быстрый старт

```bash
pip install -r requirements.txt
cp .env.example .env   # Windows: copy .env.example .env
```

В `.env` укажи:

```
TELEGRAM_TOKEN=...
TELEGRAM_CHAT_ID=...
```

Запуск сканера (цикл раз в час):

```bash
python bingx_scanner.py
```

Вспомогательные скрипты:

```bash
python test_history.py   # исторический прогон SMS по CSV в data/
python send_history.py   # рассылка исторических SMS в Telegram
```

## Данные

Свечи хранятся в `data/` как CSV: `BTC_USDT_USDT_1h.csv` и т.п.  
Папка `data/` и файл `.env` в git не попадают.

## Тесты

```bash
pip install -r requirements.txt
pytest -q
```

## Индикатор TradingView

Файл: [`indicators/SMS_Breakout_BingX.pine`](indicators/SMS_Breakout_BingX.pine) — **Pine Script v6**

1. Открой график **BingX** (например `BINGX:BTCUSDT.P`) на **1H**
2. Pine Editor → вставь весь код из файла → Save → Add to chart
3. Сигналы: `SMS↑/SMS↓`, `BRK↑/BRK↓` — те же фильтры, что у бота (пивоты 5/5, объём, рендж, размер блока)

В Telegram-алерте кнопка ведёт на монету BingX, например:  
`https://www.tradingview.com/symbols/EWZSUSDT.P/?exchange=BINGX`

## Структура

```
bingx_scanner.py                    # основной сканер, сигналы, Telegram
indicators/SMS_Breakout_BingX.pine  # индикатор-зеркало для TradingView
send_history.py                     # разовая рассылка истории
test_history.py                     # проверка SMS по локальным CSV
tests/                              # юнит-тесты
requirements.txt
.env.example
```

## Антиспам и устойчивость

- не чаще одного алерта на монету за 24 часа
- ретраи при временных ошибках BingX (`100410`, `109429`)
- CSV удаляются только при реальном pause рынка (`109415`)
- кэш pause-монет на 24 часа
