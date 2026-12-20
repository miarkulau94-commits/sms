# Все мысли

Сюда складываем **контекст проекта** для человека и для AI, чтобы в новом чате не терялась связь.

| Файл | Зачем |
|------|--------|
| **[ПАМЯТЬ_ПРОЕКТА.md](ПАМЯТЬ_ПРОЕКТА.md)** | Архитектура, цикл, Telegram, каденс CSV, Wick Volume, TP-барьеры, VPS, промпт для AI |
| **[ИСТОРИЯ_РЕШЕНИЙ.md](ИСТОРИЯ_РЕШЕНИЙ.md)** | Хронология решений, дефолты, бэктест-заметки, чеклист деплоя |
| **ГРАБЛИ.md** (локально) | Журнал ошибок AI — в `.gitignore`, не коммитить |

**Правило после правок кода:** юнит-тесты (`tests/`) → документация (README/DEPLOY/SERVER) → эта папка → commit → push.  
Отчёты `тест стратегии/backtest_results*` **не** кладём сюда и не коммитим без команды.

## Что НЕ коммитим

- `.env`
- `data/`
- `все мысли/ГРАБЛИ.md`
- `тест стратегии/backtest_results*`
- `тест стратегии/backtest_trades*`
- пароли VPS

## Срез 2026-12-21

| Коммит | Суть |
|--------|------|
| (этот коммит) | universe top200 CMC без стейблов, `/universe`, дефолт `all` |
| `10108ac` | README: порядок RateLimitExceeded и live vs дефолт репо |
| `3eccbc4` | `RequestTimeout` 1×2с; parse-failed fallback 60m |
| `6bbc284` | доки деплоя `85e27b6` и live settings |
| `85e27b6` | 100410 = OperationFailed: except ловит его, backoff 2→4→8 реально стартует |
| `0f943d8` | диагностика: в логе `update_data` печатать `type(exc).__name__` |
| `4da7812` | 100410: RPS 4 + backoff 2→4→8 с jitter, 3 повтора |
| `6effcb6` | антиспам `alert_memory.json` переживает рестарт |
| `32c53a5` | pause-кэш 109415 → `pause_cache.json`, CSV не чистим |
| `1ccd148` | Дневные барьеры TP + Day Open выкл по умолчанию (`/min_rr` `/tp_buf` `/tp_barriers` `/day_open_barrier`) |
| `320f3f5` | RPS=5, retry 100410 (1×/2с), кэш CSV 4h/1d |
| `ce8d4bf` | Telegram `/wick_vol` / `/wick` + строка в `/status` |
| `a244c37` / `9d79cf1` | SMS Wick Volume % + доки/покрытие тестов |
| `1ad41eb` | локальный `ГРАБЛИ.md` (gitignore), `.cursorrules`, доки |
| `136df60` | mid-scan пауза/режим, strict `only_last`, ТФ+deviation в алерте |
| `0ca239c` | `/alerts_*` отдельно от `/mode_*` |
| `a6af9ed` | каденс скана + CSV только нужные |
| `c792a51` | `/rr` + `/stop_buf` |

Зафиксировать в голове:

- `/mode_*` = где искать; `/alerts_*` = что слать — **независимо**.  
- `/rr N` = TP = N×риск; `/stop_buf X` = буфер стопа % за пивотом.  
- Каденс: 1h≈час, 4h≈4ч, 1d≈сутки; CSV: 1d→только 1d, 4h→4h+1d, 1h→все три.  
- SMS Wick: только в `scan_all_markets`; пороги `/wick_vol` (или `.env`); `< min` skip; в алерте «Объем в тени»; Breakout без фильтра.  
- TP-барьеры: дневные пивоты/EQH·EQL режут TP; Day Open опционально (дефолт выкл); `/tp_barriers` `/day_open_barrier` `/min_rr` `/tp_buf`; низкий RR факт → skip.  
- Rate limit: `GLOBAL_RPS_LIMIT=4`; BingX `100410` в ccxt = `OperationFailed` → ловить `ExchangeError` + `OperationFailed`; backoff 2→4→8 + jitter, 3 повтора; в логе `[info] rate limit retry N/3 sleep X.XXs`. `RateLimitExceeded`/`DDoSProtection` ловить раньше (`sleep(5)`). `RequestTimeout` — 1 retry `sleep(2)`, лог `request timeout retry 1/1`. Parse failed fallback **60m**.  
- Universe: дефолт `all`; `/universe top200` — CMC без стейблов, данные с BingX; нужен `CMC_API_KEY`; TTL 14 дней; `data/universe_cache.json` не в git.  
- VPS: после `git pull` сверяй `/status` и `data/bot_settings.json` (settings не в git). На 2026-12-18 после `85e27b6` live: поиск `1h+4h+1d`, deviation `0.5%` (не путать с дефолтом репо `1h+4h` / `1%`).
