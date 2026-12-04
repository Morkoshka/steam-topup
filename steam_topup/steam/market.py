"""Steam Community Market: order book, price history and priceoverview. The only module that parses Steam's answers.

Addresses of the reworked market (checked 04.12.2026, see scripts/probe_steam.py):
  /market/orderbook?q=Load&qp=[730,"<name>"]               order book, no login needed
  /market/actions?q=QueryPriceHistory&qp=[730,"<name>"]    price history, no login needed
  /market/priceoverview/?appid=730&currency=N&market_hash_name=<name>   strict limit, used for Steam's rates
Without a login the order book and the history come in the currency of the server's country.

Money: Steam counts every currency in hundredths, and so do we, JPY and KRW included.
"""

import json
import re
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from steam_topup.models import Level, OrderBook, PricePoint
from steam_topup.steam.client import Priority, SteamClient, SteamError

APP_ID = 730

# Steam's ECurrencyCode
CURRENCIES: dict[int, str] = {
    1: "USD",
    2: "GBP",
    3: "EUR",
    4: "CHF",
    5: "RUB",
    6: "PLN",
    7: "BRL",
    8: "JPY",
    9: "NOK",
    10: "IDR",
    11: "MYR",
    12: "PHP",
    13: "SGD",
    14: "THB",
    15: "VND",
    16: "KRW",
    17: "TRY",
    18: "UAH",
    19: "MXN",
    20: "CAD",
    21: "AUD",
    22: "NZD",
    23: "CNY",
    24: "INR",
    25: "CLP",
    26: "PEN",
    27: "COP",
    28: "ZAR",
    29: "HKD",
    30: "TWD",
    31: "SAR",
    32: "AED",
    34: "ARS",
    35: "ILS",
    36: "BYN",
    37: "KZT",
    38: "KWD",
    39: "QAR",
    40: "CRC",
    41: "UYU",
}
CURRENCY_CODES = {code: number for number, code in CURRENCIES.items()}


def currency_name(number: int) -> str:
    if number not in CURRENCIES:
        raise SteamError(f"unknown Steam currency {number}")
    return CURRENCIES[number]


def _qp(name: str) -> str:
    return json.dumps([APP_ID, name], ensure_ascii=False)


def _levels(compact: list[int]) -> tuple[Level, ...]:
    # [price, qty, price, qty, ...], qty is the number of items at this price level
    return tuple(Level(price, qty) for price, qty in zip(compact[::2], compact[1::2], strict=True))


def parse_orderbook(payload: Any, name: str, fetched_at: datetime) -> OrderBook:
    try:
        outer = payload["data"]
        if not outer.get("success", True):
            raise SteamError(f"orderbook of {name!r}: success=false, check the exact market_hash_name")
        d = outer["data"]
        return OrderBook(
            market_hash_name=name,
            currency=currency_name(d["eCurrency"]),
            buy=_levels(d.get("rgCompactBuyOrders") or []),
            sell=_levels(d.get("rgCompactSellOrders") or []),
            buy_count=int(d.get("cBuyOrders") or 0),
            sell_count=int(d.get("cSellOrders") or 0),
            fetched_at=fetched_at,
        )
    except (KeyError, TypeError, ValueError) as e:
        raise SteamError(f"orderbook of {name!r}: unexpected answer ({e!r})") from None


@dataclass(frozen=True, slots=True)
class PriceHistory:
    market_hash_name: str
    currency: str
    points: tuple[PricePoint, ...]  # oldest first: daily, the last weeks hourly
    fetched_at: datetime

    def volume_since(self, since: datetime) -> int:
        return sum(p.volume for p in self.points if p.at >= since)


def parse_price_history(payload: Any, name: str, fetched_at: datetime) -> PriceHistory:
    try:
        d = payload["data"]
        points = tuple(
            PricePoint(
                at=datetime.fromtimestamp(p["time"], UTC),
                median_price=round(p["price_median"] * 100),
                volume=int(p["purchases"]),
            )
            for p in d["prices"]
        )
        return PriceHistory(name, currency_name(d["ecurrency"]), tuple(sorted(points, key=lambda p: p.at)), fetched_at)
    except (KeyError, TypeError, ValueError) as e:
        raise SteamError(f"price history of {name!r}: unexpected answer ({e!r})") from None


_MONEY = re.compile(r"\d[\d\s.,'  ]*")


def parse_money(text: str | None) -> int | None:
    """'$25.93', '23,99€', '2143,80 руб.', '1 234,56₸', '¥ 1,234' -> hundredths. None when there is no number."""
    if not text:
        return None
    m = _MONEY.search(text)
    if not m:
        return None
    number = re.sub(r"[\s'  ]", "", m.group(0)).rstrip(".,")
    # The decimal separator is the last . or , followed by one or two digits; the rest separate thousands
    dm = re.search(r"[.,](\d{1,2})$", number)
    if dm:
        whole, frac = number[: dm.start()], dm.group(1).ljust(2, "0")
    else:
        whole, frac = number, "00"
    whole = re.sub(r"[.,]", "", whole) or "0"
    return int(whole) * 100 + int(frac)


@dataclass(frozen=True, slots=True)
class Overview:
    currency: str
    lowest_price: int | None  # cheapest listing, what the buyer pays
    median_price: int | None  # median of the last 24 hours
    volume: int  # sold in the last 24 hours


