"""Command line: python -m steam_topup <command>.

Each command lives in its own module in steam_topup/commands/ with HELP, add_arguments(parser) and
main(args, config) -> exit code. Stages fill their own command module, so this file stays as it is.
"""

import argparse
import importlib
import sys
from pathlib import Path

from steam_topup import __version__
from steam_topup.config import CONFIG_PATH, ENV_PATH, ConfigError, load

COMMANDS = ("run", "quote", "plan", "collect")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m steam_topup",
        description="Top up a Steam wallet with CS2 skins bought on bot-owned markets.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--config", type=Path, default=CONFIG_PATH, help="config.toml (default: %(default)s)")
    parser.add_argument("--env", type=Path, default=ENV_PATH, help=".env with secrets (default: %(default)s)")
    sub = parser.add_subparsers(dest="command", required=True, metavar="command")
    for name in COMMANDS:
        module = importlib.import_module(f"steam_topup.commands.{name}")
        command = sub.add_parser(name, help=module.HELP, description=module.HELP)
        module.add_arguments(command)
        command.set_defaults(handler=module.main)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        config = load(args.config, args.env)
    except ConfigError as e:
        print(f"config error: {e}", file=sys.stderr)
        return 2
    return args.handler(args, config)
