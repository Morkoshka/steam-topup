"""plan: pick a set of items for a top-up.

plan 220 USD --pay RUB      receive $220 on the wallet
plan --spend 15000 RUB      spend 15 000 ₽
"""

import argparse
import asyncio
import sys
from decimal import Decimal, InvalidOperation

import httpx

from steam_topup import db, fx, pricing
from steam_topup.commands.quote import money
from steam_topup.config import SALES, Config
from steam_topup.models import Mode, Sale
from steam_topup.planner import CHECK_LIMIT, PlanError, Request, Result, Selection, make_plan
from steam_topup.steam.client import SteamClient, SteamError
from steam_topup.steam.market import SteamMarket

HELP = "pick a set of items: 'plan 220 USD --pay RUB' or 'plan --spend 15000 RUB'"


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("amount", nargs="?", help="amount to receive on the Steam wallet")
    parser.add_argument("currency", nargs="?", help="currency of the amount (default: the wallet currency)")
    parser.add_argument("--spend", nargs=2, metavar=("AMOUNT", "CUR"), help="amount to spend instead")
    parser.add_argument("--pay", metavar="CUR", help="payment currency (default: general.pay_currency)")
    parser.add_argument("--wallet", metavar="CUR", help="Steam wallet currency (default: general.wallet_currency)")
    parser.add_argument("--profile", help="cautious, balanced or aggressive (default: general.default_profile)")
    parser.add_argument(
        "--sale", choices=SALES, help="the sale whose revenue has to reach the target (default: general.sale)"
    )
    parser.add_argument("--market", action="append", help="use only this market, can be repeated")
    parser.add_argument(
        "--check",
        type=int,
        default=CHECK_LIMIT,
        metavar="N",
        help=f"check at most N items on Steam (default {CHECK_LIMIT}; about 1-4 s each, cached ones are free)",
    )
    refresh = parser.add_mutually_exclusive_group()
    refresh.add_argument(
        "--refresh-markets", action="store_true", help="download the offers of every market first, even fresh ones"
    )
    refresh.add_argument("--no-refresh", action="store_true", help="never download offers, use the stored ones")


def parse_amount(text: str) -> int:
    """'220', '220.5', '15 000', '15000,50' -> minor units."""
    try:
        value = Decimal(text.replace(" ", "").replace(",", "."))
    except InvalidOperation:
        raise ValueError(f"not an amount: {text!r}") from None
    if not value.is_finite() or value <= 0:
        raise ValueError(f"not a positive amount: {text!r}")
    return int((value * 100).to_integral_value())


def request(args: argparse.Namespace, config: Config) -> Request:
    wallet = (args.wallet or config.general.wallet_currency).upper()
    if args.spend:
        if args.amount or args.currency:
            raise ValueError("give either an amount to receive or --spend, not both")
        amount, currency = parse_amount(args.spend[0]), args.spend[1].upper()
        mode = Mode.SPEND
        pay = (args.pay or currency).upper()
    else:
        if not args.amount:
            raise ValueError("give an amount to receive, e.g. 'plan 220 USD', or --spend 15000 RUB")
        amount, currency = parse_amount(args.amount), (args.currency or wallet).upper()
        mode = Mode.RECEIVE
        pay = (args.pay or config.general.pay_currency).upper()
    if args.check < 1:
        raise ValueError("--check must be at least 1")
    return Request(
        mode=mode,
        amount=amount,
        currency=currency,
        wallet=wallet,
        pay=pay,
        profile=args.profile or config.general.default_profile,
        sale=Sale(args.sale or config.general.sale),
        markets=tuple(args.market or ()),
        check_limit=args.check,
        refresh_markets=True if args.refresh_markets else False if args.no_refresh else None,
    )


