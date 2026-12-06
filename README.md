# BingX SMS / Breakout Scanner

Telegram-бот для сканирования USDT-M perpetual фьючерсов **BingX**. Ищет сетапы на **1H**, классифицирует по тренду **4H/1D**, шлёт алерты в Telegram.

Репозиторий: https://github.com/miarkulau94-commits/sms

## Что делает бот

| Сигнал | Суть |
|--------|------|
| **SMS** (Failed Swing) | Ложный слом: HH→LH (шорт) или LL→HL (лонг) в момент подтверждения пивота |
| **Breakout** | Пробой блока с закреплением close после BOS (Breakout & Close) |
| **A+ (OTE)** | Временно отключён в сканере (код сохранён) |

- **Снайперский** — направление = тренд 1D и 4H  
- **Обычный** — без полного совпадения старших ТФ  

## Цикл работы

1. Сканирует все USDT swap-пары BingX (1H + тренды 4H/1D).  
2. Шлёт SMS и Breakout (антиспам: 1 монета / 24ч).  
3. **Умный сон** до следующего часа **+ 60 сек** (не фиксированные 60 минут после скана).  

Пример: скан закончился в 09:35 → сон до **10:01**.

## Стек

- Python 3.10+
- [ccxt](https://github.com/ccxt/ccxt) — BingX API  
- pandas, requests, python-dotenv  

## Быстрый старт (локально)

```bash
pip install -r requirements.txt
cp .env.example .env   # Windows: copy .env.example .env
```

В `.env`:

```
TELEGRAM_TOKEN=...
TELEGRAM_CHAT_ID=...
```

```bash
python bingx_scanner.py
```

Вспомогательно:

```bash
python test_history.py   # SMS по CSV в data/
python send_history.py   # историческая рассылка в Telegram
```

## Сервер (VPS)

Полные инструкции:

- [DEPLOY.md](DEPLOY.md) — установка на Ubuntu / systemd  
- [SERVER_COMMANDS.md](SERVER_COMMANDS.md) — шпаргалка команд  

Кратко на сервере после `git pull`:

```bash
systemctl restart sms-bot
journalctl -u sms-bot -f
```

## Данные

Свечи в `data/` (`BTC_USDT_USDT_1h.csv` и т.п.).  
`data/` и `.env` в git не попадают.

## Тесты

```bash
pip install -r requirements.txt
pytest -q
```

Покрыты: хелперы API, CSV, пивоты/тренды, SMS/OTE/Breakout, Telegram, scan, умный сон, скрипты истории, глобальный smoke по всему проекту.

## Индикатор TradingView (локально)

Папка `indicators/` **не в git** (личный Pine-скрипт).  
Если файл есть локально: `indicators/SMS_Breakout_BingX.pine` (v6) — зеркало логики на графике BingX 1H.

Ссылка в Telegram-алерте:

`https://www.tradingview.com/symbols/EWZSUSDT.P/?exchange=BINGX`

## Структура

```
bingx_scanner.py      # сканер, сигналы, Telegram, умный сон
send_history.py
test_history.py
tests/                # юнит-тесты
DEPLOY.md
SERVER_COMMANDS.md
requirements.txt
.env.example
```

## Антиспам и устойчивость

- не чаще 1 алерта на монету за 24ч  
- ретраи `100410` / `109429`  
- CSV удаляются только при реальном pause (`109415`)  
- кэш pause-монет 24ч  
