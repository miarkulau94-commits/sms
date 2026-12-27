# Команды для сервера (sms-bot)

Сервер: `root@195.133.2.184`  
Проект: `/root/sms`  
Сервис: `sms-bot`

---

## Подключение с Windows

```powershell
ssh root@195.133.2.184
```

Выход с сервера:

```bash
exit
```

---

## Бот (systemd)

```bash
# статус
systemctl status sms-bot --no-pager

# запуск
systemctl start sms-bot

# стоп
systemctl stop sms-bot

# перезапуск
systemctl restart sms-bot

# автозапуск вкл/выкл
systemctl enable sms-bot
systemctl disable sms-bot

# работает ли
systemctl is-active sms-bot
```

---

## Логи

```bash
# лог в реальном времени (выход: Ctrl+C)
journalctl -u sms-bot -f
# 100410 (ccxt OperationFailed): ждать [info] rate limit retry N/3 sleep X.XXs; [warn] after 3 retries — редко
# после фикса 85e27b6 сырой 100410 / [debug] / пачки OperationFailed в update_data не должны идти
# RequestTimeout: [info] request timeout retry 1/1 sleep 2s: <symbol> <tf>; второй timeout → [skip] неполные данные
# parse failed 109415: fallback 60m (PAUSE_PARSE_FAILED_FALLBACK_MIN, дефолт 60)

# последние 100 строк
journalctl -u sms-bot -n 100 --no-pager

# логи за сегодня
journalctl -u sms-bot --since today --no-pager

# логи за последний час
journalctl -u sms-bot --since "1 hour ago" --no-pager
```

---

## Папка проекта

```bash
cd /root/sms
ls -la
ls data | head
```

---

## Обновление кода с GitHub

Полная инструкция: раздел 9 в `DEPLOY.md`.

```bash
systemctl stop sms-bot
cd /root/sms
git pull
source .venv/bin/activate
pip install -r requirements.txt
systemctl start sms-bot
systemctl status sms-bot --no-pager
```

Если менялся только код (без `requirements.txt`):

```bash
cd /root/sms && git pull && systemctl restart sms-bot
grep -E '^GLOBAL_RPS_LIMIT=' /root/sms/.env || echo "не задан (будет дефолт 4)"
# если =5 → поставить =4 и systemctl restart sms-bot
```

Если `git pull` ругается на локальные правки:

```bash
systemctl stop sms-bot
cd /root/sms
git checkout -- bingx_scanner.py
git pull
systemctl start sms-bot
```

---

## .env (токен Telegram)

```bash
# посмотреть (осторожно — секрет)
cat /root/sms/.env

# изменить
apt install -y nano   # если nano нет
nano /root/sms/.env
# или без nano:
# python3 -c "print(open('/root/sms/.env').read())"
```

После правки `.env`:

```bash
systemctl restart sms-bot
```

---

## Ручной запуск (для теста)

Сначала останови сервис, иначе будет два процесса:

```bash
systemctl stop sms-bot
cd /root/sms
source .venv/bin/activate
python bingx_scanner.py
```

Стоп теста: `Ctrl+C`, потом снова:

```bash
systemctl start sms-bot
```

---

## Python / зависимости

```bash
cd /root/sms
source .venv/bin/activate
pip list
pip install -r requirements.txt
deactivate
```

---

## Система сервера

```bash
# диск
df -h

# память
free -h

# нагрузка
uptime
htop          # если установлен: apt install -y htop

# обновление Ubuntu
export DEBIAN_FRONTEND=noninteractive
apt update
apt -y upgrade
```

---

## Сеть

```bash
# свой IP сервера
hostname -I

# проверка интернета
ping -c 3 8.8.8.8
curl -I https://api.telegram.org
```

---

## Если бот упал

```bash
systemctl status sms-bot --no-pager
journalctl -u sms-bot -n 80 --no-pager
systemctl restart sms-bot
```

---

## Переустановка сервиса (если сломался unit)

```bash
python3 -c "open('/etc/systemd/system/sms-bot.service','w').write('[Unit]\nDescription=BingX SMS Breakout Bot\nAfter=network-online.target\nWants=network-online.target\n\n[Service]\nType=simple\nUser=root\nWorkingDirectory=/root/sms\nExecStart=/root/sms/.venv/bin/python /root/sms/bingx_scanner.py\nRestart=always\nRestartSec=15\nEnvironment=PYTHONUNBUFFERED=1\n\n[Install]\nWantedBy=multi-user.target\n'); print('OK')"
systemctl daemon-reload
systemctl enable --now sms-bot
systemctl status sms-bot --no-pager
```

---

## Telegram (меню слева внизу)

Слева подсказка с эмодзи, справа команда:

| Подсказка | Команда |
|-----------|---------|
| 📊 Статус — пауза, ТФ, фильтр стратегии, пивоты, Pause cache, Alert memory, сон | `/status` |
| ⏸ Пауза сканов | `/pause` |
| ▶️ Снять паузу | `/resume` |
| ⏱ Поиск на 1h / 4h / 1d / … | `/mode_*` |
| 🎯 Тип алертов (снайпер / обычные / все) | `/alerts` |
| 🎯 Только снайпер SMS | `/alerts_sniper` |
| ⚠️ Только обычные SMS | `/alerts_ordinary` |
| 📨 Все SMS / 🚀 SMS+Breakout | `/alerts_sms` / `/alerts_all` |
| 📐 Пивоты Left/Right (дефолт 10/1) | `/pivots` |
| 💰 Прибыль RR 1:N (TP = N×риск) | `/rr` |
| 🛡 Буфер стопа за пивотом (%) | `/stop_buf` |
| 📏 Отклонение от Entry (%) | `/deviation` |
| 🔥 Wick Volume % (SMS) | `/wick_vol` (`/wick`) |
| ❓ Справка | `/help` |

Любое изменение — только после **✅ Подтвердить**.  
Пауза из Telegram не требует `systemctl stop` и блокирует алерты **строго** (в т.ч. внутри `send_telegram_alert`).  
Если после `/pause` всё равно сыпятся «старые» алерты без ТФ/Funding — убей дубликаты:

```bash
systemctl stop sms-bot
pkill -f bingx_scanner || true
pgrep -af bingx_scanner   # должно быть пусто
systemctl start sms-bot
```  
`/mode_*` = ТФ поиска; `/alerts_*` = тип сигналов — выбираются **отдельно**.  
Каденс/CSV: `1h`≈час (качает 1h+4h+1d); `4h`≈4ч (4h+1d); `1d`≈сутки (только 1d).  
SMS Wick Volume %: пороги в `.env` / `bot_settings` (`WICK_VOL_MIN=20`, `WICK_VOL_STRONG=40`); в алерте строка «Объем в тени»; Breakout без неё.  
После обновления кода меню перезаписывается при старте бота.

Настройки на диске:

```bash
cat /root/sms/data/bot_settings.json
cat /root/sms/data/alert_memory.json   # может отсутствовать до первого алерта
grep -E '^GLOBAL_RPS_LIMIT=' /root/sms/.env || echo "не задан (будет дефолт 4)"
```

---

## Кратко на каждый день

| Задача | Команда |
|--------|---------|
| Зайти | `ssh root@195.133.2.184` |
| Логи | `journalctl -u sms-bot -f` |
| Рестарт | `systemctl restart sms-bot` |
| Обновить код | `stop` → `git pull` → `pip install` → `start` |
| Выйти | `exit` |
