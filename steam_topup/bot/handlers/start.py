"""/start: the setup wizard. Language, Steam profile, wallet and payment currencies, profile, markets.

Every answer is stored at once, so a wizard left halfway keeps what was answered; /settings changes it later.
"""

from contextlib import suppress
from html import escape

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import CommandStart
from aiogram.filters.callback_data import CallbackData
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

from steam_topup import settings
from steam_topup.bot import keyboards
from steam_topup.bot.app import set_commands
from steam_topup.bot.context import App
from steam_topup.bot.format import label
from steam_topup.config import Config
from steam_topup.i18n import Translator, translator
from steam_topup.steam import profile as steam_profile
from steam_topup.steam.market import CURRENCY_CODES

COMMANDS = ("start",)


class Wizard(StatesGroup):
    language = State()
    steam = State()
    wallet = State()
    pay = State()
    profile = State()
    markets = State()


class WizCb(CallbackData, prefix="wz"):
    step: str  # lang, steam_skip, wallet, pay, profile, market, done
    value: str = ""


def _now(app: App) -> tuple[Config, Translator]:
    """Config and texts after a change: the ones the middleware gave are from before it."""
    cfg = app.cfg()
    return cfg, translator(cfg.general.language)


async def _drop_keyboard(query: CallbackQuery) -> None:
    if isinstance(query.message, Message):
        with suppress(TelegramAPIError):
            await query.message.edit_reply_markup(reply_markup=None)


async def cmd_start(message: Message, state: FSMContext, cfg: Config, tr: Translator) -> None:
    await state.set_state(Wizard.language)
    kb = keyboards.languages(lambda v: WizCb(step="lang", value=v).pack(), cfg.general.language)
    await message.answer(tr("start.welcome"), reply_markup=kb.as_markup())


async def on_language(query: CallbackQuery, callback_data: WizCb, state: FSMContext, bot: Bot, app: App) -> None:
    try:
        settings.put(app.conn, "general.language", callback_data.value, app.config)
    except settings.SettingsError:
        await query.answer()
        return
    await query.answer()
    await _drop_keyboard(query)
    await set_commands(bot, app)
    await ask_steam(bot, app, state)


async def ask_steam(bot: Bot, app: App, state: FSMContext) -> None:
    _, tr = _now(app)
    await state.set_state(Wizard.steam)
    skip = keyboards.single(tr("start.skip"), WizCb(step="steam_skip").pack())
    await bot.send_message(app.owner_id, tr("start.ask_steam"), reply_markup=skip)


async def on_steam(message: Message, state: FSMContext, bot: Bot, app: App, tr: Translator) -> None:
    try:
        id64 = await steam_profile.resolve(app.http, message.text or "")
    except steam_profile.ProfileError as e:
        await message.answer(tr("start.bad_steam", error=escape(str(e))))
        return
    settings.put(app.conn, settings.STEAM_ID, id64)
    await message.answer(tr("start.steam_ok", url=steam_profile.profile_url(id64)))
    await ask_wallet(bot, app, state)


async def on_steam_skip(query: CallbackQuery, state: FSMContext, bot: Bot, app: App) -> None:
    await query.answer()
    await _drop_keyboard(query)
    await ask_wallet(bot, app, state)


async def ask_wallet(bot: Bot, app: App, state: FSMContext) -> None:
    cfg, tr = _now(app)
    await state.set_state(Wizard.wallet)
    kb = keyboards.currencies(
        keyboards.WALLET_CURRENCIES, lambda v: WizCb(step="wallet", value=v).pack(), cfg.general.wallet_currency
    )
    await bot.send_message(app.owner_id, tr("start.ask_wallet"), reply_markup=kb.as_markup())


async def ask_pay(bot: Bot, app: App, state: FSMContext) -> None:
    cfg, tr = _now(app)
    await state.set_state(Wizard.pay)
    kb = keyboards.currencies(
        keyboards.PAY_CURRENCIES, lambda v: WizCb(step="pay", value=v).pack(), cfg.general.pay_currency
    )
    await bot.send_message(app.owner_id, tr("start.ask_pay"), reply_markup=kb.as_markup())


async def ask_profile(bot: Bot, app: App, state: FSMContext) -> None:
    cfg, tr = _now(app)
    await state.set_state(Wizard.profile)
    kb = keyboards.profiles(tr, cfg, lambda v: WizCb(step="profile", value=v).pack(), cfg.general.default_profile)
    await bot.send_message(app.owner_id, tr("start.ask_profile"), reply_markup=kb.as_markup())