def parse_priceoverview(payload: Any, currency: str) -> Overview:
    if not isinstance(payload, dict) or not payload.get("success"):
        raise SteamError("priceoverview: success=false")
    volume = re.sub(r"\D", "", str(payload.get("volume") or "")) or "0"
    return Overview(
        currency, parse_money(payload.get("lowest_price")), parse_money(payload.get("median_price")), int(volume)
    )


class SteamMarket:
    """Requests to the market through the shared client. With `conn` it saves snapshots and caches history in the db."""

    def __init__(self, client: SteamClient, conn: sqlite3.Connection | None = None) -> None:
        self.client = client
        self.conn = conn

    async def orderbook(self, name: str, priority: Priority = Priority.USER) -> OrderBook:
        payload = await self.client.get_json(
            "orderbook", "/market/orderbook", {"q": "Load", "qp": _qp(name)}, priority=priority
        )
        book = parse_orderbook(payload, name, datetime.now(UTC))
        if self.conn is not None:
            save_orderbook(self.conn, book)
        return book

    async def price_history(self, name: str, priority: Priority = Priority.USER) -> PriceHistory:
        ttl = timedelta(seconds=self.client.config.cache_ttl.get("price_history", 0))
        if self.conn is not None and ttl:
            cached = load_price_history(self.conn, name, datetime.now(UTC) - ttl)
            if cached is not None:
                return cached
        payload = await self.client.get_json(
            "price_history", "/market/actions", {"q": "QueryPriceHistory", "qp": _qp(name)}, priority=priority
        )
        history = parse_price_history(payload, name, datetime.now(UTC))
        if self.conn is not None:
            save_price_history(self.conn, history)
        return history

    async def priceoverview(self, name: str, currency: str, priority: Priority = Priority.USER) -> Overview:
        if currency not in CURRENCY_CODES:
            raise SteamError(f"Steam has no currency {currency}")
        params = {"appid": APP_ID, "currency": CURRENCY_CODES[currency], "market_hash_name": name}
        payload = await self.client.get_json("priceoverview", "/market/priceoverview/", params, priority=priority)
        return parse_priceoverview(payload, currency)


def _iso(at: datetime) -> str:
    return at.astimezone(UTC).isoformat(timespec="seconds")


def save_orderbook(conn: sqlite3.Connection, book: OrderBook) -> None:
    with conn:
        conn.execute(
            "INSERT INTO steam_quotes (market_hash_name, currency, best_buy, best_sell, buy_count, sell_count,"
            " buy_levels, sell_levels, fetched_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                book.market_hash_name,
                book.currency,
                book.best_buy,
                book.best_sell,
                book.buy_count,
                book.sell_count,
                json.dumps([[lv.price, lv.qty] for lv in book.buy]),
                json.dumps([[lv.price, lv.qty] for lv in book.sell]),
                _iso(book.fetched_at),
            ),
        )


def load_orderbook(conn: sqlite3.Connection, name: str, since: datetime) -> OrderBook | None:
    """The latest saved order book of `name` taken after `since`."""
    row = conn.execute(
        "SELECT * FROM steam_quotes WHERE market_hash_name = ? AND fetched_at >= ? ORDER BY fetched_at DESC LIMIT 1",
        (name, _iso(since)),
    ).fetchone()
    if row is None:
        return None
    return OrderBook(
        market_hash_name=name,
        currency=row["currency"],
        buy=tuple(Level(p, q) for p, q in json.loads(row["buy_levels"])),
        sell=tuple(Level(p, q) for p, q in json.loads(row["sell_levels"])),
        buy_count=row["buy_count"],
        sell_count=row["sell_count"],
        fetched_at=datetime.fromisoformat(row["fetched_at"]),
    )


def save_price_history(conn: sqlite3.Connection, history: PriceHistory) -> None:
    with conn:
        conn.execute(
            "DELETE FROM steam_history WHERE market_hash_name = ? AND currency = ?",
            (history.market_hash_name, history.currency),
        )
        conn.executemany(
            "INSERT INTO steam_history (market_hash_name, currency, at, median_price, volume) VALUES (?, ?, ?, ?, ?)",
            [
                (history.market_hash_name, history.currency, _iso(p.at), p.median_price, p.volume)
                for p in history.points
            ],
        )
        conn.execute(
            "INSERT OR REPLACE INTO steam_history_fetches (market_hash_name, currency, fetched_at) VALUES (?, ?, ?)",
            (history.market_hash_name, history.currency, _iso(history.fetched_at)),
        )


def load_price_history(conn: sqlite3.Connection, name: str, since: datetime) -> PriceHistory | None:
    """Saved history of `name` if it was fetched after `since` (in whatever currency the server got)."""
    fetch = conn.execute(
        "SELECT currency, fetched_at FROM steam_history_fetches WHERE market_hash_name = ? AND fetched_at >= ?"
        " ORDER BY fetched_at DESC LIMIT 1",
        (name, _iso(since)),
    ).fetchone()
    if fetch is None:
        return None
    rows = conn.execute(
        "SELECT at, median_price, volume FROM steam_history WHERE market_hash_name = ? AND currency = ? ORDER BY at",
        (name, fetch["currency"]),
    ).fetchall()
    points = tuple(PricePoint(datetime.fromisoformat(r["at"]), r["median_price"], r["volume"]) for r in rows)
    return PriceHistory(name, fetch["currency"], points, datetime.fromisoformat(fetch["fetched_at"]))
