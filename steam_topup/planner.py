"""Picking the set of items for a top-up.

Two modes:
  receive  "I want $220 on the wallet": the cheapest set whose revenue covers the target plus the profile's margin.
  spend    "I spend 15 000 ₽": the set with the largest revenue that costs at most that.

Revenue is of the sale the request names (Sale): listed one step below the cheapest listing, every unit at that one
price, or sold into the buy orders at once. The other sale is only shown.

The optimizer is greedy, one unit at a time, by revenue per unit of money, lowered for volatile items by the
profile's volatility_penalty. Sold at once, each next unit of an item brings what the next buy order pays (the book is
walked), so the more of one item, the worse each next unit. Limits: the market's stock, the profile's share of the
item's daily Steam sales, and the profile's share of one item in the set (of the needed revenue in receive mode, of the
budget in spend mode). A unit that brings no more than it costs is never taken. In receive mode the last step takes the
cheapest single unit that closes the gap, when that is cheaper than more of the best item, and then drops units that
are not needed. Last, tiny lines go when the set stays almost as good without them.

Preferred kinds of items (config [kinds]) go first: the greedy fills their share of the goal (of the revenue to
reach, or of the budget) with them alone, then goes on with every item; dropping unneeded units keeps that share. With
a 100% share only they are used. Excluded kinds never become candidates.

The set is picked on each market alone and on all of them together. The mixed set is offered only when it is cheaper
(receive) or brings more (spend) by MIXED_MIN_GAIN, deposit minimums included: a second deposit is extra work.
"""

import math
import sqlite3
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import httpx

from steam_topup import fx
from steam_topup.candidates import (
    MIN_RATIO,
    Candidate,
    CheckStats,
    Context,
    Payment,
    Source,
    arrange,
    check,
    estimate,
    payments,
    preferred,
    sources,
)
from steam_topup.config import Config, Kinds, Profile
from steam_topup.markets import ADAPTERS
from steam_topup.markets.avan import Avan, AvanError
from steam_topup.markets.lisskins import LisSkinsError
from steam_topup.markets.store import load_offers, refresh, snapshot_time
from steam_topup.models import Mode, Plan, PlanItem, Sale
from steam_topup.steam.market import SteamMarket
from steam_topup.steam.rates import convert, ensure_rates, load_rates

CHECK_LIMIT = 150  # names checked on Steam at most
ENOUGH = 2.0  # stop checking once the found items could cover the goal this many times over
MIN_FOUND = 10  # ... and at least this many items were found
MIXED_MIN_GAIN = 0.01
MIN_LINE_SHARE = 0.02  # lines smaller than this share of the goal are dropped when it costs little
TRIM_TOLERANCE = 0.005  # ... at most this much dearer (receive) or poorer (spend)
DEFAULT_SNAPSHOT_MINUTES = 240
PREFERRED_TOLERANCE = 0.02  # a share of the preferred kinds this much below the asked one is not reported


class PlanError(Exception):
    pass


@dataclass(frozen=True, slots=True)
class Request:
    mode: Mode
    amount: int  # minor units of `currency`: to receive on the wallet, or to spend
    currency: str
    wallet: str
    pay: str
    profile: str
    sale: Sale = Sale.INSTANT  # the sale whose revenue has to reach the target
    markets: tuple[str, ...] = ()  # empty: every enabled market
    check_limit: int = CHECK_LIMIT
    refresh_markets: bool | None = None  # True: always download, False: never, None: when missing or stale


@dataclass(frozen=True, slots=True)
class Pick:
    candidate: Candidate
    source: Source
    qty: int
    revenue: int  # wallet, instant sale of these units

    @property
    def cost(self) -> float:
        return self.source.unit_cost * self.qty

    @property
    def market(self) -> str:
        return self.source.offer.market

    @property
    def listing(self) -> int:
        """Wallet revenue of these units listed one step below the cheapest listing."""
        return self.qty * self.candidate.listing_unit

    def income(self, sale: Sale) -> int:
        return self.listing if sale is Sale.LISTING else self.revenue


