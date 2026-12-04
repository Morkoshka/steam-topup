"""quote: Steam order book of one item in the wallet currency and the markets' offers. Filled in stage 2."""

import argparse

from steam_topup.commands._stub import not_ready
from steam_topup.config import Config

HELP = "show the Steam order book and market offers for one item"


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("name", help='market_hash_name, e.g. "AK-47 | Redline (Field-Tested)"')
    parser.add_argument("--wallet", metavar="CUR", help="wallet currency (default: general.wallet_currency)")


def main(args: argparse.Namespace, config: Config) -> int:
    return not_ready("quote", 2)
