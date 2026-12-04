"""Messages of a dialog step go away when the step is over: the bot's question, the owner's typed answer, error replies.

Their ids are kept in the FSM data under TRASH. `sweep()` deletes them (bots may delete both sides of a private chat
within 48 hours); `reset()` sweeps and clears the state, for commands that start over. What stays is the result:
the plan, the summary of the wizard, the settings.
"""

from contextlib import suppress

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.fsm.context import FSMContext
from aiogram.types import Message

TRASH = "trash"


async def trash(state: FSMContext, *messages: Message | int | None) -> None:
    data = await state.get_data()
    ids = list(data.get(TRASH, []))
    ids += [m.message_id if isinstance(m, Message) else m for m in messages if m is not None]
    await state.update_data({TRASH: ids})


async def sweep(bot: Bot, chat_id: int, state: FSMContext, keep: int | None = None) -> None:
    """Delete the kept messages, except `keep` (a message the next step edits in place)."""
    data = await state.get_data()
    ids = [i for i in data.get(TRASH, []) if i != keep]
    await state.update_data({TRASH: [keep] if keep in data.get(TRASH, []) else []})
    if ids:
        with suppress(TelegramAPIError):  # already deleted, or older than 48 hours
            await bot.delete_messages(chat_id, ids)


async def reset(bot: Bot, chat_id: int, state: FSMContext) -> None:
    await sweep(bot, chat_id, state)
    await state.clear()
