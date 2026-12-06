<div align="center">

<img src="assets/icon.png" width="128" height="128" alt="">

# steam-topup

**Telegram bot that tops up your Steam wallet with CS2 skins**

Skins bought on a third-party market and sold on the Steam Community Market
usually bring 20–35% more to the wallet than they cost. steam-topup picks
the set for your goal, counts every fee and exchange rate, and watches the
prices for the 7 days the items cannot be sold.

[![CI](https://github.com/Morkoshka/steam-topup/actions/workflows/ci.yml/badge.svg)](https://github.com/Morkoshka/steam-topup/actions/workflows/ci.yml)
![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![aiogram 3](https://img.shields.io/badge/aiogram-3-26A5E4?logo=telegram&logoColor=white)
![SQLite](https://img.shields.io/badge/SQLite-003B57?logo=sqlite&logoColor=white)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

English · [Русский](README.ru.md)

</div>

> [!NOTE]
> A personal bot: one copy serves one owner, the Telegram id in `.env`,
> and silently skips everyone else. To use it, run your own copy with your
> own Telegram bot. The bot speaks English and Russian.

## Why

Buy skins on a market, wait out the 7 days of Trade Protection, sell them
on the Steam Community Market. By hand this is tedious: you have to find
profitable items that actually sell, add up the exchange rates, the deposit
fees and Steam's fee, and then check for a week whether the prices fell.

No existing tool does the whole thing: price comparison sites and browser
extensions show one item at a time, and neither picks a set for a sum nor
tracks it afterwards.

## Features

- **A set for your goal.** "Receive $220 on Steam" or "spend 15 000 ₽":
  the bot picks items from the markets and shows what you pay and what
  arrives.
- **Exact revenue.** The instant sale walks the Steam order book unit by
  unit; the listing price stays under the cheapest listing and the recent
  sales. Steam's 5% + 10% fee is counted per item, the way Steam rounds it.
- **Real cost.** Market prices in your payment currency with the exchange
  rate and the deposit fee of the payment method.
- **Profiles.** Cautious, balanced, aggressive: margin over the goal, how
  often an item has to sell, how much of a set one item may take.
- **Item kinds.** Exclude or prefer cases, capsules, skins, knives and
  gloves, stickers, patches, graffiti, agents.
- **7 days of tracking.** Finds the bought items in your public inventory,
  no password or login needed, re-prices the set and warns when it no
  longer reaches the goal.
- **Day 7 advice.** A price and an order of sales for each item.
- **Optional extras.** Deal alerts, history and statistics with CSV export,
  charts of the re-pricings. Each one is a switch in `/settings`.

You buy and sell yourself: the bot never touches your Steam account or the
markets' accounts.

## How it works

```mermaid
flowchart LR
    Markets["Lis-skins, AvanMarket<br/>offers of their own bots"] --> Scheduler["scheduler"]
    Steam["Steam<br/>order books, sales,<br/>rates, inventory"] -- "one queue,<br/>owner first" --> Scheduler
    FX["exchange rates"] --> Scheduler
    Scheduler <--> DB[("SQLite")]
    DB --> Planner["planner"]
    DB --> Tracker["tracker"]
    Planner <--> Bot["bot"]
    Tracker --> Bot
    Bot <--> Telegram["Telegram"]
```

Only markets that sell from their own bots: a player on a P2P market can
cancel the trade during the 7 days.

| Market | Data |
|---|---|
| [Lis-skins](https://lis-skins.com) | the public price export, only the market's own bots |
| [AvanMarket](https://avan.market) | the site's catalog, only instant delivery from the market's bots |

A market is one file in `steam_topup/markets/` behind one interface.

| Task | Default interval |
|---|---|
| Lis-skins full export | every 8 h, a quick update every hour |
| AvanMarket catalog | every 90 min |
| Steam order books of the best candidates | 100 every hour |
| Steam price histories of profitable-looking items | 30 every 3 h |
| Exchange rates, Steam's own rates | every 4 h |
| Re-pricing of bought top-ups | every 4 h, a summary once a day |
| Deal alerts | every 90 min |

Every interval is in [`config.example.toml`](config.example.toml).

## Getting started

**Requirements:** Python 3.12, a Telegram bot from
[@BotFather](https://t.me/BotFather), and a public Steam inventory. To sell
on the Market, Steam itself needs a Steam Guard Mobile Authenticator and an
account without restrictions.

1. Install the dependencies:

   ```bash
   python -m venv .venv
   .venv/bin/pip install -r requirements.txt    # Windows: .venv\Scripts\pip
   ```

   Charts also need matplotlib: `pip install -r requirements-charts.txt`.

2. Copy [`.env.example`](.env.example) to `.env` (ignored by git) and fill
   it in:

   | Setting | Value |
   |---|---|
   | `BOT_TOKEN` | the token from BotFather |
   | `OWNER_ID` | your numeric Telegram user id: only this account can use the bot |
   | `PROXY` | optional: a proxy for Steam requests |

   [`config.example.toml`](config.example.toml) describes the rest:
   currencies, profiles, markets, payment methods and their fees, limits,
   intervals. Copy it to `config.toml` to change them; keys you leave out
   keep their defaults.

3. Run the bot, then send it `/start`:

   ```bash
   .venv/bin/python -m steam_topup run
   ```

   The first pass of the data collection takes a few minutes. Then
   `/topup 220 USD` or `/topup spend 15000 RUB`.

| Command | What it does |
|---|---|
| `/topup` | a new top-up |
| `/active` | current top-ups: status, revenue now, shortage, chart |
| `/alerts` | deal alert rules |
| `/history`, `/stats` | closed top-ups, profit, CSV export |
| `/settings` | language, currencies, profile, markets, item kinds, features |
| `/start` | the setup again |

The console tool works with the same database:

```bash
python -m steam_topup plan 220 USD --pay RUB     # a set to receive $220
python -m steam_topup plan --spend 15000 RUB     # or to spend 15 000 ₽
python -m steam_topup quote "AK-47 | Redline (Field-Tested)"
python -m steam_topup collect --once             # one pass of the data collection
```

### Development

```bash
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest       # the tests need no network
.venv/bin/ruff check
.venv/bin/ruff format
```

CI runs the same on every push. The tests run on saved responses; only
`scripts/probe_*.py` make real requests, to check what Steam and the
markets answer from a given address.

### Running on a server

[`deploy/`](deploy) has systemd units for the bot and a daily database
backup. The [deployment guide](deploy/README.md) covers the installation,
traffic and disk, updates, logs and restoring a backup.

<details>
<summary><b>Repository layout</b></summary>

| Path | Content |
|---|---|
| `steam_topup/__main__.py`, `cli.py` | entry point and the console commands in `commands/` |
| `steam_topup/bot/` | the Telegram bot: setup, top-ups, tracking, alerts, history, settings |
| `steam_topup/markets/` | market adapters: Lis-skins, AvanMarket |
| `steam_topup/steam/` | Steam: request queue, order books and price history, fee, rates, inventory |
| `steam_topup/candidates.py`, `planner.py`, `pricing.py` | candidates, the set selection, revenue of a sale |
| `steam_topup/tracker.py`, `topups.py` | the 7 days of tracking and the top-ups |
| `steam_topup/deals.py`, `stats.py`, `charts.py` | deal alerts, statistics, charts |
| `steam_topup/kinds.py` | item kinds by name |
| `steam_topup/collector.py`, `scheduler.py` | periodic data collection |
| `steam_topup/db.py`, `config.py`, `settings.py` | SQLite storage, config, settings from the bot |
| `steam_topup/i18n/` | English and Russian texts |
| `tests/` | tests on saved responses |
| `scripts/` | probes of Steam and the markets |
| `deploy/` | systemd units, the backup script, the deployment guide |

</details>

## Limitations

- Prices move. A plan is an estimate from the order books and sales at the
  moment of the check, not a promise; the 7 days of tracking are there to
  warn you in time.
- Steam rate-limits by address and answers in the currency of the server's
  country. Some addresses get HTTP 429 on the price history from the first
  request; the bot then works with what it has and tries again later.
- AvanMarket has no public API: the bot reads the catalog the site itself
  uses and keeps those requests rare. Check the rules of the markets you use.
- A Steam wallet holds about $2000; the bot does not plan past that.

Not affiliated with Valve, Steam, Lis-skins or AvanMarket.

## Roadmap

- [x] Steam's fee, order books, price history and rates
- [x] Lis-skins and AvanMarket adapters, scheduled collection
- [x] Set selection with profiles, instant sale and listings
- [x] Telegram bot with setup and settings, English and Russian
- [x] Server with systemd and daily backups
- [x] 7 days of tracking and day 7 advice
- [x] Deal alerts, history and statistics, charts
- [x] Item kinds
- [ ] Tradeit.gg adapter
- [ ] Dockerfile

## License

[MIT](LICENSE)
