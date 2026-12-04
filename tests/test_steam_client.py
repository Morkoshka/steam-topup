import asyncio
import time

import httpx
import pytest

from steam_topup.config import Steam
from steam_topup.steam.client import Priority, RateLimited, SteamClient, SteamError


def make_client(handler, interval=0.0, **kwargs) -> SteamClient:
    config = Steam(
        min_interval={"orderbook": interval, "priceoverview": interval},
        cache_ttl={"orderbook": 600, "priceoverview": 0},
    )
    return SteamClient(config, transport=httpx.MockTransport(handler), first_backoff=0.01, **kwargs)


def ok(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json={"q": request.url.params.get("q")})


def test_gate_keeps_the_interval():
    async def run():
        async with make_client(ok, interval=0.05) as client:
            start = time.monotonic()
            for i in range(3):
                await client.get_json("priceoverview", "/x", {"q": i})
            return time.monotonic() - start

    assert asyncio.run(run()) >= 0.1


def test_higher_priority_goes_first():
    order = []

    def handler(request):
        order.append(request.url.params["q"])
        return ok(request)

    async def run():
        async with make_client(handler, interval=0.05) as client:
            first = asyncio.create_task(client.get_json("priceoverview", "/x", {"q": "user"}))
            await asyncio.sleep(0.01)  # the first one is through, the gate is closed for 50 ms
            deals = asyncio.create_task(client.get_json("priceoverview", "/x", {"q": "deals"}, priority=Priority.DEALS))
            await asyncio.sleep(0)
            tracking = asyncio.create_task(
                client.get_json("priceoverview", "/x", {"q": "tracking"}, priority=Priority.TRACKING)
            )
            await asyncio.gather(first, deals, tracking)

    asyncio.run(run())
    assert order == ["user", "tracking", "deals"]


def test_endpoints_have_separate_gates():
    async def run():
        async with make_client(ok, interval=10.0) as client:
            await client.get_json("priceoverview", "/x", {"q": 1})
            # priceoverview is closed for 10 s, the order book is not
            await asyncio.wait_for(client.get_json("orderbook", "/y", {"q": 1}), 1)

    asyncio.run(run())


def test_retries_after_429_and_resets_the_pause():
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(429) if len(calls) < 3 else ok(request)

    async def run():
        async with make_client(handler) as client:
            data = await client.get_json("priceoverview", "/x", {"q": "a"})
            return data, client._gates["priceoverview"].backoff

    data, backoff = asyncio.run(run())
    assert data == {"q": "a"}
    assert len(calls) == 3
    assert backoff == 0


def test_backoff_doubles_up_to_the_limit():
    async def run():
        async with make_client(ok) as client:
            gate = client._gate("priceoverview")
            return [gate.penalize(1, 5) for _ in range(5)]

    assert asyncio.run(run()) == [1, 2, 4, 5, 5]


def test_gives_up_after_the_retries():
    async def run():
        async with make_client(lambda r: httpx.Response(429), retries=2) as client:
            await client.get_json("priceoverview", "/x")

    with pytest.raises(RateLimited):
        asyncio.run(run())


def test_cache_answers_without_a_request():
    calls = []

    def handler(request):
        calls.append(1)
        return ok(request)

    async def run():
        async with make_client(handler) as client:
            await client.get_json("orderbook", "/x", {"q": "a"})
            await client.get_json("orderbook", "/x", {"q": "a"})
            await client.get_json("orderbook", "/x", {"q": "b"})
            await client.get_json("orderbook", "/x", {"q": "a"}, use_cache=False)

    asyncio.run(run())
    assert len(calls) == 3


def test_html_answer_is_an_error():
    async def run():
        async with make_client(lambda r: httpx.Response(200, text="<html>")) as client:
            await client.get_json("orderbook", "/x")

    with pytest.raises(SteamError, match="not JSON"):
        asyncio.run(run())


def test_other_status_is_an_error():
    async def run():
        async with make_client(lambda r: httpx.Response(403)) as client:
            await client.get_json("orderbook", "/x")

    with pytest.raises(SteamError, match="403"):
        asyncio.run(run())


def test_cancelled_waiter_does_not_block_the_gate():
    async def run():
        async with make_client(ok, interval=0.05) as client:
            await client.get_json("priceoverview", "/x", {"q": 1})
            waiting = asyncio.create_task(client.get_json("priceoverview", "/x", {"q": 2}))
            await asyncio.sleep(0.01)
            waiting.cancel()
            with pytest.raises(asyncio.CancelledError):
                await waiting
            return await asyncio.wait_for(client.get_json("priceoverview", "/x", {"q": 3}), 1)

    assert asyncio.run(run()) == {"q": "3"}
