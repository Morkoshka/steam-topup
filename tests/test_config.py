import tomllib
from pathlib import Path

import pytest

from steam_topup.config import Config, ConfigError, Profile, load, load_secrets, parse

ROOT = Path(__file__).resolve().parent.parent


def test_example_matches_defaults():
    with (ROOT / "config.example.toml").open("rb") as f:
        assert parse(tomllib.load(f)) == Config()


def test_missing_file_gives_defaults(tmp_path):
    assert load(tmp_path / "config.toml", None) == Config()


def test_table_merges_over_defaults():
    config = parse({"profiles": {"balanced": {"margin": 0.06}}, "steam": {"min_interval": {"orderbook": 2}}})
    assert config.profiles["balanced"].margin == 0.06
    assert config.profiles["balanced"].min_daily_sales == Config().profiles["balanced"].min_daily_sales
    assert config.profiles["cautious"] == Config().profiles["cautious"]
    assert config.steam.min_interval["orderbook"] == 2.0
    assert config.steam.min_interval["priceoverview"] == Config().steam.min_interval["priceoverview"]


def test_new_profile_needs_every_key():
    config = parse(
        {
            "profiles": {
                "mine": {
                    "margin": 0.03,
                    "min_daily_sales": 20,
                    "max_volume_share": 0.2,
                    "max_item_share": 0.5,
                    "volatility_penalty": 0,
                }
            }
        }
    )
    assert config.profiles["mine"] == Profile(0.03, 20, 0.2, 0.5, 0.0)
    with pytest.raises(ConfigError, match="profiles.other: missing key"):
        parse({"profiles": {"other": {"margin": 0.03}}})


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({"general": {"langauge": "en"}}, "unknown key 'langauge'"),
        ({"general": {"language": "de"}}, "general.language"),
        ({"general": {"wallet_currency": "usd"}}, "general.wallet_currency"),
        ({"general": {"default_profile": "nope"}}, "default_profile"),
        ({"features": {"charts": "yes"}}, "features.charts: expected bool"),
        ({"intervals": {"fx": 1.5}}, "intervals.fx: expected int"),
        ({"intervals": {"fx": True}}, "intervals.fx: expected int"),
        ({"profiles": {"balanced": {"max_item_share": 1.5}}}, "max_item_share"),
        ({"payment_methods": {"x": {"market": "nope", "currency": "RUB", "fee": 0.01}}}, "no market 'nope'"),
        ({"markets": {"avan": {"blacklist": "AK-47"}}}, "expected a list"),
    ],
)
def test_errors(data, message):
    with pytest.raises(ConfigError, match=message):
        parse(data)


def test_secrets_come_only_from_env(tmp_path, monkeypatch):
    for key in ("BOT_TOKEN", "OWNER_ID", "AGGREGATOR_KEY", "PROXY"):
        monkeypatch.delenv(key, raising=False)
    env = tmp_path / ".env"
    env.write_text("BOT_TOKEN=123:abc\nOWNER_ID=42\nPROXY=\n", encoding="utf-8")
    secrets = load_secrets(env)
    assert secrets.require_bot() == ("123:abc", 42)
    assert secrets.proxy is None
    assert parse({"secrets": {"bot_token": "x"}}).secrets.bot_token is None


def test_bad_owner_id(monkeypatch):
    monkeypatch.setenv("OWNER_ID", "me")
    with pytest.raises(ConfigError, match="OWNER_ID"):
        load_secrets(None)


def test_bot_needs_token():
    with pytest.raises(ConfigError, match="BOT_TOKEN"):
        Config().secrets.require_bot()
