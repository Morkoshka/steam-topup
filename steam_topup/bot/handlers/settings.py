"""/settings: features and markets switched by buttons; language, currencies, profile and Steam profile changed."""

from contextlib import suppress
from html import escape

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command
from aiogram.filters.callback_data import CallbackData
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from steam_topup import settings
from steam_topup.bot import keyboards
from steam_topup.bot.app import set_commands
from steam_topup.bot.cleanup import reset, trash
from steam_topup.bot.context import App
from steam_topup.bot.format import label
from steam_topup.config import Config
from steam_topup.i18n import Translator, translator
from steam_topup.kinds import KINDS
from steam_topup.steam import profile as steam_profile
from steam_topup.steam.market import CURRENCY_CODES

COMMANDS = ("settings",)
ORDER = 20


class SettingsForm(StatesGroup):
    wallet = State()
    pay = State()
    steam = State()


class SetCb(CallbackData, prefix="st"):
    # feature, market: switch `value`; sale: switch how the items are sold;
    # kinds: open the kinds panel; kind: cycle the kind `value`; kind_share: cycle the preferred share;
    # language, wallet, pay, profile, steam: open the choice;
    # set_language, set_wallet, set_pay, set_profile: store `value`; steam_forget; back
    action: str
    value: str = ""


def _now(app: App) -> tuple[Config, Translator]:
    cfg = app.cfg()
    return cfg, translator(cfg.general.language)


def text(app: App) -> str:
    cfg, tr = _now(app)
    id64 = settings.get(app.conn, settings.STEAM_ID)
    steam = steam_profile.profile_url(id64) if id64 else tr("settings.steam_none")
    return tr(
        "settings.text",
        language=tr("language.name"),
        wallet=cfg.general.wallet_currency,
        pay=cfg.general.pay_currency,
        profile=escape(label(tr, "profiles", cfg.general.default_profile)),
        sale=label(tr, "sales", cfg.general.sale),
        kinds=kinds_summary(tr, cfg),
        steam=steam,
    )


def _share(share: float) -> str:
    return f"{share * 100:.0f}%"


def kinds_summary(tr: Translator, cfg: Config) -> str:
    """ "⭐ Cases (at least 80%) · 🚫 Stickers", "only Cases", "any"."""
    kinds = cfg.kinds

    def names(group: list[str]) -> str:
        return ", ".join(escape(label(tr, "kinds", k)) for k in KINDS if k in group)

    if kinds.preferred and kinds.preferred_share >= 1:
        return tr("settings.kinds_only", kinds=names(kinds.preferred))
    parts = []
    if kinds.preferred:
        parts.append(tr("settings.kinds_preferred", kinds=names(kinds.preferred), share=_share(kinds.preferred_share)))
    if kinds.excluded:
        parts.append(tr("settings.kinds_excluded", kinds=names(kinds.excluded)))
    return " · ".join(parts) or tr("settings.kinds_all")


def kinds_keyboard(app: App) -> InlineKeyboardMarkup:
    cfg, tr = _now(app)
    marks = {"allowed": "✅", "preferred": "⭐", "excluded": "🚫"}
    kb = InlineKeyboardBuilder()
    for k in KINDS:
        mark = marks[settings.kind_state(cfg, k)]
        kb.button(text=f"{mark} {label(tr, 'kinds', k)}", callback_data=SetCb(action="kind", value=k).pack())
    kb.adjust(2)
    if cfg.kinds.preferred:
        kb.row(
            keyboards.button(
                tr("settings.kinds_share_button", share=_share(cfg.kinds.preferred_share)),
                SetCb(action="kind_share").pack(),
            )
        )
    kb.row(keyboards.button(tr("common.back"), SetCb(action="back").pack()))
    return kb.as_markup()


