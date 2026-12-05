"""tracker.py: statuses, re-pricing, shortage warnings and the day the items can be sold, without the network."""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from steam_topup import config as config_module
from steam_topup import settings, topups, tracker
from steam_topup.models import Level, Mode, OrderBook, Plan, PlanItem, PricePoint, Sale, TopupStatus
from steam_topup.steam import inventory
from steam_topup.steam.client import RateLimited
from steam_topup.steam.inventory import InventoryItem
from steam_topup.steam.market import PriceHistory

BOUGHT = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
SID = "76561197960287930"


class Clock:
    def __init__(self, at: datetime) -> None:
        self.at = at

    def __call__(self) -> datetime:
        return self.at


class FakeSteam:
    """Order books in USD; `buy` is the best buy order of each name, what the buyer pays, cents."""

    def __init__(self, buy: dict[str, int]) -> None:
        self.buy = buy
        self.client = SimpleNamespace(config=config_module.Steam())  # for the rates' cache ttl
        self.fail = False

    async def orderbook(self, name, priority):
        if self.fail:
            raise RateLimited("orderbook: HTTP 429")
        price = self.buy[name]
        return OrderBook(name, "USD", (Level(price, 100),), (Level(price + 20, 100),), 100, 100, datetime.now(UTC))

    async def price_history(self, name, priority):
        at = datetime(2026, 12, 5, tzinfo=UTC)
        points = tuple(PricePoint(at - timedelta(hours=h), self.buy[name] + 10, 5) for h in range(24))
        return PriceHistory(name, "USD", points, at)


def make_plan(mode: Mode = Mode.RECEIVE, target: int = 1000) -> Plan:
    items = (
        PlanItem("lisskins", "Case A", 2, 300, "USD", "https://lis-skins.com/a", 900, 950),
        PlanItem("avan", "Case B", 1, 100, "USD", "https://avan.market/b", 200, 210),
    )
    return Plan(mode, target, "USD", "USD", "RUB", "balanced", items, 50000, 1100, 1160, BOUGHT, BOUGHT)


@pytest.fixture
def cfg(conn):
    base = config_module.Config()

    def effective():
        return settings.effective(base, conn)

    return effective


def bought(conn, plan: Plan | None = None) -> int:
    topup_id = topups.save_plan(conn, plan or make_plan())
    topups.mark_bought(conn, topup_id, 7, at=BOUGHT)
    return topup_id


def run(t: tracker.Tracker, only=None):
    return asyncio.run(t.run(only))


def seen(*items: tuple[str, str, bool]) -> list[InventoryItem]:
    return [InventoryItem(a, n, m, m) for a, n, m in items]


def test_repricing_and_shortage_warnings(conn, cfg):
    topup_id = bought(conn)
    # one unit brings seller_receives(price): 600 -> 522, 400 -> 349 (fees 5% + 10%, each at least 1 cent)
    steam = FakeSteam({"Case A": 600, "Case B": 400})
    clock = Clock(BOUGHT + timedelta(hours=4))
    t = tracker.Tracker(conn, steam, cfg, clock)

    assert run(t) == []  # 2 * 522 + 349 = 1393 instant, more by listing: the goal of 1000 is met
    v = tracker.last_valuation(conn, topups.get(conn, topup_id), 1000)
    assert v.instant == 2 * 522 + 349 and v.listing == 2 * 531 + 358
    assert v.items[0].buy_price == 600 and v.items[0].daily_sales == 120

    steam.buy = {"Case A": 400, "Case B": 200}  # listing at 410 / 210 (capped by recent sales): 2 * 358 + 183 = 899
    events = run(t)
    assert [e.kind for e in events] == ["short"]
    assert events[0].valuation.shortfall(Sale.LISTING) == 1000 - 899
    assert tracker.last_shortfall(topups.get(conn, topup_id)) == 101

    steam.buy = {"Case A": 395, "Case B": 200}  # a little worse: no new warning
    assert run(t) == []
    steam.buy = {"Case A": 300, "Case B": 200}  # much worse: warned again
    assert [e.kind for e in run(t)] == ["short"]
    steam.buy = {"Case A": 600, "Case B": 400}
    assert [e.kind for e in run(t)] == ["covered"]
    assert topups.get(conn, topup_id).last_warning is None
    assert conn.execute("SELECT COUNT(*) FROM topup_snapshots").fetchone()[0] == 5