@dataclass(frozen=True, slots=True)
class Selection:
    picks: tuple[Pick, ...]

    @property
    def cost(self) -> float:
        return sum(p.cost for p in self.picks)

    @property
    def revenue(self) -> int:
        return sum(p.revenue for p in self.picks)

    @property
    def listing_revenue(self) -> int:
        return sum(p.listing for p in self.picks)

    def income(self, sale: Sale) -> int:
        """Wallet revenue of the set sold the `sale` way."""
        return self.listing_revenue if sale is Sale.LISTING else self.revenue

    def preferred_share(self, mode: Mode, sale: Sale, kinds: Kinds) -> float:
        """Share of the preferred kinds in the set: of the revenue (receive) or of the cost (spend)."""

        def size(p: Pick) -> float:
            return p.income(sale) if mode is Mode.RECEIVE else p.cost

        total = sum(size(p) for p in self.picks)
        pref = sum(size(p) for p in self.picks if preferred(p.candidate.name, kinds))
        return pref / total if total > 0 else 0.0

    @property
    def markets(self) -> tuple[str, ...]:
        return tuple(sorted({p.market for p in self.picks}))

    def deposits(self, pays: dict[str, Payment]) -> dict[str, int]:
        """What to deposit on each market, pay currency: the cost rounded up, at least the method's minimum."""
        cost: dict[str, float] = {}
        for p in self.picks:
            cost[p.market] = cost.get(p.market, 0.0) + p.cost
        return {m: max(math.ceil(c), pays[m].min_deposit) for m, c in cost.items()}

    def total_deposit(self, pays: dict[str, Payment]) -> int:
        return sum(self.deposits(pays).values())


def units(candidate: Candidate, sale: Sale) -> tuple[int, ...]:
    """Wallet revenue of the 1st, 2nd, ... unit of an item sold the `sale` way: listed, every unit brings the same."""
    if sale is Sale.INSTANT:
        return candidate.marginal
    return (candidate.listing_unit,) * min(candidate.max_qty, candidate.stock)


class _State:
    """Units of one item taken so far, cheapest source first."""

    def __init__(self, candidate: Candidate, allowed: list[Source], penalty: float, value: float, sale: Sale) -> None:
        self.candidate = candidate
        self.units = units(candidate, sale)
        self.value = value  # wallet per unit of the pay currency: a unit must bring more than it costs
        self.sources = allowed
        self.used = [0] * len(allowed)
        self.k = 0
        self.revenue = 0
        self.cost = 0.0
        self.preferred = False
        vol = min(candidate.volatility or 0.0, 1.0)
        self.factor = max(0.0, 1 - penalty * vol)

    def next_unit(self) -> tuple[int, int, float] | None:
        """(source index, revenue, cost) of the next unit, None when no more can be taken."""
        if self.k >= len(self.units) or self.k >= self.candidate.max_qty:
            return None
        for i, s in enumerate(self.sources):
            if self.used[i] < s.stock:
                if self.units[self.k] <= s.unit_cost * self.value:
                    return None  # dearer sources and the next units are worse still
                return i, self.units[self.k], s.unit_cost
        return None

    def add(self, i: int) -> None:
        self.revenue += self.units[self.k]
        self.cost += self.sources[i].unit_cost
        self.used[i] += 1
        self.k += 1

    def last_unit(self) -> tuple[int, int, float]:
        """(source index, revenue, cost) of the unit remove_last() would drop: the latest sold, the dearest bought."""
        i = max(j for j, n in enumerate(self.used) if n)
        return i, self.units[self.k - 1], self.sources[i].unit_cost

    def remove_last(self) -> None:
        i, revenue, cost = self.last_unit()
        self.revenue -= revenue
        self.cost -= cost
        self.used[i] -= 1
        self.k -= 1

    def picks(self) -> list[Pick]:
        """Picks per source; their `revenue` is the instant one, whatever sale the units were picked for."""
        result, start = [], 0
        for s, n in zip(self.sources, self.used, strict=True):
            if n:
                result.append(Pick(self.candidate, s, n, sum(self.candidate.marginal[start : start + n])))
                start += n
        return result


