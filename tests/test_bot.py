"""The bot end to end: updates go into the dispatcher, Telegram's answers come from a fake session, Steam and the
markets from tests/fixtures (the `stored` fixture of the plan command)."""

import asyncio
import itertools
import json
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import pytest
from aiogram.client.session.base import BaseSession
from aiogram.types import Update
from test_plan_command import stored  # noqa: F401 - the fixture: offers in the db, every client answers offline
from test_quote import offline  # noqa: F401

from steam_topup import config as config_module
from steam_topup import db, settings, topups
from steam_topup.bot.app import make_bot, make_dispatcher, set_commands, tasks
from steam_topup.bot.context import App
from steam_topup.bot.format import money, split
from steam_topup.bot.handlers.topup import parse_request
from steam_topup.models import Mode, TopupStatus
from steam_topup.steam.client import SteamClient
from steam_topup.steam.market import SteamMarket

OWNER = 1001
STRANGER = 2002
STEAM_ID = "76561197960287930"


class FakeSession(BaseSession):
    """Answers every Bot API call like Telegram would, and remembers the calls."""

    def __init__(self) -> None:
        super().__init__()
        self.calls: list = []
        self.ids = itertools.count(500)
        self.messages: dict[int, str] = {}  # id -> text of every message the bot sent

    async def close(self) -> None:
        pass

    async def stream_content(self, *args, **kwargs):  # pragma: no cover
        raise NotImplementedError
        yield b""

    def _message(self, chat_id, text=None, reply_markup=None, edited: int | None = None) -> dict:
        """A new message, or the edited one keeping its id."""
        message_id = edited if edited is not None else next(self.ids)
        message = {"message_id": message_id, "date": 0, "chat": {"id": chat_id, "type": "private"}, "text": text}
        if edited is None:
            self.messages[message_id] = text
        if reply_markup is not None:
            message["reply_markup"] = json.loads(reply_markup.model_dump_json(exclude_none=True))
        return message

    async def make_request(self, bot, method, timeout=None):
        self.calls.append(method)
        name = type(method).__name__
        if name == "GetMe":
            result = {"id": 42, "is_bot": True, "first_name": "Bot", "username": "test_bot"}
        elif name == "SendMessage":
            result = self._message(method.chat_id, method.text, method.reply_markup)
        elif name in ("SendDocument", "SendPhoto"):
            result = self._message(method.chat_id, None, method.reply_markup)
            kind = "document" if name == "SendDocument" else "photo"
            file = {"file_id": "f", "file_unique_id": "u"}
            result[kind] = [{**file, "width": 1, "height": 1}] if kind == "photo" else file
            result["caption"] = method.caption
        elif name == "EditMessageText":
            result = self._message(method.chat_id or OWNER, method.text, method.reply_markup, method.message_id)
        elif name == "EditMessageReplyMarkup":
            result = self._message(method.chat_id or OWNER, "", method.reply_markup, method.message_id)
        else:
            result = True
        response = self.check_response(bot, method, 200, json.dumps({"ok": True, "result": result}))
        return response.result

    def sent(self, kind: str = "SendMessage") -> list:
        return [c for c in self.calls if type(c).__name__ == kind]

    def texts(self) -> list[str]:
        return [c.text for c in self.sent()]

    def deleted(self) -> list[str]:
        """Texts of the bot's messages deleted so far."""
        ids = [i for c in self.sent("DeleteMessages") for i in c.message_ids]
        return [self.messages[i] for i in ids if i in self.messages]

    def deleted_ids(self) -> set[int]:
        return {i for c in self.sent("DeleteMessages") for i in c.message_ids}


