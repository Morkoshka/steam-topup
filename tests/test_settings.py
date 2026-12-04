import pytest

from steam_topup import settings
from steam_topup.config import Config


def test_effective_applies_stored_values(conn):
    config = Config()
    settings.put(conn, "general.language", "en", config)
    settings.put(conn, "general.wallet_currency", "EUR", config)
    settings.put(conn, "features.charts", False, config)
    settings.put(conn, "markets.avan.enabled", False, config)
    settings.put(conn, settings.STEAM_ID, "76561197960287930")
    cfg = settings.effective(config, conn)
    assert cfg.general.language == "en"
    assert cfg.general.wallet_currency == "EUR"
    assert cfg.general.pay_currency == config.general.pay_currency
    assert cfg.features.charts is False and cfg.features.history is True
    assert cfg.markets["avan"].enabled is False and cfg.markets["lisskins"].enabled is True
    assert settings.enabled_markets(cfg) == ["lisskins"]
    assert settings.get(conn, settings.STEAM_ID) == "76561197960287930"
    assert config.general.language == "ru"  # the base config stays as it was


@pytest.mark.parametrize(
    "key, value",
    [
        ("general.language", "de"),
        ("general.wallet_currency", "XYZ"),  # Steam has no such wallet
        ("general.pay_currency", "rub"),
        ("general.default_profile", "reckless"),
        ("general.db_path", "x.db"),  # not changeable from the bot
        ("features.charts", "yes"),
        ("features.unknown", True),
        ("markets.tradeit.enabled", True),
        ("markets.avan.currency", "RUB"),
    ],
)
def test_put_checks_config_keys(conn, key, value):
    with pytest.raises(settings.SettingsError):
        settings.put(conn, key, value, Config())
    assert settings.stored(conn) == {}


def test_a_value_that_no_longer_fits_is_skipped(conn):
    settings.put(conn, "markets.gone.enabled", True)  # stored without a check, e.g. by an older version
    settings.put(conn, "general.default_profile", "reckless")
    cfg = settings.effective(Config(), conn)
    assert "gone" not in cfg.markets
    assert cfg.general.default_profile == "balanced"


def test_put_overwrites_and_delete(conn):
    settings.put(conn, settings.STEAM_ID, "1")
    settings.put(conn, settings.STEAM_ID, "2")
    assert settings.get(conn, settings.STEAM_ID) == "2"
    settings.delete(conn, settings.STEAM_ID)
    assert settings.get(conn, settings.STEAM_ID, "none") == "none"


def test_the_last_market_stays_on(conn):
    config = Config()
    assert settings.toggle_market(config, conn, "avan")
    assert not settings.toggle_market(config, conn, "lisskins")
    assert settings.enabled_markets(settings.effective(config, conn)) == ["lisskins"]
    assert settings.toggle_market(config, conn, "avan")
    assert settings.enabled_markets(settings.effective(config, conn)) == ["lisskins", "avan"]


def test_toggle_feature(conn):
    config = Config()
    assert settings.toggle_feature(config, conn, "history") is False
    assert settings.effective(config, conn).features.history is False
    assert settings.toggle_feature(config, conn, "history") is True


def test_toggle_sale(conn):
    config = Config()
    assert config.general.sale == "listing"
    assert settings.toggle_sale(config, conn) == "instant"
    assert settings.effective(config, conn).general.sale == "instant"
    assert settings.toggle_sale(config, conn) == "listing"
    with pytest.raises(settings.SettingsError):
        settings.put(conn, "general.sale", "auction", config)
