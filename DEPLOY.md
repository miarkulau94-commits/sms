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

- `=== BingX бот: SMS + Breakout...`
- `[scan] старт, пар: ...`
- обновление CSV / сканирование монет
- после скана: `Ожидание N сек до следующей часовой свечи...` (умный сон до :00+60с)

Остановка: `Ctrl+C`.

Если ошибка про Telegram — проверь `.env`.  
Если ошибка сети/BingX — подожди и запусти снова.

Папка `data/` создастся сама при первой загрузке свечей.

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

```bash
systemctl stop sms-bot
cd /root/sms
git pull
source .venv/bin/activate
pip install -r requirements.txt
systemctl start sms-bot
systemctl status sms-bot
```

`.env` и папка `data/` при `git pull` не затираются (они в `.gitignore`).

---

## 10. Полезные проверки на сервере

```bash
# место на диске
df -h

# память
free -h

# бот запущен?
systemctl is-active sms-bot

# есть ли data/
ls /root/sms/data | head
```

---

## 11. Безопасность (кратко)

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

## 12. Частые проблемы

| Симптом | Что сделать |
|--------|-------------|
| `Unit sms-bot.service not found` | Проверь путь файла, затем `daemon-reload` |
| `active (failed)` | `journalctl -u sms-bot -n 50` — смотри ошибку |
| Нет алертов в Telegram | Проверь `.env`, токен, chat_id |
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

Готово: бот крутится на сервере и шлёт сигналы в Telegram.