def _markets_keyboard(app: App):
    cfg, tr = _now(app)
    kb = keyboards.markets(
        tr, cfg, lambda m: WizCb(step="market", value=m).pack(), settings.available_markets(app.config)
    )
    kb.row(keyboards.button(tr("start.done_button"), WizCb(step="done").pack()))
    return kb.as_markup()


async def ask_markets(bot: Bot, app: App, state: FSMContext) -> None:
    _, tr = _now(app)
    await state.set_state(Wizard.markets)
    await bot.send_message(app.owner_id, tr("start.ask_markets"), reply_markup=_markets_keyboard(app))


async def _currency(code: str, key: str, state: FSMContext, bot: Bot, app: App, answer) -> None:
    """Store a currency from a button or a typed code, then the next step; on a bad code ask again."""
    code = code.strip().upper()
    valid = code in CURRENCY_CODES if key == "general.wallet_currency" else settings.is_pay_currency(code)
    _, tr = _now(app)
    if not valid:
        await answer(tr("start.bad_currency", currency=escape(code)))
        return
    settings.put(app.conn, key, code, app.config)
    if key == "general.wallet_currency":
        await ask_pay(bot, app, state)
    else:
        await ask_profile(bot, app, state)


async def on_wallet(query: CallbackQuery, callback_data: WizCb, state: FSMContext, bot: Bot, app: App) -> None:
    await query.answer()
    await _drop_keyboard(query)
    await _currency(
        callback_data.value, "general.wallet_currency", state, bot, app, lambda t: bot.send_message(app.owner_id, t)
    )


async def on_wallet_text(message: Message, state: FSMContext, bot: Bot, app: App) -> None:
    await _currency(message.text or "", "general.wallet_currency", state, bot, app, message.answer)


async def on_pay(query: CallbackQuery, callback_data: WizCb, state: FSMContext, bot: Bot, app: App) -> None:
    await query.answer()
    await _drop_keyboard(query)
    await _currency(
        callback_data.value, "general.pay_currency", state, bot, app, lambda t: bot.send_message(app.owner_id, t)
    )


async def on_pay_text(message: Message, state: FSMContext, bot: Bot, app: App) -> None:
    await _currency(message.text or "", "general.pay_currency", state, bot, app, message.answer)


async def on_profile(query: CallbackQuery, callback_data: WizCb, state: FSMContext, bot: Bot, app: App) -> None:
    if callback_data.value not in app.config.profiles:
        await query.answer()
        return
    settings.put(app.conn, "general.default_profile", callback_data.value, app.config)
    await query.answer()
    await _drop_keyboard(query)
    await ask_markets(bot, app, state)


async def on_market(query: CallbackQuery, callback_data: WizCb, app: App, tr: Translator) -> None:
    if callback_data.value not in settings.available_markets(app.config):
        await query.answer()
        return
    if not settings.toggle_market(app.config, app.conn, callback_data.value):
        await query.answer(tr("settings.last_market"), show_alert=True)
        return
    await query.answer()
    if isinstance(query.message, Message):
        with suppress(TelegramAPIError):
            await query.message.edit_reply_markup(reply_markup=_markets_keyboard(app))


async def on_done(query: CallbackQuery, state: FSMContext, bot: Bot, app: App) -> None:
    await query.answer()
    await _drop_keyboard(query)
    await state.clear()
    settings.put(app.conn, settings.SETUP_DONE, True)
    cfg, tr = _now(app)
    markets = ", ".join(label(tr, "markets", m) for m in settings.enabled_markets(cfg))
    await bot.send_message(
        app.owner_id,
        tr(
            "start.done",
            wallet=cfg.general.wallet_currency,
            pay=cfg.general.pay_currency,
            profile=escape(label(tr, "profiles", cfg.general.default_profile)),
            markets=escape(markets),
        ),
    )


def make_router() -> Router:
    router = Router(name="start")
    text = F.text & ~F.text.startswith("/")
    router.message.register(cmd_start, CommandStart())
    router.callback_query.register(on_language, WizCb.filter(F.step == "lang"))
    router.message.register(on_steam, Wizard.steam, text)
    router.callback_query.register(on_steam_skip, WizCb.filter(F.step == "steam_skip"))
    router.callback_query.register(on_wallet, WizCb.filter(F.step == "wallet"))
    router.message.register(on_wallet_text, Wizard.wallet, text)
    router.callback_query.register(on_pay, WizCb.filter(F.step == "pay"))
    router.message.register(on_pay_text, Wizard.pay, text)
    router.callback_query.register(on_profile, WizCb.filter(F.step == "profile"))
    router.callback_query.register(on_market, WizCb.filter(F.step == "market"))
    router.callback_query.register(on_done, WizCb.filter(F.step == "done"))
    return router