def keyboard(app: App) -> InlineKeyboardMarkup:
    cfg, tr = _now(app)
    kb = InlineKeyboardBuilder()
    for feature in settings.FEATURES:
        on = getattr(cfg.features, feature)
        kb.row(
            keyboards.button(
                f"{keyboards.check(on)} {label(tr, 'features', feature)}", SetCb(action="feature", value=feature).pack()
            )
        )
    for m in settings.available_markets(app.config):
        on = cfg.markets[m].enabled
        kb.row(
            keyboards.button(f"{keyboards.check(on)} {label(tr, 'markets', m)}", SetCb(action="market", value=m).pack())
        )
    kb.row(
        keyboards.button(
            tr("settings.sale_button", sale=label(tr, "sales", cfg.general.sale)), SetCb(action="sale").pack()
        )
    )
    kb.row(keyboards.button(tr("settings.kinds_button"), SetCb(action="kinds").pack()))
    kb.row(
        keyboards.button(tr("settings.language_button"), SetCb(action="language").pack()),
        keyboards.button(tr("settings.profile_button"), SetCb(action="profile").pack()),
    )
    kb.row(
        keyboards.button(tr("settings.wallet_button"), SetCb(action="wallet").pack()),
        keyboards.button(tr("settings.pay_button"), SetCb(action="pay").pack()),
    )
    kb.row(keyboards.button(tr("settings.steam_button"), SetCb(action="steam").pack()))
    return kb.as_markup()


async def _show(query: CallbackQuery, app: App, body: str | None = None, markup: InlineKeyboardMarkup | None = None):
    """Redraw the settings message in place: the overview, or a choice when `body` is given."""
    if not isinstance(query.message, Message):
        return
    with suppress(TelegramAPIError):  # "message is not modified" when nothing changed
        await query.message.edit_text(body or text(app), reply_markup=markup or keyboard(app))


async def cmd_settings(message: Message, state: FSMContext, bot: Bot, app: App) -> None:
    await reset(bot, message.chat.id, state)
    await message.answer(text(app), reply_markup=keyboard(app))


async def on_feature(query: CallbackQuery, callback_data: SetCb, bot: Bot, app: App) -> None:
    if callback_data.value in settings.FEATURES:
        settings.toggle_feature(app.config, app.conn, callback_data.value)
    await query.answer()
    await _show(query, app)
    await set_commands(bot, app)  # a feature's commands leave the menu while it is off


async def on_sale(query: CallbackQuery, app: App) -> None:
    settings.toggle_sale(app.config, app.conn)
    await query.answer()
    await _show(query, app)


async def on_market(query: CallbackQuery, callback_data: SetCb, app: App, tr: Translator) -> None:
    if callback_data.value not in settings.available_markets(app.config):
        await query.answer()
        return
    if not settings.toggle_market(app.config, app.conn, callback_data.value):
        await query.answer(tr("settings.last_market"), show_alert=True)
        return
    await query.answer()
    await _show(query, app)


async def on_kinds(query: CallbackQuery, callback_data: SetCb, app: App) -> None:
    """The kinds panel; a kind's button cycles it, the share button cycles the preferred share."""
    if callback_data.action == "kind" and callback_data.value in KINDS:
        settings.cycle_kind(app.config, app.conn, callback_data.value)
    elif callback_data.action == "kind_share":
        settings.cycle_preferred_share(app.config, app.conn)
    await query.answer()
    _, tr = _now(app)
    await _show(query, app, tr("settings.kinds_text"), kinds_keyboard(app))


async def on_open(query: CallbackQuery, callback_data: SetCb, state: FSMContext, app: App) -> None:
    """A choice instead of the overview; currencies and the Steam profile can also be typed."""
    cfg, tr = _now(app)
    await query.answer()
    action = callback_data.action
    if action == "language":
        kb = keyboards.languages(lambda v: SetCb(action="set_language", value=v).pack(), cfg.general.language)
        body = tr("settings.ask_language")
    elif action == "profile":
        kb = keyboards.profiles(
            tr, cfg, lambda v: SetCb(action="set_profile", value=v).pack(), cfg.general.default_profile
        )
        body = tr("start.ask_profile")
    elif action in ("wallet", "pay"):
        codes = keyboards.WALLET_CURRENCIES if action == "wallet" else keyboards.PAY_CURRENCIES
        current = cfg.general.wallet_currency if action == "wallet" else cfg.general.pay_currency
        kb = keyboards.currencies(codes, lambda v: SetCb(action=f"set_{action}", value=v).pack(), current)
        body = tr(f"start.ask_{action}")
        await state.set_state(SettingsForm.wallet if action == "wallet" else SettingsForm.pay)
        await _remember_panel(query, state)
    else:  # steam
        kb = InlineKeyboardBuilder()
        if settings.get(app.conn, settings.STEAM_ID):
            kb.row(keyboards.button(tr("settings.steam_forget"), SetCb(action="steam_forget").pack()))
        body = tr("start.ask_steam")
        await state.set_state(SettingsForm.steam)
        await _remember_panel(query, state)
    kb.row(keyboards.button(tr("common.back"), SetCb(action="back").pack()))
    await _show(query, app, body, kb.as_markup())


