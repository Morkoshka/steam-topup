"""Messages built from data: money, the plan, names. HTML parse mode, so every outside string is escaped."""

from datetime import UTC, datetime
from html import escape

from steam_topup import pricing
from steam_topup.i18n import Translator
from steam_topup.models import Mode
from steam_topup.planner import Result, Selection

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


def plan_text(tr: Translator, result: Result) -> str:
    """The answer to /topup: totals, then the items with links to buy them, then the other options."""
    req, plan, best = result.request, result.plan, result.choice.best
    if plan is None or best is None:
        return "\n".join([tr("plan.none"), "", f"<i>{escape(stats_line(tr, result))}</i>"])
    wallet = plan.wallet_currency
    title = "plan.title_receive" if req.mode is Mode.RECEIVE else "plan.title_spend"
    lines = [
        f"<b>{tr(title, amount=money(req.amount, req.currency))}</b>",
        tr("plan.profile", profile=escape(label(tr, "profiles", req.profile))),
        "",
        tr("plan.pay", amount=f"<b>{money(plan.cost, plan.pay_currency)}</b>"),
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
    lines += [
        "",
        tr("plan.instant", amount=f"<b>{money(plan.instant_revenue, wallet)}</b>", profit=percent(result.profit(best))),
        tr("plan.listing", amount=money(plan.listing_revenue, wallet)),
    ]
    if req.mode is Mode.RECEIVE and result.shortfall:
        lines.append(tr("plan.short", amount=money(result.shortfall, wallet)))
    lines += ["", tr("plan.sellable", at=when(plan.sellable_at)), "", f"<b>{tr('plan.items')}</b>"]
    for n, p in enumerate(sorted(best.picks, key=lambda p: -p.revenue), start=1):
        c, offer = p.candidate, p.source.offer
        days = pricing.listing_days(p.qty, c.daily_sales)
        listing = money(p.qty * c.listing_unit, wallet)
        if days is not None:
            listing += f", {duration(tr, days)}"
        lines += [
            "",
            f'{n}. {p.qty} × <a href="{escape(offer.url)}">{escape(c.name)}</a>',
            tr(
                "plan.item_price",
                market=escape(label(tr, "markets", offer.market)),
                price=money(offer.price, offer.currency),
            ),
            tr("plan.item_instant", amount=money(p.revenue, wallet)),
            tr("plan.item_listing", amount=listing),
            tr("plan.item_sales", sales=count(c.daily_sales)),
        ]
    others = {k: v for k, v in result.choice.options.items() if v is not best}
    if others:
        lines += ["", f"<b>{tr('plan.others')}</b>"]
        for key, sel in others.items():
            lines += ["", *_option(tr, result, key, sel)]
    if result.warnings:
        lines.append("")
        lines += [f"⚠️ {escape(w)}" for w in result.warnings]
    lines += ["", f"<i>{escape(stats_line(tr, result))}</i>"]
    return "\n".join(lines)


def _option(tr: Translator, result: Result, key: str, sel: Selection) -> list[str]:
    name = tr("plan.mixed") if key == "mixed" else tr("plan.only", market=label(tr, "markets", key))
    wallet = result.request.wallet
    lines = [
        escape(name),
        tr("plan.option_pay", amount=money(sel.total_deposit(result.payments), result.request.pay)),
        tr("plan.option_instant", amount=money(sel.revenue, wallet), profit=percent(result.profit(sel))),
    ]
    if result.request.mode is Mode.RECEIVE and sel.revenue < result.goal:
        lines.append(tr("plan.option_short", amount=money(result.goal - sel.revenue, wallet)))
    return lines
