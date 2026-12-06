# steam-topup

[![CI](https://github.com/Morkoshka/steam-topup/actions/workflows/ci.yml/badge.svg)](https://github.com/Morkoshka/steam-topup/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

English | [Русский](README.ru.md)

A Telegram bot that tops up a Steam wallet with CS2 skins. It picks a set of items on markets that sell from their own
bots, shows what you pay and what arrives on Steam, and watches the prices for the 7 days the items cannot be sold.

## The idea

Buy skins on a third-party market, wait out the 7 days of Trade Protection, sell them on the Steam Community Market.
The wallet usually gets 20-35% more than was spent. By hand this is tedious: you have to find profitable items that
actually sell, add up the exchange rates and fees, and then check for a week whether the prices fell.

The bot does that:

- Picks a set for a goal, in one of two modes: "receive $220 on Steam" or "spend 15 000 ₽".
- Shows the price in your payment currency and the revenue on Steam, for an instant sale (to buy orders) and for
  listings.
- Finds the bought items in your public Steam inventory. No password or login needed.
- Re-prices the set during the 7 days and warns when it no longer reaches the goal.
- On day 7 suggests a price and an order of sales for each item.
- Optional: deal alerts, history and statistics with CSV export, charts. Each one can be turned off.

You buy and sell yourself: the bot never touches your Steam account or the markets' accounts.

## How it counts

- **Steam's fee.** Steam keeps 5% plus 10% for the game on every item, each part rounded down and at least one cent.
  To receive $220.00 you have to sell for $253.00. Cheap items lose a large share to the minimum fees, so they are
  skipped.
- **Instant sale** walks the order book: the revenue for N units is exact. **Listing** prices one step under the
  cheapest listing, but not above the highest sale of the last day and not below the best buy order. `general.sale`
  decides which of the two has to reach the goal (listing by default).
- **Currencies.** Steam answers in the currency of the server's country; the bot converts with Steam's own rates.
  Market prices are converted with public exchange rates (Central Bank of Russia, open.er-api.com) plus the fee of the
  payment method from `config.toml`.
- **Profiles** (cautious, balanced, aggressive) set the margin over the goal, the minimum daily sales of an item, the
  share of its daily volume you may sell, and the share of the set one item may take.
- **Item kinds.** Cases, capsules, skins, knives and gloves, stickers and so on can be excluded or preferred.

## Markets

Only markets that sell from their own bots: a player who sells on a P2P market can cancel the trade within the 7 days.

| Market | Data |
| --- | --- |
| [Lis-skins](https://lis-skins.com) | the public price export, only the market's own bots |
| [AvanMarket](https://avan.market) | the site's catalog API, only instant delivery from the market's bots |

A market is one file in `steam_topup/markets/` behind one interface, so adding another does not touch the rest.

## Requirements

- Python 3.12.
- A Telegram bot token from [@BotFather](https://t.me/BotFather) and your numeric Telegram id.
- A public Steam inventory, so the bot can see the bought items.
- To sell on the Market Steam itself needs a Steam Guard Mobile Authenticator and an account without restrictions.

## Quick start

```bash
git clone https://github.com/Morkoshka/steam-topup.git
cd steam-topup
python3.12 -m venv .venv
.venv/bin/pip install -r requirements.txt   # Windows: .venv\Scripts\pip
cp .env.example .env                        # set BOT_TOKEN and OWNER_ID
cp config.example.toml config.toml          # optional: keys you leave out keep their defaults
.venv/bin/python -m steam_topup run
```

Then send `/start` to the bot: language, Steam profile, currencies, selection profile, markets. After that:
`/topup 220 USD` or `/topup spend 15000 RUB`.

The bot answers only the account in `OWNER_ID` and silently skips everyone else. Each user runs their own copy.

`run` starts the bot and a scheduler that keeps market offers, exchange rates and Steam order books fresh in a local
SQLite database. The first pass takes a few minutes. Charts need matplotlib: `pip install -r requirements-charts.txt`.

To run it around the clock on a Linux server with systemd, see [deploy/README.md](deploy/README.md).

## Bot commands

| Command | What it does |
| --- | --- |
| `/start` | setup: language, Steam profile, currencies, profile, markets |
| `/topup` | new top-up: `/topup 220 USD` or `/topup spend 15000 RUB` |
| `/active` | current top-ups: status, revenue now, shortage, chart |
| `/alerts` | deal alert rules: a message when a top-up reaches the profit you set |
| `/history`, `/stats` | closed top-ups, profit and savings, CSV export |
| `/settings` | language, currencies, profile, markets, item kinds, optional features |
| `/help` | help |

## Command line

The same code works without Telegram:

```bash
python -m steam_topup plan 220 USD --pay RUB            # pick a set to receive $220
python -m steam_topup plan --spend 15000 RUB            # or to spend 15 000 ₽
python -m steam_topup quote "AK-47 | Redline (Field-Tested)"
python -m steam_topup collect --once                    # one pass of the data collection
python -m steam_topup run --no-collect                  # the bot alone
```

`python -m steam_topup <command> --help` lists the options.

## Settings

- `.env`: secrets. `BOT_TOKEN`, `OWNER_ID`, and if needed `PROXY` for Steam requests. See [.env.example](.env.example).
- `config.toml`: currencies, optional features, profiles, markets, payment methods and their fees, request limits,
  intervals. Every key is described in [config.example.toml](config.example.toml). Changes made in `/settings` are
  stored in the database on top of the file.

## Development

```bash
.venv/bin/pip install -r requirements-dev.txt
python -m pytest
ruff check
ruff format --check
```

The tests never go online: they run on saved responses. Real requests are made only by `scripts/probe_*.py`, which
check what Steam and the markets answer from a given address.

## Limitations

- Prices move. The plan is an estimate from the order books and sales at the moment of the check, not a promise; the
  7 days of tracking are there to warn you in time.
- Steam rate-limits by address and answers in the currency of the server's country. Some addresses get HTTP 429 on
  the price history from the first request; the bot then works with what it has and tries again later.
- The markets' APIs, Steam's fees and Trade Protection can change. Fees and limits are in the config.
- AvanMarket has no public API: the bot reads the catalog the site itself uses and keeps those requests rare. Check
  the rules of the markets you use.
- A Steam wallet holds about $2000; the bot does not plan past that.

This project is not affiliated with Valve, Steam, Lis-skins or AvanMarket.

## License

[MIT](LICENSE)