async def on_set(query: CallbackQuery, callback_data: SetCb, state: FSMContext, bot: Bot, app: App) -> None:
    key = {
        "set_language": "general.language",
        "set_profile": "general.default_profile",
        "set_wallet": "general.wallet_currency",
        "set_pay": "general.pay_currency",
    }[callback_data.action]
    try:
        settings.put(app.conn, key, callback_data.value, app.config)
    except settings.SettingsError:
        await query.answer()
        return
    await reset(bot, query.from_user.id, state)
    await query.answer()
    if key == "general.language":
        await set_commands(bot, app)
    await _show(query, app)


async def on_back(query: CallbackQuery, state: FSMContext, bot: Bot, app: App) -> None:
    await reset(bot, query.from_user.id, state)
    await query.answer()
    await _show(query, app)


async def on_steam_forget(query: CallbackQuery, state: FSMContext, bot: Bot, app: App) -> None:
    settings.delete(app.conn, settings.STEAM_ID)
    await reset(bot, query.from_user.id, state)
    await query.answer()
    await _show(query, app)


async def _remember_panel(query: CallbackQuery, state: FSMContext) -> None:
    """The settings message waits for a typed value: it turns back into the overview after the value comes."""
    if isinstance(query.message, Message):
        await state.update_data(panel=query.message.message_id)


async def _typed_done(message: Message, state: FSMContext, bot: Bot, app: App) -> None:
    """A typed value is stored: delete what was typed and the errors, show the overview in the same message."""
    panel = (await state.get_data()).get("panel")
    await reset(bot, message.chat.id, state)
    if panel is not None:
        with suppress(TelegramAPIError):
            await bot.edit_message_text(
                text(app), chat_id=message.chat.id, message_id=panel, reply_markup=keyboard(app)
            )
            return
    await message.answer(text(app), reply_markup=keyboard(app))


async def on_currency_text(message: Message, state: FSMContext, bot: Bot, app: App, tr: Translator) -> None:
    await trash(state, message)
    code = (message.text or "").strip().upper()
    wallet = await state.get_state() == SettingsForm.wallet.state
    if not (code in CURRENCY_CODES if wallet else settings.is_pay_currency(code)):
        await trash(state, await message.answer(tr("start.bad_currency", currency=escape(code))))
        return
    settings.put(app.conn, "general.wallet_currency" if wallet else "general.pay_currency", code, app.config)
    await _typed_done(message, state, bot, app)


async def on_steam_text(message: Message, state: FSMContext, bot: Bot, app: App, tr: Translator) -> None:
    await trash(state, message)
    try:
        id64 = await steam_profile.resolve(app.http, message.text or "")
    except steam_profile.ProfileError as e:
        await trash(state, await message.answer(tr("start.bad_steam", error=escape(str(e)))))
        return
    settings.put(app.conn, settings.STEAM_ID, id64)
    await _typed_done(message, state, bot, app)


def make_router() -> Router:
    router = Router(name="settings")
    typed = F.text & ~F.text.startswith("/")
    router.message.register(cmd_settings, Command("settings"))
    router.callback_query.register(on_feature, SetCb.filter(F.action == "feature"))
    router.callback_query.register(on_market, SetCb.filter(F.action == "market"))
    router.callback_query.register(on_sale, SetCb.filter(F.action == "sale"))
    router.callback_query.register(on_kinds, SetCb.filter(F.action.in_({"kinds", "kind", "kind_share"})))
    router.callback_query.register(
        on_open, SetCb.filter(F.action.in_({"language", "profile", "wallet", "pay", "steam"}))
    )
    router.callback_query.register(on_set, SetCb.filter(F.action.startswith("set_")))
    router.callback_query.register(on_back, SetCb.filter(F.action == "back"))
    router.callback_query.register(on_steam_forget, SetCb.filter(F.action == "steam_forget"))
    router.message.register(on_currency_text, SettingsForm.wallet, typed)
    router.message.register(on_currency_text, SettingsForm.pay, typed)
    router.message.register(on_steam_text, SettingsForm.steam, typed)
    return router
