"""/topup: amount and mode, the plan with links, buttons "Bought", "Recalculate", "Another profile".

/topup                    asks: receive or spend, then the amount
/topup 220                receive 220 in the wallet currency
/topup 220 USD
/topup spend 15000 RUB    spend 15 000 ₽ (also: потратить 15000)
"""

import asyncio
import logging
import re
import time
from contextlib import suppress
from html import escape

import httpx
from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandObject
from aiogram.filters.callback_data import CallbackData
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from steam_topup import fx, topups
from steam_topup.bot import keyboards
from steam_topup.bot.cleanup import reset, sweep, trash
from steam_topup.bot.context import App
from steam_topup.bot.format import label, plan_text, split, when
from steam_topup.commands.plan import parse_amount
from steam_topup.config import Config
from steam_topup.i18n import Translator
from steam_topup.models import Mode, Sale, TopupStatus
from steam_topup.planner import PlanError, Request, make_plan
from steam_topup.settings import is_pay_currency
from steam_topup.steam.client import SteamError
from steam_topup.steam.market import CURRENCY_CODES

log = logging.getLogger(__name__)

COMMANDS = ("topup",)
ORDER = 10  # first in the command menu
PROGRESS_EVERY = 10.0  # seconds between edits of the "working" message

SPEND_WORDS = {"spend", "потратить", "трачу", "-s"}
RECEIVE_WORDS = {"receive", "get", "получить"}
SYMBOLS = {"$": "USD", "€": "EUR", "₽": "RUB", "£": "GBP", "₸": "KZT", "₴": "UAH"}
_AMOUNT = re.compile(r"(?P<pre>[$€₽£₸₴])?\s*(?P<amount>\d[\d\s.,]*?)\s*(?P<cur>[A-Za-z]{3}|[$€₽£₸₴])?")


class TopupForm(StatesGroup):
    amount = State()


class TopupCb(CallbackData, prefix="tp"):
    action: str  # mode, bought, redo, profiles, profile, back
    id: int = 0
    value: str = ""


def parse_request(text: str, mode: Mode | None = None) -> tuple[Mode, int, str | None]:
    """ "spend 15 000 RUB" -> (SPEND, 1500000, "RUB"). The mode word wins over `mode`; RECEIVE when neither."""
    words = text.split()
    if words and words[0].lower() in SPEND_WORDS:
        mode, words = Mode.SPEND, words[1:]
    elif words and words[0].lower() in RECEIVE_WORDS:
        mode, words = Mode.RECEIVE, words[1:]
    match = _AMOUNT.fullmatch(" ".join(words))
    if not match:
        raise ValueError(text)
    if match["pre"] and match["cur"]:
        raise ValueError(text)
    symbol = match["pre"] or match["cur"]
    currency = SYMBOLS.get(symbol, symbol.upper()) if symbol else None
    return mode or Mode.RECEIVE, parse_amount(match["amount"]), currency


def check_currency(mode: Mode, currency: str) -> bool:
    """Receive: the amount goes to the wallet, so Steam has to know the currency. Spend: any currency code."""
    return currency in CURRENCY_CODES if mode is Mode.RECEIVE else is_pay_currency(currency)


def actions(tr: Translator, topup_id: int) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.row(keyboards.button(tr("topup.bought_button"), TopupCb(action="bought", id=topup_id).pack()))
    kb.row(
        keyboards.button(tr("topup.redo_button"), TopupCb(action="redo", id=topup_id).pack()),
        keyboards.button(tr("topup.profile_button"), TopupCb(action="profiles", id=topup_id).pack()),
    )
    return kb.as_markup()


class Progress:
    """Keeps the "working" message alive: the latest step of the planner and the time spent, every few seconds."""

    def __init__(self, message: Message, header: str, every: float = PROGRESS_EVERY) -> None:
        self.message = message
        self.header = header
        self.every = every
        self.step = ""
        self.started = time.monotonic()

    def update(self, step: str) -> None:
        self.step = step

    def render(self) -> str:
        seconds = int(time.monotonic() - self.started)
        text = f"{self.header}\n⏱ {seconds // 60}:{seconds % 60:02d}"
        return f"{text}\n<i>{escape(self.step)}</i>" if self.step else text

    async def run(self) -> None:
        while True:
            await asyncio.sleep(self.every)
            with suppress(TelegramAPIError):
                await self.message.edit_text(self.render())


