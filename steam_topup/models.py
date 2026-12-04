"""Shared types. This is a contract between stages: change it deliberately.

Money is always an int in minor units (cents, kopecks) together with a currency code ("USD", "RUB", "EUR").
Items from different markets are matched by Steam's market_hash_name.
"""

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum


class Mode(StrEnum):
    RECEIVE = "receive"  # "I want $220 on my Steam wallet"
    SPEND = "spend"  # "I am ready to spend 15 000 ₽"


class Sale(StrEnum):
    """How the items are sold on Steam: the sale whose revenue has to reach the target."""

    LISTING = "listing"  # listed one step below the cheapest listing, sold as buyers come
    INSTANT = "instant"  # sold into the buy orders at once


class TopupStatus(StrEnum):
    PLANNED = "planned"
    BOUGHT = "bought"
    PROTECTED = "protected"  # items found in the inventory, waiting for Trade Protection to end
    SELLABLE = "sellable"
    CLOSED = "closed"


@dataclass(frozen=True, slots=True)
class Offer:
    """The best offer for one item on one market, as the adapter sees it."""

    market: str  # market id, e.g. "lisskins"
    market_hash_name: str
    price: int  # minor units of `currency`
    currency: str
    qty: int
    url: str
    unlock_at: datetime | None = None  # the market's own trade lock; None: can be sent right away
    bot_owned: bool = True  # sold from the market's own bots, not by another player


@dataclass(frozen=True, slots=True)
class Level:
    """One price level of a Steam order book."""

    price: int  # what the buyer pays, minor units
    qty: int


@dataclass(frozen=True, slots=True)
class OrderBook:
    market_hash_name: str
    currency: str  # Steam answers in the currency of the server's country
    buy: tuple[Level, ...]  # buy orders, best (highest) first
    sell: tuple[Level, ...]  # listings, best (lowest) first
    buy_count: int  # total buy orders
    sell_count: int  # total listings
    fetched_at: datetime

    @property
    def best_buy(self) -> int | None:
        return self.buy[0].price if self.buy else None

    @property
    def best_sell(self) -> int | None:
        return self.sell[0].price if self.sell else None


@dataclass(frozen=True, slots=True)
class PricePoint:
    """One point of Steam price history: daily for old data, hourly for the last weeks."""

    at: datetime
    median_price: int  # minor units
    volume: int  # items sold in this period


@dataclass(frozen=True, slots=True)
class PlanItem:
    market: str
    market_hash_name: str
    qty: int
    unit_price: int  # market price, minor units of the market currency
    currency: str
    url: str
    instant_revenue: int  # wallet currency, after Steam fees, selling all `qty` into buy orders
    listing_revenue: int  # wallet currency, after Steam fees, listing one step below the cheapest listing


@dataclass(frozen=True, slots=True)
class Plan:
    mode: Mode
    target: int  # minor units of `target_currency`: wallet amount for RECEIVE, payment amount for SPEND
    target_currency: str
    wallet_currency: str
    pay_currency: str
    profile: str
    items: tuple[PlanItem, ...]
    cost: int  # what to pay, minor units of `pay_currency`, payment fees included
    instant_revenue: int  # minor units of `wallet_currency`
    listing_revenue: int  # minor units of `wallet_currency`
    sellable_at: datetime
    created_at: datetime = field(compare=False)

    @property
    def markets(self) -> tuple[str, ...]:
        return tuple(sorted({item.market for item in self.items}))
