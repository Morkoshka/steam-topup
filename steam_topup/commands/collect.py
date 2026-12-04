"""collect: keep market offers, rates and the order books of candidates fresh in the db.

collect                         run every task on its interval until stopped (the systemd service)
collect --once                  every task once, then exit
collect --once --only orderbooks
"""

import argparse
import asyncio
import contextlib
import logging
import signal
import sys

import httpx

from steam_topup import db
from steam_topup.collector import Collector
from steam_topup.config import Config
from steam_topup.scheduler import Scheduler
from steam_topup.steam.client import SteamClient
from steam_topup.steam.market import SteamMarket

HELP = "refresh market offers and Steam order books on a schedule"


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--once", action="store_true", help="run every task once and exit")
    parser.add_argument(
        "--only",
        action="append",
        metavar="TASK",
        help="run only this task, can be repeated: fx, a market id, steam_rates, orderbooks, histories, cleanup",
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="log every request and wait")


def setup_logging(verbose: bool = False) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        stream=sys.stderr,
    )
    if not verbose:
        logging.getLogger("httpx").setLevel(logging.WARNING)  # a line per request otherwise


def main(args: argparse.Namespace, config: Config) -> int:
    setup_logging(args.verbose)
    conn = db.connect(config.db_path)
    try:
        return asyncio.run(_collect(args, config, conn))
    except KeyboardInterrupt:
        return 130
    finally:
        conn.close()


async def _collect(args: argparse.Namespace, config: Config, conn) -> int:
    async with (
        SteamClient(config.steam, proxy=config.secrets.proxy) as client,
        httpx.AsyncClient(follow_redirects=True) as http,
    ):
        tasks = Collector(config, conn, SteamMarket(client, conn), http).tasks()
        if args.only:
            names = {t.name for t in tasks}
            unknown = [n for n in args.only if n not in names]
            if unknown:
                print(f"error: no task {unknown[0]!r}: {', '.join(t.name for t in tasks)}", file=sys.stderr)
                return 2
            tasks = [t for t in tasks if t.name in args.only]
        scheduler = Scheduler(tasks)
        if args.once:
            return 0 if await scheduler.run_once() else 1
        _stop_on_sigterm()
        logging.getLogger(__name__).info("collecting: %s", ", ".join(t.name for t in tasks))
        try:
            await scheduler.run_forever()
        except asyncio.CancelledError:
            logging.getLogger(__name__).info("stopped")
        return 0


def _stop_on_sigterm() -> None:
    """systemd stops the service with SIGTERM: cancel the tasks, so open requests and the db close properly."""
    task = asyncio.current_task()
    if task is None:
        return
    with contextlib.suppress(NotImplementedError):  # Windows: Ctrl+C is enough there
        asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, task.cancel)