def main(args: argparse.Namespace, config: Config) -> int:
    try:
        req = request(args, config)
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    conn = db.connect(config.db_path)
    try:
        result = asyncio.run(_plan(req, config, conn))
    except (PlanError, SteamError, fx.FxError, httpx.HTTPError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    finally:
        conn.close()
    print_result(result)
    return 0 if result.plan is not None else 1


async def _plan(req: Request, config: Config, conn) -> Result:
    async with (
        SteamClient(config.steam, proxy=config.secrets.proxy) as client,
        httpx.AsyncClient(follow_redirects=True) as http,
    ):
        return await make_plan(req, config, conn, SteamMarket(client, conn), http, progress=_progress)


def _progress(message: str) -> None:
    print(message, file=sys.stderr)


def _percent(share: float | None) -> str:
    return "-" if share is None else f"{share * 100:+.1f}%"


def print_result(result: Result) -> None:
    req, plan = result.request, result.plan
    for warning in result.warnings:
        print(f"warning: {warning}", file=sys.stderr)
    stats = result.stats
    line = f"Checked {stats.checked} items on Steam ({stats.requests} requests), {len(result.candidates)} fit"
    if stats.dropped:
        line += "; dropped: " + ", ".join(f"{reason} {n}" for reason, n in sorted(stats.dropped.items()))
    if stats.stopped:
        line += f"; stopped: {stats.stopped}"
    print(line, file=sys.stderr)

    best = result.choice.best
    if plan is None or best is None:
        print("No set found: no checked item brings more on Steam than it costs. Try another profile or --check N.")
        return
    if req.mode is Mode.RECEIVE:
        print(f"Receive {money(req.amount, req.currency)} on the Steam wallet, profile {req.profile}")
    else:
        print(f"Spend {money(req.amount, req.currency)}, profile {req.profile}")
    print()
    print(f"Pay:            {money(plan.cost, plan.pay_currency)}")
    for market, deposit in best.deposits(result.payments).items():
        pay = result.payments[market]
        how = "calibrated rate" if pay.calibrated else (pay.method or "exchange rate, no payment method in config")
        print(f"  {market:<9} {money(deposit, plan.pay_currency):>16}  ({how})")
    wallet = plan.wallet_currency
    totals = {
        Sale.LISTING: f"Listing sale:   {money(plan.listing_revenue, wallet)}",
        Sale.INSTANT: f"Instant sale:   {money(plan.instant_revenue, wallet)}",
    }
    for sale in (req.sale, *(s for s in Sale if s is not req.sale)):
        print(f"{totals[sale]}  profit {_percent(result.profit(best, sale))}")
    if req.mode is Mode.RECEIVE and result.target_wallet is not None:
        print(f"Goal:           {money(result.goal, wallet)} = target {money(result.target_wallet, wallet)} + margin")
        if result.shortfall:
            print(f"SHORT by {money(result.shortfall, wallet)}: the checked items cannot cover the goal.")
    print(f"Sellable from:  {plan.sellable_at:%Y-%m-%d %H:%M} UTC (Trade Protection)")

    print("\nItems:")
    picks = sorted(best.picks, key=lambda p: -p.income(req.sale))
    for p in picks:
        c = p.candidate
        offer = p.source.offer
        days = pricing.listing_days(p.qty, c.daily_sales)
        vol = "-" if c.volatility is None else f"{c.volatility * 100:.0f}%"
        print(
            f"  {p.qty:>3} x {c.name}\n"
            f"        {offer.market}: {money(offer.price, offer.currency)} each;"
            f" instant {money(p.revenue, wallet)}, listing {money(p.listing, wallet)}"
            + (f" in {_duration(days)}" if days is not None else "")
            + f"; sells {c.daily_sales}/day, weekly move {vol}\n"
            f"        {offer.url}"
        )

    others = {k: v for k, v in result.choice.options.items() if v is not best}
    if others:
        print("\nOther options:")
        for key, sel in others.items():
            print(f"  {_label(key):<14} {_summary(result, sel, wallet)}")


def _duration(days: float) -> str:
    if days < 1 / 24:
        return "under an hour"
    if days < 1:
        return f"~{days * 24:.0f} h"
    return f"~{days:.1f} days"


def _label(key: str) -> str:
    return "mixed" if key == "mixed" else f"{key} only"


def _summary(result: Result, sel: Selection, wallet: str) -> str:
    req = result.request
    revenue = sel.income(req.sale)
    text = (
        f"pay {money(sel.total_deposit(result.payments), req.pay)}, {req.sale} {money(revenue, wallet)},"
        f" profit {_percent(result.profit(sel))}"
    )
    if req.mode is Mode.RECEIVE and revenue < result.goal:
        text += f", short by {money(result.goal - revenue, wallet)}"
    return text
