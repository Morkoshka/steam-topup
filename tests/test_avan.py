import asyncio
import copy
from datetime import UTC, datetime

import httpx
import pytest
from conftest import json_fixture

from steam_topup.config import Market
from steam_topup.markets.avan import Avan, AvanError, parse_catalog, parse_steam_prices

NOW = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)


def test_parse_catalog_drops_long_distance_offers():
    offers = parse_catalog(json_fixture("avan_catalog.json"), "USD", NOW)
    by_name = {o.market_hash_name: o for o in offers}
    # three of the five rows deliver "up to 12 h" from other sellers
    assert set(by_name) == {
        "Souvenir Sawed-Off | Irradiated Alert (Well-Worn)",
        "StatTrak™ Nova | Wood Fired (Minimal Wear)",
    }
    nova = by_name["StatTrak™ Nova | Wood Fired (Minimal Wear)"]
    assert nova.price == 30 and nova.currency == "USD"
    assert nova.qty == 1  # 54 offers, but from 0.30 to 1.41: how many at 0.30 is unknown
    assert nova.unlock_at is None  # unhold_at is in the past
    assert nova.url == "https://avan.market/en/market/cs/stattraktm-nova-wood-fired-minimal-wear"
    assert nova.bot_owned


def test_parse_catalog_qty_and_lock():
    payload = copy.deepcopy(json_fixture("avan_catalog.json"))
    row = payload["data"][0]
    row["max_sell_price"] = row["min_sell_price"]
    row["sell_item"]["unhold_at"] = "2026-12-08T00:00:00.000Z"
    (offer,) = [o for o in parse_catalog(payload, "USD", NOW) if o.market_hash_name == row["full_name"]]
    assert offer.qty == 2
    assert offer.unlock_at == datetime(2026, 12, 8, tzinfo=UTC)


def test_parse_catalog_keeps_the_cheapest_phase():
    payload = copy.deepcopy(json_fixture("avan_catalog.json"))
    first = payload["data"][0]
    dearer = copy.deepcopy(first)
    dearer["sell_item"]["sell_price"] = 9.99
    payload["data"] = [dearer, first]
    (offer,) = parse_catalog(payload, "USD", NOW)
    assert offer.price == 247


def test_fetch_offers_pages_and_filters():
    seen = []

    def handler(request):
        params = dict(request.url.params)
        seen.append(params)
        payload = copy.deepcopy(json_fixture("avan_catalog.json"))
        payload["next_page"] = None if params["page"] == "2" else 2
        return httpx.Response(200, json=payload)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            avan = Avan(Market(currency="RUB"), http, pages=5, pause=0)
            return await avan.fetch_offers(), avan.steam_hints

    offers, hints = asyncio.run(run())
    assert [p["page"] for p in seen] == ["1", "2"]  # stopped at the last page
    assert all(p["long_distance"] == "false" and p["sort"] == "5" and p["currency"] == "2" for p in seen)
    assert len(offers) == 2 and offers[0].currency == "RUB"
    # Steam prices of every row, long-distance ones included: a hint does not depend on who sells
    assert hints == parse_steam_prices(json_fixture("avan_catalog.json")) and len(hints) > len(offers)


def test_parse_steam_prices():
    payload = json_fixture("avan_catalog.json")
    row = payload["data"][4]
    prices = parse_steam_prices(payload)
    assert prices[row["full_name"]] == round(row["steam_price"] * 100)
    assert parse_steam_prices({"data": [{"full_name": "X", "steam_price": None}, {"steam_price": 1}]}) == {}


def test_search_and_depth():
    def handler(request):
        payload = copy.deepcopy(json_fixture("avan_catalog.json"))
        name = request.url.params["name"]
        payload["data"] = [r for r in payload["data"] if r["full_name"] == name]
        if "price_max" in request.url.params:
            assert request.url.params["price_max"] == "0.31"
            payload["data"][0]["sell_items_count"] = 7
        return httpx.Response(200, json=payload)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            market = Avan(Market(), http)
            name = "StatTrak™ Nova | Wood Fired (Minimal Wear)"
            return await market.search(name), await market.depth(name, 31), await market.search("Nothing")

    found, depth, missing = asyncio.run(run())
    assert found is not None and found.price == 30
    assert depth == 7
    assert missing is None


def test_currency_check():
    with pytest.raises(AvanError):
        Avan(Market(currency="EUR"), httpx.AsyncClient())
