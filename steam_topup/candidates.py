"""Candidates for a top-up: which items to check on Steam, and the fresh check itself.

1. Filters: offers from the market's own bots, not locked on the market, within the market's price range, not
   blacklisted, not of an excluded kind (kinds.py), not known to be unsellable on Steam, and not dearer than one item
   may be in the set.
2. Estimate without requests: the latest stored order book of the name (steam_quotes, up to ESTIMATE_DAYS old), else
   the Steam price a market shows next to its offer (steam_hints, AvanMarket), taken as a listing and lowered by
   HINT_BUY_SHARE to guess the best buy order. Names with neither go last, the deepest stock first: a cold start.
3. Fresh check in the given order: the order book (from the db if it is younger than the orderbook cache), then the
   price history (cached in the db for a day). Items that bring less than they cost, sell too rarely, or whose daily
   volume allows not even one item are dropped. The check stops at `limit` names or once `enough()` says so.

Costs are in the payment currency, the deposit fee included; revenue in the wallet currency, after Steam fees.
"""

import math
import sqlite3
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import httpx

from steam_topup import fx, pricing
from steam_topup.config import Config, Kinds, Profile
from steam_topup.kinds import kind
from steam_topup.markets.store import load_hints
from steam_topup.models import Offer, OrderBook
from steam_topup.steam.client import Priority, RateLimited, SteamError
from steam_topup.steam.fees import seller_receives
from steam_topup.steam.market import SteamMarket, load_orderbook, load_price_history
from steam_topup.steam.rates import convert, ensure_rates

ESTIMATE_DAYS = 7  # stored order books older than this do not rank a name
HINT_BUY_SHARE = 0.85  # best buy order against the Steam price a market shows, a rough guess
MIN_RATIO = 1.0  # an item that brings no more than it costs is worse than a direct top-up


@dataclass(frozen=True, slots=True)
class Payment:
    """How a market is paid: pay currency per unit of the market currency, the deposit fee included."""

    market: str
    method: str | None  # payment_methods key, None: no method in the config, plain exchange rate
    rate: float
    min_deposit: int  # minor units of the pay currency
    calibrated: bool = False  # the rate comes from a real deposit, not from the exchange rate and the fee


def payments(conn: sqlite3.Connection, config: Config, pay: str, markets: Sequence[str]) -> dict[str, Payment]:
    """The cheapest way to pay each market in `pay`. A calibration ("paid 15 000 ₽, received $165.20") wins over
    the exchange rate with the configured fee."""
    result = {}
    for market in markets:
        currency = config.markets[market].currency
        options: list[Payment] = []
        for key, method in config.payment_methods.items():
            if method.market != market:
                continue
            calibrated = _calibration(conn, market, key, pay, currency)
            if calibrated is not None:
                rate = calibrated
            else:
                rate = fx.rate(conn, currency, method.currency) * (1 + method.fee) * fx.rate(conn, method.currency, pay)
            min_deposit = math.ceil(method.min_deposit * fx.rate(conn, method.currency, pay))
            options.append(Payment(market, key, rate, min_deposit, calibrated is not None))
        if not options:
            options.append(Payment(market, None, fx.rate(conn, currency, pay), 0))
        result[market] = min(options, key=lambda p: p.rate)
    return result


def _calibration(conn: sqlite3.Connection, market: str, method: str, pay: str, currency: str) -> float | None:
    row = conn.execute(
        "SELECT paid, received FROM deposit_calibrations WHERE market = ? AND payment_method = ?"
        " AND paid_currency = ? AND received_currency = ? ORDER BY created_at DESC LIMIT 1",
        (market, method, pay, currency),
    ).fetchone()
    if row is None or row["received"] <= 0:
        return None
    return row["paid"] / row["received"]


@dataclass(frozen=True, slots=True)
class Source:
    """One market's offer of a candidate."""

    offer: Offer
    unit_cost: float  # minor units of the pay currency, deposit fee included
    stock: int


@dataclass(frozen=True, slots=True)
class Estimate:
    name: str
    sources: tuple[Source, ...]  # cheapest first
    ratio: float | None  # estimated wallet revenue per unit of money, None: nothing known yet
    basis: str  # "orderbook", "hint" or "none"


@dataclass(frozen=True, slots=True)
class Candidate:
    """A checked item: what it costs on each market and what each next unit brings on Steam."""

    name: str
    sources: tuple[Source, ...]  # cheapest first
    marginal: tuple[int, ...]  # wallet revenue of the 1st, 2nd, ... unit sold into the buy orders, after fees
    listing_unit: int  # wallet revenue of one unit listed, after fees: see pricing.listing_unit
    daily_sales: int
    max_qty: int  # the profile's share of the daily sales
    volatility: float | None  # typical price move in a week, 0.05 is 5%
    book: OrderBook

    @property
    def stock(self) -> int:
        return sum(s.stock for s in self.sources)