class Chat:
    """The owner's side of the chat."""

    def __init__(self, app: App) -> None:
        self.app = app
        self.session = FakeSession()
        self.bot = make_bot("42:TEST", session=self.session)
        self.dp = make_dispatcher(app)
        self.ids = itertools.count(1)

    def _user(self, user_id: int) -> dict:
        return {"id": user_id, "is_bot": False, "first_name": "User"}

    async def say(self, text: str, user_id: int = OWNER) -> None:
        n = next(self.ids)
        message = {
            "message_id": n,
            "date": 0,
            "chat": {"id": user_id, "type": "private"},
            "from": self._user(user_id),
            "text": text,
        }
        await self.dp.feed_update(self.bot, Update.model_validate({"update_id": n, "message": message}))

    async def press(self, data: str, user_id: int = OWNER) -> None:
        n = next(self.ids)
        query = {
            "id": str(n),
            "from": self._user(user_id),
            "chat_instance": "x",
            "data": data,
            "message": {"message_id": 1, "date": 0, "chat": {"id": user_id, "type": "private"}, "text": "-"},
        }
        await self.dp.feed_update(self.bot, Update.model_validate({"update_id": n, "callback_query": query}))

    def buttons(self) -> list[str]:
        """Callback data of the buttons under the last message sent."""
        markup = self.session.sent()[-1].reply_markup
        return [b.callback_data for row in markup.inline_keyboard for b in row] if markup else []

    def alerts(self) -> list[str]:
        return [c.text for c in self.session.sent("AnswerCallbackQuery") if c.show_alert]


@asynccontextmanager
async def chat(args):
    config = config_module.load(Path(args[1]), Path(args[3]))
    conn = db.connect(config.db_path)
    try:
        async with SteamClient(config.steam) as client, httpx.AsyncClient() as http:
            yield Chat(App(config, conn, SteamMarket(client, conn), http, OWNER))
    finally:
        conn.close()


def run(coro):
    return asyncio.run(coro)


def test_strangers_are_ignored(stored):  # noqa: F811
    async def scenario():
        async with chat(stored) as c:
            await c.say("/help", user_id=STRANGER)
            await c.press("tp:bought:1", user_id=STRANGER)
            assert c.session.calls == []
            await c.say("/help")
            assert "Как это работает" in c.session.texts()[-1]

    run(scenario())


def test_topup_sends_a_plan_and_bought_marks_it(stored):  # noqa: F811
    async def scenario():
        async with chat(stored) as c:
            await c.say("/topup 5 USD")
            text = c.session.texts()[-1]
            assert "<b>Получить 5.00 USD</b>\nПрофиль: сбалансированный" in text
            assert "Мгновенно:" in text and "Продаж в сутки:" in text
            # sold by listings by default: that sum comes first, both in bold
            assert "Продажа лотами: <b>" in text and "Мгновенная продажа: <b>" in text
            assert text.index("Продажа лотами:") < text.index("Мгновенная продажа:")
            assert text.index("Лотами:") < text.index("Мгновенно:")
            assert "Заплатить:" in text and "RUB" in text
            assert "RUB</b> • <b>" in text and "USD</b>" in text  # the cost in dollars too
            assert 'href="https://lis-skins.com/Case A">Case A</a> (+' in text  # the item's profit
            assert "Другие варианты" in text
            # the "working" message is gone, the plan is stored and its buttons point at it
            assert c.session.sent("DeleteMessage")
            topup_id = conn_topup_id(c.app)
            assert c.buttons() == [f"tp:bought:{topup_id}:", f"tp:redo:{topup_id}:", f"tp:profiles:{topup_id}:"]
            assert topups.get(c.app.conn, topup_id).status is TopupStatus.PLANNED

            await c.press(f"tp:bought:{topup_id}:")
            topup = topups.get(c.app.conn, topup_id)
            assert topup.status is TopupStatus.BOUGHT
            assert "Отметил покупку" in c.session.texts()[-1]
            await c.press(f"tp:bought:{topup_id}:")
            assert c.session.sent("AnswerCallbackQuery")[-1].text == "Уже отмечено."

    run(scenario())


