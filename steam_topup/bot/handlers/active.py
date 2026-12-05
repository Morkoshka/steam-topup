"""/active: bought top-ups and their status; the tracking messages (shortage, day 7 with sell advice, daily summary).

The tracker pass (tracker.py) runs every `[intervals].tracker` minutes, the summary once a day at
`[intervals].daily_summary_hour` UTC, both in the scheduler of `run`.
"""

import asyncio
import logging
import re
from contextlib import suppress
from datetime import UTC, datetime, timedelta

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command
from aiogram.filters.callback_data import CallbackData
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import BufferedInputFile, CallbackQuery, InlineKeyboardMarkup, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from steam_topup import charts, topups, tracker
from steam_topup.bot import keyboards
from steam_topup.bot.cleanup import reset, sweep, trash
from steam_topup.bot.context import App
from steam_topup.bot.format import duration, label, money, split, when
from steam_topup.config import Config
from steam_topup.i18n import Translator, translator
from steam_topup.models import Mode, Sale
from steam_topup.scheduler import Task
from steam_topup.steam.client import SteamError
from steam_topup.steam.rates import load_rates

log = logging.getLogger(__name__)

EPOCH = datetime(2000, 1, 1, tzinfo=UTC)

COMMANDS = ("active",)
ORDER = 20  # after /topup in the command menu

_AMOUNT = re.compile(r"\d[\d\s]*(?:[.,]\d{1,2})?")


class ActiveForm(StatesGroup):
    received = State()


class ActiveCb(CallbackData, prefix="ac"):
    action: str  # refresh, sold, skip, chart
    id: int


def parse_money(text: str) -> int | None:
    """ "165.20", "165,2", "1 650" -> minor units; None when there is no amount."""
    m = _AMOUNT.search(text or "")
    if not m:
        return None
    whole, _, cents = re.sub(r"\s", "", m.group()).replace(",", ".").partition(".")
    return int(whole) * 100 + int(cents.ljust(2, "0") or 0)


def _goal(app: App, topup: topups.Topup, sale: Sale) -> int | None:
    """The goal by the latest stored Steam rates, however old: for display only. None without a needed rate."""
    try:
        return tracker.goal(topup, sale, load_rates(app.conn, EPOCH))
    except SteamError:
        return None


def title(tr: Translator, topup: topups.Topup) -> str:
    amount = money(topup.target, topup.target_currency)
    key = "plan.title_receive" if topup.mode is Mode.RECEIVE else "plan.title_spend"
    return f"#{topup.id} · {tr(key, amount=amount)}"


def status_line(tr: Translator, topup: topups.Topup) -> str:
    at = when(topup.sellable_at) if topup.sellable_at else "-"
    return tr(f"active.status_{topup.status}", at=at)


def totals(tr: Translator, v: tracker.Valuation, sale: Sale) -> list[str]:
    first, second = (v.listing, v.instant) if sale is Sale.LISTING else (v.instant, v.listing)
    keys = ("active.listing", "active.instant") if sale is Sale.LISTING else ("active.instant", "active.listing")
    lines = [
        tr(keys[0], amount=f"<b>{money(first, v.currency)}</b>"),
        tr(keys[1], amount=money(second, v.currency)),
        tr("active.goal", amount=money(v.goal, v.currency)),
    ]
    short = v.shortfall(sale)
    if short:
        lines.append(tr("active.short", amount=money(short, v.currency)))
    return lines


def found_line(tr: Translator, app: App, topup: topups.Topup) -> str | None:
    lines = topups.items(app.conn, topup.id)
    seen = sum(min(len(line.asset_ids), line.qty) for line in lines)
    if not seen:
        return None
    return tr("active.found", seen=seen, total=sum(line.qty for line in lines))


def card(tr: Translator, app: App, cfg: Config, topup: topups.Topup) -> str:
    sale = Sale(cfg.general.sale)
    lines = [f"<b>{title(tr, topup)}</b>", status_line(tr, topup)]
    goal = _goal(app, topup, sale)
    v = tracker.last_valuation(app.conn, topup, goal) if goal is not None else None
    if v is None:
        lines.append(tr("active.not_priced"))
    else:
        lines += ["", *totals(tr, v, sale), tr("active.priced_at", at=when(v.at))]
    found = found_line(tr, app, topup)
    if found:
        lines.append(found)
    return "\n".join(lines)