@dataclass
class Context:
    """Rates and settings shared by the estimate and the check."""

    config: Config
    profile: Profile
    wallet: str
    pay: str
    steam_rates: dict[str, float]  # 1 USD = rate X, Steam's own
    pay_to_wallet: float  # exchange rate, for estimates only
    payments: dict[str, Payment]
    max_unit_cost: float = math.inf  # minor units of the pay currency
    fees: pricing.Fees = field(init=False)

    def __post_init__(self) -> None:
        steam = self.config.steam
        self.fees = (steam.steam_fee, steam.game_fee, steam.min_fee)

    def to_wallet(self, currency: str) -> Callable[[int], int]:
        def convert_price(price: int) -> int:
            return convert(price, currency, self.wallet, self.steam_rates)

        return convert_price


def _usable(offer: Offer, config: Config, now: datetime) -> bool:
    market = config.markets.get(offer.market)
    if market is None or not offer.bot_owned or offer.qty <= 0:
        return False
    if offer.unlock_at is not None and offer.unlock_at > now:
        return False
    if market.min_price and offer.price < market.min_price:
        return False
    if market.max_price and offer.price > market.max_price:
        return False
    if offer.market_hash_name in market.blacklist:
        return False
    return not config.kinds.excluded or kind(offer.market_hash_name) not in config.kinds.excluded


def sources(
    conn: sqlite3.Connection, ctx: Context, offers: Sequence[Offer], now: datetime | None = None
) -> dict[str, tuple[Source, ...]]:
    """Usable offers grouped by name, each with its cost in the pay currency, cheapest first."""
    now = now or datetime.now(UTC)
    unsellable = {r[0] for r in conn.execute("SELECT market_hash_name FROM items WHERE marketable = 0")}
    grouped: dict[str, list[Source]] = {}
    for offer in offers:
        if offer.market not in ctx.payments or offer.market_hash_name in unsellable:
            continue
        if not _usable(offer, ctx.config, now):
            continue
        cost = offer.price * ctx.payments[offer.market].rate
        if cost > ctx.max_unit_cost:
            continue
        grouped.setdefault(offer.market_hash_name, []).append(Source(offer, cost, offer.qty))
    return {name: tuple(sorted(found, key=lambda s: s.unit_cost)) for name, found in grouped.items()}


def _stored_books(conn: sqlite3.Connection, since: datetime) -> dict[str, tuple[str, int]]:
    """Best buy order of each name from its latest stored order book younger than `since`: (currency, price)."""
    rows = conn.execute(
        "SELECT q.market_hash_name, q.currency, q.best_buy FROM steam_quotes q JOIN ("
        " SELECT market_hash_name, MAX(fetched_at) AS at FROM steam_quotes WHERE fetched_at >= ?"
        " GROUP BY market_hash_name) latest"
        " ON q.market_hash_name = latest.market_hash_name AND q.fetched_at = latest.at",
        (since.astimezone(UTC).isoformat(timespec="seconds"),),
    )
    return {r["market_hash_name"]: (r["currency"], r["best_buy"]) for r in rows if r["best_buy"]}


def estimate(
    conn: sqlite3.Connection, ctx: Context, grouped: dict[str, tuple[Source, ...]], now: datetime | None = None
) -> list[Estimate]:
    """Every name ranked for the fresh check: estimated ratio first, then the unknown names by the value of stock."""
    now = now or datetime.now(UTC)
    books = _stored_books(conn, now - timedelta(days=ESTIMATE_DAYS))
    hints = load_hints(conn, now - timedelta(days=ESTIMATE_DAYS))
    known, unknown = [], []
    for name, found in grouped.items():
        buy, basis = None, "none"
        if name in books and books[name][0] in ctx.steam_rates:
            buy, basis = ctx.to_wallet(books[name][0])(books[name][1]), "orderbook"
        elif name in hints:
            price, currency = hints[name]
            try:
                buy = round(fx.rate(conn, currency, ctx.wallet) * price * HINT_BUY_SHARE)
                basis = "hint"
            except fx.FxError:
                buy = None
        if buy is None:
            unknown.append(Estimate(name, found, None, "none"))
            continue
        cost = found[0].unit_cost * ctx.pay_to_wallet
        ratio = seller_receives(buy, *ctx.fees) / cost if cost > 0 else 0.0
        known.append(Estimate(name, found, ratio, basis))
    known.sort(key=lambda e: e.ratio or 0.0, reverse=True)
    unknown.sort(key=lambda e: sum(s.unit_cost * s.stock for s in e.sources), reverse=True)
    return known + unknown


def preferred(name: str, kinds: Kinds) -> bool:
    return kind(name) in kinds.preferred


