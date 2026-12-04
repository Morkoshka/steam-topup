import asyncio
import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from conftest import read_fixture
from test_quote import offline  # noqa: F401 - the fixture: every client answers from tests/fixtures

from steam_topup import cli, db, fx
from steam_topup.candidates import Estimate
from steam_topup.collector import Collector, book_order, fold_quotes
from steam_topup.config import Collect, Config, General
from steam_topup.markets.store import replace_offers, snapshot_time
from steam_topup.models import Level, Offer, OrderBook
from steam_topup.scheduler import NotReady, TryLater
from steam_topup.steam.client import SteamClient
from steam_topup.steam.market import SteamMarket, load_price_history, save_orderbook
from steam_topup.steam.rates import load_rates

NOW = datetime.now(UTC)


def book(name: str, best_buy: int, at: datetime, currency: str = "USD") -> OrderBook:
    return OrderBook(name, currency, (Level(best_buy, 10),), (Level(best_buy + 5, 10),), 10, 10, at)


def offers(conn, stock: dict[str, int]) -> None:
    replace_offers(
        conn,
        "lisskins",
        [Offer("lisskins", n, 4, "USD", qty, f"https://lis-skins.com/{n}") for n, qty in stock.items()],
    )


@pytest.fixture
def ready(conn):
    """Offers for six names and the exchange rate. A: fresh order book; B: an old profitable one; F: an old one that
    brings next to nothing; C, D, E: never seen on Steam, D has the deepest stock."""
    fx.save(conn, [("USD", "RUB", 90.0, "cbr")])
    offers(conn, {"A": 5, "B": 5, "C": 5, "D": 50, "E": 1, "F": 5})
    save_orderbook(conn, book("A", 1000, NOW - timedelta(minutes=30)))
    save_orderbook(conn, book("B", 1000, NOW - timedelta(days=2)))
    save_orderbook(conn, book("F", 1, NOW - timedelta(days=2)))
    return conn


def steam(calls: list, status: dict[str, int] | None = None):
    """Steam answers every name like the saved Revolution Case; `status` overrides the HTTP status per name."""

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        name = json.loads(request.url.params["qp"])[1] if "qp" in request.url.params else None
        calls.append((path, name))
        if name in (status or {}):
            return httpx.Response(status[name], json={"success": False})
        if path == "/market/orderbook":
            return httpx.Response(200, content=read_fixture("steam_orderbook.json"))
        if path == "/market/actions":
            return httpx.Response(200, content=read_fixture("steam_price_history.json"))
        if path == "/market/priceoverview/":
            return httpx.Response(
                200, content=read_fixture(f"steam_priceoverview_{request.url.params['currency']}.json")
            )
        return httpx.Response(404)

    return handler


def run(conn, fast_steam, method: str, config: Config | None = None, calls=None, status=None, passes: int = 1):
    config = config or Config(steam=fast_steam, collect=Collect(orderbooks_per_pass=3, histories_per_pass=5))
    calls = [] if calls is None else calls

    async def go():
        transport = httpx.MockTransport(steam(calls, status))
        async with (
            SteamClient(config.steam, transport=transport, first_backoff=0, retries=0) as client,
            httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(404))) as http,
        ):
            collector = Collector(config, conn, SteamMarket(client, conn), http)
            return [await getattr(collector, method)() for _ in range(passes)]

    reports = asyncio.run(go())
    return reports[-1] if passes == 1 else reports


def names(calls, path="/market/orderbook"):
    return [n for p, n in calls if p == path]


def test_book_order():
    def e(name, ratio):
        return Estimate(name, (), ratio, "none" if ratio is None else "orderbook")

    ranked = [e("good", 2.0), e("almost", 0.95), e("poor", 0.5), e("new1", None), e("new2", None)]
    assert [x.name for x in book_order(ranked)] == ["good", "almost", "new1", "new2", "poor"]


def test_orderbooks_promising_then_unknown_skipping_fresh(ready, fast_steam):
    calls = []
    report = run(ready, fast_steam, "collect_orderbooks", calls=calls)
    # B looks profitable; then the unknown ones by the value of stock; A is fresh, F brings nothing
    assert names(calls) == ["B", "D", "C"]
    assert report == "3 order books, 0 errors"


def test_orderbooks_fresh_ones_are_not_fetched_again(ready, fast_steam):
    calls = []
    run(ready, fast_steam, "collect_orderbooks", calls=calls, passes=2)
    assert names(calls) == ["B", "D", "C", "E", "F"]


def test_orderbooks_stop_on_rate_limit(ready, fast_steam):
    calls = []
    report = run(ready, fast_steam, "collect_orderbooks", calls=calls, status={"B": 429})
    assert names(calls) == ["B"]
    assert report.endswith("stopped: Steam rate limit")


def test_orderbooks_skip_names_steam_rejected(ready, fast_steam):
    calls = []
    reports = run(ready, fast_steam, "collect_orderbooks", calls=calls, status={"B": 500}, passes=2)
    assert reports[0] == "2 order books, 1 errors (first: orderbook: HTTP 500)"
    assert names(calls).count("B") == 1


def test_orderbooks_switched_off(ready, fast_steam):
    config = Config(steam=fast_steam, collect=Collect(orderbooks_per_pass=0))
    assert "switched off" in run(ready, fast_steam, "collect_orderbooks", config=config)


def test_orderbooks_need_offers(conn, fast_steam):
    with pytest.raises(NotReady):
        run(conn, fast_steam, "collect_orderbooks")


