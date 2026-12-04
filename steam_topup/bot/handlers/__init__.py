"""One module per feature. The bot picks up every module here by itself, so a new feature is a new file:

    def make_router() -> Router: ...         # required: a new router with the module's handlers
    COMMANDS = ("alerts",)                   # optional: commands for the menu, texts in i18n under commands.<name>
    ORDER = 50                               # optional: lower is asked first; the catch-all in help.py is 100
    def tasks(app, bot) -> list[Task]: ...   # optional: periodic tasks for the scheduler of `run`

A router is made per dispatcher, not at import: aiogram attaches a router to one parent only.
"""

import importlib
import pkgutil
from types import ModuleType

DEFAULT_ORDER = 50


def modules() -> list[ModuleType]:
    found = [importlib.import_module(f"{__name__}.{info.name}") for info in pkgutil.iter_modules(__path__)]
    found = [m for m in found if hasattr(m, "make_router")]
    return sorted(found, key=lambda m: (getattr(m, "ORDER", DEFAULT_ORDER), m.__name__))
