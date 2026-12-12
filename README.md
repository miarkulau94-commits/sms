# BingX SMS / Breakout Scanner

Telegram-бот для сканирования USDT-M perpetual фьючерсов **BingX**. Ищет сетапы SMS/Breakout на выбранных ТФ, классифицирует по старшим трендам, шлёт алерты и управляется из Telegram (меню слева внизу).

Репозиторий: https://github.com/miarkulau94-commits/sms

## Что делает бот

| Сигнал | Суть |
|--------|------|
| **SMS** (Failed Swing) | Ложный слом: HH→LH (шорт) или LL→HL (лонг) в момент подтверждения пивота |
| **Breakout** | Пробой блока с закреплением close после BOS (Breakout & Close) |
| **A+ (OTE)** | Временно отключён в сканере (код сохранён) |

Снайпер зависит от ТФ **поиска**:

| Поиск | Снайпер |
|-------|---------|
| **1h** | направление = 4h **и** 1d |
| **4h** | направление = 1d |
| **1d** | без старшего фильтра (только обычные) |

Данные **всегда** качаются по 1h/4h/1d; в Telegram меняются ТФ поиска, пауза, пивоты и лимит отклонения от Entry.

**Дефолт:** поиск **1h+4h**, алерты только **снайперский SMS**, пивоты **10/1**, отклонение Entry ≤ **1%** (тикер BingX).

## Telegram-управление

Кнопка **«Меню»** слева внизу: при старте бот сбрасывает старый список и ставит актуальный  
(`deleteMyCommands` + `setMyCommands`). Слева — подсказка с эмодзи, справа — команда.  
**Любое изменение** — только после «✅ Подтвердить» (60 сек).

| Команда в Меню (слева подсказка) | Действие |
|----------------------------------|----------|
| 📊 `/status` | пауза, ТФ, пивоты, до след. скана |
| ⏸ `/pause` | стоп сканов (процесс жив) |
| ▶️ `/resume` | снять паузу |
| ⏱ `/mode_1h` `/mode_4h` `/mode_1d` | ТФ поиска + подсказка снайпера |
| ⏱ `/mode_1h4h` `/mode_4h1d` `/mode_all` | 1h+4h (дефолт) / 4h+1d / все |
| 📐 `/pivots` | Pivot Left/Right (дефолт **10/1**) |
| 📏 `/deviation` | Макс. отклонение тикера от Entry (%) |
| ❓ `/help` | справка |

Настройки: `data/bot_settings.json` (не в git):

```json
{
  "paused": false,
  "signal_tfs": ["1h", "4h"],
  "pivot_left": 10,
  "pivot_right": 1,
  "sniper_sms_only": true,
  "max_entry_deviation": 1.0
}
```

## Цикл работы

1. Фоновый long-poll Telegram (меню / подтверждения).  
2. Если не на паузе — скан всех USDT swap-пар (CSV 1h+4h+1d).  
3. По умолчанию только **снайперский SMS** на выбранных ТФ; Pivot L/R; антиспам 1 монета / 24ч.  
4. Перед алертом: `fetch_ticker.last` vs Entry — если отклонение > лимита, сигнал пропускается.  
5. **Умный сон** до ближайшей свечи среди выбранных ТФ **+ 60 сек**  
   (режим только `4h` → скан ≈ раз в 4ч; только `1d` → ≈ раз в сутки; `1h`/`1h+4h` → ≈ каждый час).  
6. В алерте явно: **таймфрейм сигнала**, режим поиска бота, цена сейчас и отклонение от Entry.

Примеры сна: режим `1h`, сейчас 09:35 → **10:01**; режим `4h` → **12:01**; `1d` → **00:01** следующего дня.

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
MAX_ENTRY_DEVIATION=0.01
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

- [DEPLOY.md](DEPLOY.md) — установка на Ubuntu / systemd / обновление  
- [SERVER_COMMANDS.md](SERVER_COMMANDS.md) — шпаргалка команд  

Кратко после `git push` с ПК:

```bash
ssh root@IP
systemctl stop sms-bot
cd /root/sms
# если git pull ругается на локальные правки:
# git checkout -- bingx_scanner.py
git pull
source .venv/bin/activate
pip install -r requirements.txt
systemctl start sms-bot
systemctl status sms-bot --no-pager
```

`.env` и `data/` (CSV + `bot_settings.json`) при `git pull` не затираются.

## Данные

Свечи в `data/` (`BTC_USDT_USDT_1h.csv` и т.п.).  
`data/` и `.env` в git не попадают.

## Тесты

```bash
pip install -r requirements.txt
pytest -q
```

Покрытие проекта:

| Область | Файл(ы) тестов |
|---------|----------------|
| API / CSV / ретраи | `test_helpers.py`, `test_data_io.py` |
| Пивоты / тренд | `test_pivots_trend.py` |
| SMS / OTE / Breakout | `test_signals.py` |
| Telegram-алерты | `test_telegram.py` |
| Скан рынков | `test_scan.py` |
| Умный сон по ТФ | `test_sleep_cycle.py` |
| Меню, пауза, mode, pivots, deviation, confirm | `test_bot_control.py` |
| Матрица API всего сканера + `run_bot` | `test_coverage_matrix.py` |
| Глобальный smoke | `test_project_global.py` |
| `send_history` / `test_history` | `test_history_scripts.py` |
| бэктест SMS+Breakout | `test_backtest.py` |

## Индикатор TradingView

Файл в репозитории: [`indicators/SMS_Breakout_BingX.pine`](indicators/SMS_Breakout_BingX.pine) — **Pine Script v6**.  
Зеркало логики бота (SMS + Breakout) на графике BingX.

Подробная установка: [INDICATOR.md](INDICATOR.md).

Кратко:

1. TradingView → график `BINGX:…USDT.P` (нужный ТФ, обычно **1H**).  
2. Pine Editor → вставь весь код из файла → Save → Add to chart.  
3. Пивоты по умолчанию **Left=10 / Right=1** (как у бота); меняй в настройках индикатора.  
4. На графике: `SMS↑/↓`, `BRK↑/↓`, линии Entry/SL/TP, панель справа.

Ссылка в Telegram-алерте: `https://www.tradingview.com/symbols/EWZSUSDT.P/?exchange=BINGX`

## Структура

```
bingx_scanner.py                 # сканер, сигналы, Telegram-меню, сон, настройки
тест стратегии/                  # бэктест SMS+Breakout (--tf 1h|4h|1d)
все мысли/                       # память проекта для AI и документации
indicators/SMS_Breakout_BingX.pine
INDICATOR.md                     # инструкция по индикатору
send_history.py
test_history.py
tests/                           # юнит-тесты основного сканера
DEPLOY.md
SERVER_COMMANDS.md
pytest.ini
requirements.txt
.env.example
```

## Антиспам и устойчивость

- не чаще 1 алерта на монету за 24ч  
- фильтр свежести Entry: тикер vs `sig['entry']` (`MAX_ENTRY_DEVIATION` / `/deviation`)  
- ретраи `100410` / `109429`  
- CSV удаляются только при реальном pause (`109415`)  
- кэш pause-монет 24ч  
- пауза из Telegram не убивает процесс (команды продолжают работать)  
- отчёты бэктеста (`тест стратегии/backtest_results*`) локальные — в git не кладём без команды  
