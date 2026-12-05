import string

from steam_topup.bot import handlers
from steam_topup.bot.app import commands
from steam_topup.config import LANGUAGES, Config, Features
from steam_topup.i18n import texts, translator
from steam_topup.markets import ADAPTERS


def fields(text: str) -> set[str]:
    return {name for _, name, _, _ in string.Formatter().parse(text) if name}


def test_every_language_has_the_same_keys_and_fields():
    base = texts("en")
    for language in LANGUAGES:
        own = texts(language)
        assert set(own) == set(base), language
        for key, text in own.items():
            assert fields(text) == fields(base[key]), f"{language}: {key}"


def test_names_for_every_command_profile_market_and_feature():
    for language in LANGUAGES:
        own = texts(language)
        for name in commands():
            assert f"commands.{name}" in own
        for name in Config().profiles:
            assert f"profiles.{name}" in own
        for name in ADAPTERS:
            assert f"markets.{name}" in own
        for name in Features.__dataclass_fields__:
            assert f"features.{name}" in own


def test_translator():
    tr = translator("ru")
    assert tr("topup.bought", at="11.12.2026").startswith(
        "Отметил покупку.\n\nЗащита обмена кончится около 11.12.2026, тогда предметы можно продавать."
    )
    assert tr("no.such.key") == "no.such.key"
    assert translator("de")("language.name") == "English"


def test_handler_modules_are_found():
    names = [m.__name__.rsplit(".", 1)[1] for m in handlers.modules()]
    assert set(names) == {"active", "alerts", "help", "history", "settings", "start", "topup"}
    assert names[0] == "topup" and names[-1] == "help"  # the menu starts with /topup, the catch-all is last
