"""Top-ups in the db: a plan the bot sent is stored as `planned`, the owner's "Bought" moves it on.

tracker.py takes the active ones (bought, protected, sellable) from here and moves them on; /active closes them.
"""

import json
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
    received: int | None = None  # what really reached the wallet, wallet currency
    paid: int | None = None  # what was really paid, pay currency; nothing sets it yet, the cost stands for it
    closed_at: datetime | None = None
    last_warning: str | None = None


ACTIVE = (TopupStatus.BOUGHT, TopupStatus.PROTECTED, TopupStatus.SELLABLE)


@dataclass(frozen=True, slots=True)
class Item:
    id: int
    market: str
    market_hash_name: str
    qty: int
    unit_price: int
    currency: str
    url: str
    asset_ids: tuple[str, ...]  # found in the inventory
    acquired_at: datetime | None
    tradable_at: datetime | None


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
    return None if row is None else _topup(row)


def _topup(row: sqlite3.Row) -> Topup:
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
        received=row["received"],
        paid=row["paid"],
        closed_at=_when(row["closed_at"]),
        last_warning=row["last_warning"],
    )


def active(conn: sqlite3.Connection) -> list[Topup]:
    """Bought and not closed yet, oldest first."""
    marks = ", ".join("?" * len(ACTIVE))
    rows = conn.execute(f"SELECT * FROM topups WHERE status IN ({marks}) ORDER BY id", ACTIVE).fetchall()
    return [_topup(r) for r in rows]


def items(conn: sqlite3.Connection, topup_id: int) -> list[Item]:
    rows = conn.execute("SELECT * FROM topup_items WHERE topup_id = ? ORDER BY id", (topup_id,)).fetchall()
    return [
        Item(
            id=r["id"],
            market=r["market"],
            market_hash_name=r["market_hash_name"],
            qty=r["qty"],
            unit_price=r["unit_price"],
            currency=r["currency"],
            url=r["url"],
            asset_ids=tuple(json.loads(r["asset_ids"])),
            acquired_at=_when(r["acquired_at"]),
            tradable_at=_when(r["tradable_at"]),
        )
        for r in rows
    ]


def set_found(
    conn: sqlite3.Connection, item_id: int, asset_ids: list[str], at: datetime, tradable_at: datetime | None
) -> None:
    """Items of a plan line found in the inventory."""
    with conn:
        conn.execute(
            "UPDATE topup_items SET asset_ids = ?, acquired_at = ?, tradable_at = ? WHERE id = ?",
            (json.dumps(asset_ids), _iso(at), _iso(tradable_at) if tradable_at else None, item_id),
        )


def set_status(conn: sqlite3.Connection, topup_id: int, status: TopupStatus) -> None:
    with conn:
        conn.execute("UPDATE topups SET status = ? WHERE id = ?", (status, topup_id))


def set_warning(conn: sqlite3.Connection, topup_id: int, warning: str | None) -> None:
    with conn:
        conn.execute("UPDATE topups SET last_warning = ? WHERE id = ?", (warning, topup_id))


def close(conn: sqlite3.Connection, topup_id: int, received: int | None = None, at: datetime | None = None) -> bool:
    """An active top-up -> closed, with what reached the wallet if the owner told. False when it is not active."""
    marks = ", ".join("?" * len(ACTIVE))
    with conn:
        cur = conn.execute(
            f"UPDATE topups SET status = ?, closed_at = ?, received = ? WHERE id = ? AND status IN ({marks})",
            (TopupStatus.CLOSED, _iso(at or datetime.now(UTC)), received, topup_id, *ACTIVE),
        )
    return cur.rowcount == 1


def count_closed(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT COUNT(*) FROM topups WHERE status = ?", (TopupStatus.CLOSED,)).fetchone()[0]


def clear_closed(conn: sqlite3.Connection) -> int:
    """Delete the closed top-ups with their items and snapshots: /history and /stats start over. Active and planned
    ones stay. Returns how many were deleted."""
    with conn:
        cur = conn.execute("DELETE FROM topups WHERE status = ?", (TopupStatus.CLOSED,))
    return cur.rowcount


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
