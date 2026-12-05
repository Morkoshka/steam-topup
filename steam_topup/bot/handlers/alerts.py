"""/alerts: rules of deal alerts ("target $220, balanced profile, tell me at +35%"), and the periodic check.

A rule is added in one line, "220 USD 35%" or "spend 15000 RUB 30%", then its profile by buttons. The check runs
every `[intervals].deals` minutes in the scheduler of `run` (deals.py); an alert is the plan itself, stored like one
from /topup, with the same buttons.
"""

import logging
import re
from contextlib import suppress
from datetime import timedelta
from html import escape

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command
from aiogram.filters.callback_data import CallbackData
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from steam_topup import deals, topups
from steam_topup.bot import keyboards
from steam_topup.bot.cleanup import reset, trash
from steam_topup.bot.context import App
from steam_topup.bot.format import duration, label, money, percent, plan_text, split, when
from steam_topup.bot.handlers.topup import actions, check_currency, parse_request
from steam_topup.config import Config
from steam_topup.i18n import Translator, translator
from steam_topup.models import Mode
from steam_topup.scheduler import Task

log = logging.getLogger(__name__)

COMMANDS = ("alerts",)
ORDER = 30
FEATURE = "deal_alerts"  # the command is in the menu only while the feature is on

_PERCENT = re.compile(r"\+?\s*(\d+(?:[.,]\d+)?)\s*%")
MAX_PROFIT = 10.0  # +1000%: anything above is a typo


class AlertForm(StatesGroup):
    rule = State()


class AlertCb(CallbackData, prefix="al"):
    action: str  # add, profile, toggle, delete
    id: int = 0
    value: str = ""


def parse_rule(text: str) -> tuple[Mode, int, str | None, float]:
    """ "220 USD 35%" -> (RECEIVE, 22000, "USD", 0.35); "spend 15000 RUB +30%" -> (SPEND, ...). ValueError if not."""
    found = _PERCENT.findall(text)
    if len(found) != 1:
        raise ValueError(text)
    share = float(found[0].replace(",", ".")) / 100
    if not 0 < share <= MAX_PROFIT:
        raise ValueError(text)
    mode, amount, currency = parse_request(_PERCENT.sub(" ", text).strip())
    return mode, amount, currency, share


def title(tr: Translator, rule: deals.Rule) -> str:
    key = "plan.title_receive" if rule.mode is Mode.RECEIVE else "plan.title_spend"
    return tr(key, amount=money(rule.target, rule.target_currency))


def text(tr: Translator, app: App, cfg: Config) -> str:
    found = deals.rules(app.conn)
    lines = [tr("alerts.title")]
    if not found:
        lines += ["", tr("alerts.empty")]
    for rule in found:
        line = tr(
            "alerts.rule",
            n=rule.id,
            title=title(tr, rule),
            profile=escape(label(tr, "profiles", rule.profile)),
            profit=percent(rule.min_profit),
            cooldown=duration(tr, rule.cooldown_minutes / 1440),
        )
        if not rule.enabled:
            line += "\n" + tr("alerts.paused")
        if rule.last_sent:
            line += "\n" + tr("alerts.last", at=when(rule.last_sent))
        lines += ["", line]
    lines += ["", tr("alerts.how", every=duration(tr, cfg.intervals.deals / 1440))]
    return "\n".join(lines)


def keyboard(tr: Translator, app: App) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    for rule in deals.rules(app.conn):
        switch = "alerts.pause_button" if rule.enabled else "alerts.resume_button"
        kb.row(
            keyboards.button(tr(switch, n=rule.id), AlertCb(action="toggle", id=rule.id).pack()),
            keyboards.button(tr("alerts.delete_button", n=rule.id), AlertCb(action="delete", id=rule.id).pack()),
        )
    kb.row(keyboards.button(tr("alerts.add_button"), AlertCb(action="add").pack()))
    return kb.as_markup()


async def _redraw(bot: Bot, chat_id: int, message_id: int | None, app: App, cfg: Config, tr: Translator) -> None:
    """The rules in the message they were shown in, or in a new one when it cannot be edited."""
    if message_id is not None:
        with suppress(TelegramAPIError):
            await bot.edit_message_text(
                text(tr, app, cfg), chat_id=chat_id, message_id=message_id, reply_markup=keyboard(tr, app)
            )
            return
    await bot.send_message(chat_id, text(tr, app, cfg), reply_markup=keyboard(tr, app))


async def cmd_alerts(message: Message, state: FSMContext, bot: Bot, app: App, cfg: Config, tr: Translator) -> None:
    await reset(bot, message.chat.id, state)
    if not cfg.features.deal_alerts:
        await message.answer(tr("alerts.off"))
        return
    await message.answer(text(tr, app, cfg), reply_markup=keyboard(tr, app))


