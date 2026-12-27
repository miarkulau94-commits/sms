# BingX SMS / Breakout Scanner

Telegram-бот для сканирования USDT-M perpetual фьючерсов **BingX**. Ищет сетапы SMS/Breakout на выбранных ТФ, классифицирует по старшим трендам, шлёт алерты и управляется из Telegram (меню слева внизу).

Репозиторий: https://github.com/miarkulau94-commits/sms

## Key Numbers

- **1155** пар с локальными CSV (USDT-M).
- **4723** SMS-сделки на 1h: WR **50.31%**, expectancy **0.382 R**, P&L **$4,986**.
- **388** unit-тест (`pytest -q`).
- **4** бэктест-эксперимента задокументированы в [RESEARCH_REPORT.md](RESEARCH_REPORT.md).
- Production-ready: pause cache, антиспам, backoff **2→4→8**, retry `RequestTimeout`.

## Why This Bot Is Different

- Честный research: проверены 4 фильтра, все отвергнуты цифрами — см. [RESEARCH_REPORT.md](RESEARCH_REPORT.md).
- Anti-overfitting: дефолты не подгонялись под лучший локальный срез.
- Полная прозрачность: методика, данные и результаты открыты в отчёте.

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

**Сейчас:** алерт только **4h sniper SMS**, если deviation по тикеру **> 1%** и сила 1D **≥ 4**. Пивоты **10/1**. Старый лимит «не дальше 1%» при этом фильтре не режет сигнал: иначе deviation > 1% никогда не прошёл бы. Бэктест считал deviation по close алерта; live берёт тикер. Wick и TP-барьеры в этом фильтре не используются: в `/status` и алерте их нет. SL и TP в алерте остаются.

## Telegram-управление

Кнопка **«Меню»** слева внизу: при старте бот сбрасывает старый список и ставит актуальный  
(`deleteMyCommands` + `setMyCommands`). Слева — подсказка с эмодзи, справа — команда.  
**Любое изменение настроек** — только после «✅ Подтвердить» (60 сек).  
`/status` и `/stats` (в т.ч. `7d` / `30d` / `last N`) — **без** confirm.

| Команда в Меню (слева подсказка) | Действие |
|----------------------------------|----------|
| 📊 `/status` | пауза, ТФ, фильтр стратегии, пивоты, Pause cache, Alert memory, до след. скана |
| 📈 `/stats` | live-статистика алертов (WR% / R gross); без confirm |
| ⏸ `/pause` | стоп сканов (процесс жив) |
| ▶️ `/resume` | снять паузу |
| ⏱ `/mode_1h` `/mode_4h` `/mode_1d` | ТФ поиска |
| ⏱ `/mode_1h4h` `/mode_4h1d` `/mode_all` | 1h+4h (дефолт) / 4h+1d / все |
| 🎯 `/alerts` `/alerts_sniper` | тип алертов / только снайпер SMS |
| ⚠️ `/alerts_ordinary` | только обычные SMS |
| 📨 `/alerts_sms` `/alerts_all` | все SMS / SMS+Breakout |
| 📐 `/pivots` | Pivot Left/Right (дефолт **10/1**) |
| 💰 `/rr` | Прибыль RR 1:N (TP = N×риск), дефолт **2** |
| 🛡 `/stop_buf` | Буфер стопа за пивотом %, дефолт **0.2** |
| ⚖️ `/min_rr` | Мин. факт. RR после обрезки TP барьером, дефолт **1.0** |
| 🧱 `/tp_buf` | Буфер TP от дневного препятствия %, дефолт **0.1** |
| 🚧 `/tp_barriers` | Учёт дневных барьеров TP вкл/выкл, дефолт **вкл** |
| 🌅 `/day_open_barrier` | Day Open как барьер TP вкл/выкл, дефолт **выкл** |
| 📏 `/deviation` | Макс. отклонение тикера от Entry (%) |
| 🔥 `/wick_vol` | Wick Volume % для SMS (min / strong); алиас `/wick` |
| 🌐 `/universe` | вселенная скана: `all` / `top200` / `refresh` |
| ❓ `/help` | справка |

**ТФ и тип алертов независимы:** `/mode_*` (где искать), `/alerts_*` (что слать).  
**Риск/прибыль:** стоп за структурой (+ буфер), TP = расстояние до стопа × RR.  
**Дневные барьеры TP:** если между Entry и TP есть дневной пивот / EQH·EQL (и опционально Day Open) — TP обрезается до барьера±буфер; при `rr_fact < MIN_RR_FACT` сигнал skip. Day Open по умолчанию **выкл** (`USE_DAY_OPEN_BARRIER=false`).

