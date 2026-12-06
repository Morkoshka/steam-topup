"""Values changed in the bot (/start, /settings), stored in the settings table on top of config.toml.

Keys mirror the config: "general.language", "features.history", "markets.avan.enabled". Besides them the table holds
values the config has no place for, such as the owner's Steam profile ("steam.id64"). `effective()` gives the config
with the stored values applied; a stored value that no longer fits (a market removed from config.toml) is skipped.
"""

import json
import logging
import sqlite3
from dataclasses import fields, replace
from datetime import UTC, datetime
from typing import Any

from steam_topup.config import LANGUAGES, SALES, Config, Features
from steam_topup.kinds import KINDS
from steam_topup.markets import ADAPTERS
from steam_topup.steam.market import CURRENCY_CODES

log = logging.getLogger(__name__)

STEAM_ID = "steam.id64"  # the owner's SteamID64, for the public inventory
SETUP_DONE = "bot.setup_done"  # the /start wizard was finished once

GENERAL_KEYS = ("language", "wallet_currency", "pay_currency", "default_profile", "sale")
FEATURES = tuple(f.name for f in fields(Features))
KIND_STATES = ("allowed", "preferred", "excluded")  # the order a kind's button goes through
PREFERRED_SHARES = (1.0, 0.8, 0.6)  # the order the share button goes through


class SettingsError(ValueError):
    pass


def get(conn: sqlite3.Connection, key: str, default: Any = None) -> Any:
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return json.loads(row["value"]) if row else default


def stored(conn: sqlite3.Connection) -> dict[str, Any]:
    return {row["key"]: json.loads(row["value"]) for row in conn.execute("SELECT key, value FROM settings")}


def put(conn: sqlite3.Connection, key: str, value: Any, config: Config | None = None) -> None:
    """Store one value. With `config`, a config key is checked first and SettingsError raised when it does not fit."""
    if config is not None:
        check(config, key, value)
    with conn:
        conn.execute(
            "INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?)"
            " ON CONFLICT (key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
            (key, json.dumps(value, ensure_ascii=False), datetime.now(UTC).isoformat(timespec="seconds")),
        )


def delete(conn: sqlite3.Connection, key: str) -> None:
    with conn:
        conn.execute("DELETE FROM settings WHERE key = ?", (key,))


def is_pay_currency(code: str) -> bool:
    return len(code) == 3 and code.isascii() and code.isalpha() and code.isupper()


def check(config: Config, key: str, value: Any) -> None:
    """Raise SettingsError when `value` cannot go under `key`. Keys outside the config are not checked."""
    section, _, rest = key.partition(".")
    if section == "general":
        if rest not in GENERAL_KEYS or not isinstance(value, str):
            raise SettingsError(f"unknown setting {key!r}")
        if rest == "language" and value not in LANGUAGES:
            raise SettingsError(f"language: one of {', '.join(LANGUAGES)}")
        if rest == "wallet_currency" and value not in CURRENCY_CODES:
            raise SettingsError(f"Steam has no wallet currency {value!r}")
        if rest == "pay_currency" and not is_pay_currency(value):
            raise SettingsError(f"not a currency code: {value!r}")
        if rest == "default_profile" and value not in config.profiles:
            raise SettingsError(f"no profile {value!r}")
        if rest == "sale" and value not in SALES:
            raise SettingsError(f"sale: one of {', '.join(SALES)}")
    elif section == "features":
        if rest not in FEATURES or not isinstance(value, bool):
            raise SettingsError(f"unknown setting {key!r}")
    elif section == "markets":
        market, _, field = rest.partition(".")
        if field != "enabled" or market not in config.markets or market not in ADAPTERS or not isinstance(value, bool):
            raise SettingsError(f"unknown setting {key!r}")
    elif section == "kinds":
        if rest in ("excluded", "preferred"):
            if not isinstance(value, list) or any(k not in KINDS for k in value):
                raise SettingsError(f"{key}: a list of {', '.join(KINDS)}")
        elif rest == "preferred_share":
            if isinstance(value, bool) or not isinstance(value, int | float) or not 0 < value <= 1:
                raise SettingsError(f"{key}: a share above 0 and at most 1")
        else:
            raise SettingsError(f"unknown setting {key!r}")


