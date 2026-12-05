"""The bot: dispatcher with the owner check and every handler module, the command menu, the feature tasks."""

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommand, BotCommandScopeChat

from steam_topup.bot import handlers
from steam_topup.bot.access import OwnerOnly
from steam_topup.bot.context import App
from steam_topup.config import Config
from steam_topup.i18n import translator
from steam_topup.scheduler import Task


def make_bot(token: str, **kwargs) -> Bot:
    return Bot(token, default=DefaultBotProperties(parse_mode=ParseMode.HTML, link_preview_is_disabled=True), **kwargs)


def make_dispatcher(app: App) -> Dispatcher:
    dp = Dispatcher(storage=MemoryStorage())
    dp.update.outer_middleware(OwnerOnly(app))
    for module in handlers.modules():
        dp.include_router(module.make_router())
    return dp


def commands(config: Config | None = None) -> list[str]:
    """Commands for the menu. With `config`, a module's commands are left out while its `FEATURE` is off."""
    return [
        name
        for module in handlers.modules()
        if config is None or getattr(config.features, getattr(module, "FEATURE", ""), True)
        for name in getattr(module, "COMMANDS", ())
    ]


async def set_commands(bot: Bot, app: App) -> None:
    """The command menu of the owner's chat, in the language from the settings, without the features that are off."""
    cfg = app.cfg()
    tr = translator(cfg.general.language)
    await bot.set_my_commands(
        [BotCommand(command=name, description=tr(f"commands.{name}")) for name in commands(cfg)],
        scope=BotCommandScopeChat(chat_id=app.owner_id),
    )


def tasks(app: App, bot: Bot) -> list[Task]:
    """Periodic tasks of the feature modules (tracking, alerts), for the scheduler next to the collection."""
    result: list[Task] = []
    for module in handlers.modules():
        if hasattr(module, "tasks"):
            result += module.tasks(app, bot)
    return result
