import copy

import httpx
import pytest
from conftest import json_fixture, read_fixture
from test_steam_market import steam_handler

from steam_topup import cli

NAME = "Revolution Case"


def router(request: httpx.Request) -> httpx.Response:
    host = request.url.host
    if host == "steamcommunity.com":
        return steam_handler([])(request)
    if host == "avan.market":
        payload = copy.deepcopy(json_fixture("avan_catalog.json"))
        row = payload["data"][4]  # an instant offer
        row["full_name"] = request.url.params["name"]
        payload["data"] = [row]
        return httpx.Response(200, json=payload)
    if host == "www.cbr.ru":
        return httpx.Response(200, content=read_fixture("cbr_daily.xml"))
    if host == "open.er-api.com":
        return httpx.Response(200, content=read_fixture("open_er_api.json"))
    return httpx.Response(404)


@pytest.fixture
def offline(monkeypatch, tmp_path):
    """Every httpx client answers from the saved responses; settings without pauses; the db in a temp dir."""
    real = httpx.AsyncClient

    class Mocked(real):
        def __init__(self, *args, **kwargs):
            kwargs["transport"] = httpx.MockTransport(router)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", Mocked)
    config = tmp_path / "config.toml"
    db = (tmp_path / "test.db").as_posix()
    config.write_text(
        f'[general]\ndb_path = "{db}"\n'
        "[steam.min_interval]\norderbook = 0.0\nprice_history = 0.0\npriceoverview = 0.0\n",
        encoding="utf-8",
    )
    return ["--config", str(config), "--env", str(tmp_path / "none.env")]


def test_quote_in_wallet_currency(offline, capsys):
    assert cli.main([*offline, "quote", NAME, "--wallet", "RUB"]) == 0
    out = capsys.readouterr().out
    rate = 2143.80 / 23.99  # RUB per EUR by Steam's rates from priceoverview
    assert f"1 EUR = {rate:.4f} RUB" in out
    best = round(10 * rate)  # the best buy order, 0.10 EUR
    assert f"{best / 100:.2f} RUB" in out
    assert "Buy orders: 1806452 in total" in out
    assert "avan" in out and "instant sale gives x" in out
    assert "https://avan.market/en/market/cs/" in out


def test_quote_in_the_server_currency_needs_no_rates(offline, capsys):
    assert cli.main([*offline, "quote", NAME, "--wallet", "EUR"]) == 0
    out = capsys.readouterr().out
    assert "Steam's rate" not in out
    assert "0.10 EUR  you get" in out


def test_quote_unknown_item(offline, monkeypatch, capsys):
    empty = {"data": {"success": True, "data": {"eCurrency": 3, "cBuyOrders": 0, "cSellOrders": 0}}}

    def handler(request):
        if request.url.path == "/market/orderbook":
            return httpx.Response(200, json=empty)
        return router(request)

    monkeypatch.setitem(globals(), "router", handler)  # Mocked looks the router up at request time
    assert cli.main([*offline, "quote", "No Such Item"]) == 1
    assert "exact market_hash_name" in capsys.readouterr().err
