"""Tracking of bought top-ups: statuses, re-pricing, shortage warnings, the day the items can be sold.

    planned --Bought--> bought --items seen, not marketable--> protected --sellable_at--> sellable --/active--> closed

- **End of protection** is counted from "Bought" (`topups.sellable_at`). The public inventory does not show items under
  Trade Protection at all (see steam/inventory.py), so it cannot tell the date; it can only confirm the items once they
  appear. A bought item seen there and marketable means its protection is over: when every item is seen, the top-up is
  sellable at once, even before `sellable_at`.
- **Inventory snapshot** is taken at the first pass after "Bought". The bought items are hidden from the public
  inventory for the whole protection, so they are not in it; new items with the planned names found later are them.
  The inventory is optional: a private profile, no SteamID or a 429 only leave the items unconfirmed.
- **Re-pricing** every pass: instant and listing revenue now, in the wallet currency, saved to `topup_snapshots`.
- **Shortage**: the revenue of the configured sale below the goal. The goal is the wallet target for "receive", the
  planned revenue for "spend". A warning is repeated only when the shortfall grew by `WORSE` of the goal since the last
  one; when it is covered again, one message says so.

`Tracker.run()` returns events; the bot turns them into messages (bot/handlers/active.py).
"""

import json
import logging
import sqlite3
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime

from steam_topup import pricing, settings, topups
from steam_topup.config import Config
from steam_topup.models import Mode, Sale, TopupStatus
from steam_topup.steam import inventory
from steam_topup.steam.client import Priority, SteamError
from steam_topup.steam.market import SteamMarket
from steam_topup.steam.rates import convert, ensure_rates

log = logging.getLogger(__name__)

WORSE = 0.02  # a shortage warning repeats when the shortfall grew by this share of the goal


def _now() -> datetime:
    return datetime.now(UTC)


def _iso(at: datetime) -> str:
    return at.astimezone(UTC).isoformat(timespec="seconds")


@dataclass(frozen=True, slots=True)
class ItemValue:
    """One plan line now, wallet currency. Unit prices are what the buyer pays, totals what the seller gets."""

    name: str
    qty: int
    instant: int  # all `qty` sold into the buy orders, after fees
    listing: int  # all `qty` listed, after fees
    buy_price: int | None  # the best buy order
    list_price: int | None  # one step below the cheapest listing, capped by recent sales
    daily_sales: int
    days: float | None  # until `qty` listed items are sold at the current pace


@dataclass(frozen=True, slots=True)
class Valuation:
    topup_id: int
    at: datetime
    currency: str  # wallet currency
    goal: int
    instant: int
    listing: int
    items: tuple[ItemValue, ...]

    def revenue(self, sale: Sale) -> int:
        return self.listing if sale is Sale.LISTING else self.instant

    def shortfall(self, sale: Sale) -> int:
        return max(0, self.goal - self.revenue(sale))


@dataclass(frozen=True, slots=True)
class Event:
    kind: str  # "short", "covered", "sellable"
    topup: topups.Topup
    valuation: Valuation | None  # None when Steam could not be asked this time
    sale: Sale


def goal(topup: topups.Topup, sale: Sale, rates: dict[str, float]) -> int:
    """What the top-up has to bring, wallet currency."""
    if topup.mode is Mode.RECEIVE:
        return convert(topup.target, topup.target_currency, topup.wallet_currency, rates)
    return topup.listing_revenue if sale is Sale.LISTING else topup.instant_revenue


def warning_kind(previous: int, shortfall: int, goal_: int) -> str | None:
    """`previous`: the shortfall of the last warning, 0 when none is standing."""
    if shortfall > 0 and (previous == 0 or shortfall - previous >= goal_ * WORSE):
        return "short"
    if shortfall == 0 and previous > 0:
        return "covered"
    return None


def last_shortfall(topup: topups.Topup) -> int:
    if not topup.last_warning:
        return 0
    try:
        return int(json.loads(topup.last_warning).get("short", 0))
    except (ValueError, AttributeError):
        return 0


def save_valuation(conn: sqlite3.Connection, v: Valuation) -> None:
    details = [asdict(i) for i in v.items]
    with conn:
        conn.execute(
            "INSERT INTO topup_snapshots (topup_id, taken_at, currency, instant_revenue, listing_revenue, details)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (v.topup_id, _iso(v.at), v.currency, v.instant, v.listing, json.dumps(details, ensure_ascii=False)),
        )


def last_valuation(conn: sqlite3.Connection, topup: topups.Topup, goal_: int) -> Valuation | None:
    row = conn.execute(
        "SELECT * FROM topup_snapshots WHERE topup_id = ? ORDER BY taken_at DESC, id DESC LIMIT 1", (topup.id,)
    ).fetchone()
    if row is None:
        return None
    return Valuation(
        topup_id=topup.id,
        at=datetime.fromisoformat(row["taken_at"]),
        currency=row["currency"],
        goal=goal_,
        instant=row["instant_revenue"],
        listing=row["listing_revenue"],
        items=tuple(ItemValue(**d) for d in json.loads(row["details"])),
    )


def last_pass(conn: sqlite3.Connection) -> datetime | None:
    row = conn.execute("SELECT MAX(taken_at) AS at FROM topup_snapshots").fetchone()
    return datetime.fromisoformat(row["at"]) if row and row["at"] else None