def test_active_reprices_and_closes(stored):  # noqa: F811
    async def scenario():
        async with chat(stored) as c:
            await c.say("/active")
            assert "Активных пополнений нет" in c.session.texts()[-1]

            await c.say("/topup 5 USD")
            topup_id = conn_topup_id(c.app)
            await c.press(f"tp:bought:{topup_id}:")
            assert "/active" in c.session.texts()[-1]

            await c.say("/active")
            card = c.session.texts()[-1]
            assert f"#{topup_id} · Получить 5.00 USD" in card and "Идёт защита обмена" in card
            assert "Ещё не переоценивал" in card
            assert c.buttons() == [f"ac:refresh:{topup_id}", f"ac:sold:{topup_id}", f"ac:chart:{topup_id}"]

            await c.press(f"ac:refresh:{topup_id}")
            card = c.session.sent("EditMessageText")[-1].text
            assert "Лотами: <b>" in card and "Цель: 5.00 USD" in card and "Оценка от" in card

            await c.press(f"ac:sold:{topup_id}")
            assert "Сколько пришло на кошелёк Steam, в USD?" in c.session.texts()[-1]
            await c.say("сколько-то")
            assert "Не понял сумму" in c.session.texts()[-1]
            await c.say("4,5")
            assert c.session.texts()[-1] == f"Закрыл пополнение #{topup_id} · Получить 5.00 USD.\nПришло: 4.50 USD"
            topup = topups.get(c.app.conn, topup_id)
            assert topup.status is TopupStatus.CLOSED and topup.received == 450
            assert "Сколько пришло" in "".join(c.session.deleted())  # the question went away

            await c.say("/active")
            assert "Активных пополнений нет" in c.session.texts()[-1]

    run(scenario())


def test_tracking_tasks(stored):  # noqa: F811
    async def scenario():
        async with chat(stored) as c:
            names = [t.name for t in tasks(c.app, c.bot)]
            assert "tracker" in names and "tracker_summary" in names

    run(scenario())


def conn_topup_id(app: App) -> int:
    return app.conn.execute("SELECT MAX(id) FROM topups").fetchone()[0]


def test_topup_asks_mode_and_amount(stored):  # noqa: F811
    async def scenario():
        async with chat(stored) as c:
            await c.say("/topup")
            assert c.buttons() == ["tp:mode:0:receive", "tp:mode:0:spend"]
            await c.press("tp:mode:0:spend")
            assert "Что нужно?" in c.session.deleted()
            assert "Сколько потратить" in c.session.texts()[-1]
            await c.say("lots")
            assert "Не понял сумму" in c.session.texts()[-1]
            await c.say("300")  # the state survived the bad answer
            text = c.session.texts()[-1]
            assert "Потратить 300.00 RUB" in text
            # the question, the error and both typed answers are gone
            deleted = c.session.deleted()
            assert any("Сколько потратить" in t for t in deleted) and any("Не понял сумму" in t for t in deleted)
            assert {3, 4} <= c.session.deleted_ids()  # the owner's messages "lots" and "300"
            topup = topups.get(c.app.conn, conn_topup_id(c.app))
            assert topup.mode is Mode.SPEND and topup.pay_currency == "RUB"

    run(scenario())


def test_another_profile_recalculates(stored):  # noqa: F811
    async def scenario():
        async with chat(stored) as c:
            await c.say("/topup 5")
            first = conn_topup_id(c.app)
            await c.press(f"tp:profiles:{first}:")
            markup = c.session.sent("EditMessageReplyMarkup")[-1].reply_markup
            data = [b.callback_data for row in markup.inline_keyboard for b in row]
            assert f"tp:profile:{first}:aggressive" in data and f"tp:back:{first}:" in data
            await c.press(f"tp:profile:{first}:aggressive")
            assert "Профиль: агрессивный" in c.session.texts()[-1]
            second = topups.get(c.app.conn, conn_topup_id(c.app))
            assert second.id != first and second.profile == "aggressive" and second.target == 500

    run(scenario())


