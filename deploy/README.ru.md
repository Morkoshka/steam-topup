# Развёртывание

[English](README.md) | Русский

Как запустить steam-topup круглосуточно на Linux-сервере с systemd. Сервис запускает `run`: Telegram-бот
и планировщик в одном процессе. Планировщик держит в базе свежими предложения площадок, курсы валют и стаканы Steam
по кандидатам (те же задачи, что у `collect`), поэтому бот ранжирует предметы по настоящим ценам и отвечает быстрее.
Бот и сбор данных ходят в Steam через одну очередь, запросы владельца идут первыми.

Файлы в этой папке рассчитаны на такую раскладку:

| Путь | Что там |
| --- | --- |
| `/opt/steam-topup` | код, владелец — системный пользователь `steam-topup` |
| `/opt/steam-topup/.venv` | виртуальное окружение |
| `/opt/steam-topup/.env` | секреты, см. `.env.example` |
| `/opt/steam-topup/config.toml` | настройки, см. `config.example.toml` |
| `/opt/steam-topup/steam_topup.db` | база |
| `/opt/steam-topup/backups` | ежедневные копии базы в gzip, за последние 14 дней |

Проверено на Ubuntu 24.04, там Python 3.12. Команды выполняются от root на сервере; `<server>` — его адрес.

## Перед началом

- **Steam отвечает в валюте страны сервера**, и лимиты у разных адресов разные. Сначала проверьте сервер:
  `python scripts/probe_steam.py` (только стандартная библиотека, venv не нужен). Если история цен
  и `priceoverview` отвечают HTTP 429 с первого запроса, collect всё равно работает: стаканы и предложения площадок
  приходят, а задачи `steam_rates` и `histories` пишут в журнал об ограничении и пробуют позже. Чтобы запросы к Steam
  шли через другой адрес, укажите `PROXY` в `.env`.
- **Трафик.** Полная выгрузка Lis-skins — около 230 МБ за раз, по умолчанию три раза в сутки
  (`intervals.lisskins_full = 480`): 20–30 ГБ в месяц.
- **Диск.** Один стакан занимает около 2,5 КБ. С настройками по умолчанию (100 в час) это до 6 МБ в сутки; через
  `collect.keep_quotes_days` (90) дней стаканы сворачиваются в дневные итоги, и база останавливается примерно
  на 0,5 ГБ. Копии сжимаются gzip.

## Установка

1. Системный пользователь без входа и модуль venv:

   ```bash
   apt install python3-venv
   useradd --system --home-dir /opt/steam-topup --shell /usr/sbin/nologin steam-topup
   mkdir -p /opt/steam-topup
   ```

2. Код. Из клона репозитория, файлы последнего коммита (на Windows — в Git Bash: PowerShell 5.1 портит двоичные
   потоки):

   ```bash
   git archive --format=tar HEAD | ssh root@<server> "tar -x -C /opt/steam-topup"
   ```

   Можно и `git clone` на сервере.

3. Виртуальное окружение и зависимости:

   ```bash
   chown -R steam-topup:steam-topup /opt/steam-topup
   cd /opt/steam-topup
   sudo -H -u steam-topup python3 -m venv .venv
   sudo -H -u steam-topup .venv/bin/pip install -r requirements.txt
   ```

   Для графиков в боте (`features.charts`) нужен ещё matplotlib; без него всё остальное работает:

   ```bash
   sudo -H -u steam-topup .venv/bin/pip install -r requirements-charts.txt
   ```

