"""Periodic collection: what `collect` (and later the bot's scheduler) keeps fresh in the db.

| Task | Every | What |
| --- | --- | --- |
| fx | intervals.fx | exchange rates |
| lisskins, avan, ... | the market's interval | a full snapshot of offers with Steam price hints (store.refresh) |
| steam_rates | intervals.steam_rates | Steam's rates of the wallet currency and of the server's currency |
| orderbooks | intervals.orderbooks | order books of the best candidates, so the plan ranks names by real prices |
| histories | intervals.histories | price histories of profitable-looking names, the plan then needs none |
| cleanup | intervals.cleanup | order books older than collect.keep_quotes_days folded into daily totals |

Candidates are ranked as the plan ranks them (candidates.sources and estimate) for the default profile and the
general wallet and pay currencies. Order books are fetched in this order: names estimated to bring at least
PROMISING of their cost, then names with no estimate yet (a cold start, the deepest stock first), then the rest; a name
whose stored order book is younger than collect.orderbook_fresh_minutes is skipped. Steam requests go with the lowest
priority, so the owner's requests and tracking pass first.
"""

import logging
import sqlite3
from collections.abc import Callable, Iterable, Sequence
from datetime import UTC, datetime, timedelta

import httpx

from steam_topup import fx, settings
from steam_topup.candidates import MIN_RATIO, Context, Estimate, arrange, estimate, payments, sources
from steam_topup.config import Config
from steam_topup.markets import ADAPTERS
from steam_topup.markets.base import Market
from steam_topup.markets.store import load_offers, refresh, snapshot_time
from steam_topup.planner import server_currency, snapshot_minutes
from steam_topup.scheduler import NotReady, Task, TryLater
from steam_topup.steam.client import Priority, RateLimited, SteamError
from steam_topup.steam.market import SteamMarket, load_price_history
from steam_topup.steam.rates import fetch_rates, load_rates, save_rates

log = logging.getLogger(__name__)

PROMISING = 0.9  # estimated revenue per unit of cost worth a fresh order book before unknown names
RATES_MAX_AGE = timedelta(days=7)  # Steam's rates used for ranking only, an old one is fine
SKIP_FAILED = timedelta(days=1)  # a name Steam answered with an error is not asked again for this long


def _iso(at: datetime) -> str:
    return at.astimezone(UTC).isoformat(timespec="seconds")


def _minutes(n: int) -> timedelta:
    return timedelta(minutes=n)


def _latest(conn: sqlite3.Connection, table: str) -> datetime | None:
    row = conn.execute(f"SELECT MAX(fetched_at) FROM {table}").fetchone()  # table: a constant of this module
    return datetime.fromisoformat(row[0]) if row[0] else None