async def on_add(query: CallbackQuery, state: FSMContext, bot: Bot, cfg: Config, tr: Translator) -> None:
    await query.answer()
    await reset(bot, query.from_user.id, state)
    await state.set_state(AlertForm.rule)
    if isinstance(query.message, Message):
        await state.update_data(panel=query.message.message_id)
    asked = await bot.send_message(
        query.from_user.id, tr("alerts.ask", wallet=cfg.general.wallet_currency, pay=cfg.general.pay_currency)
    )
    await trash(state, asked)


async def on_rule_text(message: Message, state: FSMContext, cfg: Config, tr: Translator) -> None:
    await trash(state, message)
    try:
        mode, amount, currency, share = parse_rule(message.text or "")
    except ValueError:
        await trash(state, await message.answer(tr("alerts.bad_rule")))
        return
    if currency and not check_currency(mode, currency):
        await trash(state, await message.answer(tr("topup.bad_currency", currency=escape(currency))))
        return
    currency = currency or (cfg.general.wallet_currency if mode is Mode.RECEIVE else cfg.general.pay_currency)
    await state.update_data(rule={"mode": mode.value, "amount": amount, "currency": currency, "share": share})
    kb = keyboards.profiles(
        tr, cfg, lambda p: AlertCb(action="profile", value=p).pack(), cfg.general.default_profile
    ).as_markup()
    await trash(state, await message.answer(tr("alerts.ask_profile"), reply_markup=kb))


async def on_profile(
    query: CallbackQuery, callback_data: AlertCb, state: FSMContext, bot: Bot, app: App, cfg: Config, tr: Translator
) -> None:
    data = await state.get_data()
    rule = data.get("rule")
    if rule is None or callback_data.value not in cfg.profiles:
        await query.answer(tr("help.stale_button"), show_alert=True)
        return
    await query.answer()
    mode = Mode(rule["mode"])
    deals.add_rule(
        app.conn,
        mode,
        rule["amount"],
        rule["currency"],
        cfg.general.pay_currency if mode is Mode.RECEIVE else rule["currency"],
        callback_data.value,
        rule["share"],
        cfg.deals.cooldown_minutes,
    )
    await reset(bot, query.from_user.id, state)
    await _redraw(bot, query.from_user.id, data.get("panel"), app, cfg, tr)


async def on_change(query: CallbackQuery, callback_data: AlertCb, app: App, cfg: Config, tr: Translator) -> None:
    rule = deals.get_rule(app.conn, callback_data.id)
    if rule is None:
        await query.answer(tr("alerts.gone"), show_alert=True)
    elif callback_data.action == "toggle":
        deals.set_enabled(app.conn, rule.id, not rule.enabled)
        await query.answer()
    else:
        deals.delete_rule(app.conn, rule.id)
        await query.answer(tr("alerts.deleted", n=rule.id))
    message_id = query.message.message_id if isinstance(query.message, Message) else None
    await _redraw(query.bot, query.from_user.id, message_id, app, cfg, tr)


def make_router() -> Router:
    router = Router(name="alerts")
    router.message.register(cmd_alerts, Command("alerts"))
    router.message.register(on_rule_text, AlertForm.rule, F.text & ~F.text.startswith("/"))
    router.callback_query.register(on_add, AlertCb.filter(F.action == "add"))
    router.callback_query.register(on_profile, AlertCb.filter(F.action == "profile"))
    router.callback_query.register(on_change, AlertCb.filter(F.action.in_({"toggle", "delete"})))
    return router


def alert_text(tr: Translator, hit: deals.Hit) -> str:
    head = tr("alerts.hit", n=hit.rule.id, profit=percent(hit.profit), threshold=percent(hit.rule.min_profit))
    return f"{head}\n\n{plan_text(tr, hit.result)}"


async def send_hit(bot: Bot, app: App, tr: Translator, hit: deals.Hit) -> None:
    """The plan of an alert, stored as a planned top-up: "Bought" and the other buttons work as after /topup."""
    assert hit.result.plan is not None
    topup_id = topups.save_plan(app.conn, hit.result.plan)
    parts = split(alert_text(tr, hit))
    for n, part in enumerate(parts, start=1):
        await bot.send_message(app.owner_id, part, reply_markup=actions(tr, topup_id) if n == len(parts) else None)


def tasks(app: App, bot: Bot) -> list[Task]:
    async def job() -> str:
        cfg = app.cfg()
        if not cfg.features.deal_alerts:
            return "off"
        hits = await deals.run(app.conn, cfg, app.steam, app.http, lock=app.plan_lock)
        tr = translator(cfg.general.language)
        for hit in hits:
            await send_hit(bot, app, tr, hit)
        return f"{len(deals.rules(app.conn))} rules, {len(hits)} alerts"

    return [Task("deals", timedelta(minutes=app.config.intervals.deals), job, lambda: deals.last_pass(app.conn))]