def optimize(
    candidates: Sequence[Candidate],
    mode: Mode,
    goal: int,
    profile: Profile,
    markets: set[str] | None = None,
    value: float = 0.0,
    sale: Sale = Sale.INSTANT,
    kinds: Kinds | None = None,
) -> Selection:
    """The set for `goal`: wallet revenue of the `sale` to reach (receive, margin included) or pay currency to spend
    at most.

    `value` is the wallet worth of one unit of the pay currency: units that bring no more than they cost are never
    taken. Then lines smaller than MIN_LINE_SHARE of the goal are dropped one by one, smallest first, as long as the
    set stays within TRIM_TOLERANCE of the untrimmed one: a long list of cents is not worth buying by hand.
    """
    base = _solve(candidates, mode, goal, profile, markets, value, sale, kinds)
    best, dropped = base, set()
    for name in _small_lines(base, mode, goal, sale):
        rest = [c for c in candidates if c.name not in dropped | {name}]
        trial = _solve(rest, mode, goal, profile, markets, value, sale, kinds)
        if _close_enough(trial, base, mode, goal, sale):
            best = trial
            dropped.add(name)
    return best


def _small_lines(sel: Selection, mode: Mode, goal: int, sale: Sale) -> list[str]:
    size: dict[str, float] = {}
    for p in sel.picks:
        size[p.candidate.name] = size.get(p.candidate.name, 0.0) + (p.income(sale) if mode is Mode.RECEIVE else p.cost)
    return sorted((n for n, v in size.items() if v < MIN_LINE_SHARE * goal), key=lambda n: size[n])


def _close_enough(trial: Selection, base: Selection, mode: Mode, goal: int, sale: Sale) -> bool:
    if mode is Mode.RECEIVE:
        return trial.income(sale) >= goal and trial.cost <= base.cost * (1 + TRIM_TOLERANCE)
    return trial.income(sale) >= base.income(sale) * (1 - TRIM_TOLERANCE)


def _solve(
    candidates: Sequence[Candidate],
    mode: Mode,
    goal: int,
    profile: Profile,
    markets: set[str] | None,
    value: float,
    sale: Sale,
    kinds: Kinds | None = None,
) -> Selection:
    states = []
    for c in candidates:
        allowed = [s for s in c.sources if markets is None or s.offer.market in markets]
        if allowed and c.marginal:
            st = _State(c, allowed, profile.volatility_penalty, value, sale)
            st.preferred = kinds is not None and preferred(c.name, kinds)
            states.append(st)
    item_cap = math.inf if profile.max_item_share >= 1 else profile.max_item_share * goal
    fill = _receive if mode is Mode.RECEIVE else _spend
    pref = [st for st in states if st.preferred]
    if kinds is None or not kinds.preferred:
        fill(states, goal, item_cap)
    elif kinds.preferred_share >= 1:
        fill(pref, goal, item_cap)
    else:
        part = math.ceil(goal * kinds.preferred_share)
        fill(pref, part, item_cap)
        keep = min(part, sum(st.revenue for st in pref)) if mode is Mode.RECEIVE else 0
        fill(states, goal, item_cap, keep)
    return Selection(tuple(p for st in states for p in st.picks()))


def _score(state: _State, revenue: int, cost: float) -> float:
    return revenue / cost * state.factor if cost > 0 else math.inf


def _receive(states: list[_State], need: int, item_cap: float, keep: int = 0) -> None:
    """Units until the revenue reaches `need`, then the unneeded ones dropped; the preferred keep at least `keep`."""
    total = sum(st.revenue for st in states)
    while total < need:
        options = []
        for st in states:
            unit = st.next_unit()
            if unit is not None and st.revenue + unit[1] <= item_cap:
                options.append((st, *unit))
        if not options:
            return  # the found items cannot reach the goal: the caller reports the shortfall
        gap = need - total
        best = max(options, key=lambda o: _score(o[0], o[2], o[3]))
        pick = best
        covering = [o for o in options if o[2] >= gap]
        if covering:
            cheapest = min(covering, key=lambda o: (o[3], -_score(o[0], o[2], o[3])))
            # closing the gap with the best item takes whole units of it
            if cheapest[3] <= math.ceil(gap / best[2]) * best[3]:
                pick = cheapest
        st, i, revenue, _ = pick
        st.add(i)
        total += revenue
    # Drop units the goal does not need, the dearest first
    while True:
        kept = sum(st.revenue for st in states if st.preferred)
        removable = [
            st
            for st in states
            if st.k and total - st.last_unit()[1] >= need and (not st.preferred or kept - st.last_unit()[1] >= keep)
        ]
        if not removable:
            return
        st = max(removable, key=lambda s: s.last_unit()[2])
        total -= st.last_unit()[1]
        st.remove_last()


