# Развёртывание бота на VPS (Ubuntu)

Инструкция для сервера вроде deephost.pw: Ubuntu 22.04 / 24.04 / 26.04, 1 CPU, 2 GiB RAM.

Репозиторий: https://github.com/miarkulau94-commits/sms

---

## 0. Что нужно заранее

1. IP сервера, логин (`root` или другой), пароль или SSH-ключ.
2. `TELEGRAM_TOKEN` и `TELEGRAM_CHAT_ID` из `.env` на ПК.
3. Компьютер с терминалом (PowerShell / Windows Terminal).

---

## 1. Подключение к серверу

### С Windows (PowerShell)

```powershell
ssh root@IP_СЕРВЕРА
```

Пример:

```powershell
ssh root@123.45.67.89
```

При первом входе напиши `yes`, затем пароль (символы не отображаются — это нормально).

Если вход по ключу:

```powershell
ssh -i C:\path\to\private_key root@IP_СЕРВЕРА
```

Ты на сервере, когда в приглашении что-то вроде `root@hostname:~#`.

---

## 2. Обновление системы и пакеты

```bash
apt update && apt upgrade -y
apt install -y python3 python3-venv python3-pip git
```

Проверка:

```bash
python3 --version
git --version
```

---

## 3. Клонирование проекта

```bash
cd /root
git clone https://github.com/miarkulau94-commits/sms.git
cd sms
ls
```

Должны быть файлы: `bingx_scanner.py`, `requirements.txt`, `.env.example`, `README.md`.

> Если репозиторий приватный — сначала настрой GitHub token или deploy key.

---

## 4. Виртуальное окружение Python

```bash
cd /root/sms
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
```

В начале строки появится `(.venv)`.

Выйти из venv (когда нужно):

```bash
deactivate
```

Снова войти:

```bash
cd /root/sms
source .venv/bin/activate
```

---

## 5. Файл `.env` (секреты)

```bash
cd /root/sms
nano .env
```

Содержимое (подставь свои значения):

```env
TELEGRAM_TOKEN=123456:ABC-твой_токен
TELEGRAM_CHAT_ID=твой_chat_id
MAX_ENTRY_DEVIATION=0.01
GLOBAL_RPS_LIMIT=4
# SMS Wick Volume % (опционально; дефолт 20/40)
WICK_VOL_MIN=20
WICK_VOL_STRONG=40
# антиспам: часов между алертами по монете (дефолт 24)
ANTISPAM_HOURS=24
```

В nano:

- сохранить: `Ctrl+O`, Enter  
- выйти: `Ctrl+X`

Проверка, что файл на месте (токен не светить в чат):

```bash
ls -la .env
wc -l .env
```

---

## 6. Первый ручной запуск (проверка)

```bash
cd /root/sms
source .venv/bin/activate
python bingx_scanner.py
```

Ожидаемо в логе:

- `=== BingX бот: SMS + Breakout + Telegram-управление ===`
- `[tg] меню команд обновлено` / поток управления
- `[scan] старт, пар: ... поиск: 1h, 4h, скачивание: 1h, 4h, 1d, каденс: 1h, Pivot L=10 R=1`
- на монете: `поиск=... | CSV=... | каденс=...`; при `/pause` mid-scan: `[scan] остановлен паузой…`
- после скана: сон по **каденсу** режима +60с  
  (`1h`/`1h+4h` ≈ час; `4h` ≈ 4ч; `1d` ≈ сутки; CSV только нужные ТФ)

В Telegram придёт сообщение «Бот запущен» и кнопка **Меню** слева внизу.  
В меню: 📊 `/status`, ⏸ `/pause`, ▶️ `/resume`, ⏱ `/mode_*`, 🎯 `/alerts_*`, 📐 `/pivots`, 💰 `/rr`, 🛡 `/stop_buf`, 📏 `/deviation`, 🔥 `/wick_vol`, ❓ `/help`.  
При старте бот сбрасывает старый список команд (`deleteMyCommands`) и ставит актуальный.  
Изменения настроек — только после «✅ Подтвердить».

Остановка: `Ctrl+C`.

