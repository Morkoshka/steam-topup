"""Configuration: secrets from .env, everything else from config.toml.

Defaults live here, in the dataclasses. config.toml overrides only what it names: a table merges key by key over the
defaults, so `[profiles.balanced] margin = 0.06` keeps the other balanced values. config.example.toml lists every key
with its default (a test keeps the two in sync). Changes made in the bot's /settings are stored in the database on top
of this config.
"""

import os
import tomllib
import types
from dataclasses import dataclass, field, fields, is_dataclass, replace
from pathlib import Path
from typing import Any, Union, get_args, get_origin, get_type_hints

from dotenv import load_dotenv

from steam_topup.kinds import KINDS
from steam_topup.models import Sale

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config.toml"
ENV_PATH = ROOT / ".env"

LANGUAGES = ("ru", "en")
SALES = tuple(s.value for s in Sale)


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Secrets:
    bot_token: str | None = None
    owner_id: int | None = None
    aggregator_key: str | None = None
    proxy: str | None = None

    def require_bot(self) -> tuple[str, int]:
        if not self.bot_token or self.owner_id is None:
            raise ConfigError("BOT_TOKEN and OWNER_ID must be set in .env")
        return self.bot_token, self.owner_id


@dataclass(frozen=True)
class General:
    language: str = "ru"
    wallet_currency: str = "USD"  # currency of the Steam wallet
    pay_currency: str = "RUB"  # currency you pay the markets in
    default_profile: str = "balanced"
    sale: str = "listing"  # listing or instant: the sale whose revenue has to reach the target
    db_path: str = "steam_topup.db"  # relative to the project root


@dataclass(frozen=True)
class Features:
    sell_advice: bool = True
    deal_alerts: bool = True
    history: bool = True
    charts: bool = True  # needs matplotlib


@dataclass(frozen=True)
class Profile:
    margin: float  # instant revenue must exceed the target by this share
    min_daily_sales: int  # skip items that sell less often on Steam
    max_volume_share: float  # at most this share of an item's daily Steam sales
    max_item_share: float  # at most this share of the whole set in one item
    volatility_penalty: float  # 0: ignore volatility, 1: high penalty


def _profiles() -> dict[str, Profile]:
    return {
        "cautious": Profile(0.08, 200, 0.05, 0.25, 1.0),
        "balanced": Profile(0.05, 50, 0.10, 0.40, 0.5),
        "aggressive": Profile(0.02, 10, 0.25, 0.70, 0.0),
    }


@dataclass(frozen=True)
class Steam:
    base_url: str = "https://steamcommunity.com"
    steam_fee: float = 0.05
    game_fee: float = 0.10
    min_fee: int = 1  # minor units
    trade_protection_days: int = 7
    wallet_limit_usd: int = 2000
    # Seconds between requests to the same endpoint, one limiter per endpoint for the whole process
    min_interval: dict[str, float] = field(
        default_factory=lambda: {"orderbook": 1.0, "price_history": 3.0, "priceoverview": 30.0, "inventory": 10.0}
    )
    # Seconds a response stays in the cache
    cache_ttl: dict[str, int] = field(
        default_factory=lambda: {"orderbook": 600, "price_history": 86400, "priceoverview": 14400}
    )
    max_backoff: int = 900  # longest pause after HTTP 429, seconds


@dataclass(frozen=True)
class Market:
    enabled: bool = True
    currency: str = "USD"
    min_price: int = 0  # minor units of the market currency, 0: no limit
    max_price: int = 0
    blacklist: list[str] = field(default_factory=list)  # market_hash_name values to skip


def _markets() -> dict[str, Market]:
    return {"lisskins": Market(), "avan": Market()}


@dataclass(frozen=True)
class PaymentMethod:
    market: str
    currency: str
    fee: float  # deposit fee as a share: 0.03 is 3%
    min_deposit: int = 0  # minor units of `currency`


def _payment_methods() -> dict[str, PaymentMethod]:
    # Placeholder fees: check them on the market's deposit page and set your own
    return {
        "lisskins_sbp": PaymentMethod("lisskins", "RUB", 0.0),
        "avan_sbp": PaymentMethod("avan", "RUB", 0.0),
    }


