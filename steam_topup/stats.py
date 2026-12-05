"""History and statistics of top-ups: what was spent and what arrived, the profit, markets and items, CSV export.

The real result is known only when the owner told what reached the wallet ("Sold" in /active). The profit is that
amount against the payment, both in the wallet currency at the exchange rate of the day of "Bought". A direct top-up
is the same amount bought at that exchange rate: the saving is what it would have cost minus what was paid. Steam's
own price for a direct top-up in some currencies is worse than the exchange rate, so the saving is a lower bound.

Items have no real result of their own: they are rated by their last re-pricing before the top-up was closed, against
what they cost at the exchange rate (the deposit fee left out).
"""

import csv
import io
import json
import sqlite3
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from steam_topup import fx, topups
from steam_topup.models import Sale, TopupStatus

ANY_AGE = timedelta(days=36500)


@dataclass(frozen=True, slots=True)
class Record:
    topup: topups.Topup
    items: tuple[topups.Item, ...]
    spent: int  # pay currency: what was paid, the planned cost when not told
    rate: float | None  # 1 pay currency = rate wallet currency on the day of "Bought"
    expected: int  # wallet currency, the planned revenue of the sale

    @property
    def markets(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(i.market for i in self.items))

    @property
    def received(self) -> int | None:
        return self.topup.received

    @property
    def profit(self) -> float | None:
        """What arrived against what was paid: 0.12 is +12%. None until the owner told the amount."""
        if self.received is None or not self.rate or self.spent <= 0:
            return None
        return self.received / (self.spent * self.rate) - 1

    @property
    def direct(self) -> int | None:
        """Pay currency a direct top-up of the same amount would cost at the exchange rate."""
        if self.received is None or not self.rate:
            return None
        return round(self.received / self.rate)

    @property
    def saved(self) -> int | None:
        return None if self.direct is None else self.direct - self.spent


def _rate(conn: sqlite3.Connection, base: str, quote: str, at: datetime | None) -> float | None:
    """The exchange rate of the day `at`, the latest stored one when that day has none, None when none at all."""
    for when, age in ((at, fx.MAX_AGE), (None, ANY_AGE)):
        try:
            return fx.rate(conn, base, quote, age, at=when)
        except fx.FxError:
            continue
    return None


def record(conn: sqlite3.Connection, topup: topups.Topup, sale: Sale) -> Record:
    return Record(
        topup=topup,
        items=tuple(topups.items(conn, topup.id)),
        spent=topup.paid if topup.paid is not None else topup.cost,
        rate=_rate(conn, topup.pay_currency, topup.wallet_currency, topup.bought_at or topup.created_at),
        expected=topup.listing_revenue if sale is Sale.LISTING else topup.instant_revenue,
    )


def history(conn: sqlite3.Connection, sale: Sale, limit: int | None = None) -> list[Record]:
    """Bought top-ups, active and closed, newest first. Plans nobody bought are left out."""
    rows = conn.execute(
        "SELECT id FROM topups WHERE status != ? ORDER BY COALESCE(bought_at, created_at) DESC, id DESC"
        + (" LIMIT ?" if limit else ""),
        (TopupStatus.PLANNED, limit) if limit else (TopupStatus.PLANNED,),
    ).fetchall()
    found = [topups.get(conn, r["id"]) for r in rows]
    return [record(conn, t, sale) for t in found if t is not None]


@dataclass
class Totals:
    """Closed top-ups of one pair of currencies."""

    pay_currency: str
    wallet_currency: str
    closed: int = 0
    told: int = 0  # closed with the amount that arrived
    spent: int = 0  # pay currency, of the told ones
    received: int = 0  # wallet currency
    spent_in_wallet: float = 0.0
    saved: int = 0  # pay currency

    @property
    def profit(self) -> float | None:
        """Everything that arrived against everything paid, both in the wallet currency."""
        return self.received / self.spent_in_wallet - 1 if self.spent_in_wallet > 0 else None


