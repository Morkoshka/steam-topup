# Deployment

English | [Русский](README.ru.md)

How to run steam-topup around the clock on a Linux server with systemd. The service runs `run`: the Telegram bot and
the scheduler in one process. The scheduler keeps market offers, exchange rates and the Steam order books of candidates
fresh in the database (the same tasks as `collect`), so the bot ranks items by real prices and answers faster. The bot
and the collection share one queue to Steam, the owner's requests go first.

The units in this folder expect this layout:

| Path | Content |
| --- | --- |
| `/opt/steam-topup` | the code, owned by the system user `steam-topup` |
| `/opt/steam-topup/.venv` | the virtualenv |
| `/opt/steam-topup/.env` | secrets, see `.env.example` |
| `/opt/steam-topup/config.toml` | settings, see `config.example.toml` |
| `/opt/steam-topup/steam_topup.db` | the database |
| `/opt/steam-topup/backups` | daily gzipped copies of the database, the last 14 days |

Tested on Ubuntu 24.04, which comes with Python 3.12. The commands run as root on the server; `<server>` is its
address.

## Before you start

- **Steam answers in the currency of the server's country**, and limits differ from address to address. Check the
  server first: `python scripts/probe_steam.py` (standard library only, runs without the venv). If the price history
  and `priceoverview` answer HTTP 429 from the first request, collect still works: order books and market offers come
  in, the `steam_rates` and `histories` tasks log the rate limit and try again later. Set `PROXY` in `.env` to send
  Steam requests through another address.
- **Traffic.** The full Lis-skins export is about 230 MB per download, three times a day by default
  (`intervals.lisskins_full = 480`): 20-30 GB a month.
- **Disk.** One order book takes about 2.5 KB. With the defaults (100 per hour) that is up to 6 MB a day; after
  `collect.keep_quotes_days` (90) they are folded into daily totals, so the database levels off at about 0.5 GB.
  Backups are gzipped.

## Install

1. A system user without a login, and Python's venv module:

   ```bash
   apt install python3-venv
   useradd --system --home-dir /opt/steam-topup --shell /usr/sbin/nologin steam-topup
   mkdir -p /opt/steam-topup
   ```

2. The code. From a clone of the repository, the files of the last commit (on Windows, run it in Git Bash:
   PowerShell 5.1 breaks binary pipes):

   ```bash
   git archive --format=tar HEAD | ssh root@<server> "tar -x -C /opt/steam-topup"
   ```

   `git clone` on the server works too.

3. The virtualenv and the dependencies:

   ```bash
   chown -R steam-topup:steam-topup /opt/steam-topup
   cd /opt/steam-topup
   sudo -H -u steam-topup python3 -m venv .venv
   sudo -H -u steam-topup .venv/bin/pip install -r requirements.txt
   ```

   Charts in the bot (`features.charts`) also need matplotlib; without it the rest works:

   ```bash
   sudo -H -u steam-topup .venv/bin/pip install -r requirements-charts.txt
   ```

4. The settings. `.env` holds secrets and stays readable only by the service; `config.toml` is optional, keys you
   leave out keep their defaults. The bot needs `BOT_TOKEN` (from [@BotFather](https://t.me/BotFather)) and
   `OWNER_ID`, your numeric Telegram id (shown by [@userinfobot](https://t.me/userinfobot), for example) in `.env`.
   The bot silently skips messages from anyone else.

   ```bash
   sudo -H -u steam-topup cp .env.example .env
   chmod 600 .env
   nano .env
   sudo -H -u steam-topup cp config.example.toml config.toml
   nano config.toml
   ```

5. One pass by hand, to see that every task works from this server (the first one takes a few minutes: the full
   Lis-skins export and 100 order books):

   ```bash
   sudo -H -u steam-topup .venv/bin/python -m steam_topup collect --once
   ```

6. The services:

   ```bash
   cp deploy/steam-topup.service deploy/steam-topup-backup.service deploy/steam-topup-backup.timer /etc/systemd/system/
   systemctl daemon-reload
   systemctl enable --now steam-topup steam-topup-backup.timer
   ```

`steam-topup.service` restarts after any failure, without a limit on restarts. It runs with `NoNewPrivileges`,
`ProtectSystem=full`, `ProtectHome` and `PrivateTmp`. It stops on SIGTERM between requests; a market download in
progress is dropped and repeated after the restart.

Then in Telegram: `/start` to the bot runs the setup (language, Steam profile, currencies, selection profile, markets),
then `/topup 220 USD`. The bot alone, without the collection (at home while the server collects): `run --no-collect`.

## Periodic tasks

Both `run` and `collect` (collection only, no bot) run them. Every task runs on its own interval from `config.toml`. After a restart a task waits for the rest of its interval
when its data in the database is fresh, so a restart does not download Lis-skins again. A failed task is repeated
after 15 minutes, then 30, 60, ..., but never later than its interval.

| Task | Interval | What |
| --- | --- | --- |
| `fx` | `intervals.fx` | exchange rates (Central Bank of Russia, open.er-api.com) |
| `lisskins`, `avan` | `intervals.lisskins_full`, `intervals.avan` | offers of the market's own bots, Steam price hints |
| `steam_rates` | `intervals.steam_rates` | Steam's own rates of the wallet currency and of the server's currency |
| `orderbooks` | `intervals.orderbooks` | up to `collect.orderbooks_per_pass` order books of the best candidates |
| `histories` | `intervals.histories` | up to `collect.histories_per_pass` price histories of profitable-looking names |
| `cleanup` | `intervals.cleanup` | order books older than `collect.keep_quotes_days` folded into daily totals |

One task by hand: `collect --once --only orderbooks`. `-v` logs every wait.

## Logs

```bash
journalctl -u steam-topup -f            # follow
journalctl -u steam-topup -p warning    # failures and rate limits only
systemctl status steam-topup
```

Every run of a task writes one line: what it fetched and how long it took.

## Check that data comes in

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

## Update

Commit first, then from the clone:

```bash
git archive --format=tar HEAD | ssh root@<server> "tar -x -C /opt/steam-topup && chown -R steam-topup:steam-topup /opt/steam-topup && systemctl restart steam-topup"
```

- If `requirements.txt` changed, install it before the restart:
  `cd /opt/steam-topup && sudo -H -u steam-topup .venv/bin/pip install -r requirements.txt`.
- If a unit in `deploy/` changed, copy it to `/etc/systemd/system/` and run `systemctl daemon-reload`. This is how
  the service switches from `collect` to `run` with the bot version; add `BOT_TOKEN` and `OWNER_ID` to `.env` first,
  or the service keeps failing with `config error`.
- `tar -x` adds and replaces files but never removes them: delete a file that left the repository by hand.
- The database migrates itself on the next start.

## Backups

`steam-topup-backup.timer` runs `deploy/backup.py` every day at 04:30 server time, and after a boot if the server was
off then. It copies the database with SQLite's backup API, which gives a consistent copy while collect keeps writing,
gzips it to `backups/steam_topup-<date>.db.gz` and removes copies older than 14 days (`--keep DAYS` changes that).

The copies are on the same disk. To keep one elsewhere:

```bash
scp root@<server>:/opt/steam-topup/backups/steam_topup-<date>.db.gz .
```

To restore a copy:

```bash
systemctl stop steam-topup
cd /opt/steam-topup
rm -f steam_topup.db-wal steam_topup.db-shm
gunzip -c backups/steam_topup-<date>.db.gz > steam_topup.db
chown steam-topup:steam-topup steam_topup.db
systemctl start steam-topup
```