async def run_plan(
    bot: Bot,
    app: App,
    cfg: Config,
    tr: Translator,
    chat_id: int,
    req: Request,
) -> int | None:
    """Make a plan and send it. Returns the id of the stored top-up, None when there is no plan."""
    if app.plan_lock.locked():
        await bot.send_message(chat_id, tr("topup.busy"))
        return None
    async with app.plan_lock:
        header = tr("topup.working", profile=escape(label(tr, "profiles", req.profile)))
        status = await bot.send_message(chat_id, header)
        progress = Progress(status, header)
        ticker = asyncio.create_task(progress.run())
        try:
            result = await make_plan(req, cfg, app.conn, app.steam, app.http, progress=progress.update)
        except (PlanError, SteamError, fx.FxError, httpx.HTTPError) as e:
            await _replace(status, tr("topup.failed", error=escape(str(e) or type(e).__name__)))
            return None
        except Exception:
            log.exception("plan failed")
            await _replace(status, tr("topup.crashed"))
            return None
        finally:
            ticker.cancel()
        topup_id = topups.save_plan(app.conn, result.plan) if result.plan else None
        parts = split(plan_text(tr, result))
        with suppress(TelegramAPIError):
            await status.delete()
        for n, part in enumerate(parts, start=1):
            markup = actions(tr, topup_id) if topup_id and n == len(parts) else None
            await bot.send_message(chat_id, part, reply_markup=markup)
        return topup_id


async def _replace(message: Message, text: str) -> None:
    try:
        await message.edit_text(text)
    except TelegramAPIError:
        await message.answer(text)


def _request(cfg: Config, mode: Mode, amount: int, currency: str | None, profile: str | None = None) -> Request:
    wallet, pay = cfg.general.wallet_currency, cfg.general.pay_currency
    currency = currency or (wallet if mode is Mode.RECEIVE else pay)
    return Request(
        mode=mode,
        amount=amount,
        currency=currency,
        wallet=wallet,
        pay=pay if mode is Mode.RECEIVE else currency,
        profile=profile or cfg.general.default_profile,
        sale=Sale(cfg.general.sale),
    )


def _repeat(cfg: Config, topup: topups.Topup, profile: str) -> Request:
    """The same top-up again with another profile, sold the way the settings say now."""
    return Request(
        mode=topup.mode,
        amount=topup.target,
        currency=topup.target_currency,
        wallet=topup.wallet_currency,
        pay=topup.pay_currency,
        profile=profile,
        sale=Sale(cfg.general.sale),
    )


def read_request(cfg: Config, tr: Translator, text: str, mode: Mode | None) -> Request | str:
    """The request from the text of an amount, or the error to answer with."""
    try:
        mode, amount, currency = parse_request(text, mode)
    except ValueError:
        return tr("topup.bad_amount")
    if currency and not check_currency(mode, currency):
        return tr("topup.bad_currency", currency=escape(currency))
    return _request(cfg, mode, amount, currency)


async def cmd_topup(
    message: Message, command: CommandObject, state: FSMContext, bot: Bot, app: App, cfg: Config, tr: Translator
) -> None:
    await reset(bot, message.chat.id, state)
    if command.args:
        req = read_request(cfg, tr, command.args, None)
        if isinstance(req, str):
            await message.answer(req)
        else:
            await run_plan(bot, app, cfg, tr, message.chat.id, req)
        return
    kb = InlineKeyboardBuilder()
    kb.row(
        keyboards.button(tr("topup.mode_receive"), TopupCb(action="mode", value=Mode.RECEIVE).pack()),
        keyboards.button(tr("topup.mode_spend"), TopupCb(action="mode", value=Mode.SPEND).pack()),
    )
    await trash(state, await message.answer(tr("topup.ask_mode"), reply_markup=kb.as_markup()))


async def on_mode(
    query: CallbackQuery, callback_data: TopupCb, state: FSMContext, bot: Bot, cfg: Config, tr: Translator
) -> None:
    mode = Mode(callback_data.value)
    await query.answer()
    await sweep(bot, query.from_user.id, state)
    await state.set_state(TopupForm.amount)
    await state.update_data(mode=mode.value)
    if mode is Mode.RECEIVE:
        text = tr("topup.ask_receive", currency=cfg.general.wallet_currency)
    else:
        text = tr("topup.ask_spend", currency=cfg.general.pay_currency)
    await trash(state, await bot.send_message(query.from_user.id, text))


