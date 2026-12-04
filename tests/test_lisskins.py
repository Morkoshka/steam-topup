import asyncio
import gzip
import json

import httpx
import pytest
from conftest import json_fixture, read_fixture

from steam_topup.config import Market
from steam_topup.markets.lisskins import LisSkins, LisSkinsError, iter_offers, parse_quick, slug_url


async def chunks(data: bytes, size: int):
    for i in range(0, len(data), size):
        yield data[i : i + size]


async def collect(data: bytes, size: int) -> list[dict]:
    return [o async for o in iter_offers(chunks(data, size))]


@pytest.mark.parametrize("size", [1, 7, 100, 1 << 20])
def test_stream_parser_any_chunk_size(size):
    data = read_fixture("lisskins_full.json")
    offers = asyncio.run(collect(data, size))
    assert offers == json.loads(data)["items"]


def test_stream_parser_cut_file():
    data = read_fixture("lisskins_full.json")
    with pytest.raises(LisSkinsError, match="ended"):
        asyncio.run(collect(data[: len(data) // 2], 100))


def test_stream_parser_broken_file():
    data = b'{"items":[' + b'{"name":"x",' + b" " * (2 << 20) + b"!!}]}"
    with pytest.raises(LisSkinsError, match="broken"):
        asyncio.run(collect(data, 1 << 16))


def test_quick_export():
    rows = parse_quick(json_fixture("lisskins_quick.json"))
    row = rows["★ Hand Wraps | Giraffe (Battle-Scarred)"]
    assert (row.price, row.count) == (3063, 271)
    assert row.url == "https://lis-skins.com/market/csgo/%E2%98%85-hand-wraps-giraffe-battle-scarred/"


def test_slug_url_for_plain_names():
    for row in json_fixture("lisskins_quick.json"):
        if row["name"].isascii():
            assert slug_url(row["name"]) == row["url"]


def full_export() -> bytes:
    """The saved export plus offers of other sellers and locked ones, which the adapter must skip."""
    data = json_fixture("lisskins_full.json")
    case = next(o for o in data["items"] if o["name"] == "Dreams & Nightmares Case")
    data["items"] += [
        {**case, "price": 0.10, "is_internal": False, "delivery_type": 2},
        {**case, "price": 0.11, "unlock_at": "2026-12-10T00:00:00.000000Z"},
        {**case, "name": "Not In Quick Export", "price": 1.0},
    ]
    return json.dumps(data).encode()


def handler(request: httpx.Request) -> httpx.Response:
    if request.url.path.endswith("/csgo.json"):
        return httpx.Response(200, content=read_fixture("lisskins_quick.json"))
    if request.url.path.endswith("/api_csgo_full.json"):
        # the server sends the export gzip-encoded; httpx decodes it while streaming
        return httpx.Response(200, content=gzip.compress(full_export()), headers={"Content-Encoding": "gzip"})
    return httpx.Response(404)


def test_fetch_offers():
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            market = LisSkins(Market(), http)
            return market, await market.fetch_offers()

    market, offers = asyncio.run(run())
    by_name = {o.market_hash_name: o for o in offers}
    assert market.last_stats == {"offers": 11, "external": 1, "locked": 1, "names": 4}

    case = by_name["Dreams & Nightmares Case"]
    assert (case.price, case.qty) == (58, 1)  # 0.58, the four at 0.72 are more than 1% dearer
    assert case.url == "https://lis-skins.com/market/csgo/dreams-&-nightmares-case/"
    assert case.bot_owned and case.unlock_at is None and case.currency == "USD"

    glass = by_name["M4A1-S | Leaded Glass (Factory New)"]
    assert (glass.price, glass.qty) == (6185, 1)
    assert by_name["Not In Quick Export"].url == "https://lis-skins.com/market/csgo/not-in-quick-export/"


def test_price_band_counts_close_offers_at_the_highest_price():
    data = {"items": [{"name": "A", "price": p, "unlock_at": None, "is_internal": True} for p in (1.00, 1.01, 1.02)]}

    def band_handler(request):
        if request.url.path.endswith("/csgo.json"):
            return httpx.Response(200, json=[])
        return httpx.Response(200, json=data)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(band_handler)) as http:
            return await LisSkins(Market(), http).fetch_offers()

    (offer,) = asyncio.run(run())
    assert (offer.price, offer.qty) == (101, 2)


def test_only_usd():
    with pytest.raises(LisSkinsError, match="USD"):
        LisSkins(Market(currency="RUB"), httpx.AsyncClient())
