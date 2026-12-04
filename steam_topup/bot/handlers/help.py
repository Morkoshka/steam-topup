"""/help, /cancel and the catch-all for messages no other handler took. Asked last (ORDER)."""

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from steam_topup.bot.cleanup import reset
from steam_topup.i18n import Translator

COMMANDS = ("help", "cancel")
ORDER = 100


async def cmd_help(message: Message, state: FSMContext, bot: Bot, tr: Translator) -> None:
    await reset(bot, message.chat.id, state)
    await message.answer(tr("help.text"))


async def cmd_cancel(message: Message, state: FSMContext, bot: Bot, tr: Translator) -> None:
    had = await state.get_state() is not None
    await reset(bot, message.chat.id, state)
    await message.answer(tr("help.cancelled" if had else "help.nothing_to_cancel"))


async def unknown(message: Message, tr: Translator) -> None:
    await message.answer(tr("help.unknown"))


async def stale_button(query: CallbackQuery, tr: Translator) -> None:
    """A button of a step that is over (after a restart, or an old message)."""
    await query.answer(tr("help.stale_button"))


def make_router() -> Router:
    router = Router(name="help")
    router.message.register(cmd_help, Command("help"))
    router.message.register(cmd_cancel, Command("cancel"))
    router.message.register(unknown, F.text)
    router.callback_query.register(stale_button)
    return router
