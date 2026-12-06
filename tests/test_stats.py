"""History and statistics: the real result of closed top-ups, totals, markets, items, CSV; /history and /stats."""

import csv
import io
from datetime import timedelta

import pytest
from test_bot import chat, conn_topup_id, run
from test_plan_command import stored  # noqa: F401 - offers in the db, every client answers offline
from test_quote import offline  # noqa: F401
from test_tracker import BOUGHT, bought, make_plan

from steam_topup import fx, stats, topups, tracker
from steam_topup.models import Sale, TopupStatus

CLOSED = BOUGHT + timedelta(days=8)


def rates(conn):
    fx.save(conn, [("USD", "RUB", 100.0, "cbr")], at=BOUGHT)
    fx.save(conn, [("USD", "RUB", 50.0, "cbr")], at=CLOSED)  # later rates do not change the result


def priced(conn, topup_id: int) -> None:
    items = (
        tracker.ItemValue("Case A", 2, 900, 1000, 460, 520, 50, 0.1),
        tracker.ItemValue("Case B", 1, 120, 150, 130, 170, 5, 0.5),
    )
    tracker.save_valuation(conn, tracker.Valuation(topup_id, CLOSED, "USD", 1000, 1020, 1150, items))


def test_rate_at_a_moment(conn):
    rates(conn)
    assert fx.rate(conn, "RUB", "USD", at=BOUGHT + timedelta(hours=1)) == pytest.approx(0.01)
    assert fx.rate(conn, "RUB", "USD", at=CLOSED + timedelta(hours=1)) == pytest.approx(0.02)
    with pytest.raises(fx.FxError):
        fx.rate(conn, "RUB", "USD", at=BOUGHT - timedelta(hours=1))


def test_closed_with_the_amount(conn):
    rates(conn)
    topup_id = bought(conn)
    priced(conn, topup_id)
    topups.close(conn, topup_id, received=600, at=CLOSED)
    planned = topups.save_plan(conn, make_plan())  # never bought: not in the history

    (rec,) = stats.history(conn, Sale.LISTING)
    assert rec.topup.id == topup_id and planned != topup_id
    assert rec.spent == 50000 and rec.rate == pytest.approx(0.01) and rec.expected == 1160
    assert rec.profit == pytest.approx(0.2)  # 6.00 USD for 500 RUB, 5.00 USD at the rate of the day of "Bought"
    assert rec.direct == 60000 and rec.saved == 10000
    assert rec.markets == ("lisskins", "avan")

    s = stats.summary(conn, Sale.LISTING)
    (t,) = s.totals
    assert (t.closed, t.told, t.spent, t.received, t.saved) == (1, 1, 50000, 600, 10000)
    assert t.profit == pytest.approx(0.2)
    assert [(m.name, m.count) for m in s.markets] == [("avan", 1), ("lisskins", 1)]
    # items by the last re-pricing against their cost: Case A 10.00 for 6.00, Case B 1.50 for 1.00
    assert [(i.name, round(i.profit, 3)) for i in s.items] == [("Case A", 0.667), ("Case B", 0.5)]
    assert s.active == 0


def test_closed_without_the_amount_and_active(conn):
    rates(conn)
    closed = bought(conn)
    topups.close(conn, closed, at=CLOSED)
    active = bought(conn)
    recs = stats.history(conn, Sale.INSTANT)
    assert [r.topup.id for r in recs] == [active, closed]  # newest first
    assert recs[1].profit is None and recs[1].saved is None and recs[1].expected == 1100

    s = stats.summary(conn, Sale.INSTANT)
    (t,) = s.totals
    assert (t.closed, t.told, t.profit) == (1, 0, None)
    assert s.active == 1 and s.items == []


def test_csv(conn):
    rates(conn)
    topup_id = bought(conn)
    topups.close(conn, topup_id, received=600, at=CLOSED)
    data = stats.to_csv(stats.history(conn, Sale.LISTING))
    assert data.startswith(b"\xef\xbb\xbf")
    (row,) = list(csv.DictReader(io.StringIO(data.decode("utf-8-sig"))))
    assert row["id"] == str(topup_id) and row["status"] == TopupStatus.CLOSED
    assert (row["spent"], row["received"], row["profit"], row["saved"]) == ("500.00", "6.00", "0.2000", "100.00")
    assert row["items"] == "Case A x2; Case B x1" and row["markets"] == "lisskins avan"
    assert row["bought_at"] == "2026-12-05T12:00:00+00:00"


def test_history_and_stats_in_the_bot(stored):  # noqa: F811
    async def scenario():
        async with chat(stored) as c:
            await c.say("/history")
            assert "Пока нет ни одного купленного пополнения" in c.session.texts()[-1]
            await c.say("/stats")
            assert "Закрытых пополнений пока нет, активных: 0" in c.session.texts()[-1]

            await c.say("/topup 5 USD")
            topup_id = conn_topup_id(c.app)
            await c.press(f"tp:bought:{topup_id}:")
            await c.say("/history")
            text = c.session.texts()[-1]
            assert f"<b>#{topup_id} · Получить 5.00 USD</b> · сбалансированный" in text
            assert "ещё идёт" in text and "Ожидается по плану:" in text and "Lis-skins" in text
            assert c.buttons() == ["hs:csv", "hs:clear"]
            await c.press("hs:clear")
            assert "Закрытых пополнений нет" in c.session.texts()[-1]

            await c.press(f"ac:sold:{topup_id}")
            await c.say("4,5")
            await c.say("/history")
            text = c.session.texts()[-1]
            assert "Пришло: <b>4.50 USD</b> (+" in text and "Экономия против прямого пополнения" in text

            await c.say("/stats")
            text = c.session.texts()[-1]
            assert "Закрыто: 1, с суммой: 1, активных: 0" in text and "Средняя выгода: <b>+" in text
            assert "• Lis-skins — в среднем +" in text and "(пополнений: 1)" in text

            await c.press("hs:csv")
            (doc,) = c.session.sent("SendDocument")
            assert doc.caption == "Все пополнения: 1" and doc.document.filename.endswith(".csv")

            await c.press("hs:clear")
            assert "Удалить из истории закрытые пополнения (1)?" in c.session.texts()[-1]
            assert c.buttons() == ["hs:clear_yes", "hs:clear_no"]
            await c.press("hs:clear_no")
            await c.say("/history")
            assert f"#{topup_id}" in c.session.texts()[-1]
            await c.press("hs:clear")
            await c.press("hs:clear_yes")
            assert "История очищена: удалено пополнений — 1." in c.session.sent("EditMessageText")[-1].text
            assert c.app.conn.execute("SELECT COUNT(*) FROM topup_items").fetchone()[0] == 0
            await c.say("/history")
            assert "Пока нет ни одного купленного пополнения" in c.session.texts()[-1]

            await c.say("/settings")
            await c.press("st:feature:history")
            menu = [cmd.command for cmd in c.session.sent("SetMyCommands")[-1].commands]
            assert "history" not in menu and "stats" not in menu
            await c.say("/stats")
            assert "История и статистика выключены" in c.session.texts()[-1]

    run(scenario())