@dataclass(frozen=True)
class Intervals:
    """Minutes between periodic tasks."""

    lisskins_full: int = 480
    lisskins_quick: int = 60
    avan: int = 90
    steam_rates: int = 240
    fx: int = 240
    tracker: int = 240
    deals: int = 90
    daily_summary_hour: int = 10  # local hour of the daily tracking summary
    orderbooks: int = 60  # collect: order books of the best candidates
    histories: int = 180  # collect: price histories of the candidates that look profitable
    cleanup: int = 1440  # collect: old order books folded into daily totals


@dataclass(frozen=True)
class Collect:
    """What the periodic collection (the collect command, later the scheduler of the bot) fetches from Steam."""

    orderbooks_per_pass: int = 100  # about 2.5 KB of db each
    histories_per_pass: int = 30
    orderbook_fresh_minutes: int = 360  # a name whose stored order book is younger is not fetched again
    keep_quotes_days: int = 90  # detailed order books, older ones are folded into steam_quotes_daily


@dataclass(frozen=True)
class Deals:
    """Alerts about unusually profitable top-ups (deals.py, /alerts)."""

    cooldown_minutes: int = 720  # a rule that sent an alert stays quiet this long; new rules take this value
    # The estimate by stored prices counts the instant sale and only the first unit of each item: the fresh check on
    # Steam runs when it is at most this share below the rule's profit
    rough_slack: float = 0.1


@dataclass(frozen=True)
class Kinds:
    """Which kinds of items go into a set (kinds.py): case, capsule, skin, knife, sticker, patch, graffiti, agent,
    other."""

    excluded: list[str] = field(default_factory=list)  # never offered
    preferred: list[str] = field(default_factory=list)  # make at least preferred_share of the set
    # Of the revenue to reach (receive) or of the budget (spend); 1.0: only the preferred kinds
    preferred_share: float = 0.8


@dataclass(frozen=True)
class Config:
    general: General = field(default_factory=General)
    features: Features = field(default_factory=Features)
    profiles: dict[str, Profile] = field(default_factory=_profiles)
    steam: Steam = field(default_factory=Steam)
    markets: dict[str, Market] = field(default_factory=_markets)
    payment_methods: dict[str, PaymentMethod] = field(default_factory=_payment_methods)
    intervals: Intervals = field(default_factory=Intervals)
    collect: Collect = field(default_factory=Collect)
    deals: Deals = field(default_factory=Deals)
    kinds: Kinds = field(default_factory=Kinds)
    secrets: Secrets = field(default_factory=Secrets, compare=False)

    @property
    def db_path(self) -> Path:
        return ROOT / self.general.db_path


def load_secrets(env_path: Path | None = ENV_PATH) -> Secrets:
    if env_path is not None:
        load_dotenv(env_path)
    owner = os.getenv("OWNER_ID") or None
    try:
        owner_id = int(owner) if owner else None
    except ValueError:
        raise ConfigError(f"OWNER_ID must be a number, got {owner!r}") from None
    return Secrets(
        bot_token=os.getenv("BOT_TOKEN") or None,
        owner_id=owner_id,
        aggregator_key=os.getenv("AGGREGATOR_KEY") or None,
        proxy=os.getenv("PROXY") or None,
    )


def parse(data: dict[str, Any], secrets: Secrets | None = None) -> Config:
    """Config from already parsed TOML, merged over the defaults."""
    data = {k: v for k, v in data.items() if k != "secrets"}  # secrets come only from .env
    config = _merge(Config, data, "config", Config())
    config = replace(config, secrets=secrets or Secrets())
    _validate(config)
    return config


def load(path: Path | None = CONFIG_PATH, env_path: Path | None = ENV_PATH) -> Config:
    """Config from config.toml (missing file: all defaults) and secrets from .env."""
    data: dict[str, Any] = {}
    if path is not None and path.exists():
        try:
            with path.open("rb") as f:
                data = tomllib.load(f)
        except tomllib.TOMLDecodeError as e:
            raise ConfigError(f"{path}: {e}") from None
    return parse(data, load_secrets(env_path))


def _merge(cls: type, data: Any, where: str, base: Any = None) -> Any:
    if not isinstance(data, dict):
        raise ConfigError(f"{where}: expected a table")
    hints = get_type_hints(cls)
    known = {f.name for f in fields(cls)}
    unknown = sorted(set(data) - known)
    if unknown:
        raise ConfigError(f"{where}: unknown key {unknown[0]!r}")
    values = {
        name: _convert(hints[name], value, f"{where}.{name}", getattr(base, name, None) if base else None)
        for name, value in data.items()
    }
    if base is not None:
        return replace(base, **values)
    try:
        return cls(**values)
    except TypeError:
        missing = sorted(f.name for f in fields(cls) if f.name not in values)
        raise ConfigError(f"{where}: missing key {missing[0]!r}") from None