async def on_amount(message: Message, state: FSMContext, bot: Bot, app: App, cfg: Config, tr: Translator) -> None:
    data = await state.get_data()
    await trash(state, message)
    req = read_request(cfg, tr, message.text or "", Mode(data.get("mode", Mode.RECEIVE)))
    if isinstance(req, str):
        await trash(state, await message.answer(req))  # the state stays: the next message is another try
        return
    await reset(bot, message.chat.id, state)
    await run_plan(bot, app, cfg, tr, message.chat.id, req)


async def on_bought(query: CallbackQuery, callback_data: TopupCb, app: App, cfg: Config, tr: Translator) -> None:
    topup = topups.get(app.conn, callback_data.id)
    if topup is None:
        await query.answer(tr("topup.gone"), show_alert=True)
        return
    if not topups.mark_bought(app.conn, topup.id, cfg.steam.trade_protection_days):
        await query.answer(tr("topup.already_bought"))
        return
    topup = topups.get(app.conn, topup.id)
    await query.answer()
    if isinstance(query.message, Message):
        with suppress(TelegramAPIError):
            await query.message.edit_reply_markup(reply_markup=None)
    assert topup is not None and topup.sellable_at is not None
    await query.bot.send_message(query.from_user.id, tr("topup.bought", at=when(topup.sellable_at)))


async def on_redo(query: CallbackQuery, callback_data: TopupCb, bot: Bot, app: App, cfg: Config, tr: Translator):
    topup = topups.get(app.conn, callback_data.id)
    if topup is None:
        await query.answer(tr("topup.gone"), show_alert=True)
        return
    profile = callback_data.value or topup.profile
    if profile not in cfg.profiles:
        await query.answer(tr("topup.gone"), show_alert=True)
        return
    await query.answer()
    if callback_data.action == "profile" and isinstance(query.message, Message):
        with suppress(TelegramAPIError):
            await query.message.edit_reply_markup(reply_markup=_still_open(tr, topup))
    await run_plan(bot, app, cfg, tr, query.from_user.id, _repeat(cfg, topup, profile))


def _still_open(tr: Translator, topup: topups.Topup) -> InlineKeyboardMarkup | None:
    return actions(tr, topup.id) if topup.status is TopupStatus.PLANNED else None


async def on_profiles(query: CallbackQuery, callback_data: TopupCb, app: App, cfg: Config, tr: Translator) -> None:
    topup = topups.get(app.conn, callback_data.id)
    if topup is None or not isinstance(query.message, Message):
        await query.answer(tr("topup.gone"), show_alert=True)
        return
    await query.answer()
    kb = keyboards.profiles(
        tr, cfg, lambda p: TopupCb(action="profile", id=topup.id, value=p).pack(), current=topup.profile
    )
    kb.row(keyboards.button(tr("common.back"), TopupCb(action="back", id=topup.id).pack()))
    with suppress(TelegramAPIError):
        await query.message.edit_reply_markup(reply_markup=kb.as_markup())


async def on_back(query: CallbackQuery, callback_data: TopupCb, app: App, tr: Translator) -> None:
    topup = topups.get(app.conn, callback_data.id)
    await query.answer()
    if topup is not None and isinstance(query.message, Message):
        with suppress(TelegramAPIError):
            await query.message.edit_reply_markup(reply_markup=_still_open(tr, topup))


def make_router() -> Router:
    router = Router(name="topup")
    router.message.register(cmd_topup, Command("topup"))
    router.message.register(on_amount, TopupForm.amount, F.text, ~F.text.startswith("/"))
    router.callback_query.register(on_mode, TopupCb.filter(F.action == "mode"))
    router.callback_query.register(on_bought, TopupCb.filter(F.action == "bought"))
    router.callback_query.register(on_redo, TopupCb.filter(F.action.in_({"redo", "profile"})))
    router.callback_query.register(on_profiles, TopupCb.filter(F.action == "profiles"))
    router.callback_query.register(on_back, TopupCb.filter(F.action == "back"))
    return router
