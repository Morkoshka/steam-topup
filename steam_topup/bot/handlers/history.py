"""/history: the latest bought top-ups with what was paid and what arrived; /stats: totals, markets, items; CSV."""

from datetime import UTC, datetime
from html import escape

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.filters.callback_data import CallbackData
from aiogram.fsm.context import FSMContext
from aiogram.types import BufferedInputFile, CallbackQuery, InlineKeyboardMarkup, Message

from steam_topup import stats, topups
from steam_topup.bot import keyboards
from steam_topup.bot.cleanup import reset
from steam_topup.bot.context import App
from steam_topup.bot.format import label, money, percent, split
from steam_topup.bot.handlers.active import title
from steam_topup.config import Config
from steam_topup.i18n import Translator
from steam_topup.models import Sale, TopupStatus

COMMANDS = ("history", "stats")
ORDER = 25  # after /active
FEATURE = "history"  # the commands are in the menu only while the feature is on

SHOWN = 10  # top-ups in /history; the CSV has all of them


class HistoryCb(CallbackData, prefix="hs"):
    action: str  # csv; clear: ask to clear; clear_yes, clear_no


def _day(at: datetime | None) -> str:
    return at.astimezone(UTC).strftime("%d.%m.%Y") if at else "-"


def entry(tr: Translator, rec: stats.Record) -> str:
    t = rec.topup
    markets = ", ".join(label(tr, "markets", m) for m in rec.markets)
    lines = [
        f"<b>{title(tr, t)}</b> · {escape(label(tr, 'profiles', t.profile))}",
        tr(
            "history.dates_closed" if t.status is TopupStatus.CLOSED else "history.dates_active",
            bought=_day(t.bought_at),
            closed=_day(t.closed_at),
        ),
        tr("history.spent", amount=money(rec.spent, t.pay_currency), markets=markets),
    ]
    if rec.received is not None:
        lines.append(tr("history.received", amount=money(rec.received, t.wallet_currency), profit=percent(rec.profit)))
        if rec.saved is not None:
            lines.append(tr("history.saved", amount=money(rec.saved, t.pay_currency)))
    elif t.status is TopupStatus.CLOSED:
        lines.append(tr("history.not_told", amount=money(rec.expected, t.wallet_currency)))
    else:
        lines.append(tr("history.expected", amount=money(rec.expected, t.wallet_currency)))
    items = ", ".join(f"{escape(i.market_hash_name)} ×{i.qty}" for i in rec.items)
    lines.append(tr("history.items", items=items))
    return "\n".join(lines)


def history_text(tr: Translator, records: list[stats.Record], total: int) -> str:
    if not records:
        return tr("history.none")
    head = tr("history.title", shown=len(records), total=total)
    return "\n\n".join([head, *(entry(tr, r) for r in records)])


def stats_text(tr: Translator, s: stats.Summary) -> str:
    lines = [tr("stats.title")]
    if not s.totals:
        lines += ["", tr("stats.none", active=s.active)]
        return "\n".join(lines)
    for t in s.totals:
        lines += [
            "",
            tr("stats.closed", closed=t.closed, told=t.told, active=s.active),
        ]
        if t.told:
            lines += [
                tr("stats.spent", spent=money(t.spent, t.pay_currency), received=money(t.received, t.wallet_currency)),
                tr("stats.profit", profit=f"<b>{percent(t.profit)}</b>"),
                tr("stats.saved", amount=money(t.saved, t.pay_currency)),
            ]
        else:
            lines.append(tr("stats.not_told"))
    if s.markets:
        lines += ["", tr("stats.markets")]
        for m in s.markets:
            lines.append(tr("stats.rated", name=label(tr, "markets", m.name), count=m.count, profit=percent(m.profit)))
    if s.items:
        lines += ["", tr("stats.items")]
        for i in s.items:
            lines.append(tr("stats.rated", name=escape(i.name), count=i.count, profit=percent(i.profit)))
    return "\n".join(lines)


def buttons(tr: Translator) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [keyboards.button(tr("history.csv_button"), HistoryCb(action="csv").pack())],
            [keyboards.button(tr("history.clear_button"), HistoryCb(action="clear").pack())],
        ]
    )


async def _answer(message: Message, text: str, tr: Translator) -> None:
    parts = split(text)
    for n, part in enumerate(parts, start=1):
        await message.answer(part, reply_markup=buttons(tr) if n == len(parts) else None)


async def cmd_history(message: Message, state: FSMContext, bot: Bot, app: App, cfg: Config, tr: Translator) -> None:
    await reset(bot, message.chat.id, state)
    if not cfg.features.history:
        await message.answer(tr("history.off"))
        return
    sale = Sale(cfg.general.sale)
    records = stats.history(app.conn, sale, SHOWN)
    if not records:
        await message.answer(tr("history.none"))
        return
    await _answer(message, history_text(tr, records, len(stats.history(app.conn, sale))), tr)


async def cmd_stats(message: Message, state: FSMContext, bot: Bot, app: App, cfg: Config, tr: Translator) -> None:
    await reset(bot, message.chat.id, state)
    if not cfg.features.history:
        await message.answer(tr("history.off"))
        return
    await _answer(message, stats_text(tr, stats.summary(app.conn, Sale(cfg.general.sale))), tr)


async def on_csv(query: CallbackQuery, bot: Bot, app: App, cfg: Config, tr: Translator) -> None:
    if not cfg.features.history:
        await query.answer(tr("history.off"), show_alert=True)
        return
    await query.answer()
    records = stats.history(app.conn, Sale(cfg.general.sale))
    name = f"steam_topup_{datetime.now(UTC):%Y-%m-%d}.csv"
    await bot.send_document(
        query.from_user.id,
        BufferedInputFile(stats.to_csv(records), filename=name),
        caption=tr("history.csv_caption", count=len(records)),
    )


async def on_clear(query: CallbackQuery, callback_data: HistoryCb, app: App, cfg: Config, tr: Translator) -> None:
    """Clearing the history: a confirmation first, it cannot be undone."""
    if not cfg.features.history:
        await query.answer(tr("history.off"), show_alert=True)
        return
    await query.answer()
    if not isinstance(query.message, Message):
        return
    if callback_data.action == "clear":
        count = topups.count_closed(app.conn)
        if not count:
            await query.message.answer(tr("history.clear_nothing"))
            return
        markup = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    keyboards.button(tr("history.clear_yes"), HistoryCb(action="clear_yes").pack()),
                    keyboards.button(tr("history.clear_no"), HistoryCb(action="clear_no").pack()),
                ]
            ]
        )
        await query.message.answer(tr("history.clear_ask", count=count), reply_markup=markup)
    elif callback_data.action == "clear_yes":
        count = topups.clear_closed(app.conn)
        await query.message.edit_text(tr("history.cleared", count=count))
    else:
        await query.message.edit_text(tr("help.cancelled"))


def make_router() -> Router:
    router = Router(name="history")
    router.message.register(cmd_history, Command("history"))
    router.message.register(cmd_stats, Command("stats"))
    router.callback_query.register(on_csv, HistoryCb.filter(F.action == "csv"))
    router.callback_query.register(on_clear, HistoryCb.filter(F.action.in_({"clear", "clear_yes", "clear_no"})))
    return router
