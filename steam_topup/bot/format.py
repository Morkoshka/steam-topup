"""Messages built from data: money, the plan, names. HTML parse mode, so every outside string is escaped."""

from datetime import UTC, datetime
from html import escape

from steam_topup import pricing
from steam_topup.i18n import Translator
from steam_topup.models import Mode, Sale
from steam_topup.planner import Pick, Result, Selection

LIMIT = 4096  # Telegram's limit for one message


def money(amount: int | None, currency: str) -> str:
    """12345, "USD" -> "123.45 USD"; groups of thousands split by a narrow no-break space."""
    if amount is None:
        return "-"
    return f"{amount / 100:,.2f} {currency}".replace(",", " ")


def percent(share: float | None) -> str:
    return "-" if share is None else f"{share * 100:+.1f}%"


def when(at: datetime) -> str:
    return at.astimezone(UTC).strftime("%d.%m.%Y %H:%M UTC")


def duration(tr: Translator, days: float) -> str:
    if days < 1 / 24:
        return tr("time.under_hour")
    if days < 1:
        return tr("time.hours", n=round(days * 24))
    return tr("time.days", n=f"{days:.1f}")


def label(tr: Translator, group: str, name: str) -> str:
    """Translated name of a profile, market or feature; the id itself when the texts do not know it."""
    key = f"{group}.{name}"
    text = tr(key)
    return name if text == key else text


def split(text: str, limit: int = LIMIT) -> list[str]:
    """Long text in parts under Telegram's limit, cut between lines."""
    parts: list[str] = []
    current = ""
    for line in text.split("\n"):
        candidate = f"{current}\n{line}" if current else line
        if len(candidate) <= limit:
            current = candidate
            continue
        if current:
            parts.append(current)
        while len(line) > limit:
            parts.append(line[:limit])
            line = line[limit:]
        current = line
    if current or not parts:
        parts.append(current)
    return parts


def stats_line(tr: Translator, result: Result) -> str:
    return tr("plan.checked", checked=result.stats.checked, fit=len(result.candidates))


def count(n: int) -> str:
    return f"{n:,}".replace(",", " ")


def sales(first: Sale) -> tuple[Sale, Sale]:
    """Both sales, the one that has to reach the target first."""
    return (first, Sale.INSTANT if first is Sale.LISTING else Sale.LISTING)


def plan_text(tr: Translator, result: Result) -> str:
    """The answer to /topup: totals, then the items with links to buy them, then the other options.

    Both sales are shown, the request's one first: it is the one the set is picked for."""
    req, plan, best = result.request, result.plan, result.choice.best
    if plan is None or best is None:
        return "\n".join([tr("plan.none"), "", f"<i>{escape(stats_line(tr, result))}</i>"])
    wallet = plan.wallet_currency
    title = "plan.title_receive" if req.mode is Mode.RECEIVE else "plan.title_spend"
    lines = [
        f"<b>{tr(title, amount=money(req.amount, req.currency))}</b>",
        tr("plan.profile", profile=escape(label(tr, "profiles", req.profile))),
        "",
        tr("plan.pay", amount=_cost(plan.cost, plan.pay_currency, result.pay_to_usd)),
    ]
    deposits = best.deposits(result.payments)
    if len(deposits) > 1 or not result.payments[next(iter(deposits))].method:
        for market, deposit in deposits.items():
            pay = result.payments[market]
            how = tr("plan.calibrated") if pay.calibrated else (pay.method or tr("plan.no_method"))
            lines.append(
                tr(
                    "plan.deposit",
                    market=escape(label(tr, "markets", market)),
                    amount=money(deposit, plan.pay_currency),
                    how=escape(how),
                )
            )
    totals = {Sale.LISTING: plan.listing_revenue, Sale.INSTANT: plan.instant_revenue}
    lines.append("")
    for sale in sales(req.sale):
        amount = f"<b>{money(totals[sale], wallet)}</b>"
        lines.append(tr(f"plan.{sale}", amount=amount, profit=percent(result.profit(best, sale))))
    if req.mode is Mode.RECEIVE and result.shortfall:
        lines.append(tr("plan.short", amount=money(result.shortfall, wallet)))
    lines += ["", tr("plan.sellable", at=when(plan.sellable_at)), "", f"<b>{tr('plan.items')}</b>"]
    for n, p in enumerate(sorted(best.picks, key=lambda p: -p.income(req.sale)), start=1):
        c, offer = p.candidate, p.source.offer
        days = pricing.listing_days(p.qty, c.daily_sales)
        listing = money(p.listing, wallet)
        if days is not None:
            listing += f", {duration(tr, days)}"
        amounts = {Sale.LISTING: listing, Sale.INSTANT: money(p.revenue, wallet)}
        lines += [
            "",
            f'{n}. {p.qty} × <a href="{escape(offer.url)}">{escape(c.name)}</a>{_item_profit(result, p)}',
            tr(
                "plan.item_price",
                market=escape(label(tr, "markets", offer.market)),
                price=money(offer.price, offer.currency),
            ),
            *(tr(f"plan.item_{sale}", amount=amounts[sale]) for sale in sales(req.sale)),
            tr("plan.item_sales", sales=count(c.daily_sales)),
        ]
    others = {k: v for k, v in result.choice.options.items() if v is not best}
    if others:
        lines += ["", f"<b>{tr('plan.others')}</b>"]
        for key, sel in others.items():
            lines += ["", *_option(tr, result, key, sel)]
    if result.preferred_short is not None:
        lines += ["", tr("plan.preferred_short", share=f"{result.preferred_short * 100:.0f}%")]
    if result.warnings:
        lines.append("")
        lines += [f"⚠️ {escape(w)}" for w in result.warnings]
    lines += ["", f"<i>{escape(stats_line(tr, result))}</i>"]
    return "\n".join(lines)


def _item_profit(result: Result, pick: Pick) -> str:
    """ " (+12.0%)": what the item brings on Steam, sold the request's way, against what it costs."""
    spent = pick.cost * result.pay_to_wallet
    return f" ({percent(pick.income(result.request.sale) / spent - 1)})" if spent > 0 else ""


def _cost(cost: int, currency: str, to_usd: float | None) -> str:
    """The cost in bold, and in dollars after a bullet when paid in another currency: handy for paying in crypto."""
    text = f"<b>{money(cost, currency)}</b>"
    if currency != "USD" and to_usd:
        text += f" • <b>{money(round(cost * to_usd), 'USD')}</b>"
    return text


def _option(tr: Translator, result: Result, key: str, sel: Selection) -> list[str]:
    name = tr("plan.mixed") if key == "mixed" else tr("plan.only", market=label(tr, "markets", key))
    req = result.request
    revenue = sel.income(req.sale)
    lines = [
        escape(name),
        tr("plan.option_pay", amount=money(sel.total_deposit(result.payments), req.pay)),
        tr(f"plan.option_{req.sale}", amount=money(revenue, req.wallet), profit=percent(result.profit(sel))),
    ]
    if req.mode is Mode.RECEIVE and revenue < result.goal:
        lines.append(tr("plan.option_short", amount=money(result.goal - revenue, req.wallet)))
    return lines
