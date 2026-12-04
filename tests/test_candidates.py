import asyncio
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from conftest import read_fixture

from steam_topup import config as config_module
from steam_topup import fx
from steam_topup.candidates import Context, check, estimate, payments, sources
from steam_topup.markets.store import replace_offers, save_hints
from steam_topup.models import Level, Offer, OrderBook
from steam_topup.steam.client import SteamClient
from steam_topup.steam.fees import seller_receives
from steam_topup.steam.market import SteamMarket, save_orderbook

NOW = datetime.now(UTC)


def make_config(**data):
    return config_module.parse(data)


def offer(name, price=100, market="lisskins", qty=10, **kw):
    return Offer(market, name, price, "USD", qty, f"https://{market}/{name}", **kw)


@pytest.fixture
def rates(conn):
    fx.save(conn, [("USD", "RUB", 90.0, "cbr"), ("EUR", "RUB", 100.0, "cbr")])
    return conn


def context(config, conn, wallet="USD", pay="USD", **kw):
    markets = [m for m in config.markets]
    return Context(
        config,
        config.profiles["balanced"],
        wallet,
        pay,
        {"USD": 1.0},
        fx.rate(conn, pay, wallet),
        payments(conn, config, pay, markets),
        **kw,
    )


def test_payment_rate_with_the_fee(rates):
    config = make_config(payment_methods={"lisskins_sbp": {"fee": 0.03, "min_deposit": 100000}})
    pay = payments(rates, config, "RUB", ["lisskins"])["lisskins"]
    assert pay.method == "lisskins_sbp" and not pay.calibrated
    assert pay.rate == pytest.approx(90 * 1.03)
    assert pay.min_deposit == 100000


def test_payment_calibration_wins(rates):
    config = make_config(payment_methods={"lisskins_sbp": {"fee": 0.03}})
    with rates:
        rates.execute(
            "INSERT INTO deposit_calibrations (market, payment_method, paid, paid_currency, received,"
            " received_currency, created_at) VALUES ('lisskins', 'lisskins_sbp', 1500000, 'RUB', 16520, 'USD', ?)",
            (NOW.isoformat(),),
        )
    pay = payments(rates, config, "RUB", ["lisskins"])["lisskins"]
    assert pay.calibrated and pay.rate == pytest.approx(1500000 / 16520)


def test_payment_without_a_method_uses_the_exchange_rate(rates):
    config = replace(make_config(), payment_methods={})
    pay = payments(rates, config, "EUR", ["lisskins"])["lisskins"]
    assert pay.method is None and pay.rate == pytest.approx(90 / 100) and pay.min_deposit == 0


def test_sources_filter_and_cost(rates):
    config = make_config(markets={"lisskins": {"max_price": 1000, "blacklist": ["Black"]}})
    with rates:
        rates.execute("INSERT INTO items (market_hash_name, marketable, first_seen_at) VALUES ('Unsellable', 0, '')")
    offers = [
        offer("Good", 100),
        offer("Good", 120, market="avan", qty=3),
        offer("Black"),
        offer("Unsellable"),
        offer("Dear", 2000),
        offer("Locked", unlock_at=NOW + timedelta(days=2)),
        offer("Unlocked", unlock_at=NOW - timedelta(days=1)),
        offer("P2P", bot_owned=False),
        offer("TooBig", 900),
    ]
    ctx = context(config, rates, pay="RUB", max_unit_cost=90 * 500)
    grouped = sources(rates, ctx, offers)
    assert set(grouped) == {"Good", "Unlocked"}
    good = grouped["Good"]
    assert [s.offer.market for s in good] == ["lisskins", "avan"]
    assert good[0].unit_cost == pytest.approx(9000) and good[1].stock == 3


def test_estimate_ranks_books_hints_then_stock(rates):
    config = make_config()
    ctx = context(config, rates)
    offers = [offer("Booked", 100), offer("Hinted", 100), offer("Small", 50, qty=2), offer("Deep", 50, qty=50)]
    save_orderbook(rates, OrderBook("Booked", "USD", (Level(200, 5),), (), 5, 0, NOW))
    save_hints(rates, "avan", {"Hinted": 400}, "USD")
    ranked = estimate(rates, ctx, sources(rates, ctx, offers))
    assert [(e.name, e.basis) for e in ranked] == [
        ("Hinted", "hint"),  # 400 * 0.85 = 340 to buy, more than the stored 200
        ("Booked", "orderbook"),
        ("Deep", "none"),
        ("Small", "none"),
    ]
    assert ranked[1].ratio == pytest.approx(seller_receives(200) / 100)


