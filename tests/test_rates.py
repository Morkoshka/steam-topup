import asyncio
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from test_steam_market import steam_handler

from steam_topup.steam.client import SteamClient, SteamError
from steam_topup.steam.market import SteamMarket
from steam_topup.steam.rates import convert, ensure_rates, fetch_rates, load_rates, save_rates


def test_fetch_rates_from_priceoverview(fast_steam):
    async def run():
        async with SteamClient(fast_steam, transport=httpx.MockTransport(steam_handler([]))) as client:
            return await fetch_rates(SteamMarket(client), {"EUR", "RUB", "USD"})

    rates = asyncio.run(run())
    assert rates["USD"] == 1.0
    assert rates["EUR"] == pytest.approx(23.99 / 25.93)
    assert rates["RUB"] == pytest.approx(2143.80 / 25.93)


def test_ensure_rates_stores_and_reuses(conn, fast_steam):
    calls = []

    async def run():
        for _ in range(2):
            async with SteamClient(fast_steam, transport=httpx.MockTransport(steam_handler(calls))) as client:
                rates = await ensure_rates(conn, SteamMarket(client), {"EUR", "RUB"})
        return rates

    rates = asyncio.run(run())
    assert len(calls) == 3  # USD, EUR and RUB once
    assert set(rates) == {"USD", "EUR", "RUB"}


def test_load_rates_takes_the_latest_fresh_one(conn):
    now = datetime.now(UTC)
    save_rates(conn, {"USD": 1.0, "RUB": 80.0}, now - timedelta(hours=10))
    save_rates(conn, {"RUB": 82.0, "EUR": 0.9}, now - timedelta(hours=1))
    assert load_rates(conn, now - timedelta(hours=4)) == {"USD": 1.0, "RUB": 82.0, "EUR": 0.9}
    assert load_rates(conn, now) == {"USD": 1.0}


def test_convert():
    rates = {"USD": 1.0, "EUR": 0.925, "RUB": 82.68}
    assert convert(1000, "USD", "USD", rates) == 1000
    assert convert(1000, "USD", "RUB", rates) == 82680
    assert convert(10, "EUR", "RUB", rates) == 894
    with pytest.raises(SteamError, match="KZT"):
        convert(10, "KZT", "USD", rates)