4. Настройки. `.env` хранит секреты и доступен только сервису; `config.toml` необязателен, ключи, которых в нём нет,
   берутся по умолчанию. Для бота в `.env` нужны `BOT_TOKEN` (выдаёт [@BotFather](https://t.me/BotFather))
   и `OWNER_ID` — ваш числовой Telegram ID (его показывает, например, [@userinfobot](https://t.me/userinfobot)).
   Сообщения от остальных бот молча пропускает.

   ```bash
   sudo -H -u steam-topup cp .env.example .env
   chmod 600 .env
   nano .env
   sudo -H -u steam-topup cp config.example.toml config.toml
   nano config.toml
   ```

5. Один проход вручную, чтобы увидеть, что все задачи работают с этого сервера (первый занимает несколько минут:
   полная выгрузка Lis-skins и 100 стаканов):

   ```bash
   sudo -H -u steam-topup .venv/bin/python -m steam_topup collect --once
   ```

6. Сервисы:

   ```bash
   cp deploy/steam-topup.service deploy/steam-topup-backup.service deploy/steam-topup-backup.timer /etc/systemd/system/
   systemctl daemon-reload
   systemctl enable --now steam-topup steam-topup-backup.timer
   ```

`steam-topup.service` перезапускается после любого сбоя, без ограничения числа перезапусков. Работает
с `NoNewPrivileges`, `ProtectSystem=full`, `ProtectHome` и `PrivateTmp`. По SIGTERM останавливается между запросами;
начатая выгрузка площадки бросается и повторяется после перезапуска.

Дальше в Telegram: `/start` у бота — мастер настройки (язык, профиль Steam, валюты, профиль подбора, площадки),
потом `/topup 220 USD`. Только бот, без сбора данных (например, дома, пока сервер собирает): `run --no-collect`.

## Периодические задачи

Их запускают и `run`, и `collect` (только сбор, без бота). Каждая задача идёт со своим интервалом из `config.toml`. После перезапуска задача ждёт остаток интервала, если её
данные в базе свежие, поэтому перезапуск не скачивает Lis-skins заново. Упавшая задача повторяется через 15 минут,
потом через 30, 60 и так далее, но не реже своего интервала.

| Задача | Интервал | Что |
| --- | --- | --- |
| `fx` | `intervals.fx` | курсы валют (ЦБ РФ, open.er-api.com) |
| `lisskins`, `avan` | `intervals.lisskins_full`, `intervals.avan` | предложения своих ботов площадки, подсказки цен Steam |
| `steam_rates` | `intervals.steam_rates` | внутренние курсы Steam для валюты кошелька и валюты сервера |
| `orderbooks` | `intervals.orderbooks` | до `collect.orderbooks_per_pass` стаканов лучших кандидатов |
| `histories` | `intervals.histories` | до `collect.histories_per_pass` историй цен предметов, которые выглядят выгодными |
| `cleanup` | `intervals.cleanup` | стаканы старше `collect.keep_quotes_days` сворачиваются в дневные итоги |

Одна задача вручную: `collect --once --only orderbooks`. С `-v` в журнал пишется каждое ожидание.

## Журнал

```bash
journalctl -u steam-topup -f            # следить
journalctl -u steam-topup -p warning    # только сбои и ограничения
systemctl status steam-topup
```

Каждый запуск задачи пишет одну строку: что получено и сколько это заняло.

## Проверить, что данные копятся

```bash
cd /opt/steam-topup
sudo -H -u steam-topup .venv/bin/python - <<'EOF'
import sqlite3
c = sqlite3.connect("steam_topup.db")
for sql in [
    "SELECT market, COUNT(*), MAX(fetched_at) FROM market_offers GROUP BY market",
    "SELECT COUNT(*), COUNT(DISTINCT market_hash_name), MAX(fetched_at) FROM steam_quotes",
    "SELECT COUNT(*), MAX(fetched_at) FROM steam_history_fetches",
    "SELECT currency, rate, fetched_at FROM steam_rates ORDER BY fetched_at DESC LIMIT 3",
]:
    print(c.execute(sql).fetchall())
EOF
```

## Обновление

Сначала коммит, потом из клона:

```bash
git archive --format=tar HEAD | ssh root@<server> "tar -x -C /opt/steam-topup && chown -R steam-topup:steam-topup /opt/steam-topup && systemctl restart steam-topup"
```

- Если изменился `requirements.txt`, установите его до перезапуска:
  `cd /opt/steam-topup && sudo -H -u steam-topup .venv/bin/pip install -r requirements.txt`.
- Если изменился файл в `deploy/`, скопируйте его в `/etc/systemd/system/` и выполните `systemctl daemon-reload`.
  Так при переходе на версию с ботом сервис меняет `collect` на `run`; до этого добавьте `BOT_TOKEN` и `OWNER_ID`
  в `.env`, иначе сервис будет падать с `config error`.
- `tar -x` добавляет и заменяет файлы, но не удаляет: файл, которого больше нет в репозитории, удалите вручную.
- База обновляет схему сама при следующем запуске.

## Резервные копии

`steam-topup-backup.timer` каждый день в 04:30 по времени сервера, а также после загрузки, если сервер в это время
был выключен, запускает `deploy/backup.py`. Он копирует базу через backup API SQLite (копия целостная, даже пока
collect пишет), сжимает её в `backups/steam_topup-<дата>.db.gz` и удаляет копии старше 14 дней (`--keep ДНЕЙ` меняет
срок).

Копии лежат на том же диске. Чтобы сохранить одну в другом месте:

```bash
scp root@<server>:/opt/steam-topup/backups/steam_topup-<дата>.db.gz .
```

Восстановить копию:

```bash
systemctl stop steam-topup
cd /opt/steam-topup
rm -f steam_topup.db-wal steam_topup.db-shm
gunzip -c backups/steam_topup-<дата>.db.gz > steam_topup.db
chown steam-topup:steam-topup steam_topup.db
systemctl start steam-topup
```