Настройки: `data/bot_settings.json` (не в git):

```json
{
  "paused": false,
  "signal_tfs": ["1h", "4h"],
  "pivot_left": 10,
  "pivot_right": 1,
  "alert_filter": "sniper_sms",
  "sniper_sms_only": true,
  "max_entry_deviation": 1.0,
  "tp_rr": 2.0,
  "stop_buffer_pct": 0.2,
  "min_rr_fact": 1.0,
  "tp_barrier_buffer": 0.1,
  "use_tp_barriers": true,
  "use_day_open_barrier": false,
  "wick_vol_min": 20,
  "wick_vol_strong": 40,
  "universe_mode": "all"
}
```

Пример выше — дефолты репозитория. Live-настройки на VPS могут отличаться (например, 1h+4h+1d, deviation 0.5% — см. DEPLOY.md / SERVER_COMMANDS.md, чеклист после деплоя).

## Цикл работы

1. Фоновый long-poll Telegram (меню / подтверждения).  
2. Если не на паузе — скан USDT swap-пар: все пары (`universe_mode=all`, дефолт) или top200 CMC без стейблов. CSV по-прежнему с BingX.  
3. В начале скана (после prune): `update_outcomes` по open-алертам → лог `[info] stats: updated N open (…)`.  
4. По умолчанию только **снайперский SMS** на выбранных ТФ; Pivot L/R; антиспам 1 монета / `ANTISPAM_HOURS` (дефолт 24ч, переживает рестарт).  
5. Сигнал только с **последней** закрытой свечи ТФ (`only_last`: confirm == last bar).  
6. Перед алертом фильтр стратегии: только 4h sniper, сила 1D ≥ 4, deviation тикера строго > 1%. Wick и TP-барьеры при этом фильтре не применяются. Сигнал с deviation ≤ 1% или слабой/короткой 1D не уходит.  
7. После успешной отправки: `log_alert` → `data/alert_log.json` (см. Live stats).  
8. **Умный сон** до ближайшей свечи среди выбранных ТФ **+ 60 сек**.  
9. В алерте: **таймфрейм сигнала**, режим поиска бота, цена сейчас и отклонение от Entry.

### Пауза и смена режима mid-scan

Длинный скан (~1000 пар) занимает много минут. Настройки из Telegram читаются **на каждой монете** и ещё раз **прямо перед** `send_telegram_alert`.  
`/pause` или `/mode_*` после подтверждения применяются сразу — бот не дожидается конца текущего полного прохода.

### Умный сон и скачивание (каденс)

Каденс = **самый короткий** ТФ среди выбранных. В этом цикле качаются только нужные CSV:

| Режим поиска | Как часто скан | Какие CSV |
|--------------|----------------|-----------|
| `1h` или `1h+4h` | ≈ каждый час | 1h + 4h + 1d |
| только `4h` или `4h+1d` | ≈ раз в 4 часа | 4h + 1d |
| только `1d` | ≈ раз в сутки | только 1d |

Примеры: `1h` в 09:35 → сон до **10:01**; `4h` в 12:00 → до **16:01**; `1d` в 12:00 → до **00:01**.

### Что в Telegram-алерте

- заголовок с ТФ: `СНАЙПЕРСКИЙ СИГНАЛ (SMS) · 4h`  
- строки **Таймфрейм сигнала** и **Режим поиска бота**  
- Entry, **Цена сейчас**, **Funding сейчас**, SL, TP  
- При фильтре стратегии цена пишет откл. X% > 1%. Wick и строки TP-барьеров в алерте нет. SL и TP остаются.  
- Если фильтр стратегии выключен, SMS снова показывает **Объем в тени** (wick % по 5m; `<20` skip, `20…40` weak, `≥40` strong; пороги `WICK_VOL_MIN` / `WICK_VOL_STRONG`) и текст TP-барьера.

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
| API / CSV / ретраи / 100410 backoff / RequestTimeout | `test_helpers.py`, `test_data_io.py` |
| Пивоты / тренд | `test_pivots_trend.py` |
| SMS / OTE / Breakout | `test_signals.py` |
| Telegram-алерты (ТФ, deviation в тексте) | `test_telegram.py` |
| Скан рынков | `test_scan.py` |
| Умный сон по ТФ | `test_sleep_cycle.py` |
| Меню, пауза, mode, pivots, deviation, confirm | `test_bot_control.py` |
| Пауза/режим mid-scan, каденс/CSV, Entry filter | `test_live_controls.py` |
| Сон по каденсу ТФ | `test_sleep_cycle.py` |
| Матрица API всего сканера + `run_bot` | `test_coverage_matrix.py` |
| Глобальный smoke + strict `only_last` | `test_project_global.py` |
| `send_history` / `test_history` | `test_history_scripts.py` |
| бэктест SMS+Breakout | `test_backtest.py` |
| Wick Volume % (SMS filter + scan branches) | `test_wick_volume.py` |
| Дневные барьеры TP (`find_tp_barrier`, skip RR) | `test_tp_barriers.py` |
| Pause cache 109415 | `test_pause_cache.py`, `test_scan.py` |
| Universe top200 CMC | `test_universe.py` |
| Антиспам `alert_memory.json` | `test_alert_memory.py`, `test_scan.py` |
| Live stats `alert_log.json` / `/stats` | `test_alert_stats.py`, `test_bot_control.py`, `test_scan.py` |
| Фильтр 4h sniper + deviation > 1% + сила 1D ≥ 4 | `test_sniper_quality.py` |

