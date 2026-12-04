"""run: the Telegram bot and the scheduler in one asyncio process. Filled in stage 5."""

import argparse

from steam_topup.commands._stub import not_ready
from steam_topup.config import Config

HELP = "run the Telegram bot and the scheduler"


def add_arguments(parser: argparse.ArgumentParser) -> None:
    pass


def main(args: argparse.Namespace, config: Config) -> int:
    return not_ready("run", 5)