def _spend(states: list[_State], budget: int, item_cap: float, keep: int = 0) -> None:
    """Units while the budget lasts, the best first; `keep` is unused, a spend set drops nothing."""
    spent = sum(st.cost for st in states)
    while True:
        options = []
        for st in states:
            unit = st.next_unit()
            if unit is not None and unit[1] > 0 and spent + unit[2] <= budget and st.cost + unit[2] <= item_cap:
                options.append((st, *unit))
        if not options:
            return
        st, i, _, cost = max(options, key=lambda o: _score(o[0], o[2], o[3]))
        st.add(i)
        spent += cost


@dataclass
class Choice:
    best: Selection | None
    options: dict[str, Selection]  # market id or "mixed"


def choose(
    candidates: Sequence[Candidate],
    mode: Mode,
    goal: int,
    profile: Profile,
    pays: dict[str, Payment],
    markets: Sequence[str],
    value: float = 0.0,
    sale: Sale = Sale.INSTANT,
    kinds: Kinds | None = None,
) -> Choice:
    """The best set on each market alone and on all together, and which one to offer."""
    options = {m: optimize(candidates, mode, goal, profile, {m}, value, sale, kinds) for m in markets}
    if len(markets) > 1:
        options["mixed"] = optimize(candidates, mode, goal, profile, set(markets), value, sale, kinds)
    options = {k: v for k, v in options.items() if v.picks}

    def feasible(sel: Selection) -> bool:
        if mode is Mode.RECEIVE:
            return sel.income(sale) >= goal
        return sel.total_deposit(pays) <= goal

    singles = [sel for key, sel in options.items() if key != "mixed" and feasible(sel)]
    mixed = options.get("mixed")
    mixed = mixed if mixed is not None and feasible(mixed) and len(mixed.markets) > 1 else None
    if mode is Mode.RECEIVE:
        best = min(singles, key=lambda s: s.total_deposit(pays), default=None)
        if mixed and (best is None or mixed.total_deposit(pays) < best.total_deposit(pays) * (1 - MIXED_MIN_GAIN)):
            best = mixed
        if best is None and options:  # nothing reaches the goal: the closest, to show the shortfall
            best = max(options.values(), key=lambda s: s.income(sale))
    else:
        best = max(singles, key=lambda s: s.income(sale), default=None)
        if mixed and (best is None or mixed.income(sale) > best.income(sale) * (1 + MIXED_MIN_GAIN)):
            best = mixed
    return Choice(best, options)


@dataclass
class Result:
    request: Request
    plan: Plan | None
    choice: Choice
    candidates: list[Candidate]
    stats: CheckStats
    payments: dict[str, Payment]
    pay_to_wallet: float  # exchange rate
    goal: int  # receive: wallet revenue needed, margin included; spend: budget in the pay currency
    target_wallet: int | None  # receive: the target itself in the wallet currency
    warnings: list[str] = field(default_factory=list)
    pay_to_usd: float | None = None  # exchange rate, to show the cost in dollars too
    # Preferred kinds asked for but short in the set: their share in it, else None
    preferred_short: float | None = None

    def profit(self, sel: Selection, sale: Sale | None = None) -> float | None:
        """Wallet revenue per unit spent, both in the wallet currency at the exchange rate, minus one: 0.3 is +30%.

        Revenue of the `sale`, the request's one by default."""
        spent = sel.total_deposit(self.payments) * self.pay_to_wallet
        return sel.income(sale or self.request.sale) / spent - 1 if spent > 0 else None

    @property
    def shortfall(self) -> int:
        """Receive mode: wallet revenue of the request's sale missing to the goal, 0 when it is reached."""
        if self.request.mode is not Mode.RECEIVE:
            return 0
        best = self.choice.best
        return max(0, self.goal - (best.income(self.request.sale) if best else 0))


