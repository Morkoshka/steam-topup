import asyncio
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from conftest import json_fixture, read_fixture

from steam_topup.models import Level
from steam_topup.steam.client import SteamClient, SteamError
from steam_topup.steam.market import (
    SteamMarket,
    load_orderbook,
    parse_money,
    parse_orderbook,
    parse_price_history,
    parse_priceoverview,
)

NAME = "Revolution Case"
NOW = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)


def test_orderbook():
    book = parse_orderbook(json_fixture("steam_orderbook.json"), NAME, NOW)
    assert book.currency == "EUR"
    assert book.best_buy == 10
    assert book.best_sell == 11
    assert book.buy[:2] == (Level(10, 56233), Level(9, 290534))
    assert len(book.buy) == 8 and len(book.sell) == 30
    assert [lv.price for lv in book.buy] == sorted((lv.price for lv in book.buy), reverse=True)
    assert [lv.price for lv in book.sell] == sorted(lv.price for lv in book.sell)
    assert book.buy_count == 1806452 and book.sell_count == 559952


def test_orderbook_unexpected_answer():
    with pytest.raises(SteamError, match="unexpected"):
        parse_orderbook({"data": {"success": True, "data": {}}}, NAME, NOW)
    with pytest.raises(SteamError, match="success=false"):
        parse_orderbook({"data": {"success": False}}, NAME, NOW)


def test_price_history():
    history = parse_price_history(json_fixture("steam_price_history.json"), NAME, NOW)
    assert history.currency == "EUR"
    assert len(history.points) == 63
    first, last = history.points[0], history.points[-1]
    assert first.at == datetime(2023, 2, 10, tzinfo=UTC)
    assert first.median_price == 1246  # 12.4559... EUR
    assert first.volume == 79764
    assert last.median_price == 11 and last.volume == 1638
    assert history.volume_since(last.at) == 1638


@pytest.mark.parametrize(
    ("text", "minor"),
    [
        ("$25.93", 2593),
        ("23,99€", 2399),
        ("2143,80 руб.", 214380),
        ("1 234,56₸", 123456),
        ("$1,234.5", 123450),
        ("¥ 1,234", 123400),
        ("12 €", 1200),
        ("", None),
        (None, None),
        ("--", None),
    ],
)
def test_parse_money(text, minor):
    assert parse_money(text) == minor


def test_priceoverview():
    rub = parse_priceoverview(json_fixture("steam_priceoverview_5.json"), "RUB")
    assert (rub.lowest_price, rub.median_price, rub.volume) == (214380, 214340, 86)
    usd = parse_priceoverview(json_fixture("steam_priceoverview_1.json"), "USD")
    assert usd.lowest_price == 2593
    with pytest.raises(SteamError):
        parse_priceoverview({"success": False}, "USD")


def steam_handler(calls: list[str]):
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path == "/market/orderbook":
            return httpx.Response(200, content=read_fixture("steam_orderbook.json"))
        if request.url.path == "/market/actions":
            return httpx.Response(200, content=read_fixture("steam_price_history.json"))
        if request.url.path == "/market/priceoverview/":
            return httpx.Response(
                200, content=read_fixture(f"steam_priceoverview_{request.url.params['currency']}.json")
            )
        return httpx.Response(404)

    return handler


def test_market_saves_orderbook(conn, fast_steam):
    calls = []

    async def run():
        async with SteamClient(fast_steam, transport=httpx.MockTransport(steam_handler(calls))) as client:
            return await SteamMarket(client, conn).orderbook(NAME)

    book = asyncio.run(run())
    assert calls == ["/market/orderbook"]
    saved = load_orderbook(conn, NAME, datetime.now(UTC) - timedelta(minutes=1))
    assert saved is not None
    assert (saved.currency, saved.buy, saved.sell) == (book.currency, book.buy, book.sell)
    assert load_orderbook(conn, NAME, datetime.now(UTC) + timedelta(minutes=1)) is None


def test_price_history_is_cached_in_the_db(conn, fast_steam):
    calls = []

    async def run():
        # two clients: the second has an empty memory cache, so only the db can answer
        for _ in range(2):
            async with SteamClient(fast_steam, transport=httpx.MockTransport(steam_handler(calls))) as client:
                history = await SteamMarket(client, conn).price_history(NAME)
        return history

    history = asyncio.run(run())
    assert calls == ["/market/actions"]
    assert history.currency == "EUR" and len(history.points) == 63
    assert history.points[-1].median_price == 11


def test_priceoverview_rejects_unknown_currency(fast_steam):
    async def run():
        async with SteamClient(fast_steam, transport=httpx.MockTransport(steam_handler([]))) as client:
            await SteamMarket(client).priceoverview(NAME, "XXX")

    with pytest.raises(SteamError, match="XXX"):
        asyncio.run(run())