## Research & Validation

We tested 4 major hypotheses on 1155 pairs and 4723+ trades: S/R filter, 1W trend, wick strong-only, pivot 10–15. All were rejected — see [RESEARCH_REPORT.md](RESEARCH_REPORT.md).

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
alert_stats.py                   # live stats → data/alert_log.json, /stats
pause_cache.py                   # 109415 → data/pause_cache.json
alert_memory.py                  # антиспам → data/alert_memory.json
universe.py                      # top200 CMC → data/universe_cache.json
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

## Что НЕ коммитим

| Путь / секрет | Почему |
|---------------|--------|
| `data/` | CSV свечей + `bot_settings.json` + `pause_cache.json` + `alert_memory.json` + `alert_log.json` |
| `.env` | токены Telegram / секреты |
| `все мысли/ГРАБЛИ.md` | локальный журнал ошибок AI (в `.gitignore`) |
| `тест стратегии/backtest_results*` | локальные отчёты бэктеста |
| `тест стратегии/backtest_trades*` | локальные сделки бэктеста |
| пароли VPS | никогда в git и в чат |

Индикатор, код бота и остальная память в `все мысли/` (кроме `ГРАБЛИ.md`) — в git.

## Universe (top200 CMC)

Список монет для скана можно сузить до топ-200 CoinMarketCap **без стейблкоинов**. Свечи по-прежнему качаются с **BingX**. Дефолт — `universe_mode=all` (все пары, как раньше). Переключатель: Telegram `/universe`.

- CMC: `GET /v1/cryptocurrency/listings/latest?limit=200`. После исключения стейблов и пересечения с BingX монет будет **меньше 200** (список до 200 не добиваем). Если N заметно меньше 200 — это сигнал, не ошибка.  
- Стейблы исключаются по тегу CMC `stablecoin` и по `STABLECOIN_SYMBOLS` (USDT, USDC, DAI, FDUSD и т.п.).  
- Маппинг: алиас как в бэктесте (`1000PEPE`, `1000SHIB`, `MATIC→POL` и т.п.) → `SYM/USDT:USDT` → `1000SYM/USDT:USDT`. Нет пары на BingX — пропуск.  
- Кэш: `data/universe_cache.json` (**не в git**), TTL `UNIVERSE_CACHE_TTL_HOURS=336` (14 дней). Обновление по TTL при старте скана и по `/universe refresh`. В цикле сна автообновления нет.  
- `/universe` — показать режим, без confirm. `/universe top200` и `/universe all` — confirm 60 с, применяются **со следующего скана**. `/universe refresh` — без confirm, только кэш, режим не меняет.  
- `/status`: `Universe: top200 (N монет, без стейблов)` или `Universe: all (M пар)`. M — число пар BingX с последнего скана, в памяти процесса; `/status` в биржу не ходит. Если скана ещё не было — `Universe: all`.  
- Fallback: CMC недоступен и кэш есть → старый кэш + `[warn]`; кэша нет → скан в `all` + `[warn]`. Нет `CMC_API_KEY` → `/universe top200` ошибка, режим остаётся `all`.  
- Лог старта: `[scan] старт, пар: N (universe: top200, M монет, без стейблов)` или `(universe: all)`.

### Как получить CMC_API_KEY

