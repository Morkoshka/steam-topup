"""quote: Steam order book of one item in the wallet currency and the markets' offers."""

import argparse
import asyncio
import sqlite3
import sys
from datetime import UTC, datetime, timedelta

import httpx

from steam_topup import db, fx
from steam_topup.config import Config
from steam_topup.markets import enabled
from steam_topup.markets.avan import Avan
from steam_topup.markets.store import load_offers, replace_offers, upsert_offers
from steam_topup.models import Offer, OrderBook
from steam_topup.steam.client import SteamClient, SteamError
from steam_topup.steam.fees import seller_receives
from steam_topup.steam.market import PriceHistory, SteamMarket
from steam_topup.steam.rates import convert, ensure_rates

HELP = "show the Steam order book and market offers for one item"
LEVELS = 5


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("name", help='market_hash_name, e.g. "AK-47 | Redline (Field-Tested)"')
    parser.add_argument("--wallet", metavar="CUR", help="wallet currency (default: general.wallet_currency)")
    parser.add_argument(
        "--refresh-markets",
        action="store_true",
        help="download the full offers of every enabled market first (Lis-skins: about 230 MB, a minute or more)",
    )


def main(args: argparse.Namespace, config: Config) -> int:
    wallet = (args.wallet or config.general.wallet_currency).upper()
    conn = db.connect(config.db_path)
    try:
        return asyncio.run(_quote(args.name, wallet, args.refresh_markets, config, conn))
    except (SteamError, fx.FxError, httpx.HTTPError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    finally:
        conn.close()


def money(amount: int | None, currency: str) -> str:
    if amount is None:
        return "-"
    return f"{amount / 100:,.2f} {currency}".replace(",", " ")


def _ago(at: datetime) -> str:
    minutes = int((datetime.now(UTC) - at).total_seconds() // 60)
    if minutes < 2:
        return "just now"
    if minutes < 120:
        return f"{minutes} min ago"
    return f"{minutes // 60} h ago"


async def _quote(name: str, wallet: str, refresh: bool, config: Config, conn: sqlite3.Connection) -> int:
    steam_fees = (config.steam.steam_fee, config.steam.game_fee, config.steam.min_fee)
    async with (
        SteamClient(config.steam, proxy=config.secrets.proxy) as client,
        httpx.AsyncClient(follow_redirects=True) as http,
    ):
        market = SteamMarket(client, conn)
        book = await market.orderbook(name)
        if not book.buy and not book.sell:
            print(f"Steam has no orders or listings for {name!r}: check the exact market_hash_name", file=sys.stderr)
            return 1
        try:
            history: PriceHistory | None = await market.price_history(name)
        except SteamError as e:
            print(f"price history: {e}", file=sys.stderr)
            history = None

        rates = {book.currency: 1.0, wallet: 1.0}
        if wallet != book.currency:
            print(f"Steam answers in {book.currency}, fetching Steam's rate to {wallet}...", file=sys.stderr)
            rates = await ensure_rates(conn, market, {book.currency, wallet})

        offers = await _offers(name, refresh, config, conn, http)
        fx_ok = await _ensure_fx(conn, http, config, {o.currency for o, _ in offers} | {wallet})

    def w(amount: int) -> int:
        return convert(amount, book.currency, wallet, rates)

    _print_book(name, book, wallet, rates, w, steam_fees)
    if history is not None:
        _print_history(history, wallet, w)
    instant = seller_receives(w(book.best_buy), *steam_fees) if book.best_buy else None
    _print_offers(offers, wallet, instant, conn if fx_ok else None, config)
    return 0


async def _offers(
    name: str, refresh: bool, config: Config, conn: sqlite3.Connection, http: httpx.AsyncClient
) -> list[tuple[Offer, datetime]]:
    for adapter in enabled(config, http):
        try:
            if refresh:
                print(f"downloading {adapter.id} offers...", file=sys.stderr)
                replace_offers(conn, adapter.id, await adapter.fetch_offers())
            elif isinstance(adapter, Avan):  # one cheap request answers for one name
                found = await adapter.search(name)
                if found is not None:
                    upsert_offers(conn, [found])
        except (httpx.HTTPError, ValueError) as e:
            print(f"{adapter.id}: {e}", file=sys.stderr)
    return load_offers(conn, name)


async def _ensure_fx(conn: sqlite3.Connection, http: httpx.AsyncClient, config: Config, currencies: set[str]) -> bool:
    fresh = timedelta(minutes=config.intervals.fx)
    try:
        for c in currencies:
            fx.rate(conn, c, "USD", fresh)
        return True
    except fx.FxError:
        pass
    try:
        await fx.refresh(conn, http)
        return True
    except fx.FxError as e:
        print(f"exchange rates: {e}", file=sys.stderr)
        return False


def _print_book(name, book: OrderBook, wallet, rates, w, steam_fees) -> None:
    print(name)
    if wallet != book.currency:
        rate = rates[wallet] / rates[book.currency]
        print(f"Steam answers in {book.currency}; converted at Steam's rate 1 {book.currency} = {rate:.4f} {wallet}")
    print(f"\nBuy orders: {book.buy_count} in total. Selling into them, you get:")
    for level in book.buy[:LEVELS]:
        price = w(level.price)
        print(
            f"  {money(price, wallet):>14}  you get {money(seller_receives(price, *steam_fees), wallet):>14}"
            f"  x{level.qty}"
        )
    print(f"\nListings: {book.sell_count} in total")
    for level in book.sell[:LEVELS]:
        print(f"  {money(w(level.price), wallet):>14}  x{level.qty}")
    if book.best_sell:
        step = w(book.best_sell) - 1
        print(
            f"\nListing one step below the cheapest, at {money(step, wallet)}: you get "
            f"{money(seller_receives(step, *steam_fees), wallet)}"
        )


def _print_history(history: PriceHistory, wallet: str, w) -> None:
    now = datetime.now(UTC)
    day = history.volume_since(now - timedelta(days=1))
    week = [p for p in history.points if p.at >= now - timedelta(days=7)]
    line = f"Sold in the last 24 h: {day}"
    if week:
        prices = sorted(p.median_price for p in week)
        line += f"; median price over 7 days: {money(w(prices[len(prices) // 2]), wallet)}"
    print(line)


def _print_offers(offers, wallet, instant, conn, config: Config) -> None:
    print("\nMarkets (bot-owned offers):")
    if not offers:
        print("  none stored for this name; --refresh-markets downloads the full offers")
        return
    for offer, at in offers:
        line = f"  {offer.market:<9} {money(offer.price, offer.currency):>14}  qty {offer.qty:<6}"
        if conn is not None and instant:
            cost = fx.convert(conn, offer.price, offer.currency, wallet)
            line += f"  costs {money(cost, wallet)}, instant sale gives x{instant / cost:.2f}" if cost else ""
        if offer.unlock_at:
            line += f"  locked until {offer.unlock_at:%Y-%m-%d %H:%M}"
        print(f"{line}  ({_ago(at)})\n    {offer.url}")
    print("  x: what an instant sale on Steam brings per unit of money spent, before deposit fees")
