"""Steam's internal exchange rates.

Steam shows every listing in the buyer's currency, converted by its own rates. So the cheapest listing of one item,
asked in USD and in another currency at the same moment, gives the rate: 1 USD = lowest(X) / lowest(USD). An expensive
liquid item keeps the rounding error small. priceoverview is strictly limited, so rates are cached in the db for
`[steam.cache_ttl] priceoverview` seconds.

Rates are stored as "1 USD = rate X" in steam_rates; USD itself is always 1.
"""

import sqlite3
import statistics
from datetime import UTC, datetime, timedelta

from steam_topup.steam.client import Priority, SteamError
from steam_topup.steam.market import SteamMarket

REFERENCE_ITEMS = ("AK-47 | Redline (Field-Tested)",)


async def fetch_rates(
    market: SteamMarket,
    currencies: set[str] | list[str],
    priority: Priority = Priority.USER,
    items: tuple[str, ...] = REFERENCE_ITEMS,
) -> dict[str, float]:
    """1 USD = rate X for each currency, by the median over the reference items."""
    wanted = sorted(set(currencies) - {"USD"})
    if not wanted:
        return {"USD": 1.0}
    ratios: dict[str, list[float]] = {c: [] for c in wanted}
    for item in items:
        usd = (await market.priceoverview(item, "USD", priority)).lowest_price
        if not usd:
            continue
        for currency in wanted:
            price = (await market.priceoverview(item, currency, priority)).lowest_price
            if price:
                ratios[currency].append(price / usd)
    missing = [c for c, r in ratios.items() if not r]
    if missing:
        raise SteamError(f"no Steam rate for {', '.join(missing)}: the reference items have no listings")
    return {"USD": 1.0, **{c: statistics.median(r) for c, r in ratios.items()}}


def save_rates(conn: sqlite3.Connection, rates: dict[str, float], at: datetime | None = None) -> None:
    at_iso = (at or datetime.now(UTC)).astimezone(UTC).isoformat(timespec="seconds")
    with conn:
        conn.executemany(
            "INSERT INTO steam_rates (currency, rate, fetched_at) VALUES (?, ?, ?)",
            [(c, r, at_iso) for c, r in rates.items() if c != "USD"],
        )


def load_rates(conn: sqlite3.Connection, since: datetime) -> dict[str, float]:
    """The latest stored rate of each currency fetched after `since`, plus USD."""
    rows = conn.execute(
        "SELECT currency, rate FROM steam_rates s WHERE fetched_at >= ? AND fetched_at ="
        " (SELECT MAX(fetched_at) FROM steam_rates WHERE currency = s.currency)",
        (since.astimezone(UTC).isoformat(timespec="seconds"),),
    ).fetchall()
    return {"USD": 1.0, **{r["currency"]: r["rate"] for r in rows}}


async def ensure_rates(
    conn: sqlite3.Connection,
    market: SteamMarket,
    currencies: set[str] | list[str],
    priority: Priority = Priority.USER,
) -> dict[str, float]:
    """Rates for `currencies`: stored ones if fresh enough, the missing ones fetched and stored."""
    ttl = timedelta(seconds=market.client.config.cache_ttl.get("priceoverview", 0))
    rates = load_rates(conn, datetime.now(UTC) - ttl)
    missing = set(currencies) - set(rates)
    if missing:
        fresh = await fetch_rates(market, missing, priority)
        save_rates(conn, fresh)
        rates.update(fresh)
    return rates


def convert(amount: int, src: str, dst: str, rates: dict[str, float]) -> int:
    """`amount` in hundredths of `src` to hundredths of `dst` by Steam's rates."""
    if src == dst:
        return amount
    try:
        return round(amount * rates[dst] / rates[src])
    except KeyError as e:
        raise SteamError(f"no Steam rate for {e.args[0]}") from None
