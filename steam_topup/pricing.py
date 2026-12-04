"""What selling an item on Steam brings, how liquid it is and how much its price moves. Pure functions.

Order books and history come in the currency of the server's country. `to_wallet` converts one buyer price into the
wallet currency (by Steam's rates), and the fee is taken from the converted price, per item, as Steam does.
"""

import math
import statistics
from collections.abc import Callable
from datetime import timedelta

from steam_topup.models import OrderBook
from steam_topup.steam.fees import GAME_FEE, MIN_FEE, STEAM_FEE, seller_receives
from steam_topup.steam.market import PriceHistory

Fees = tuple[float, float, int]  # steam_fee, game_fee, min_fee
DEFAULT_FEES: Fees = (STEAM_FEE, GAME_FEE, MIN_FEE)
VOLATILITY_DAYS = 30


def _same(price: int) -> int:
    return price


def instant_units(
    book: OrderBook, qty: int, fees: Fees = DEFAULT_FEES, to_wallet: Callable[[int], int] = _same
) -> list[int]:
    """What each of `qty` items brings when they are sold one after another into the buy orders, after fees.

    The best order goes first, so the list never grows. It is shorter than `qty` when the visible orders run out:
    Steam shows only the top levels of the book, deeper orders are not counted.
    """
    units: list[int] = []
    for level in book.buy:
        if len(units) >= qty:
            break
        receive = seller_receives(to_wallet(level.price), *fees)
        if receive <= 0:
            break
        units.extend([receive] * min(level.qty, qty - len(units)))
    return units


def instant_revenue(
    book: OrderBook, qty: int, fees: Fees = DEFAULT_FEES, to_wallet: Callable[[int], int] = _same
) -> int:
    """Selling `qty` items into the buy orders right away: the total after fees, in the wallet currency."""
    return sum(instant_units(book, qty, fees, to_wallet))


def listing_price(book: OrderBook, to_wallet: Callable[[int], int] = _same) -> int | None:
    """One step below the cheapest listing, what the buyer pays in the wallet currency. None without listings."""
    if not book.sell:
        return None
    return max(1, to_wallet(book.sell[0].price) - 1)


def listing_unit(
    book: OrderBook,
    fees: Fees = DEFAULT_FEES,
    to_wallet: Callable[[int], int] = _same,
    cap: int | None = None,
) -> int:
    """What one item brings, after fees, listed one step below the cheapest listing.

    `cap` (wallet currency, what the buyer pays) keeps the price at most at what buyers paid lately: a cheapest listing
    far above the recent sales does not get bought. Never less than the best buy order pays, and that without listings.
    """
    units = instant_units(book, 1, fees, to_wallet)
    instant = units[0] if units else 0
    price = listing_price(book, to_wallet)
    if price is None:
        return instant
    if cap is not None:
        price = min(price, cap)
    return max(seller_receives(price, *fees), instant)


def listing_revenue(
    book: OrderBook, qty: int, fees: Fees = DEFAULT_FEES, to_wallet: Callable[[int], int] = _same
) -> int:
    return qty * listing_unit(book, fees, to_wallet)


def daily_sales(history: PriceHistory) -> int:
    """Items sold in the last 24 hours of the history (counted back from its last point, Steam lags a little)."""
    if not history.points:
        return 0
    last = history.points[-1].at
    return sum(p.volume for p in history.points if p.at > last - timedelta(days=1))


def recent_high(history: PriceHistory, days: float = 1) -> int | None:
    """The highest median price of the last `days` of the history (counted back from its last point): about the most
    buyers paid lately. None without points."""
    if not history.points:
        return None
    since = history.points[-1].at - timedelta(days=days)
    prices = [p.median_price for p in history.points if p.at > since and p.median_price > 0]
    return max(prices, default=None)


def listing_days(qty: int, sales_per_day: int) -> float | None:
    """Days until `qty` items listed as the cheapest are all bought, at the current pace of sales."""
    if sales_per_day <= 0:
        return None
    return qty / sales_per_day


def buy_depth(book: OrderBook, within: float = 0.05) -> int:
    """Buy orders priced at most `within` below the best one."""
    if not book.buy:
        return 0
    floor = book.buy[0].price * (1 - within)
    return sum(level.qty for level in book.buy if level.price >= floor)


def daily_prices(history: PriceHistory, days: int = VOLATILITY_DAYS) -> list[int]:
    """Median price of each day over the last `days` days of the history, oldest first."""
    if not history.points:
        return []
    since = history.points[-1].at - timedelta(days=days)
    by_day: dict[str, list[int]] = {}
    for p in history.points:
        if p.at > since and p.median_price > 0:
            by_day.setdefault(p.at.date().isoformat(), []).append(p.median_price)
    return [round(statistics.median(prices)) for _, prices in sorted(by_day.items())]


def volatility(history: PriceHistory, days: int = VOLATILITY_DAYS) -> float | None:
    """How much the price moves in a week: the spread of daily price changes over `days` days, scaled to 7 days.

    0.05 means a typical week moves the price by about 5%. None when there are fewer than 4 days of data.
    """
    prices = daily_prices(history, days)
    if len(prices) < 4:
        return None
    changes = [math.log(b / a) for a, b in zip(prices, prices[1:], strict=False)]
    return statistics.pstdev(changes) * math.sqrt(7)
