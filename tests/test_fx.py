import asyncio
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from conftest import json_fixture, read_fixture

from steam_topup import fx


def test_parse_cbr():
    rates = {base: (quote, rate, source) for base, quote, rate, source in fx.parse_cbr(read_fixture("cbr_daily.xml"))}
    assert set(rates) == {"USD", "EUR", "KZT", "JPY"}
    assert all(quote == "RUB" and source == "cbr" for quote, _, source in rates.values())
    assert 50 < rates["USD"][1] < 200
    assert rates["KZT"][1] < 1  # quoted per 100 tenge, VunitRate is per one


def test_parse_open_er_api():
    rates = fx.parse_open_er_api(json_fixture("open_er_api.json"))
    pairs = {(b, q) for b, q, _, _ in rates}
    assert ("USD", "RUB") in pairs and ("USD", "USD") not in pairs
    with pytest.raises(fx.FxError):
        fx.parse_open_er_api({"result": "error"})


def test_rate_lookup(conn):
    now = datetime.now(UTC)
    fx.save(
        conn,
        [
            ("USD", "RUB", 90.0, "open_er_api"),
            ("USD", "EUR", 0.9, "open_er_api"),
            ("USD", "RUB", 80.0, "cbr"),
            ("KZT", "RUB", 0.2, "cbr"),
        ],
        now,
    )
    assert fx.rate(conn, "USD", "USD") == 1.0
    assert fx.rate(conn, "USD", "RUB") == 80.0  # the Central Bank wins for rubles
    assert fx.rate(conn, "RUB", "USD") == pytest.approx(1 / 80)
    assert fx.rate(conn, "EUR", "RUB") == pytest.approx(80 / 0.9)  # through USD
    assert fx.rate(conn, "KZT", "USD") == pytest.approx(0.2 / 80)  # through RUB
    assert fx.convert(conn, 100_00, "USD", "RUB") == 8000_00
    with pytest.raises(fx.FxError):
        fx.rate(conn, "USD", "GBP")


def test_stale_rates_are_ignored(conn):
    fx.save(conn, [("USD", "RUB", 80.0, "cbr")], datetime.now(UTC) - timedelta(days=5))
    with pytest.raises(fx.FxError):
        fx.rate(conn, "USD", "RUB")
    assert fx.rate(conn, "USD", "RUB", max_age=timedelta(days=6)) == 80.0


def test_refresh_survives_one_source_down(conn):
    def handler(request):
        if request.url.host == "open.er-api.com":
            return httpx.Response(200, content=read_fixture("open_er_api.json"))
        return httpx.Response(503)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            return await fx.refresh(conn, http)

    assert asyncio.run(run()) == 4
    assert fx.rate(conn, "USD", "EUR") > 0


def test_refresh_fails_when_every_source_is_down(conn):
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(503))) as http:
            await fx.refresh(conn, http)

    with pytest.raises(fx.FxError):
        asyncio.run(run())
