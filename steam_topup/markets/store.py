"""The latest snapshot of market offers in the db: one row per market and item."""

import sqlite3
from datetime import UTC, datetime

from steam_topup.models import Offer


def _iso(at: datetime) -> str:
    return at.astimezone(UTC).isoformat(timespec="seconds")


def replace_offers(conn: sqlite3.Connection, market: str, offers: list[Offer], at: datetime | None = None) -> None:
    """A full snapshot of one market: its old rows go, names it no longer offers included."""
    at_iso = _iso(at or datetime.now(UTC))
    with conn:
        conn.execute("DELETE FROM market_offers WHERE market = ?", (market,))
        _insert(conn, offers, at_iso)


def upsert_offers(conn: sqlite3.Connection, offers: list[Offer], at: datetime | None = None) -> None:
    """Some offers of a market, e.g. a search for one name: other rows stay."""
    with conn:
        _insert(conn, offers, _iso(at or datetime.now(UTC)))


def _insert(conn: sqlite3.Connection, offers: list[Offer], at_iso: str) -> None:
    conn.executemany(
        "INSERT OR REPLACE INTO market_offers (market, market_hash_name, price, currency, qty, url, unlock_at,"
        " bot_owned, fetched_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (
                o.market,
                o.market_hash_name,
                o.price,
                o.currency,
                o.qty,
                o.url,
                _iso(o.unlock_at) if o.unlock_at else None,
                int(o.bot_owned),
                at_iso,
            )
            for o in offers
        ],
    )
    conn.executemany(
        "INSERT OR IGNORE INTO items (market_hash_name, first_seen_at) VALUES (?, ?)",
        [(o.market_hash_name, at_iso) for o in offers],
    )


def load_offers(conn: sqlite3.Connection, name: str | None = None) -> list[tuple[Offer, datetime]]:
    """Stored offers with the time of their snapshot, of one name or of all."""
    sql = "SELECT * FROM market_offers"
    args: tuple = ()
    if name is not None:
        sql += " WHERE market_hash_name = ?"
        args = (name,)
    result = []
    for r in conn.execute(sql + " ORDER BY market_hash_name, market", args):
        offer = Offer(
            market=r["market"],
            market_hash_name=r["market_hash_name"],
            price=r["price"],
            currency=r["currency"],
            qty=r["qty"],
            url=r["url"],
            unlock_at=datetime.fromisoformat(r["unlock_at"]) if r["unlock_at"] else None,
            bot_owned=bool(r["bot_owned"]),
        )
        result.append((offer, datetime.fromisoformat(r["fetched_at"])))
    return result