def to_plan(sel: Selection, req: Request, pays: dict[str, Payment], trade_protection_days: int) -> Plan:
    now = datetime.now(UTC)
    items = tuple(
        PlanItem(
            market=p.market,
            market_hash_name=p.candidate.name,
            qty=p.qty,
            unit_price=p.source.offer.price,
            currency=p.source.offer.currency,
            url=p.source.offer.url,
            instant_revenue=p.revenue,
            listing_revenue=p.listing,
        )
        for p in sorted(sel.picks, key=lambda p: -p.income(req.sale))
    )
    return Plan(
        mode=req.mode,
        target=req.amount,
        target_currency=req.currency,
        wallet_currency=req.wallet,
        pay_currency=req.pay,
        profile=req.profile,
        items=items,
        cost=sel.total_deposit(pays),
        instant_revenue=sel.revenue,
        listing_revenue=sel.listing_revenue,
        sellable_at=now + timedelta(days=trade_protection_days),
        created_at=now,
    )


def snapshot_minutes(config: Config, market: str) -> int:
    """How old a market's stored snapshot may get before it is downloaded again."""
    intervals = {"lisskins": config.intervals.lisskins_full, "avan": config.intervals.avan}
    return intervals.get(market, DEFAULT_SNAPSHOT_MINUTES)


def server_currency(conn: sqlite3.Connection) -> str | None:
    """Currency of the latest stored order book: the one Steam answers this server in."""
    row = conn.execute("SELECT currency FROM steam_quotes ORDER BY fetched_at DESC LIMIT 1").fetchone()
    return row["currency"] if row else None


def _enough(
    mode: Mode, goal: int, profile: Profile, sale: Sale, kinds: Kinds | None = None
) -> Callable[[list[Candidate]], bool]:
    """Whether the found items could cover the goal ENOUGH times over, and the preferred kinds their share of it."""
    cap = profile.max_item_share * goal
    min_found = max(MIN_FOUND, math.ceil(2 / profile.max_item_share))
    share = kinds.preferred_share if kinds is not None and kinds.preferred else 0.0

    def capacity(found: list[Candidate]) -> float:
        if mode is Mode.RECEIVE:
            return sum(min(sum(units(c, sale)), cap) for c in found)
        return sum(min(len(units(c, sale)) * c.sources[0].unit_cost, cap) for c in found)

    def enough(found: list[Candidate]) -> bool:
        if len(found) < min_found or capacity(found) < ENOUGH * goal:
            return False
        if share and kinds is not None:
            return capacity([c for c in found if preferred(c.name, kinds)]) >= ENOUGH * share * goal
        return True

    return enough