def effective(config: Config, conn: sqlite3.Connection) -> Config:
    """The config with the values stored in the bot applied."""
    general: dict[str, Any] = {}
    features: dict[str, Any] = {}
    markets = dict(config.markets)
    kinds: dict[str, Any] = {}
    for key, value in stored(conn).items():
        section = key.partition(".")[0]
        if section not in ("general", "features", "markets", "kinds"):
            continue
        try:
            check(config, key, value)
        except SettingsError as e:
            log.warning("stored setting skipped: %s", e)
            continue
        name = key.split(".")[1]
        if section == "general":
            general[name] = value
        elif section == "features":
            features[name] = value
        elif section == "kinds":
            kinds[name] = float(value) if name == "preferred_share" else value
        else:
            markets[name] = replace(markets[name], enabled=value)
    return replace(
        config,
        general=replace(config.general, **general),
        features=replace(config.features, **features),
        markets=markets,
        kinds=replace(config.kinds, **kinds),
    )


def enabled_markets(config: Config) -> list[str]:
    return [m for m, mc in config.markets.items() if mc.enabled and m in ADAPTERS]


def available_markets(config: Config) -> list[str]:
    """Markets the config knows and the code has an adapter for: the ones /settings can switch."""
    return [m for m in config.markets if m in ADAPTERS]


def toggle_market(config: Config, conn: sqlite3.Connection, market: str) -> bool:
    """Switch a market on or off. False, and nothing stored, when it is the last one on: a plan needs a market."""
    current = effective(config, conn)
    on = not current.markets[market].enabled
    if not on and enabled_markets(current) == [market]:
        return False
    put(conn, f"markets.{market}.enabled", on, config)
    return True


def toggle_sale(config: Config, conn: sqlite3.Connection) -> str:
    """Switch between selling by listings and into the buy orders; returns the new value."""
    current = effective(config, conn).general.sale
    sale = SALES[(SALES.index(current) + 1) % len(SALES)]
    put(conn, "general.sale", sale, config)
    return sale


def toggle_feature(config: Config, conn: sqlite3.Connection, feature: str) -> bool:
    """Switch a feature; returns its new state."""
    on = not getattr(effective(config, conn).features, feature)
    put(conn, f"features.{feature}", on, config)
    return on


def kind_state(config: Config, kind: str) -> str:
    """allowed, preferred or excluded."""
    if kind in config.kinds.excluded:
        return "excluded"
    return "preferred" if kind in config.kinds.preferred else "allowed"


def cycle_kind(config: Config, conn: sqlite3.Connection, kind: str) -> str:
    """Move a kind to its next state: allowed, preferred, excluded, allowed again. Returns the new state.

    A kind is not excluded when it is the last one left: a set needs something to buy."""
    now = effective(config, conn)
    current, state = now.kinds, kind_state(now, kind)
    new = KIND_STATES[(KIND_STATES.index(state) + 1) % len(KIND_STATES)]
    if new == "excluded" and set(current.excluded) | {kind} >= set(KINDS):
        new = "allowed"
    preferred = [k for k in KINDS if k in current.preferred and k != kind] + ([kind] if new == "preferred" else [])
    excluded = [k for k in KINDS if k in current.excluded and k != kind] + ([kind] if new == "excluded" else [])
    put(conn, "kinds.preferred", sorted(preferred, key=KINDS.index), config)
    put(conn, "kinds.excluded", sorted(excluded, key=KINDS.index), config)
    return new


def cycle_preferred_share(config: Config, conn: sqlite3.Connection) -> float:
    """Switch the share of the preferred kinds: 100%, 80%, 60%. Returns the new share."""
    current = effective(config, conn).kinds.preferred_share
    nxt = next((s for s in PREFERRED_SHARES if s < current - 1e-9), PREFERRED_SHARES[0])
    put(conn, "kinds.preferred_share", nxt, config)
    return nxt
