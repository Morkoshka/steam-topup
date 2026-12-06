"""Deal alerts: "target $220, balanced profile, tell me at +35% and above".

Every `[intervals].deals` minutes each enabled rule out of its cooldown is estimated by stored prices only: the latest
stored order books and the markets' hints, the same ranking the planner starts from (candidates.estimate). The
estimate counts the instant sale of the first unit of each item, so it is rough. When it comes within
`[deals].rough_slack` of the rule, the full plan is made with the fresh check on Steam (planner.make_plan), and the
owner gets it when its profit reaches the rule. Each alert goes to alert_log; a rule stays quiet for its cooldown
after one.
"""

import asyncio
import json
import logging
import math
import sqlite3
from contextlib import AbstractAsyncContextManager, nullcontext
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import httpx

from steam_topup import fx, settings
from steam_topup.candidates import Context, arrange, estimate, payments, sources
from steam_topup.config import Config
from steam_topup.markets.store import load_offers
from steam_topup.models import Mode, Sale
from steam_topup.planner import PlanError, Request, Result, make_plan
from steam_topup.steam.client import SteamError
from steam_topup.steam.market import SteamMarket
from steam_topup.steam.rates import convert, load_rates

log = logging.getLogger(__name__)

EPOCH = datetime(2000, 1, 1, tzinfo=UTC)
LAST_PASS = "deals.last_pass"  # settings key: when the rules were last checked


def _iso(at: datetime) -> str:
    return at.astimezone(UTC).isoformat(timespec="seconds")


def _now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True)
class Rule:
    id: int
    mode: Mode
    target: int  # minor units of target_currency: to receive on the wallet, or to spend
    target_currency: str
    pay_currency: str
    profile: str
    min_profit: float  # 0.35 is +35%
    cooldown_minutes: int
    enabled: bool
    created_at: datetime
    last_sent: datetime | None = None


@dataclass(frozen=True, slots=True)
class Hit:
    rule: Rule
    result: Result
    profit: float
    rough: float


def _rule(row: sqlite3.Row) -> Rule:
    return Rule(
        id=row["id"],
        mode=Mode(row["mode"]),
        target=row["target"],
        target_currency=row["target_currency"],
        pay_currency=row["pay_currency"],
        profile=row["profile"],
        min_profit=row["min_profit"],
        cooldown_minutes=row["cooldown_minutes"],
        enabled=bool(row["enabled"]),
        created_at=datetime.fromisoformat(row["created_at"]),
        last_sent=datetime.fromisoformat(row["last_sent"]) if row["last_sent"] else None,
    )


_SELECT = "SELECT r.*, (SELECT MAX(sent_at) FROM alert_log l WHERE l.rule_id = r.id) AS last_sent FROM alert_rules r"


def add_rule(
    conn: sqlite3.Connection,
    mode: Mode,
    target: int,
    target_currency: str,
    pay_currency: str,
    profile: str,
    min_profit: float,
    cooldown_minutes: int,
    at: datetime | None = None,
) -> int:
    with conn:
        cur = conn.execute(
            "INSERT INTO alert_rules (mode, target, target_currency, pay_currency, profile, min_profit,"
            " cooldown_minutes, enabled, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)",
            (mode, target, target_currency, pay_currency, profile, min_profit, cooldown_minutes, _iso(at or _now())),
        )
    assert cur.lastrowid is not None
    return cur.lastrowid


def rules(conn: sqlite3.Connection) -> list[Rule]:
    return [_rule(r) for r in conn.execute(f"{_SELECT} ORDER BY r.id")]


def get_rule(conn: sqlite3.Connection, rule_id: int) -> Rule | None:
    row = conn.execute(f"{_SELECT} WHERE r.id = ?", (rule_id,)).fetchone()
    return None if row is None else _rule(row)


def set_enabled(conn: sqlite3.Connection, rule_id: int, enabled: bool) -> bool:
    with conn:
        cur = conn.execute("UPDATE alert_rules SET enabled = ? WHERE id = ?", (int(enabled), rule_id))
    return cur.rowcount == 1


def delete_rule(conn: sqlite3.Connection, rule_id: int) -> bool:
    with conn:
        cur = conn.execute("DELETE FROM alert_rules WHERE id = ?", (rule_id,))
    return cur.rowcount == 1


def log_alert(conn: sqlite3.Connection, rule_id: int, profit: float, details: dict, at: datetime) -> None:
    with conn:
        conn.execute(
            "INSERT INTO alert_log (rule_id, sent_at, profit, details) VALUES (?, ?, ?, ?)",
            (rule_id, _iso(at), profit, json.dumps(details, ensure_ascii=False)),
        )


def last_pass(conn: sqlite3.Connection) -> datetime | None:
    value = settings.get(conn, LAST_PASS)
    return datetime.fromisoformat(value) if value else None


def quiet(rule: Rule, now: datetime) -> bool:
    """The rule sent an alert less than its cooldown ago."""
    return rule.last_sent is not None and now - rule.last_sent < timedelta(minutes=rule.cooldown_minutes)


def request(rule: Rule, config: Config) -> Request:
    """The plan a rule asks for, in the wallet currency and sold the way the settings say now."""
    return Request(
        mode=rule.mode,
        amount=rule.target,
        currency=rule.target_currency,
        wallet=config.general.wallet_currency,
        pay=rule.pay_currency,
        profile=rule.profile,
        sale=Sale(config.general.sale),
    )