def orderbook_payload(buy, sell=(), currency=1):
    flat = lambda levels: [x for level in levels for x in level]  # noqa: E731
    return {
        "data": {
            "success": True,
            "data": {
                "eCurrency": currency,
                "cBuyOrders": sum(q for _, q in buy),
                "cSellOrders": sum(q for _, q in sell),
                "rgCompactBuyOrders": flat(buy),
                "rgCompactSellOrders": flat(sell),
            },
        }
    }


def run_check(conn, ctx, names, books, **kw):
    calls = []

    def handler(request):
        name = json.loads(request.url.params["qp"])[1]
        calls.append((request.url.path, name))
        if request.url.path == "/market/orderbook":
            return httpx.Response(200, json=orderbook_payload(books[name]))
        return httpx.Response(200, content=read_fixture("steam_price_history.json"))  # ~40 000 sales a day

    async def go():
        async with SteamClient(ctx.config.steam, transport=httpx.MockTransport(handler)) as client:
            ranked = estimate(conn, ctx, sources(conn, ctx, [offer(n) for n in names]))
            return await check(conn, ctx, ranked, SteamMarket(client, conn), **kw)

    found, stats = asyncio.run(go())
    return found, stats, calls


def test_check_keeps_profitable_items(rates, fast_steam):
    conn = rates
    config = make_config(steam={"min_interval": dict.fromkeys(fast_steam.min_interval, 0.0)})
    ctx = context(config, conn)
    books = {"Good": [(200, 3), (150, 100)], "Poor": [(110, 100)], "Empty": []}
    found, stats, calls = run_check(conn, ctx, ["Good", "Poor", "Empty"], books, limit=10)
    assert [c.name for c in found] == ["Good"]
    good = found[0]
    assert good.marginal[:4] == (175, 175, 175, seller_receives(150)) and good.daily_sales > 1000
    assert good.max_qty == good.daily_sales // 10 and len(good.marginal) == 10  # the stock of 10 limits it
    assert stats.dropped == {"brings less than it costs": 1, "no buy orders": 1}
    assert ("/market/actions", "Poor") not in calls  # no history for an item that does not pay


def test_check_uses_the_db_and_stops_when_enough(rates, fast_steam):
    conn = rates
    config = make_config(steam={"min_interval": dict.fromkeys(fast_steam.min_interval, 0.0)})
    ctx = context(config, conn)
    books = {n: [(200, 100)] for n in "ABC"}
    found, _, calls = run_check(conn, ctx, list("ABC"), books, limit=10, enough=lambda found: len(found) >= 2)
    assert len(found) == 2 and len(calls) == 4
    # a second run within the cache time asks Steam nothing
    found, stats, calls = run_check(conn, ctx, list("ABC"), books, limit=10)
    assert len(found) == 3 and calls == [("/market/orderbook", "C"), ("/market/actions", "C")]
    assert stats.requests == 2


def test_check_asks_avan_for_the_depth(rates, fast_steam):
    conn = rates
    config = make_config(steam={"min_interval": dict.fromkeys(fast_steam.min_interval, 0.0)})
    ctx = context(config, conn)
    asked = []

    async def depth(name, max_price):
        asked.append((name, max_price))
        return 7

    async def go():
        transport = httpx.MockTransport(
            lambda r: (
                httpx.Response(200, json=orderbook_payload([(200, 100)]))
                if r.url.path == "/market/orderbook"
                else httpx.Response(200, content=read_fixture("steam_price_history.json"))
            )
        )
        async with SteamClient(ctx.config.steam, transport=transport) as client:
            ranked = estimate(conn, ctx, sources(conn, ctx, [offer("A", market="avan", qty=1)]))
            return await check(conn, ctx, ranked, SteamMarket(client, conn), limit=5, depth=depth)

    found, _ = asyncio.run(go())
    assert asked == [("A", 100)] and found[0].stock == 7


def test_store_refresh_keeps_avan_hints(conn):
    from steam_topup.markets.store import load_hints, refresh

    class Fake:
        id = "avan"
        currency = "USD"
        steam_hints = {"A": 500}

        async def fetch_offers(self):
            return [offer("A", market="avan")]

    assert asyncio.run(refresh(conn, Fake())) == 1
    assert load_hints(conn, NOW - timedelta(minutes=1)) == {"A": (500, "USD")}
    replace_offers(conn, "avan", [])