class Collector:
    def __init__(self, config: Config, conn: sqlite3.Connection, steam: SteamMarket, http: httpx.AsyncClient) -> None:
        self.config = config
        self.conn = conn
        self.steam = steam
        self.http = http
        self.markets = [m for m, mc in config.markets.items() if mc.enabled and m in ADAPTERS]
        self._failed: dict[str, datetime] = {}  # name -> when Steam answered it with an error

    def tasks(self) -> list[Task]:
        """Every collection task, in the order `collect --once` runs them: rates and offers before the Steam data."""
        iv = self.config.intervals
        result = [Task("fx", _minutes(iv.fx), self.refresh_fx, lambda: _latest(self.conn, "fx_rates"))]
        for m in self.markets:
            adapter = ADAPTERS[m](self.config.markets[m], self.http)
            result.append(
                Task(
                    m,
                    _minutes(snapshot_minutes(self.config, m)),
                    lambda adapter=adapter: self.refresh_market(adapter),
                    lambda m=m: snapshot_time(self.conn, m),
                )
            )
        result += [
            Task(
                "steam_rates",
                _minutes(iv.steam_rates),
                self.refresh_steam_rates,
                lambda: _latest(self.conn, "steam_rates"),
            ),
            Task("orderbooks", _minutes(iv.orderbooks), self.collect_orderbooks),
            Task("histories", _minutes(iv.histories), self.collect_histories),
            Task("cleanup", _minutes(iv.cleanup), self.cleanup),
        ]
        return result

    async def refresh_fx(self) -> str:
        return f"{await fx.refresh(self.conn, self.http)} rates"

    async def refresh_market(self, adapter: Market) -> str:
        return f"{await refresh(self.conn, adapter)} offers"

    async def refresh_steam_rates(self) -> str:
        currencies = {self.config.general.wallet_currency}
        server = server_currency(self.conn)
        if server:
            currencies.add(server)
        if currencies == {"USD"}:
            return "nothing to fetch: the wallet and Steam's answers are both in USD"
        try:
            rates = await fetch_rates(self.steam, currencies, Priority.DEALS)
        except RateLimited as e:
            raise TryLater(f"Steam rate limit ({e})") from None
        save_rates(self.conn, rates)
        return ", ".join(f"1 USD = {r:.4f} {c}" for c, r in sorted(rates.items()) if c != "USD")

    async def rank(self, now: datetime | None = None) -> list[Estimate]:
        """Every usable name, best estimate first, as the plan would rank them for the default settings."""
        now = now or datetime.now(UTC)
        conn = self.conn
        config = settings.effective(self.config, conn)  # kinds switched in /settings since the start
        offers = [o for o, _ in load_offers(conn) if o.market in self.markets]
        if not offers:
            raise NotReady("no market offers stored yet")
        general = config.general
        currencies = {general.wallet_currency, general.pay_currency} | {
            config.markets[m].currency for m in self.markets
        }
        currencies |= {p.currency for p in config.payment_methods.values() if p.market in self.markets}
        await fx.ensure(conn, self.http, currencies)
        steam_rates = load_rates(conn, now - RATES_MAX_AGE)
        # Without Steam's rate of the wallet currency the ranking counts in USD: a ratio does not depend on the currency
        wallet = general.wallet_currency if general.wallet_currency in steam_rates else "USD"
        ctx = Context(
            config,
            config.profiles[general.default_profile],
            wallet,
            general.pay_currency,
            steam_rates,
            fx.rate(conn, general.pay_currency, wallet),
            payments(conn, config, general.pay_currency, self.markets),
        )
        return arrange(estimate(conn, ctx, sources(conn, ctx, offers, now), now), config.kinds)

    def _skipped(self, name: str, now: datetime) -> bool:
        failed = self._failed.get(name)
        return failed is not None and now - failed < SKIP_FAILED

    async def collect_orderbooks(self) -> str:
        limit = self.config.collect.orderbooks_per_pass
        if limit == 0:
            return "switched off (collect.orderbooks_per_pass = 0)"
        now = datetime.now(UTC)
        fresh = fresh_books(self.conn, now - _minutes(self.config.collect.orderbook_fresh_minutes))
        names = (e.name for e in book_order(await self.rank(now)) if e.name not in fresh)
        return await self._fetch(names, self.steam.orderbook, limit, now, "order books")

    async def _fetch(self, names: Iterable[str], fetch: Callable, limit: int, now: datetime, what: str) -> str:
        """`fetch(name, priority)` for up to `limit` names, the ones Steam rejected lately skipped. A rate limit ends
        the pass: the next one comes on the interval."""
        fetched = errors = 0
        first_error = stopped = ""
        for name in names:
            if fetched + errors >= limit:
                break
            if self._skipped(name, now):
                continue
            try:
                await fetch(name, Priority.DEALS)
                fetched += 1
            except RateLimited:
                stopped = ", stopped: Steam rate limit"
                break
            except SteamError as e:
                log.debug("%s", e)
                self._failed[name] = now
                errors += 1
                first_error = first_error or f" (first: {e})"
        return f"{fetched} {what}, {errors} errors{first_error}{stopped}"

    async def collect_histories(self) -> str:
        limit = self.config.collect.histories_per_pass
        if limit == 0:
            return "switched off (collect.histories_per_pass = 0)"
        now = datetime.now(UTC)
        ttl = timedelta(seconds=self.config.steam.cache_ttl.get("price_history", 0))
        names = (
            e.name
            for e in await self.rank(now)
            if e.basis == "orderbook"
            and (e.ratio or 0.0) > MIN_RATIO
            and not (ttl and load_price_history(self.conn, e.name, now - ttl) is not None)
        )
        return await self._fetch(names, self.steam.price_history, limit, now, "price histories")

    async def cleanup(self) -> str:
        quotes, days = fold_quotes(self.conn, self.config.collect.keep_quotes_days)
        self.conn.execute("PRAGMA optimize")
        return f"{quotes} old order books folded into {days} daily rows"


