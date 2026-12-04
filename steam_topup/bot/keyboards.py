"""Choice keyboards shared by the /start wizard and /settings. `data(value)` makes the callback data of a button."""

from collections.abc import Callable, Iterable

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from steam_topup.bot.format import label
from steam_topup.config import LANGUAGES, Config
from steam_topup.i18n import Translator, translator

WALLET_CURRENCIES = ("USD", "EUR", "RUB", "KZT", "UAH", "GBP", "PLN", "TRY", "CNY", "BRL")
PAY_CURRENCIES = ("RUB", "USD", "EUR", "KZT", "UAH")

Data = Callable[[str], str]


def button(text: str, callback_data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=callback_data)


def check(on: bool) -> str:
    return "✅" if on else "⬜"


def choices(
    options: Iterable[tuple[str, str]], data: Data, current: str | None = None, width: int = 3
) -> InlineKeyboardBuilder:
    """Buttons of (value, text), the current value marked."""
    kb = InlineKeyboardBuilder()
    for value, text in options:
        kb.add(button(f"• {text}" if value == current else text, data(value)))
    kb.adjust(width)
    return kb


def languages(data: Data, current: str | None = None) -> InlineKeyboardBuilder:
    return choices(((code, translator(code)("language.name")) for code in LANGUAGES), data, current, width=2)


def currencies(codes: Iterable[str], data: Data, current: str | None = None) -> InlineKeyboardBuilder:
    return choices(((c, c) for c in codes), data, current, width=5)


def profiles(tr: Translator, config: Config, data: Data, current: str | None = None) -> InlineKeyboardBuilder:
    return choices(((p, label(tr, "profiles", p)) for p in config.profiles), data, current, width=1)


def markets(tr: Translator, config: Config, data: Data, available: Iterable[str]) -> InlineKeyboardBuilder:
    """A toggle per market."""
    kb = InlineKeyboardBuilder()
    for m in available:
        kb.row(button(f"{check(config.markets[m].enabled)} {label(tr, 'markets', m)}", data(m)))
    return kb


def single(text: str, callback_data: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[button(text, callback_data)]])