def card_buttons(tr: Translator, topup_id: int, chart: bool = False) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.row(
        keyboards.button(tr("active.refresh_button"), ActiveCb(action="refresh", id=topup_id).pack()),
        keyboards.button(tr("active.sold_button"), ActiveCb(action="sold", id=topup_id).pack()),
    )
    if chart:
        kb.row(keyboards.button(tr("charts.button"), ActiveCb(action="chart", id=topup_id).pack()))
    return kb.as_markup()


def advice(tr: Translator, v: tracker.Valuation) -> list[str]:
    """Per item, slowest to sell first: list those first so they have the most time."""
    lines = [tr("active.advice_title")]
    order = sorted(v.items, key=lambda i: (i.days is None, -(i.days or 0)))
    for item in order:
        wait = duration(tr, item.days) if item.days is not None else tr("active.no_sales")
        lines.append(
            tr(
                "active.advice_item",
                name=item.name,
                qty=item.qty,
                listing=money(item.list_price, v.currency),
                wait=wait,
                instant=money(item.buy_price, v.currency),
            )
        )
    lines.append(tr("active.advice_order"))
    return lines


def event_text(tr: Translator, cfg: Config, event: tracker.Event) -> str:
    topup, v, sale = event.topup, event.valuation, event.sale
    head = f"<b>{title(tr, topup)}</b>"
    if event.kind == "sellable":
        lines = [head, tr("active.sellable")]
        if v is not None:
            lines += ["", *totals(tr, v, sale)]
            if cfg.features.sell_advice and v.items:
                lines += ["", *advice(tr, v)]
            if v.shortfall(sale):
                lines += ["", tr("active.short_options")]
        else:
            lines.append(tr("active.not_priced"))
        return "\n".join(lines)
    assert v is not None
    if event.kind == "short":
        return "\n".join([head, tr("active.warn_short"), "", *totals(tr, v, sale), "", tr("active.short_options")])
    return "\n".join([head, tr("active.warn_covered"), "", *totals(tr, v, sale)])


def summary(tr: Translator, app: App, cfg: Config) -> str | None:
    active = topups.active(app.conn)
    if not active:
        return None
    sale = Sale(cfg.general.sale)
    lines = [tr("active.summary_title")]
    for topup in active:
        goal = _goal(app, topup, sale)
        v = tracker.last_valuation(app.conn, topup, goal) if goal is not None else None
        now = money(v.revenue(sale), v.currency) if v else "-"
        short = money(v.shortfall(sale), v.currency) if v and v.shortfall(sale) else None
        lines.append(
            tr(
                "active.summary_short" if short else "active.summary_item",
                title=title(tr, topup),
                status=status_line(tr, topup),
                amount=now,
                short=short,
            )
        )
    return "\n\n".join(lines)


async def cmd_active(message: Message, state: FSMContext, bot: Bot, app: App, cfg: Config, tr: Translator) -> None:
    await reset(bot, message.chat.id, state)
    active = topups.active(app.conn)
    if not active:
        await message.answer(tr("active.none"))
        return
    for topup in active:
        await message.answer(card(tr, app, cfg, topup), reply_markup=card_buttons(tr, topup.id, cfg.features.charts))


async def on_refresh(query: CallbackQuery, callback_data: ActiveCb, app: App, cfg: Config, tr: Translator) -> None:
    topup = topups.get(app.conn, callback_data.id)
    if topup is None or topup.status not in topups.ACTIVE:
        await query.answer(tr("active.gone"), show_alert=True)
        return
    await query.answer(tr("active.refreshing"))
    events = await tracker.Tracker(app.conn, app.steam, app.cfg).run(only=topup.id)
    topup = topups.get(app.conn, topup.id) or topup
    if isinstance(query.message, Message):
        with suppress(TelegramAPIError):  # "message is not modified" when nothing changed
            markup = card_buttons(tr, topup.id, cfg.features.charts)
            await query.message.edit_text(card(tr, app, cfg, topup), reply_markup=markup)
    for event in events:
        for part in split(event_text(tr, cfg, event)):
            await query.bot.send_message(query.from_user.id, part)


async def on_chart(query: CallbackQuery, callback_data: ActiveCb, app: App, cfg: Config, tr: Translator) -> None:
    """The top-up's re-pricings as a PNG: drawn in a thread, the data read here first."""
    if not cfg.features.charts:
        await query.answer(tr("charts.off"), show_alert=True)
        return
    if not charts.available():
        await query.answer(tr("charts.missing"), show_alert=True)
        return
    topup = topups.get(app.conn, callback_data.id)
    if topup is None:
        await query.answer(tr("active.gone"), show_alert=True)
        return
    sale = Sale(cfg.general.sale)
    points = charts.load(app.conn, topup.id, sale)
    if not points:
        await query.answer(tr("active.not_priced"), show_alert=True)
        return
    await query.answer()
    labels = charts.Labels(
        title=title(tr, topup),
        listing=tr("charts.listing"),
        instant=tr("charts.instant"),
        goal=tr("charts.goal"),
        sellable=tr("charts.sellable"),
        prices=tr("charts.prices", sale=label(tr, "sales", sale)),
        revenue=tr("charts.revenue", currency=topup.wallet_currency),
    )
    png = await asyncio.to_thread(charts.render, points, labels, sale, _goal(app, topup, sale), topup.sellable_at)
    await query.bot.send_photo(
        query.from_user.id, BufferedInputFile(png, filename=f"topup_{topup.id}.png"), caption=title(tr, topup)
    )