Если ошибка про Telegram — проверь `.env`.  
Если ошибка сети/BingX — подожди и запусти снова.

Папка `data/` создастся сама (свечи + `bot_settings.json`).

---

## 7. Автозапуск через systemd

Чтобы бот работал 24/7 и поднимался после перезагрузки сервера.

### 7.1. Создать unit-файл

```bash
nano /etc/systemd/system/sms-bot.service
```

Вставь целиком:

```ini
[Unit]
Description=BingX SMS Breakout Bot
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=root
WorkingDirectory=/root/sms
ExecStart=/root/sms/.venv/bin/python /root/sms/bingx_scanner.py
Restart=always
RestartSec=15
Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=multi-user.target
```

Если проект лежит не в `/root/sms` (например `/home/ubuntu/sms`) — замени `User`, `WorkingDirectory` и `ExecStart`.

Сохрани и выйди из nano.

### 7.2. Включить и запустить

```bash
systemctl daemon-reload
systemctl enable sms-bot
systemctl start sms-bot
systemctl status sms-bot
```

В `status` должно быть `active (running)` (зелёным).

Выйти из status: `q`.

---

## 8. Логи и управление

### Лог в реальном времени

```bash
journalctl -u sms-bot -f
```

Выход: `Ctrl+C`.

### Последние 100 строк

```bash
journalctl -u sms-bot -n 100 --no-pager
```

### Перезапуск / стоп / старт

```bash
systemctl restart sms-bot
systemctl stop sms-bot
systemctl start sms-bot
```

### Статус

```bash
systemctl status sms-bot
```

---

## 9. Обновление бота с GitHub

Делай так каждый раз, когда на GitHub уже есть новый коммит (после `git push` с ПК).

### 9.1. Подключись к серверу

С Windows (PowerShell):

```powershell
ssh root@195.133.2.184
```

(подставь свой IP, если другой)

### 9.2. Останови бота, подтяни код, обнови зависимости, запусти

```bash
systemctl stop sms-bot
cd /root/sms
git pull
source .venv/bin/activate
pip install -r requirements.txt
systemctl start sms-bot
systemctl status sms-bot --no-pager
```

Ожидаемо в `status`: `active (running)`. Выход из status: `q`.

### 9.3. Проверь логи

```bash
journalctl -u sms-bot -n 50 --no-pager
```

или в реальном времени:

```bash
journalctl -u sms-bot -f
```

Выход из follow: `Ctrl+C`, затем `exit` чтобы выйти с сервера.

### Что не трогается при обновлении

| Файл / папка | Сохраняется? |
|--------------|--------------|
| `.env` (токен Telegram) | да (в `.gitignore`) |
| `data/` CSV свечей | да (в `.gitignore`) |
| `data/bot_settings.json` (пауза, ТФ, пивоты) | да (внутри `data/`) |
| код бота, тесты, docs | обновляются из GitHub |

### Если `git pull` ругается на локальные правки

На сервере не должно быть ручных правок кода. Если всё же есть:

```bash
systemctl stop sms-bot
cd /root/sms
git checkout -- bingx_scanner.py
# или: git stash
git pull
systemctl start sms-bot
```

### Быстрый вариант (если зависимости не менялись)

Когда в коммите только код/docs, без `requirements.txt`:

```bash
cd /root/sms && git pull && systemctl restart sms-bot
systemctl status sms-bot --no-pager
```

---

## 10. Telegram после деплоя

