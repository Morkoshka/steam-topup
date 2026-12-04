"""run: the Telegram bot and the scheduler in one asyncio process (the systemd service).

The bot and the collection share one Steam client, so one queue and one rate limit per endpoint serve both; the
owner's requests go first. BOT_TOKEN and OWNER_ID come from .env.

run                 the bot and every collection task
run --no-collect    the bot only, e.g. on a home computer while the server collects
"""

import argparse
import asyncio
import logging
import sys

import httpx
from aiogram.exceptions import TelegramUnauthorizedError

from steam_topup import db
from steam_topup.bot.app import make_bot, make_dispatcher, set_commands, tasks
from steam_topup.bot.context import App
from steam_topup.collector import Collector
from steam_topup.commands.collect import setup_logging, stop_on_sigterm
from steam_topup.config import Config, ConfigError
from steam_topup.scheduler import Scheduler
from steam_topup.steam.client import SteamClient
from steam_topup.steam.market import SteamMarket

HELP = "run the Telegram bot and the scheduler"

log = logging.getLogger(__name__)


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--no-collect", action="store_true", help="run the bot without the collection tasks")
    parser.add_argument("-v", "--verbose", action="store_true", help="log every request and wait")


def main(args: argparse.Namespace, config: Config) -> int:
    try:
        token, owner_id = config.secrets.require_bot()
    except ConfigError as e:
        print(f"config error: {e}", file=sys.stderr)
        return 2
    setup_logging(args.verbose)
    conn = db.connect(config.db_path)
    try:
        return asyncio.run(_run(args, config, conn, token, owner_id))
    except KeyboardInterrupt:
        return 130
    finally:
        conn.close()


async def _run(args: argparse.Namespace, config: Config, conn, token: str, owner_id: int) -> int:
    async with (
        SteamClient(config.steam, proxy=config.secrets.proxy) as client,
        httpx.AsyncClient(follow_redirects=True) as http,
    ):
        steam = SteamMarket(client, conn)
        app = App(config, conn, steam, http, owner_id)
        bot = make_bot(token)
        try:
            try:
                me = await bot.get_me()
            except TelegramUnauthorizedError:
                print("error: Telegram does not accept BOT_TOKEN", file=sys.stderr)
                return 2
            dp = make_dispatcher(app)
            await set_commands(bot, app)
            # Markets switched in /settings take effect for the collection after a restart
            jobs = [] if args.no_collect else Collector(app.cfg(), conn, steam, http).tasks()
            jobs += tasks(app, bot)
            stop_on_sigterm()
            log.info("bot @%s for owner %s; tasks: %s", me.username, owner_id, ", ".join(t.name for t in jobs) or "-")
            try:
                async with asyncio.TaskGroup() as group:
                    group.create_task(dp.start_polling(bot, handle_signals=False, close_bot_session=False))
                    if jobs:
                        group.create_task(Scheduler(jobs).run_forever())
            except asyncio.CancelledError:
                log.info("stopped")
            return 0
        finally:
            await bot.session.close()