def rough_profit(conn: sqlite3.Connection, config: Config, rule: Rule, now: datetime | None = None) -> float | None:
    """The rule's profit by stored prices only, no request anywhere. None when the stored data cannot tell.

    Items go greedily by their estimated ratio, each up to the profile's share of the set and the market's stock,
    until the goal is covered (receive) or the budget spent (spend). An item counts its first unit's instant price
    for every unit, so a deep or thin order book is not seen here: that is what the fresh check is for."""
    now = now or _now()
    profile = config.profiles.get(rule.profile)
    if profile is None:
        return None
    wallet, pay = config.general.wallet_currency, rule.pay_currency
    markets = settings.enabled_markets(config)
    steam_rates = load_rates(conn, EPOCH)  # rough anyway: however old
    try:
        pays = payments(conn, config, pay, markets)
        pay_to_wallet = fx.rate(conn, pay, wallet)
        if rule.mode is Mode.RECEIVE:
            goal = math.ceil(convert(rule.target, rule.target_currency, wallet, steam_rates) * (1 + profile.margin))
            cap = profile.max_item_share * goal  # wallet revenue per item
            max_unit_cost = cap / pay_to_wallet
        else:
            goal = (
                rule.target if rule.target_currency == pay else fx.convert(conn, rule.target, rule.target_currency, pay)
            )
            cap = max_unit_cost = profile.max_item_share * goal  # pay currency per item
    except (fx.FxError, SteamError):
        return None
    ctx = Context(config, profile, wallet, pay, steam_rates, pay_to_wallet, pays, max_unit_cost)
    offers = [o for o, _ in load_offers(conn) if o.market in markets]
    ranked = estimate(conn, ctx, sources(conn, ctx, offers, now), now)
    if config.kinds.preferred and config.kinds.preferred_share >= 1:
        ranked = arrange(ranked, config.kinds)  # only the preferred kinds, still best first
    spent = revenue = 0.0  # pay currency, wallet currency
    for e in ranked:
        if e.ratio is None or e.ratio <= 1:
            break  # ranked best first, the unknown names last
        unit_cost = e.sources[0].unit_cost
        unit_revenue = e.ratio * unit_cost * pay_to_wallet
        if rule.mode is Mode.RECEIVE:
            qty = min(math.floor(cap / unit_revenue), math.ceil((goal - revenue) / unit_revenue))
        else:
            qty = min(math.floor(cap / unit_cost), math.floor((goal - spent) / unit_cost))
        qty = min(qty, e.sources[0].stock)
        if qty <= 0:
            continue
        spent += qty * unit_cost
        revenue += qty * unit_revenue
        if rule.mode is Mode.RECEIVE and revenue >= goal:
            break
    if spent <= 0 or (rule.mode is Mode.RECEIVE and revenue < goal):
        return None
    return revenue / (spent * pay_to_wallet) - 1


def _details(result: Result, profit: float) -> dict:
    plan = result.plan
    assert plan is not None
    return {
        "profit": profit,
        "cost": plan.cost,
        "pay_currency": plan.pay_currency,
        "instant_revenue": plan.instant_revenue,
        "listing_revenue": plan.listing_revenue,
        "wallet_currency": plan.wallet_currency,
        "items": [[i.market, i.market_hash_name, i.qty] for i in plan.items],
    }


async def run(
    conn: sqlite3.Connection,
    config: Config,
    steam: SteamMarket,
    http: httpx.AsyncClient,
    *,
    lock: asyncio.Lock | None = None,
    now=_now,
) -> list[Hit]:
    """One pass over the rules: the alerts to send, already logged. `lock` is held around each fresh check, the
    same one /topup takes, so the two do not share Steam's limits at the same time."""
    hits: list[Hit] = []
    for rule in rules(conn):
        if not rule.enabled or quiet(rule, now()):
            continue
        rough = rough_profit(conn, config, rule, now())
        if rough is None or rough < rule.min_profit - config.deals.rough_slack:
            log.info("rule %d: estimate %s, below %.0f%%", rule.id, _pct(rough), rule.min_profit * 100)
            continue
        log.info("rule %d: estimate %s, checking on Steam", rule.id, _pct(rough))
        guard: AbstractAsyncContextManager = lock if lock is not None else nullcontext()
        async with guard:
            try:
                result = await make_plan(request(rule, config), config, conn, steam, http)
            except (PlanError, SteamError, fx.FxError, httpx.HTTPError) as e:
                log.warning("rule %d: the fresh check failed: %s", rule.id, e or type(e).__name__)
                continue
        best = result.choice.best
        profit = result.profit(best) if best is not None and result.plan is not None else None
        if profit is None or result.shortfall or profit < rule.min_profit:
            log.info("rule %d: checked on Steam, %s", rule.id, _pct(profit))
            continue
        log_alert(conn, rule.id, profit, _details(result, profit), now())
        hits.append(Hit(rule, result, profit, rough))
    settings.put(conn, LAST_PASS, _iso(now()))
    return hits


def _pct(share: float | None) -> str:
    return "unknown" if share is None else f"{share * 100:+.1f}%"
