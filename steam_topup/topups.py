"""Top-ups in the db: a plan the bot sent is stored as `planned`, the owner's "Bought" moves it on.

Stage 6 (tracker.py) takes `bought` top-ups from here: inventory, Trade Protection, re-pricing.
"""

import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from steam_topup.models import Mode, Plan, TopupStatus


def _iso(at: datetime) -> str:
    return at.astimezone(UTC).isoformat(timespec="seconds")


@dataclass(frozen=True, slots=True)
class Topup:
    id: int
    status: TopupStatus
    mode: Mode
    target: int
    target_currency: str
    wallet_currency: str
    pay_currency: str
    profile: str
    cost: int
    instant_revenue: int
    listing_revenue: int
    created_at: datetime
    bought_at: datetime | None
    sellable_at: datetime | None


def save_plan(conn: sqlite3.Connection, plan: Plan) -> int:
    with conn:
        cur = conn.execute(
            "INSERT INTO topups (status, mode, target, target_currency, wallet_currency, pay_currency, profile, cost,"
            " instant_revenue, listing_revenue, created_at, sellable_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                TopupStatus.PLANNED,
                plan.mode,
                plan.target,
                plan.target_currency,
                plan.wallet_currency,
                plan.pay_currency,
                plan.profile,
                plan.cost,
                plan.instant_revenue,
                plan.listing_revenue,
                _iso(plan.created_at),
                _iso(plan.sellable_at),
            ),
        )
        topup_id = cur.lastrowid
        conn.executemany(
            "INSERT INTO topup_items (topup_id, market, market_hash_name, qty, unit_price, currency, url)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            [(topup_id, i.market, i.market_hash_name, i.qty, i.unit_price, i.currency, i.url) for i in plan.items],
        )
    assert topup_id is not None
    return topup_id


def _when(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def get(conn: sqlite3.Connection, topup_id: int) -> Topup | None:
    row = conn.execute("SELECT * FROM topups WHERE id = ?", (topup_id,)).fetchone()
    if row is None:
        return None
    return Topup(
        id=row["id"],
        status=TopupStatus(row["status"]),
        mode=Mode(row["mode"]),
        target=row["target"],
        target_currency=row["target_currency"],
        wallet_currency=row["wallet_currency"],
        pay_currency=row["pay_currency"],
        profile=row["profile"],
        cost=row["cost"],
        instant_revenue=row["instant_revenue"],
        listing_revenue=row["listing_revenue"],
        created_at=datetime.fromisoformat(row["created_at"]),
        bought_at=_when(row["bought_at"]),
        sellable_at=_when(row["sellable_at"]),
    )


def mark_bought(conn: sqlite3.Connection, topup_id: int, protection_days: int, at: datetime | None = None) -> bool:
    """planned -> bought; Trade Protection counts from now. False when the top-up is not planned (already marked)."""
    at = at or datetime.now(UTC)
    with conn:
        cur = conn.execute(
            "UPDATE topups SET status = ?, bought_at = ?, sellable_at = ? WHERE id = ? AND status = ?",
            (
                TopupStatus.BOUGHT,
                _iso(at),
                _iso(at + timedelta(days=protection_days)),
                topup_id,
                TopupStatus.PLANNED,
            ),
        )
    return cur.rowcount == 1