def test_sellable_on_day_seven(conn, cfg):
    topup_id = bought(conn)
    steam = FakeSteam({"Case A": 600, "Case B": 400})
    clock = Clock(BOUGHT + timedelta(days=6))
    t = tracker.Tracker(conn, steam, cfg, clock)
    assert run(t) == []
    assert topups.get(conn, topup_id).status is TopupStatus.BOUGHT

    clock.at = BOUGHT + timedelta(days=7, minutes=1)
    events = run(t)
    assert [e.kind for e in events] == ["sellable"]
    assert events[0].topup.status is TopupStatus.SELLABLE
    assert run(t) == []  # said once


def test_sellable_even_when_steam_fails(conn, cfg):
    bought(conn)
    steam = FakeSteam({})
    steam.fail = True
    t = tracker.Tracker(conn, steam, cfg, Clock(BOUGHT + timedelta(days=8)))
    events = run(t)
    assert [(e.kind, e.valuation) for e in events] == [("sellable", None)]


def test_goal_of_spend_is_the_planned_revenue(conn, cfg):
    topup_id = bought(conn, make_plan(Mode.SPEND, 50000))
    topup = topups.get(conn, topup_id)
    assert tracker.goal(topup, Sale.LISTING, {"USD": 1.0}) == 1160
    assert tracker.goal(topup, Sale.INSTANT, {"USD": 1.0}) == 1100


def test_warning_kind():
    assert tracker.warning_kind(0, 0, 1000) is None
    assert tracker.warning_kind(0, 1, 1000) == "short"
    assert tracker.warning_kind(50, 60, 1000) is None
    assert tracker.warning_kind(50, 70, 1000) == "short"
    assert tracker.warning_kind(50, 0, 1000) == "covered"


def test_inventory_snapshot_then_found(conn, cfg, monkeypatch):
    settings.put(conn, settings.STEAM_ID, SID)
    topup_id = bought(conn)
    answers = [
        seen(("10", "Case A", True)),  # the snapshot: an old Case A, the bought ones are hidden
        seen(("10", "Case A", True), ("21", "Case A", True), ("22", "Case B", True)),  # protection over for some
        seen(("10", "Case A", True), ("21", "Case A", True), ("22", "Case B", True), ("23", "Case A", True)),
    ]

    async def fetch(client, steamid, priority=None):
        assert steamid == SID
        return answers.pop(0)

    monkeypatch.setattr(inventory, "fetch", fetch)
    steam = FakeSteam({"Case A": 600, "Case B": 400})
    t = tracker.Tracker(conn, steam, cfg, Clock(BOUGHT + timedelta(hours=1)))

    assert run(t) == []
    assert inventory.snapshot_assets(conn, topup_id) == {"10"}

    assert run(t) == []
    lines = topups.items(conn, topup_id)
    assert [line.asset_ids for line in lines] == [("21",), ("22",)]
    assert topups.get(conn, topup_id).status is TopupStatus.PROTECTED  # one Case A still to come

    events = run(t)  # every item is seen and marketable: sellable before day 7
    assert [e.kind for e in events] == ["sellable"]
    assert [line.asset_ids for line in topups.items(conn, topup_id)] == [("21", "23"), ("22",)]


def test_inventory_failure_is_not_fatal(conn, cfg, monkeypatch):
    settings.put(conn, settings.STEAM_ID, SID)
    bought(conn)

    async def fetch(client, steamid, priority=None):
        raise RateLimited("inventory: HTTP 429")

    monkeypatch.setattr(inventory, "fetch", fetch)
    t = tracker.Tracker(conn, FakeSteam({"Case A": 600, "Case B": 400}), cfg, Clock(BOUGHT + timedelta(hours=1)))
    assert run(t) == []
    assert conn.execute("SELECT COUNT(*) FROM inventory_snapshots").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM topup_snapshots").fetchone()[0] == 1


def test_closed_and_planned_are_not_tracked(conn, cfg):
    topups.save_plan(conn, make_plan())  # planned only
    closed = bought(conn)
    assert topups.close(conn, closed, received=1234)
    assert not topups.close(conn, closed)
    topup = topups.get(conn, closed)
    assert topup.status is TopupStatus.CLOSED and topup.received == 1234
    t = tracker.Tracker(conn, FakeSteam({}), cfg, Clock(BOUGHT + timedelta(days=9)))
    assert run(t) == []
    assert topups.active(conn) == []


def test_run_only_one(conn, cfg):
    first, second = bought(conn), bought(conn)
    t = tracker.Tracker(conn, FakeSteam({"Case A": 600, "Case B": 400}), cfg, Clock(BOUGHT + timedelta(hours=1)))
    run(t, only=second)
    rows = conn.execute("SELECT topup_id FROM topup_snapshots").fetchall()
    assert [r[0] for r in rows] == [second]
    assert replace(topups.get(conn, first)).status is TopupStatus.BOUGHT