def test_histories_for_profitable_names_only(ready, fast_steam):
    calls = []
    report = run(ready, fast_steam, "collect_histories", calls=calls)
    # A and B have order books that bring more than they cost; F does not; the others are unknown
    assert sorted(names(calls, "/market/actions")) == ["A", "B"]
    assert report == "2 price histories, 0 errors"
    calls.clear()
    run(ready, fast_steam, "collect_histories", calls=calls)
    assert names(calls, "/market/actions") == []  # cached for a day
    assert load_price_history(ready, "B", NOW - timedelta(minutes=5)) is not None


def test_steam_rates_not_needed_in_usd(conn, fast_steam):
    calls = []
    report = run(conn, fast_steam, "refresh_steam_rates", calls=calls)
    assert "nothing to fetch" in report and calls == []


def test_steam_rates_of_wallet_and_server(conn, fast_steam):
    save_orderbook(conn, book("A", 10, NOW, currency="EUR"))  # Steam answers this server in euro
    config = Config(general=General(wallet_currency="RUB"), steam=fast_steam)
    report = run(conn, fast_steam, "refresh_steam_rates", config=config)
    assert "EUR" in report and "RUB" in report
    assert {"USD", "EUR", "RUB"} <= set(load_rates(conn, NOW - timedelta(minutes=1)))


def test_steam_rates_rate_limit_is_try_later(conn, fast_steam):
    save_orderbook(conn, book("A", 10, NOW, currency="EUR"))

    def limited(request):
        return httpx.Response(429)

    async def go():
        async with (
            SteamClient(fast_steam, transport=httpx.MockTransport(limited), first_backoff=0, retries=0) as client,
            httpx.AsyncClient() as http,
        ):
            await Collector(Config(steam=fast_steam), conn, SteamMarket(client, conn), http).refresh_steam_rates()

    with pytest.raises(TryLater, match="Steam rate limit"):
        asyncio.run(go())


def test_ranking_without_the_wallet_rate_counts_in_usd(ready, fast_steam):
    """No Steam rate for RUB yet: the order books in USD still rank the names."""
    config = Config(general=General(wallet_currency="RUB"), steam=fast_steam, collect=Collect(orderbooks_per_pass=1))
    calls = []
    run(ready, fast_steam, "collect_orderbooks", config=config, calls=calls)
    assert names(calls) == ["B"]


def test_tasks_and_their_last_runs(ready, fast_steam):
    async def go():
        async with httpx.AsyncClient() as http, SteamClient(fast_steam) as client:
            return Collector(Config(), ready, SteamMarket(client, ready), http).tasks()

    tasks = {t.name: t for t in asyncio.run(go())}
    assert list(tasks) == ["fx", "lisskins", "avan", "steam_rates", "orderbooks", "histories", "cleanup"]
    assert tasks["lisskins"].last_done() == snapshot_time(ready, "lisskins")
    assert tasks["avan"].last_done() is None
    assert tasks["fx"].last_done() is not None
    assert tasks["lisskins"].every == timedelta(minutes=480)


def quotes_on(conn, day: datetime, prices: list[int | None]) -> None:
    for i, price in enumerate(prices):
        at = day.replace(hour=1 + i)
        buy = (Level(price, 1),) if price else ()
        save_orderbook(conn, OrderBook("X", "USD", buy, (Level(500, 1),), len(buy), 1, at))


def test_fold_quotes_keeps_recent_days():
    conn = db.connect(":memory:")
    now = datetime(2026, 12, 4, 15, tzinfo=UTC)
    old = datetime(2026, 9, 1, tzinfo=UTC)
    quotes_on(conn, old, [100, 200, None])
    quotes_on(conn, now.replace(hour=0), [300])
    removed, days = fold_quotes(conn, 90, now)
    assert (removed, days) == (3, 1)
    row = conn.execute("SELECT * FROM steam_quotes_daily").fetchone()
    assert (row["day"], row["best_buy_min"], row["best_buy_max"], row["best_buy_avg"], row["samples"]) == (
        "2026-09-01",
        100,
        200,
        150,
        3,
    )
    assert (row["best_sell_min"], row["best_sell_avg"]) == (500, 500)
    assert conn.execute("SELECT COUNT(*) FROM steam_quotes").fetchone()[0] == 1

    # a late quote of an already folded day merges into its row
    quotes_on(conn, old, [400])
    assert fold_quotes(conn, 90, now) == (1, 1)
    row = conn.execute("SELECT * FROM steam_quotes_daily").fetchone()
    assert (row["best_buy_min"], row["best_buy_max"], row["samples"]) == (100, 400, 4)
    assert row["best_buy_avg"] == round((150 * 3 + 400) / 4)
    conn.close()


def test_collect_once_from_the_command_line(offline, capsys):  # noqa: F811
    conn = db.connect(_db_path(offline))
    offers(conn, {"Revolution Case": 100})
    conn.close()
    tasks = ["fx", "steam_rates", "orderbooks", "histories", "cleanup"]
    argv = [*offline, "collect", "--once", *(x for t in tasks for x in ("--only", t))]
    assert cli.main(argv) == 0
    conn = db.connect(_db_path(offline))
    assert conn.execute("SELECT COUNT(*) FROM steam_quotes").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM fx_rates").fetchone()[0] > 0
    conn.close()


def test_collect_unknown_task(offline, capsys):  # noqa: F811
    assert cli.main([*offline, "collect", "--once", "--only", "nope"]) == 2
    assert "no task 'nope'" in capsys.readouterr().err


def _db_path(argv: list[str]) -> str:
    config = argv[argv.index("--config") + 1]
    text = open(config, encoding="utf-8").read()
    return text.split('db_path = "')[1].split('"')[0]