1. Открой чат с ботом → кнопка **Меню** слева внизу.  
2. В списке должны быть **наши** пункты с эмодзи (не `/long` `/trap` и т.п. — это чужой/старый список).  
3. `/status` — ТФ, **тип алертов**, CSV, **каденс**, pivots, **фильтр стратегии** (`4h sniper + deviation > 1% + сила 1D ≥ 4`), Pause cache, Alert memory, до скана (RPS в `/status` не показывается). Поиск при этом фильтре идёт только на 4h. Wick Volume, TP-барьеры и Day Open в статусе не показываются.  
   После pull: `grep -E '^GLOBAL_RPS_LIMIT=' /root/sms/.env` — должно быть `4` или ключ отсутствует (дефолт 4). Если `=5` — поставить `=4` и `systemctl restart sms-bot`.  
   В `journalctl -u sms-bot -f`: при `100410` должно быть `[info] rate limit retry N/3 sleep X.XXs` (ccxt бросает `OperationFailed`). `[warn] rate limit retry failed after 3 retries` — редко. `[ошибка] update_data(...): OperationFailed: ...100410` после фикса не должен идти пачками. На деплое `85e27b6` backoff стартовал сразу (`1/3 sleep 2.44s`, `2/3 sleep 4.10s`).  
   `RequestTimeout`: один повтор `[info] request timeout retry 1/1 sleep 2s: <symbol> <tf>`; второй timeout → `[skip] неполные данные`. Parse failed 109415: `fallback 60m` (`PAUSE_PARSE_FAILED_FALLBACK_MIN`, дефолт 60; ключ в `.env` не обязателен).  
   `/status` сверять с `data/bot_settings.json`. Live 2026-12-18: поиск `1h+4h+1d`, deviation `0.5%` — это текущие settings, не дефолт репо.
4. `/alerts_sniper` (или `/alerts`) — что слать; `/mode_1h4h` — где искать.  
5. `/pivots` — дефолт 10/1; `/deviation` — дефолт 1%.  
6. `/pause` / `/resume` — без `systemctl` (пауза mid-scan).  

В алерте: **Таймфрейм сигнала**, **Режим поиска бота**, **Цена сейчас**, **Funding сейчас**, SL/TP;  
для SMS ещё **Объем в тени** (wick %; `<20` skip, пороги `WICK_VOL_MIN`/`WICK_VOL_STRONG`).  
Если меню старое: `systemctl restart sms-bot`, закрой/открой чат.

---

## 11. Полезные проверки на сервере

```bash
# место на диске
df -h

# память
free -h

# бот запущен?
systemctl is-active sms-bot

# есть ли data/ и настройки
ls /root/sms/data | head
cat /root/sms/data/bot_settings.json
# антиспам переживает рестарт; файла может не быть до первого алерта
cat /root/sms/data/alert_memory.json
# RPS: 4 или ключ не задан
grep -E '^GLOBAL_RPS_LIMIT=' /root/sms/.env || echo "не задан (будет дефолт 4)"
```

---

## 12. Безопасность (кратко)

1. Смени пароль root, если выдан временный: `passwd`
2. По возможности вход по SSH-ключу, пароль отключить позже.
3. Не коммить `.env` в GitHub.
4. Firewall (по желанию):

```bash
apt install -y ufw
ufw allow OpenSSH
ufw enable
ufw status
```

Бот сам наружу порты не открывает — ему нужен только исходящий доступ в интернет (BingX + Telegram).

---

## 13. Частые проблемы

| Симптом | Что сделать |
|--------|-------------|
| `Unit sms-bot.service not found` | Проверь путь файла, затем `daemon-reload` |
| `active (failed)` | `journalctl -u sms-bot -n 50` — смотри ошибку |
| Нет алертов в Telegram | Проверь `.env`, токен, chat_id |
| Нет кнопки «Меню» | `systemctl restart sms-bot`, открой чат заново |
| В Меню чужие команды (`/long`…) | `git pull` + restart; закрыть/открыть чат — бот перезаписывает меню |
| `git pull` overwritten by merge | `git checkout -- bingx_scanner.py` затем `git pull` |
| Долго качает CSV | Нормально на первом прогоне (много пар) |
| `git: command not found` | `apt install -y git` |
| Нет `.venv` | Заново шаги 4 |

---

## Краткий чеклист

1. `ssh root@IP`
2. `apt update && apt install -y python3 python3-venv python3-pip git`
3. `git clone ... && cd sms`
4. `python3 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt`
5. Создать `.env`
6. Ручной тест: `python bingx_scanner.py`
7. systemd: enable + start
8. `journalctl -u sms-bot -f`
9. В Telegram: **Меню** → `/status` (пивоты 10/1, 1h+4h, отклонение Entry, снайпер SMS)

Готово: бот крутится на сервере, шлёт сигналы и управляется из Telegram.