def _convert(tp: Any, value: Any, where: str, base: Any = None) -> Any:
    origin = get_origin(tp)
    if origin in (Union, types.UnionType):  # X | None: TOML has no null, so only X can come
        (tp,) = [a for a in get_args(tp) if a is not type(None)]
        origin = get_origin(tp)
    if is_dataclass(tp):
        return _merge(tp, value, where, base)
    if origin is dict:
        if not isinstance(value, dict):
            raise ConfigError(f"{where}: expected a table")
        _, item_tp = get_args(tp)
        result = dict(base or {})
        for key, item in value.items():
            result[key] = _convert(item_tp, item, f"{where}.{key}", result.get(key))
        return result
    if origin is list:
        if not isinstance(value, list):
            raise ConfigError(f"{where}: expected a list")
        (item_tp,) = get_args(tp)
        return [_convert(item_tp, item, f"{where}[{i}]") for i, item in enumerate(value)]
    if tp is float and isinstance(value, int | float) and not isinstance(value, bool):
        return float(value)
    if tp in (int, str, bool) and type(value) is tp:
        return value
    raise ConfigError(f"{where}: expected {tp.__name__}, got {type(value).__name__}")


def _is_currency(code: str) -> bool:
    return len(code) == 3 and code.isascii() and code.isalpha() and code.isupper()


def _validate(config: Config) -> None:
    general = config.general
    if general.language not in LANGUAGES:
        raise ConfigError(f"general.language: one of {', '.join(LANGUAGES)}")
    if general.default_profile not in config.profiles:
        raise ConfigError(f"general.default_profile: no profile {general.default_profile!r}")
    if general.sale not in SALES:
        raise ConfigError(f"general.sale: one of {', '.join(SALES)}")
    currencies = {
        "general.wallet_currency": general.wallet_currency,
        "general.pay_currency": general.pay_currency,
        **{f"markets.{k}.currency": m.currency for k, m in config.markets.items()},
        **{f"payment_methods.{k}.currency": p.currency for k, p in config.payment_methods.items()},
    }
    for where, code in currencies.items():
        if not _is_currency(code):
            raise ConfigError(f"{where}: expected a currency code like USD, got {code!r}")
    for name, p in config.profiles.items():
        for key in ("margin", "max_volume_share", "max_item_share", "volatility_penalty"):
            if not 0 <= getattr(p, key) <= 1:
                raise ConfigError(f"profiles.{name}.{key}: expected a share from 0 to 1")
    for f in fields(Intervals):
        if f.name != "daily_summary_hour" and getattr(config.intervals, f.name) < 1:
            raise ConfigError(f"intervals.{f.name}: expected at least 1 minute")
    for f in fields(Collect):
        if getattr(config.collect, f.name) < (1 if f.name == "keep_quotes_days" else 0):
            raise ConfigError(f"collect.{f.name}: expected a positive number")
    if config.deals.cooldown_minutes < 0:
        raise ConfigError("deals.cooldown_minutes: expected a positive number")
    if not 0 <= config.deals.rough_slack <= 1:
        raise ConfigError("deals.rough_slack: expected a share from 0 to 1")
    _validate_kinds(config.kinds)
    for name, m in config.payment_methods.items():
        if m.market not in config.markets:
            raise ConfigError(f"payment_methods.{name}.market: no market {m.market!r}")
        if not 0 <= m.fee < 1:
            raise ConfigError(f"payment_methods.{name}.fee: expected a share from 0 to 1")


def _validate_kinds(kinds: Kinds) -> None:
    for key in ("excluded", "preferred"):
        for k in getattr(kinds, key):
            if k not in KINDS:
                raise ConfigError(f"kinds.{key}: no kind {k!r}, one of {', '.join(KINDS)}")
    if set(kinds.excluded) & set(kinds.preferred):
        raise ConfigError("kinds: a kind cannot be both excluded and preferred")
    if not 0 < kinds.preferred_share <= 1:
        raise ConfigError("kinds.preferred_share: expected a share above 0 and at most 1")
