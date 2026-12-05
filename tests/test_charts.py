"""Charts: re-pricings read from the db, the PNG, and the button in /active."""

from datetime import timedelta

import pytest
from test_bot import chat, conn_topup_id, run
from test_plan_command import stored  # noqa: F401 - offers in the db, every client answers offline
from test_quote import offline  # noqa: F401
from test_tracker import BOUGHT, bought

from steam_topup import charts, tracker
from steam_topup.models import Sale

LABELS = charts.Labels("#1 · Получить 10.00 USD", "Лотами", "Мгновенно", "Цель", "Можно продавать", "Цены", "USD")


def priced(conn, topup_id: int, hours: int, a_price: int, b_price: int | None) -> None:
    items = (
        tracker.ItemValue("Case A", 2, 900, 1000, a_price - 40, a_price, 50, 0.1),
        tracker.ItemValue("Case B", 1, 120, 150, 130, b_price, 5, None),
    )
    at = BOUGHT + timedelta(hours=hours)
    tracker.save_valuation(conn, tracker.Valuation(topup_id, at, "USD", 1000, 1020, 1150 + hours, items))


def test_load(conn):
    topup_id = bought(conn)
    assert charts.load(conn, topup_id, Sale.LISTING) == []
    priced(conn, topup_id, 4, 500, None)
    priced(conn, topup_id, 0, 520, 170)
    points = charts.load(conn, topup_id, Sale.LISTING)
    assert [p.at for p in points] == [BOUGHT, BOUGHT + timedelta(hours=4)]  # oldest first
    assert points[0].prices == {"Case A": 520, "Case B": 170} and points[1].prices["Case B"] is None
    assert points[1].listing == 1154 and points[1].instant == 1020
    assert charts.load(conn, topup_id, Sale.INSTANT)[0].prices == {"Case A": 480, "Case B": 130}


def test_render(conn):
    pytest.importorskip("matplotlib")
    topup_id = bought(conn)
    for h, price in ((0, 520), (4, 500), (8, 540)):
        priced(conn, topup_id, h, price, 170 if h else None)
    png = charts.render(charts.load(conn, topup_id, Sale.LISTING), LABELS, Sale.LISTING, 1000, BOUGHT)
    assert png.startswith(b"\x89PNG") and len(png) > 10_000
    with pytest.raises(ValueError):
        charts.render([], LABELS, Sale.LISTING)


def test_chart_button(stored, monkeypatch):  # noqa: F811
    pytest.importorskip("matplotlib")

    async def scenario():
        async with chat(stored) as c:
            await c.say("/topup 5 USD")
            topup_id = conn_topup_id(c.app)
            await c.press(f"tp:bought:{topup_id}:")
            await c.press(f"ac:chart:{topup_id}")
            assert c.alerts()[-1].startswith("Ещё не переоценивал")

            await c.press(f"ac:refresh:{topup_id}")
            await c.press(f"ac:chart:{topup_id}")
            (photo,) = c.session.sent("SendPhoto")
            assert photo.caption == f"#{topup_id} · Получить 5.00 USD"
            assert photo.photo.filename == f"topup_{topup_id}.png"

            monkeypatch.setattr(charts, "available", lambda: False)
            await c.press(f"ac:chart:{topup_id}")
            assert "matplotlib" in c.alerts()[-1]

            await c.say("/settings")
            await c.press("st:feature:charts")
            await c.say("/active")
            assert f"ac:chart:{topup_id}" not in c.buttons()
            await c.press(f"ac:chart:{topup_id}")
            assert c.alerts()[-1].startswith("Графики выключены")

    run(scenario())
