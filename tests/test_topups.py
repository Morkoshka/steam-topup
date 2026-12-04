from datetime import UTC, datetime, timedelta

from steam_topup import topups
from steam_topup.models import Mode, Plan, PlanItem, TopupStatus

NOW = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)


def plan() -> Plan:
    items = (
        PlanItem("lisskins", "Case A", 3, 40, "USD", "https://lis-skins.com/a", 150, 160),
        PlanItem("avan", "Case B", 1, 30, "USD", "https://avan.market/b", 40, 45),
    )
    return Plan(Mode.RECEIVE, 500, "USD", "USD", "RUB", "balanced", items, 15000, 190, 205, NOW + timedelta(7), NOW)


def test_save_and_get(conn):
    topup_id = topups.save_plan(conn, plan())
    topup = topups.get(conn, topup_id)
    assert topup is not None
    assert topup.status is TopupStatus.PLANNED and topup.mode is Mode.RECEIVE
    assert (topup.target, topup.target_currency, topup.pay_currency, topup.cost) == (500, "USD", "RUB", 15000)
    assert topup.created_at == NOW and topup.bought_at is None
    rows = conn.execute("SELECT market, market_hash_name, qty FROM topup_items WHERE topup_id = ?", (topup_id,))
    assert [tuple(r) for r in rows] == [("lisskins", "Case A", 3), ("avan", "Case B", 1)]
    assert topups.get(conn, topup_id + 1) is None


def test_mark_bought_once(conn):
    topup_id = topups.save_plan(conn, plan())
    later = NOW + timedelta(hours=2)
    assert topups.mark_bought(conn, topup_id, 7, at=later)
    topup = topups.get(conn, topup_id)
    assert topup.status is TopupStatus.BOUGHT
    assert topup.bought_at == later and topup.sellable_at == later + timedelta(days=7)
    assert not topups.mark_bought(conn, topup_id, 7)