def test_one_plan_at_a_time(stored):  # noqa: F811
    async def scenario():
        async with chat(stored) as c:
            async with c.app.plan_lock:
                await c.say("/topup 5")
            assert "Уже считаю" in c.session.texts()[-1]

    run(scenario())


def test_topup_errors(stored):  # noqa: F811
    async def scenario():
        async with chat(stored) as c:
            await c.say("/topup 5 ABC")
            assert "Валюта ABC не подходит" in c.session.texts()[-1]
            await c.say("/topup 5000 USD")  # over the wallet limit
            # the "working" message turns into the error
            assert "Не получилось: Steam wallet holds" in c.session.sent("EditMessageText")[-1].text
            assert conn_topup_id(c.app) is None

    run(scenario())


def test_start_wizard(stored):  # noqa: F811
    async def scenario():
        async with chat(stored) as c:
            await c.say("/start")
            assert c.buttons() == ["wz:lang:ru", "wz:lang:en"]
            await c.press("wz:lang:en")
            assert "link to your Steam profile" in c.session.texts()[-1]
            assert c.session.sent("SetMyCommands")[-1].commands[0].description == "New top-up"
            await c.say("not a profile at all")
            assert "Profile not found" in c.session.texts()[-1]
            await c.say(f"https://steamcommunity.com/profiles/{STEAM_ID}")
            assert "wz:wallet:EUR" in c.buttons()
            await c.press("wz:wallet:EUR")
            await c.say("usd")  # the payment currency typed
            assert "wz:profile:cautious" in c.buttons()
            await c.press("wz:profile:cautious")
            assert c.buttons() == ["wz:market:lisskins", "wz:market:avan", "wz:done:"]
            await c.press("wz:market:avan")
            await c.press("wz:market:lisskins")  # the last one on stays
            assert c.alerts() == ["At least one market has to stay on."]
            await c.press("wz:done:")
            done = c.session.texts()[-1]
            assert "All set" in done
            assert "Wallet: EUR\nPayment: USD\nSelection profile: cautious\nMarkets: Lis-skins\n" in done
            assert f"Steam profile: https://steamcommunity.com/profiles/{STEAM_ID}" in done
            # every step's question and every typed answer is gone, only the summary stays
            assert set(c.session.messages) - c.session.deleted_ids() == {max(c.session.messages)}

            cfg = c.app.cfg()
            assert cfg.general.language == "en" and cfg.general.default_profile == "cautious"
            assert settings.enabled_markets(cfg) == ["lisskins"]
            assert settings.get(c.app.conn, settings.STEAM_ID) == STEAM_ID
            assert settings.get(c.app.conn, settings.SETUP_DONE) is True

    run(scenario())


