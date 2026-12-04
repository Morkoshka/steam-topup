"""plan: pick a set of items for a top-up. Filled in stage 3.

plan 220 USD --pay RUB      receive $220 on the wallet
plan --spend 15000 RUB      spend 15 000 ₽
"""

import argparse

from steam_topup.commands._stub import not_ready
from steam_topup.config import Config

HELP = "pick a set of items: 'plan 220 USD --pay RUB' or 'plan --spend 15000 RUB'"


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("amount", nargs="?", help="amount to receive on the Steam wallet")
    parser.add_argument("currency", nargs="?", help="currency of the amount")
    parser.add_argument("--spend", nargs=2, metavar=("AMOUNT", "CUR"), help="amount to spend instead")
    parser.add_argument("--pay", metavar="CUR", help="payment currency (default: general.pay_currency)")
    parser.add_argument("--profile", help="cautious, balanced or aggressive (default: general.default_profile)")
    parser.add_argument("--market", action="append", help="use only this market, can be repeated")


def main(args: argparse.Namespace, config: Config) -> int:
    return not_ready("plan", 3)