async def make_plan(
    req: Request,
    config: Config,
    conn: sqlite3.Connection,
    steam: SteamMarket,
    http: httpx.AsyncClient,
    progress: Callable[[str], None] = lambda message: None,
) -> Result:
    """From stored offers to a plan: refresh stale markets, rates, ranking, the check on Steam, the set."""
    if req.profile not in config.profiles:
        raise PlanError(f"no profile {req.profile!r}: {', '.join(config.profiles)}")
    profile = config.profiles[req.profile]
    if req.amount <= 0:
        raise PlanError("the amount must be positive")
    markets = list(req.markets) or [m for m, mc in config.markets.items() if mc.enabled and m in ADAPTERS]
    for m in markets:
        if m not in config.markets or m not in ADAPTERS:
            raise PlanError(f"no market {m!r}: {', '.join(m for m in config.markets if m in ADAPTERS)}")
    if not markets:
        raise PlanError("no market is enabled in the config")
    warnings: list[str] = []
    adapters = {m: ADAPTERS[m](config.markets[m], http) for m in markets}

    # Offers: the stored snapshot, downloaded again when missing or older than the market's interval
    now = datetime.now(UTC)
    for m, adapter in adapters.items():
        taken = snapshot_time(conn, m)
        stale = taken is None or now - taken > timedelta(minutes=snapshot_minutes(config, m))
        if req.refresh_markets or (req.refresh_markets is None and stale):
            progress(f"downloading {m} offers...")
            try:
                count = await refresh(conn, adapter)
                progress(f"{m}: {count} offers")
            except (httpx.HTTPError, ValueError, AvanError, LisSkinsError) as e:
                warnings.append(f"{m}: could not download the offers ({e}), the stored ones are used")
        elif taken is None:
            warnings.append(f"{m}: no offers stored")
    offers = [o for o, _ in load_offers(conn) if o.market in adapters]
    if not offers:
        raise PlanError("no market offers stored: download them first (plan --refresh-markets)")

    # Rates: exchange rates for money, Steam's own for the wallet
    currencies = {req.pay, req.wallet, req.currency, "USD"} | {config.markets[m].currency for m in markets}
    currencies |= {p.currency for p in config.payment_methods.values() if p.market in markets}
    await fx.ensure(conn, http, currencies, timedelta(minutes=config.intervals.fx))
    steam_currencies = {req.wallet} | ({req.currency} if req.mode is Mode.RECEIVE else set())
    server = server_currency(conn)
    if server:
        steam_currencies.add(server)
    ttl = timedelta(seconds=config.steam.cache_ttl.get("priceoverview", 0))
    if steam_currencies - set(load_rates(conn, datetime.now(UTC) - ttl)):
        progress("fetching Steam's exchange rates, about 30 s per currency...")
    steam_rates = await ensure_rates(conn, steam, steam_currencies)
    pays = payments(conn, config, req.pay, markets)
    pay_to_wallet = fx.rate(conn, req.pay, req.wallet)

    target_wallet = None
    if req.mode is Mode.RECEIVE:
        target_wallet = convert(req.amount, req.currency, req.wallet, steam_rates)
        limit = config.steam.wallet_limit_usd * 100
        if convert(target_wallet, req.wallet, "USD", steam_rates) > limit:
            raise PlanError(f"Steam wallet holds at most about {config.steam.wallet_limit_usd} USD")
        goal = math.ceil(target_wallet * (1 + profile.margin))
        max_unit_cost = profile.max_item_share * goal / pay_to_wallet
    else:
        goal = req.amount if req.currency == req.pay else fx.convert(conn, req.amount, req.currency, req.pay)
        max_unit_cost = profile.max_item_share * goal

    ctx = Context(config, profile, req.wallet, req.pay, steam_rates, pay_to_wallet, pays, max_unit_cost)
    grouped = sources(conn, ctx, offers)
    ranked = arrange(estimate(conn, ctx, grouped), config.kinds)
    progress(f"{len(grouped)} items on sale fit the filters, checking the best of them on Steam...")
    avan = adapters.get("avan")
    found, stats = await check(
        conn,
        ctx,
        ranked,
        steam,
        limit=req.check_limit,
        enough=_enough(req.mode, goal, profile, req.sale, config.kinds),
        depth=avan.depth if isinstance(avan, Avan) else None,
        progress=progress,
    )
    kinds = config.kinds if config.kinds.preferred else None
    choice = choose(found, req.mode, goal, profile, pays, markets, pay_to_wallet * MIN_RATIO, req.sale, kinds)
    plan = to_plan(choice.best, req, pays, config.steam.trade_protection_days) if choice.best else None
    pay_to_usd = fx.rate(conn, req.pay, "USD")
    result = Result(req, plan, choice, found, stats, pays, pay_to_wallet, goal, target_wallet, warnings, pay_to_usd)
    if kinds is not None and kinds.preferred_share < 1 and choice.best is not None:
        share = choice.best.preferred_share(req.mode, req.sale, kinds)
        if share < kinds.preferred_share - PREFERRED_TOLERANCE:
            result.preferred_short = share
    if req.mode is Mode.SPEND and choice.best is not None:
        revenue = choice.best.income(req.sale)
        if convert(revenue, req.wallet, "USD", steam_rates) > config.steam.wallet_limit_usd * 100:
            warnings.append(f"the revenue exceeds the Steam wallet limit of about {config.steam.wallet_limit_usd} USD")
    return result