def book_order(ranked: Sequence[Estimate]) -> list[Estimate]:
    """Promising names first (in their order), then the unknown ones, then the rest."""
    promising = [e for e in ranked if e.ratio is not None and e.ratio >= PROMISING]
    unknown = [e for e in ranked if e.ratio is None]
    rest = [e for e in ranked if e.ratio is not None and e.ratio < PROMISING]
    return promising + unknown + rest


def fresh_books(conn: sqlite3.Connection, since: datetime) -> set[str]:
    """Names with an order book stored after `since`."""
    rows = conn.execute("SELECT DISTINCT market_hash_name FROM steam_quotes WHERE fetched_at >= ?", (_iso(since),))
    return {r[0] for r in rows}


_DAILY = ("best_buy_min", "best_buy_max", "best_buy_avg", "best_sell_min", "best_sell_max", "best_sell_avg")


def _merge(old: sqlite3.Row | None, new: dict) -> dict:
    """Two daily totals of one name and day into one: min of mins, max of maxes, averages weighted by samples."""
    if old is None:
        return new
    merged = dict(new)
    total = old["samples"] + new["samples"]
    for side in ("best_buy", "best_sell"):
        lo = [v for v in (old[f"{side}_min"], new[f"{side}_min"]) if v is not None]
        hi = [v for v in (old[f"{side}_max"], new[f"{side}_max"]) if v is not None]
        merged[f"{side}_min"] = min(lo) if lo else None
        merged[f"{side}_max"] = max(hi) if hi else None
        avgs = [(v, n) for v, n in ((old[f"{side}_avg"], old["samples"]), (new[f"{side}_avg"], new["samples"])) if v]
        weight = sum(n for _, n in avgs)
        merged[f"{side}_avg"] = round(sum(v * n for v, n in avgs) / weight) if weight else None
    merged["samples"] = total
    return merged


def fold_quotes(conn: sqlite3.Connection, keep_days: int, now: datetime | None = None) -> tuple[int, int]:
    """Order books of whole UTC days older than `keep_days` become one daily row per name, day and currency.
    Returns (order books removed, daily rows written)."""
    now = now or datetime.now(UTC)
    cutoff = _iso((now - timedelta(days=keep_days)).astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0))
    rows = conn.execute(
        "SELECT market_hash_name, substr(fetched_at, 1, 10) AS day, currency,"
        " MIN(best_buy) AS best_buy_min, MAX(best_buy) AS best_buy_max, ROUND(AVG(best_buy)) AS best_buy_avg,"
        " MIN(best_sell) AS best_sell_min, MAX(best_sell) AS best_sell_max, ROUND(AVG(best_sell)) AS best_sell_avg,"
        " COUNT(*) AS samples FROM steam_quotes WHERE fetched_at < ? GROUP BY market_hash_name, day, currency",
        (cutoff,),
    ).fetchall()
    with conn:
        for r in rows:
            new = dict(r)
            for key in ("best_buy_avg", "best_sell_avg"):
                new[key] = int(new[key]) if new[key] is not None else None
            old = conn.execute(
                "SELECT * FROM steam_quotes_daily WHERE market_hash_name = ? AND day = ? AND currency = ?",
                (r["market_hash_name"], r["day"], r["currency"]),
            ).fetchone()
            row = _merge(old, new)
            conn.execute(
                "INSERT OR REPLACE INTO steam_quotes_daily (market_hash_name, day, currency, "
                + ", ".join(_DAILY)
                + ", samples) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (row["market_hash_name"], row["day"], row["currency"], *(row[k] for k in _DAILY), row["samples"]),
            )
        removed = conn.execute("DELETE FROM steam_quotes WHERE fetched_at < ?", (cutoff,)).rowcount
    return removed, len(rows)