@dataclass
class Rated:
    """A market or an item: how many top-ups had it and their average profit."""

    name: str
    count: int = 0
    profits: list[float] = field(default_factory=list)  # of the top-ups whose result is known

    @property
    def profit(self) -> float | None:
        return sum(self.profits) / len(self.profits) if self.profits else None

    def add(self, profit: float | None) -> None:
        self.count += 1
        if profit is not None:
            self.profits.append(profit)


@dataclass
class Summary:
    active: int
    totals: list[Totals]
    markets: list[Rated]
    items: list[Rated]


def _item_profits(conn: sqlite3.Connection, rec: Record, sale: Sale) -> dict[str, float]:
    """Each item's revenue at the last re-pricing against its cost at the exchange rate, by name."""
    row = conn.execute(
        "SELECT details, currency FROM topup_snapshots WHERE topup_id = ? ORDER BY taken_at DESC, id DESC LIMIT 1",
        (rec.topup.id,),
    ).fetchone()
    if row is None:
        return {}
    revenue = {d["name"]: d["listing" if sale is Sale.LISTING else "instant"] for d in json.loads(row["details"])}
    at = rec.topup.bought_at or rec.topup.created_at
    result: dict[str, float] = {}
    for item in rec.items:
        rate = _rate(conn, item.currency, row["currency"], at)
        cost = item.unit_price * item.qty * (rate or 0)
        if item.market_hash_name in revenue and cost > 0:
            result[item.market_hash_name] = revenue[item.market_hash_name] / cost - 1
    return result


def summary(conn: sqlite3.Connection, sale: Sale, top: int = 5) -> Summary:
    records = history(conn, sale)
    totals: dict[tuple[str, str], Totals] = {}
    markets: dict[str, Rated] = {}
    items: dict[str, Rated] = {}
    for rec in records:
        if rec.topup.status is not TopupStatus.CLOSED:
            continue
        t = rec.topup
        pair = totals.setdefault((t.pay_currency, t.wallet_currency), Totals(t.pay_currency, t.wallet_currency))
        pair.closed += 1
        if rec.profit is not None and rec.rate and rec.received is not None and rec.saved is not None:
            pair.told += 1
            pair.spent += rec.spent
            pair.received += rec.received
            pair.spent_in_wallet += rec.spent * rec.rate
            pair.saved += rec.saved
        for m in rec.markets:
            markets.setdefault(m, Rated(m)).add(rec.profit)
        for name, profit in _item_profits(conn, rec, sale).items():
            items.setdefault(name, Rated(name)).add(profit)
    best = sorted((i for i in items.values() if i.profit is not None), key=lambda i: -(i.profit or 0))[:top]
    return Summary(
        active=len(topups.active(conn)),
        totals=list(totals.values()),
        markets=sorted(markets.values(), key=lambda m: (-m.count, m.name)),
        items=best,
    )


CSV_COLUMNS = (
    "id",
    "status",
    "mode",
    "target",
    "target_currency",
    "profile",
    "created_at",
    "bought_at",
    "closed_at",
    "pay_currency",
    "spent",
    "wallet_currency",
    "expected",
    "received",
    "profit",
    "direct",
    "saved",
    "markets",
    "items",
)


def _amount(value: int | None) -> str:
    return "" if value is None else f"{value / 100:.2f}"


def _time(at: datetime | None) -> str:
    return "" if at is None else at.astimezone(UTC).isoformat(timespec="seconds")


def to_csv(records: list[Record]) -> bytes:
    """One row per top-up, amounts in major units, UTF-8 with a BOM so that Excel reads it right."""
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(CSV_COLUMNS)
    for rec in records:
        t = rec.topup
        writer.writerow(
            [
                t.id,
                t.status,
                t.mode,
                _amount(t.target),
                t.target_currency,
                t.profile,
                _time(t.created_at),
                _time(t.bought_at),
                _time(t.closed_at),
                t.pay_currency,
                _amount(rec.spent),
                t.wallet_currency,
                _amount(rec.expected),
                _amount(rec.received),
                "" if rec.profit is None else f"{rec.profit:.4f}",
                _amount(rec.direct),
                _amount(rec.saved),
                " ".join(rec.markets),
                "; ".join(f"{i.market_hash_name} x{i.qty}" for i in rec.items),
            ]
        )
    return out.getvalue().encode("utf-8-sig")