async def on_sold(query: CallbackQuery, callback_data: ActiveCb, state: FSMContext, app: App, tr: Translator) -> None:
    topup = topups.get(app.conn, callback_data.id)
    if topup is None or topup.status not in topups.ACTIVE:
        await query.answer(tr("active.gone"), show_alert=True)
        return
    await query.answer()
    await state.set_state(ActiveForm.received)
    await state.update_data(topup_id=topup.id)
    asked = await query.bot.send_message(
        query.from_user.id,
        tr("active.ask_received", currency=topup.wallet_currency),
        reply_markup=keyboards.single(tr("active.skip_button"), ActiveCb(action="skip", id=topup.id).pack()),
    )
    await trash(state, asked)


async def _close(bot: Bot, chat_id: int, state: FSMContext, app: App, tr: Translator, topup_id: int, received):
    topup = topups.get(app.conn, topup_id)
    await reset(bot, chat_id, state)
    if topup is None or not topups.close(app.conn, topup_id, received):
        await bot.send_message(chat_id, tr("active.gone"))
        return
    text = tr("active.closed", title=title(tr, topup))
    if received is not None:
        text += "\n" + tr("active.closed_received", amount=money(received, topup.wallet_currency))
    await bot.send_message(chat_id, text)


async def on_received(message: Message, state: FSMContext, bot: Bot, app: App, tr: Translator) -> None:
    await trash(state, message)
    amount = parse_money(message.text or "")
    if amount is None:
        await sweep(bot, message.chat.id, state)
        asked = await message.answer(tr("active.bad_received"))
        await trash(state, asked)
        return
    data = await state.get_data()
    await _close(bot, message.chat.id, state, app, tr, data["topup_id"], amount)


async def on_skip(
    query: CallbackQuery, callback_data: ActiveCb, state: FSMContext, bot: Bot, app: App, tr: Translator
) -> None:
    await query.answer()
    await _close(bot, query.from_user.id, state, app, tr, callback_data.id, None)


def make_router() -> Router:
    router = Router(name="active")
    router.message.register(cmd_active, Command("active"))
    router.message.register(on_received, ActiveForm.received, F.text)
    router.callback_query.register(on_refresh, ActiveCb.filter(F.action == "refresh"))
    router.callback_query.register(on_sold, ActiveCb.filter(F.action == "sold"))
    router.callback_query.register(on_skip, ActiveCb.filter(F.action == "skip"))
    router.callback_query.register(on_chart, ActiveCb.filter(F.action == "chart"))
    return router


def last_summary_hour(now: datetime, hour: int) -> datetime:
    """The latest moment at `hour`:00 UTC not after `now`: the summary is due one day after it."""
    at = now.replace(hour=hour % 24, minute=0, second=0, microsecond=0)
    return at if at <= now else at - timedelta(days=1)


def tasks(app: App, bot: Bot) -> list[Task]:
    cfg = app.cfg()
    track = tracker.Tracker(app.conn, app.steam, app.cfg)

    async def send(text: str) -> None:
        for part in split(text):
            await bot.send_message(app.owner_id, part)

    async def track_job() -> str:
        events = await track.run()
        cfg = app.cfg()
        tr = translator(cfg.general.language)
        for event in events:
            await send(event_text(tr, cfg, event))
        return f"{len(topups.active(app.conn))} active, {len(events)} messages"

    async def summary_job() -> str:
        cfg = app.cfg()
        text = summary(translator(cfg.general.language), app, cfg)
        if text:
            await send(text)
        return "sent" if text else "nothing active"

    hour = cfg.intervals.daily_summary_hour
    return [
        Task(
            "tracker",
            timedelta(minutes=cfg.intervals.tracker),
            track_job,
            lambda: tracker.last_pass(app.conn),
        ),
        Task("tracker_summary", timedelta(days=1), summary_job, lambda: last_summary_hour(track.now(), hour)),
    ]