def arrange(ranked: Sequence[Estimate], kinds: Kinds) -> list[Estimate]:
    """The order of the fresh check with preferred kinds: only them when the share is 100%, else one preferred name,
    one other, and so on, each line in its own order: a long list of other names must not crowd them out."""
    if not kinds.preferred:
        return list(ranked)
    pref = [e for e in ranked if preferred(e.name, kinds)]
    if kinds.preferred_share >= 1:
        return pref
    rest = [e for e in ranked if not preferred(e.name, kinds)]
    mixed = [e for pair in zip(pref, rest, strict=False) for e in pair]
    n = min(len(pref), len(rest))
    return mixed + pref[n:] + rest[n:]


@dataclass
class CheckStats:
    checked: int = 0  # names looked at on Steam
    requests: int = 0  # order books and histories fetched from Steam, not from the db
    dropped: dict[str, int] = field(default_factory=dict)
    stopped: str | None = None  # why the check stopped before `limit`

    def drop(self, reason: str) -> None:
        self.dropped[reason] = self.dropped.get(reason, 0) + 1


async def check(
    conn: sqlite3.Connection,
    ctx: Context,
    ranked: Sequence[Estimate],
    market: SteamMarket,
    *,
    limit: int,
    enough: Callable[[list[Candidate]], bool] = lambda found: False,
    depth: Callable | None = None,
    progress: Callable[[str], None] = lambda message: None,
    priority: Priority = Priority.USER,
) -> tuple[list[Candidate], CheckStats]:
    """Fresh data from Steam for the ranked names, in order. `depth(name, max_price)` asks AvanMarket how many items
    cost at most the offer's price, when its catalog did not tell."""
    stats = CheckStats()
    found: list[Candidate] = []
    now = datetime.now(UTC)
    book_ttl = timedelta(seconds=ctx.config.steam.cache_ttl.get("orderbook", 0))
    history_ttl = timedelta(seconds=ctx.config.steam.cache_ttl.get("price_history", 0))
    for est in ranked[:limit]:
        if enough(found):
            stats.stopped = "enough candidates"
            break
        stats.checked += 1
        if stats.checked % 10 == 0:
            progress(f"checked {stats.checked} items on Steam, {len(found)} fit")
        name = est.name
        try:
            history = load_price_history(conn, name, now - history_ttl) if history_ttl else None
            if history is not None and pricing.daily_sales(history) < ctx.profile.min_daily_sales:
                stats.drop("sells too rarely")
                continue
            book = load_orderbook(conn, name, now - book_ttl) if book_ttl else None
            if book is None:
                book = await market.orderbook(name, priority)
                stats.requests += 1
            if not book.buy:
                stats.drop("no buy orders")
                continue
            if book.currency not in ctx.steam_rates:
                progress(f"Steam answers in {book.currency}, fetching Steam's rate to {ctx.wallet}...")
                ctx.steam_rates.update(await ensure_rates(conn, market, {book.currency, ctx.wallet}, priority))
            to_wallet = ctx.to_wallet(book.currency)
            first = pricing.instant_units(book, 1, ctx.fees, to_wallet)
            best_cost = est.sources[0].unit_cost * ctx.pay_to_wallet
            if not first or first[0] <= best_cost * MIN_RATIO:
                stats.drop("brings less than it costs")
                continue
            if history is None:
                history = await market.price_history(name, priority)
                stats.requests += 1
        except RateLimited:
            stats.stopped = "Steam rate limit"
            break
        except SteamError:
            stats.drop("Steam error")
            continue
        sales = pricing.daily_sales(history)
        if sales < ctx.profile.min_daily_sales:
            stats.drop("sells too rarely")
            continue
        max_qty = math.floor(sales * ctx.profile.max_volume_share)
        if max_qty < 1:
            stats.drop("sells too rarely")
            continue
        found_sources = est.sources
        if depth is not None:
            found_sources = await _with_depth(found_sources, depth)
        stock = sum(s.stock for s in found_sources)
        marginal = pricing.instant_units(book, min(max_qty, stock), ctx.fees, to_wallet)
        high = pricing.recent_high(history)
        cap = ctx.to_wallet(history.currency)(high) if high and history.currency in ctx.steam_rates else None
        found.append(
            Candidate(
                name=name,
                sources=found_sources,
                marginal=tuple(marginal),
                listing_unit=pricing.listing_unit(book, ctx.fees, to_wallet, cap),
                daily_sales=sales,
                max_qty=max_qty,
                volatility=pricing.volatility(history),
                book=book,
            )
        )
    else:
        if len(ranked) > limit:
            stats.stopped = f"checked the limit of {limit} items"
    return found, stats


async def _with_depth(found: tuple[Source, ...], depth: Callable) -> tuple[Source, ...]:
    result = []
    for source in found:
        if source.offer.market == "avan" and source.stock <= 1:
            try:
                count = await depth(source.offer.market_hash_name, source.offer.price)
            except (httpx.HTTPError, ValueError):  # one count is not worth failing the plan: the catalog's 1 stays
                count = source.stock
            source = Source(source.offer, source.unit_cost, max(source.stock, count))
        result.append(source)
    return tuple(result)
