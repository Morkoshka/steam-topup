"""collect: refresh market offers and order books of candidates on a schedule. Filled in stage 4."""

import argparse

from steam_topup.commands._stub import not_ready
from steam_topup.config import Config

HELP = "refresh market offers and Steam order books on a schedule"


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--once", action="store_true", help="run every task once and exit")


def main(args: argparse.Namespace, config: Config) -> int:
    return not_ready("collect", 4)