class Tracker:
    def __init__(
        self,
        conn: sqlite3.Connection,
        steam: SteamMarket,
        cfg: Callable[[], Config],
        now: Callable[[], datetime] = _now,
    ) -> None:
        self.conn = conn
        self.steam = steam
        self.cfg = cfg
        self.now = now

    async def rates(self, currencies: set[str]) -> dict[str, float]:
        return await ensure_rates(self.conn, self.steam, currencies, Priority.TRACKING)

    async def valuate(self, topup: topups.Topup, sale: Sale) -> Valuation:
        cfg = self.cfg()
        fees = (cfg.steam.steam_fee, cfg.steam.game_fee, cfg.steam.min_fee)
        wallet = topup.wallet_currency
        values = []
        rates = await self.rates({wallet, topup.target_currency})
        for item in topups.items(self.conn, topup.id):
            name = item.market_hash_name
            book = await self.steam.orderbook(name, Priority.TRACKING)
            history = await self.steam.price_history(name, Priority.TRACKING)
            rates = await self.rates({wallet, topup.target_currency, book.currency, history.currency})

            def to_wallet(price: int, src: str = book.currency, rates: dict[str, float] = rates) -> int:
                return convert(price, src, wallet, rates)

            high = pricing.recent_high(history)
            cap = convert(high, history.currency, wallet, rates) if high else None
            unit = pricing.listing_unit(book, fees, to_wallet, cap)
            list_price = pricing.listing_price(book, to_wallet)
            if list_price is not None and cap is not None:
                list_price = min(list_price, cap)
            sales = pricing.daily_sales(history)
            values.append(
                ItemValue(
                    name=name,
                    qty=item.qty,
                    instant=pricing.instant_revenue(book, item.qty, fees, to_wallet),
                    listing=item.qty * unit,
                    buy_price=to_wallet(book.best_buy) if book.best_buy else None,
                    list_price=list_price,
                    daily_sales=sales,
                    days=pricing.listing_days(item.qty, sales),
                )
            )
        return Valuation(
            topup_id=topup.id,
            at=self.now(),
            currency=wallet,
            goal=goal(topup, sale, rates),
            instant=sum(v.instant for v in values),
            listing=sum(v.listing for v in values),
            items=tuple(values),
        )

    async def check_inventory(self, active: list[topups.Topup]) -> None:
        """Snapshot for new top-ups, bought items found for the others. Any failure is only logged."""
        steamid = settings.get(self.conn, settings.STEAM_ID)
        if not steamid or not active:
            return
        try:
            seen = await inventory.fetch(self.steam.client, steamid)
        except SteamError as e:
            log.warning("inventory of %s: %s", steamid, e)
            return
        now = self.now()
        taken = {
            asset
            for t in topups.active(self.conn)
            for item in topups.items(self.conn, t.id)
            for asset in item.asset_ids
        }
        for topup in active:
            before = inventory.snapshot_assets(self.conn, topup.id)
            if before is None:
                inventory.save_snapshot(self.conn, steamid, topup.id, seen, now)
                continue
            lines = topups.items(self.conn, topup.id)
            missing = {i.market_hash_name: i.qty - len(i.asset_ids) for i in lines if len(i.asset_ids) < i.qty}
            if not missing:
                continue
            found = inventory.find_new(before, seen, missing, taken)
            for line in lines:
                new = found.get(line.market_hash_name)
                if not new:
                    continue
                found[line.market_hash_name] = []  # one plan line per name takes them
                marketable = all(i.marketable for i in new)
                ids = [*line.asset_ids, *(i.asset_id for i in new)]
                topups.set_found(self.conn, line.id, ids, now, now if marketable else None)
                taken |= {i.asset_id for i in new}
            self._status_from_inventory(topup)

    def _status_from_inventory(self, topup: topups.Topup) -> None:
        lines = topups.items(self.conn, topup.id)
        if not any(line.asset_ids for line in lines) or topup.status is not TopupStatus.BOUGHT:
            return
        complete = all(len(line.asset_ids) >= line.qty for line in lines)
        if complete and all(line.tradable_at for line in lines):
            return  # every item is out of protection: the pass makes it sellable
        topups.set_status(self.conn, topup.id, TopupStatus.PROTECTED)

    def _ready(self, topup: topups.Topup) -> bool:
        if topup.sellable_at is not None and self.now() >= topup.sellable_at:
            return True
        lines = topups.items(self.conn, topup.id)
        return bool(lines) and all(len(line.asset_ids) >= line.qty and line.tradable_at for line in lines)

    async def run(self, only: int | None = None) -> list[Event]:
        """One pass over the active top-ups (or the one with id `only`)."""
        sale = Sale(self.cfg().general.sale)
        active = [t for t in topups.active(self.conn) if only is None or t.id == only]
        await self.check_inventory([t for t in active if t.status is not TopupStatus.SELLABLE])
        events: list[Event] = []
        for topup in active:
            topup = topups.get(self.conn, topup.id) or topup
            valuation: Valuation | None
            try:
                valuation = await self.valuate(topup, sale)
            except SteamError as e:
                log.warning("re-pricing of top-up %s: %s", topup.id, e)
                valuation = None
            if valuation is not None:
                save_valuation(self.conn, valuation)
            if topup.status is not TopupStatus.SELLABLE and self._ready(topup):
                topups.set_status(self.conn, topup.id, TopupStatus.SELLABLE)
                topup = topups.get(self.conn, topup.id) or topup
                events.append(Event("sellable", topup, valuation, sale))
                if valuation is not None:
                    self._remember(topup, valuation.shortfall(sale))
                continue
            if valuation is None:
                continue
            short = valuation.shortfall(sale)
            kind = warning_kind(last_shortfall(topup), short, valuation.goal)
            if kind:
                self._remember(topup, short)
                events.append(Event(kind, topup, valuation, sale))
        return events

    def _remember(self, topup: topups.Topup, short: int) -> None:
        topups.set_warning(self.conn, topup.id, json.dumps({"short": short}) if short else None)
