"""Texts of the bot in Russian and English: i18n/<language>.toml, nested tables flattened to dotted keys.

    tr = translator("ru")
    tr("topup.ask_amount", currency="USD")

Both files hold the same keys (a test checks). A missing key falls back to English, then to the key itself.
"""

import tomllib
from collections.abc import Callable
from functools import cache
from pathlib import Path
from typing import Any

from steam_topup.config import LANGUAGES

DIR = Path(__file__).parent
FALLBACK = "en"

Translator = Callable[..., str]


def _flatten(table: dict[str, Any], prefix: str = "") -> dict[str, str]:
    result: dict[str, str] = {}
    for key, value in table.items():
        if isinstance(value, dict):
            result.update(_flatten(value, f"{prefix}{key}."))
        else:
            result[f"{prefix}{key}"] = str(value)
    return result


@cache
def texts(language: str) -> dict[str, str]:
    with (DIR / f"{language}.toml").open("rb") as f:
        return _flatten(tomllib.load(f))


def translator(language: str) -> Translator:
    own = texts(language if language in LANGUAGES else FALLBACK)
    fallback = texts(FALLBACK)

    def tr(key: str, **values: Any) -> str:
        text = own.get(key) or fallback.get(key)
        if text is None:
            return key
        return text.format(**values) if values else text

    return tr