1. Регистрация: [pro.coinmarketcap.com/signup](https://pro.coinmarketcap.com/signup) — план **Basic free**, без карты.  
2. Ключ — в Developer Portal (Dashboard).  
3. Добавить в `.env`: `CMC_API_KEY=...`  
4. Ключ **не коммитить** (`.env` в `.gitignore`).  
5. Basic: **15k кредитов/мес**, **1 кредит** за вызов `listings/latest`. При TTL 336 ч (14 дней) расход копеечный.  
6. Если ключа нет — `/universe top200` вернёт ошибку, режим останется `all`.

## Pause cache (109415)

Рынки вне сессии (NCCO/NCFX/NCSK и др.) отдают BingX `109415` с телом  
`Next trading session: … to YYYY-MM-DD HH:MM:SS UTC (<ms_end>)`.

- Парсим **pause_until** (ms) → пишем в `data/pause_cache.json` (`symbol → pause_until_ms`).  
- **CSV при 109415 не чистятся** (нет `[clean]`).  
- Guard перед `download_initial_data` / `update_data`: `[skip] pause cache (до HH:MM UTC)` — без сети.  
- Инвалидация: `now >= pause_until - PAUSE_SAFETY_MARGIN_MIN` (дефолт **5** минут) → снова fetch; при новом 109415 кэш обновляется.  
- Если в теле нет расписания → **fallback 60 мин** (`PAUSE_PARSE_FAILED_FALLBACK_MIN`, дефолт **60**), лог `[pause] … parse failed, fallback 60m | body: <200 chars>`.  
- `/status`: `Pause cache: N монет, ближайшее открытие через Xч Yм` (или `Pause cache: 0`). `/status` от длины fallback не зависит.  
- Env: `PAUSE_SAFETY_MARGIN_MIN=5` (минуты до `pause_until`); `PAUSE_PARSE_FAILED_FALLBACK_MIN=60`. Файл кэша **не в git**.

## Live stats (alert_log.json)

Live-учёт алертов после отправки в Telegram: исходы TP/SL/expired/`no_fill` по CSV, команда `/stats`.  
`/status` показывает фильтр стратегии: `4h sniper + deviation > 1% + сила 1D ≥ 4`.

- **Модуль:** `alert_stats.py`. Файл: `data/alert_log.json` (**не в git**). При старте `load_alert_log()`; в начале каждого скана (после prune, до цикла по монетам) — `update_outcomes(refresh_fn=update_data)`.  
- **`log_alert`** после успешного `send_telegram_alert` + `mark_alert_sent`: `symbol`, `tf`, `direction`, `entry`, `sl`, `tp`, `type`, `wick`, `funding`, `alert_filter`, `universe_mode` (те же, что при отправке; дефолт `sniper_sms` / `all`), `created_at_ms`, `id = symbol_tf_created_at_ms`, плюс `strategy_filter`, `entry_deviation_pct`, `trend_strength`.  
- **Касание entry** (как `--limit-entry` в бэктесте, но бары **строго после** `created_at_ms`): long — `low <= entry`; short — `high >= entry`; окно fill — первые **N** баров (`N = 24/18/10` для 1h/4h/1d). Нет касания и баров `< N` → `open`. Нет касания за N баров → **`no_fill`** (`r_multiple=None`, не входит в WR/expectancy). Early-cancel по TP/SL до fill нет.  
- **После fill:** TP/SL на барах `entry_bar … entry_bar+N-1` (бар входа включён; оба на одной свече → **`hit_sl`**). Hold не закрыт → `open`. Expired: R от close последнего бара hold.  
- **`update_outcomes`:** только open; refresh → DataFrame / `None` или exception (open остаётся). Лимит refresh: **`MAX_OPEN_REFRESH=50`**. Лог: `[info] stats: updated N open (M TP, K SL, L expired, X no_fill)`.  
- **Метрики:** WR% = `tp / (tp + sl)`; expectancy = mean R по `tp + sl + expired` (без `no_fill`); fill rate = `filled / (filled + no_fill)` или **`n/a`**, если знаменатель 0. Open в fill rate не входит.  
- **\* R gross, без комиссий и проскальзывания** — сноска в тексте `/stats` и здесь. P&L в $ не считается.  
- **`/stats`** (без confirm): сверху строка фильтра стратегии; заголовок `📊 Live stats · всё время` / `· 7 дней` / `· 30 дней`; `Сигналов: N`; TP/SL/Open всегда, Exp/No-fill только если >0; `WR | E | Fill`. `/stats 7d`, `/stats 30d`, `/stats last 10` (список `1. BTC 1h ↑ · TP +1.88R · дата`). Неизвестный аргумент → сводка + подсказка. **По ТФ**; **По типу** только если типов >1; **По фильтру алертов** и **По вселенной** отдельно, каждый блок только если уникальных значений >1.  
- **Старые записи** без `no_fill` не падают. Сброс `alert_log.json` — **вручную** (`mv` + restart), не в коде.  
- **Prune при save:** если записей >1000 — удалять старые **closed** (включая `no_fill`); **open не трогать**. Если open >1000 — prune не делаем.

## Антиспам (alert_memory.json)

- **1 алерт / монета / `ANTISPAM_HOURS`** (дефолт **24**); память переживает рестарт процесса.  
- Состояние: `data/alert_memory.json` (`symbol → last_alert_ts_ms`), **не в git**. При старте `load_alert_memory()` один раз; `mark_alert_sent` — **только после успешной** отправки в Telegram.  
- Early-skip **до** download (экономия API); повторная проверка перед циклом алертов. Оба skip через `can_send_alert`; лог `[skip] alert anti-spam (был Xч назад)`.  
- `/status`: строка `Alert memory: N монет` (или `Alert memory: 0`), рядом с Pause cache.  
- Env: `ANTISPAM_HOURS=24` (часы).

## Rate limit (100410)

- `GLOBAL_RPS_LIMIT=4` (пауза ~0.25 с = `1/RPS`), дефолт в `.env`.  
- BingX `100410` в ccxt 4.x приходит как `OperationFailed` (не `ExchangeError`); `_fetch_ohlcv_with_retry` ловит оба: `except (ccxt.ExchangeError, ccxt.OperationFailed)`.  
- `100410` / Too many requests: backoff **2→4→8 с** + jitter `random.uniform(0, 1)`, **3 повтора** (1 исходный запрос + 3 повтора = 4 вызова `fetch_ohlcv`, 3 sleep).  
- Лог каждого повтора: `[info] rate limit retry N/3 sleep X.XXs` (фактическое время с jitter, 2 знака).  
- Финал: `[warn] rate limit retry failed after 3 retries: <symbol> <tf>` → `None` → `[skip] неполные данные (CSV сохранены)`.  
- `100410` больше не пробрасывается из retry в `update_data`; `[ошибка] update_data(...): {type}: {exc}` остаётся для прочих исключений.  
- `RateLimitExceeded` / `DDoSProtection` ловятся **раньше** `except (ccxt.ExchangeError, ccxt.OperationFailed)` → `sleep(5)` как раньше.  
- `RequestTimeout` (сеть, не `100410`): **1** повтор через фиксированные **2 с**, без jitter и без backoff 2→4→8. Лог: `[info] request timeout retry 1/1 sleep 2s: <symbol> <tf>`. Второй timeout → `raise` → `[ошибка] update_data(...): RequestTimeout` → `[skip] неполные данные (CSV сохранены)`. `except ccxt.RequestTimeout` стоит **раньше** `ExchangeError`/`OperationFailed`.  
- `109429` — старый путь (`_retry_sleep_seconds`); новый backoff не применяется.  
- Wick 5m (`check_wick_volume`): `100410` → `n/a`; новый backoff не применяется.  
- Circuit breaker **не** добавляли — отдельная задача, если RPS 4 + backoff не хватит.  
- Коммит фикса типа исключения: `85e27b6`. На VPS после restart backoff стартует: `[info] rate limit retry 1/3 sleep …`.

## Антиспам и устойчивость

- не чаще 1 алерта на монету за `ANTISPAM_HOURS` (см. выше)  
- фильтр свежести Entry: тикер vs `sig['entry']` (`MAX_ENTRY_DEVIATION` / `/deviation`)  
- `only_last` — без повторных алертов 4h/1d на каждом часовом цикле  
- rate limit / `100410` / `RequestTimeout` (1×2 с) — см. раздел выше  
- CSV 4h/1d: если файл свежий (<4ч / <24ч) — без fetch (кэш)  
- `109415` → pause-кэш по `pause_until` (см. выше); CSV **не** чистим  
- пауза из Telegram не убивает процесс; mid-scan тоже останавливает алерты  
- SMS Wick Volume %: `< WICK_VOL_MIN` skip; ошибка 5m → `n/a` (алерт не теряется); Breakout/OTE без фильтра. При фильтре стратегии wick не считается и не режет сигнал.
- Дневные барьеры TP: `USE_TP_BARRIERS` / `MIN_RR_FACT` / `TP_BARRIER_BUFFER`; Day Open опционально (`USE_DAY_OPEN_BARRIER=false`); команды `/tp_barriers`, `/day_open_barrier`, `/min_rr`, `/tp_buf`. При фильтре стратегии барьеры не применяются.  
- отчёты бэктеста (`тест стратегии/backtest_results*`) локальные — в git не кладём без команды  

## License

This project is licensed under a proprietary license. See [LICENSE](LICENSE) for details.

