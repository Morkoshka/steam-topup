"""Only the owner (OWNER_ID in .env) talks to the bot, and only in a private chat: other updates are dropped."""

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.types import TelegramObject

from steam_topup.bot.context import App
from steam_topup.i18n import translator

log = logging.getLogger(__name__)

Handler = Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]]


class OwnerOnly(BaseMiddleware):
    """Outer middleware of the dispatcher: drops strangers, then puts `app`, `cfg` and `tr` into the handler data."""

    def __init__(self, app: App) -> None:
        self.app = app

    async def __call__(self, handler: Handler, event: TelegramObject, data: dict[str, Any]) -> Any:
        user = data.get("event_from_user")
        chat = data.get("event_chat")
        if user is None or user.id != self.app.owner_id or (chat is not None and chat.type != "private"):
            log.info("update from %s dropped: not the owner", user.id if user else "nobody")
            return None
        cfg = self.app.cfg()
        data["app"] = self.app
        data["cfg"] = cfg
        data["tr"] = translator(cfg.general.language)
        return await handler(event, data)