def test_settings(stored):  # noqa: F811
    async def scenario():
        async with chat(stored) as c:
            await c.say("/settings")
            assert "Профиль Steam: не указан" in c.session.texts()[-1]
            assert "st:feature:history" in c.buttons()
            await c.press("st:feature:history")
            assert c.app.cfg().features.history is False
            edited = c.session.sent("EditMessageText")[-1]
            assert any("⬜ История" in b.text for row in edited.reply_markup.inline_keyboard for b in row)

            assert "Продаю в Steam: лотами" in c.session.texts()[-1]
            await c.press("st:sale:")
            assert c.app.cfg().general.sale == "instant"
            assert "Продаю в Steam: в заказы, мгновенно" in c.session.sent("EditMessageText")[-1].text

            assert "Типы предметов: любые" in c.session.sent("EditMessageText")[-1].text
            await c.press("st:kinds:")
            assert "Кнопка типа меняет его по кругу" in c.session.sent("EditMessageText")[-1].text
            assert "st:kind_share:" not in c.buttons()
            await c.press("st:kind:case")  # allowed -> preferred
            await c.press("st:kind:sticker")
            await c.press("st:kind:sticker")  # -> excluded
            kinds = c.app.cfg().kinds
            assert kinds.preferred == ["case"] and kinds.excluded == ["sticker"] and kinds.preferred_share == 0.8
            edited = c.session.sent("EditMessageText")[-1]
            names = [b.text for row in edited.reply_markup.inline_keyboard for b in row]
            assert "⭐ Кейсы" in names and "🚫 Стикеры" in names and "✅ Скины" in names
            assert "Доля ⭐ в наборе: 80%" in names
            await c.press("st:kind_share:")
            assert c.app.cfg().kinds.preferred_share == 0.6
            await c.press("st:back:")
            assert "Типы предметов: ⭐ Кейсы (от 60%) · 🚫 Стикеры" in c.session.sent("EditMessageText")[-1].text

            await c.press("st:wallet:")
            await c.say("xyz")
            assert "Не знаю валюту XYZ" in c.session.texts()[-1]
            await c.say("kzt")
            assert c.app.cfg().general.wallet_currency == "KZT"

            await c.press("st:language:")
            await c.press("st:set_language:en")
            assert "Language: English" in c.session.sent("EditMessageText")[-1].text

            await c.press("st:steam:")
            await c.say(STEAM_ID)
            # the settings message itself turns back into the overview
            assert f"https://steamcommunity.com/profiles/{STEAM_ID}" in c.session.sent("EditMessageText")[-1].text
            await c.press("st:steam_forget:")
            assert settings.get(c.app.conn, settings.STEAM_ID) is None

    run(scenario())


def test_cancel_and_unknown(stored):  # noqa: F811
    async def scenario():
        async with chat(stored) as c:
            await c.say("/cancel")
            assert c.session.texts()[-1] == "Отменять нечего."
            await c.say("/topup")
            await c.press("tp:mode:0:receive")
            await c.say("/cancel")
            assert c.session.texts()[-1] == "Отменено."
            await c.say("5")
            assert "Не понял" in c.session.texts()[-1]  # the amount step is over
            await c.press("wz:lang:xx")
            await c.press("zz:whatever")
            assert c.session.sent("AnswerCallbackQuery")[-1].text == "Эта кнопка уже не работает."

    run(scenario())


def test_set_commands(stored):  # noqa: F811
    async def scenario():
        async with chat(stored) as c:
            await set_commands(c.bot, c.app)
            call = c.session.sent("SetMyCommands")[-1]
            assert [cmd.command for cmd in call.commands] == [
                "topup",
                "active",
                "settings",
                "history",
                "stats",
                "alerts",
                "start",
                "help",
                "cancel",
            ]
            assert call.scope.chat_id == OWNER

    run(scenario())


@pytest.mark.parametrize(
    "text, expected",
    [
        ("220", (Mode.RECEIVE, 22000, None)),
        ("220 USD", (Mode.RECEIVE, 22000, "USD")),
        ("220.5usd", (Mode.RECEIVE, 22050, "USD")),
        ("$220", (Mode.RECEIVE, 22000, "USD")),
        ("spend 15 000 RUB", (Mode.SPEND, 1500000, "RUB")),
        ("потратить 15000,50 ₽", (Mode.SPEND, 1500050, "RUB")),
        ("получить 100 eur", (Mode.RECEIVE, 10000, "EUR")),
    ],
)
def test_parse_request(text, expected):
    assert parse_request(text) == expected


@pytest.mark.parametrize("text", ["", "abc", "spend", "0", "-5", "$5 USD", "5 dollars"])
def test_parse_request_rejects(text):
    with pytest.raises(ValueError):
        parse_request(text)


def test_parse_request_keeps_the_asked_mode():
    assert parse_request("300", Mode.SPEND)[0] is Mode.SPEND


def test_money_and_split():
    assert money(1234567, "RUB") == "12 345.67 RUB"
    assert split("a\nb\nc", limit=3) == ["a\nb", "c"]
    assert split("x" * 7, limit=3) == ["xxx", "xxx", "x"]
    assert split("") == [""]
