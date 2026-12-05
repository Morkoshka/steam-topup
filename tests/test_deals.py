"""Deal alerts: rules in the db, the rough estimate, the pass and /alerts in the bot on saved Steam answers."""

from datetime import UTC, datetime, timedelta

import pytest
from test_bot import Chat, chat, conn_topup_id, run  # noqa: F401
from test_plan_command import stored  # noqa: F401 - offers in the db, every client answers offline
from test_quote import offline  # noqa: F401

from steam_topup import deals, topups
from steam_topup.bot.app import tasks
from steam_topup.bot.handlers.alerts import parse_rule
from steam_topup.config import Config
from steam_topup.models import Mode, TopupStatus

AT = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)


def test_rules_in_the_db(conn):
    rule_id = deals.add_rule(conn, Mode.RECEIVE, 22000, "USD", "RUB", "balanced", 0.35, 720, at=AT)
    rule = deals.get_rule(conn, rule_id)
    assert rule.target == 22000 and rule.min_profit == 0.35 and rule.enabled and rule.last_sent is None
    assert not deals.quiet(rule, AT)

    deals.log_alert(conn, rule_id, 0.4, {"cost": 1}, AT)
    rule = deals.get_rule(conn, rule_id)
    assert rule.last_sent == AT
    assert deals.quiet(rule, AT + timedelta(hours=11))
    assert not deals.quiet(rule, AT + timedelta(hours=12))

    assert deals.set_enabled(conn, rule_id, False) and not deals.get_rule(conn, rule_id).enabled
    assert deals.delete_rule(conn, rule_id) and deals.rules(conn) == []
    assert not deals.delete_rule(conn, rule_id)
    assert conn.execute("SELECT COUNT(*) FROM alert_log").fetchone()[0] == 0  # the log goes with the rule


def test_rough_profit_needs_stored_data(conn):
    rule_id = deals.add_rule(conn, Mode.RECEIVE, 500, "USD", "RUB", "balanced", 0.35, 720)
    assert deals.rough_profit(conn, Config(), deals.get_rule(conn, rule_id)) is None  # no rates, no offers


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("220 USD 35%", (Mode.RECEIVE, 22000, "USD", 0.35)),
        ("$220 +35 %", (Mode.RECEIVE, 22000, "USD", 0.35)),
        ("220 12,5%", (Mode.RECEIVE, 22000, None, 0.125)),
        ("потратить 15 000 RUB 30%", (Mode.SPEND, 1500000, "RUB", 0.30)),
        ("spend 35% 15000", (Mode.SPEND, 1500000, None, 0.35)),
    ],
)
def test_parse_rule(text, expected):
    assert parse_rule(text) == pytest.approx(expected)


@pytest.mark.parametrize("text", ["220 USD", "35%", "220 USD 0%", "220 USD 35% 40%", "220 USD 5000%", "abc 10%"])
def test_parse_rule_rejects(text):
    with pytest.raises(ValueError):
        parse_rule(text)


def _deals_job(c: Chat):
    (task,) = [t for t in tasks(c.app, c.bot) if t.name == "deals"]
    return task


def test_alerts_end_to_end(stored):  # noqa: F811
    async def scenario():
        async with chat(stored) as c:
            await c.say("/alerts")
            assert "Правил пока нет" in c.session.texts()[-1]
            assert c.buttons() == ["al:add:0:"]

            await c.press("al:add:0:")
            assert "одной строкой" in c.session.texts()[-1]
            await c.say("5 USD")
            assert "Не понял правило" in c.session.texts()[-1]
            await c.say("5 USD 35%")
            assert "Профиль подбора для этого правила" in c.session.texts()[-1]
            await c.press("al:profile:0:balanced")
            rule = deals.rules(c.app.conn)[0]
            assert (rule.mode, rule.target, rule.target_currency, rule.pay_currency) == (
                Mode.RECEIVE,
                500,
                "USD",
                "RUB",
            )
            assert rule.profile == "balanced" and rule.min_profit == 0.35 and rule.cooldown_minutes == 720
            panel = c.session.sent("EditMessageText")[-1]  # the list is redrawn where "Add" was pressed
            assert "#1</b> · Получить 5.00 USD · сбалансированный" in panel.text
            assert "Сообщить от +35.0%" in panel.text
            assert "одной строкой" in "".join(c.session.deleted())  # the question went away

            # No order books stored yet: the estimate cannot tell, nothing is checked on Steam
            task = _deals_job(c)
            assert await task.job() == "1 rules, 0 alerts"
            assert deals.last_pass(c.app.conn) is not None
            sent = len(c.session.texts())

            # A plan stores order books and rates: now the estimate passes and the fresh check confirms
            await c.say("/topup 5 USD")
            planned = conn_topup_id(c.app)
            unreachable = deals.add_rule(c.app.conn, Mode.RECEIVE, 500, "USD", "RUB", "balanced", 9.0, 720)
            assert await task.job() == "2 rules, 1 alerts"
            text = c.session.texts()[-1]
            assert "🔔 <b>Выгода +" in text and "по правилу #1 (порог +35.0%)" in text
            assert "<b>Получить 5.00 USD</b>" in text and "lis-skins.com" in text
            topup_id = conn_topup_id(c.app)
            assert topup_id > planned and topups.get(c.app.conn, topup_id).status is TopupStatus.PLANNED
            assert c.buttons() == [f"tp:bought:{topup_id}:", f"tp:redo:{topup_id}:", f"tp:profiles:{topup_id}:"]
            assert deals.get_rule(c.app.conn, unreachable).last_sent is None

            # The rule is quiet for its cooldown
            sent = len(c.session.texts())
            assert await task.job() == "2 rules, 0 alerts"
            assert len(c.session.texts()) == sent

            # Pause and delete by buttons, the list is redrawn in place
            await c.say("/alerts")
            assert c.buttons() == ["al:toggle:1:", "al:delete:1:", "al:toggle:2:", "al:delete:2:", "al:add:0:"]
            await c.press("al:toggle:1:")
            assert not deals.get_rule(c.app.conn, 1).enabled
            assert "На паузе" in c.session.sent("EditMessageText")[-1].text
            await c.press("al:delete:2:")
            assert [r.id for r in deals.rules(c.app.conn)] == [1]
            await c.press("al:delete:2:")
            assert c.alerts()[-1] == "Этого правила больше нет."

    run(scenario())


def test_alerts_feature_off(stored):  # noqa: F811
    async def scenario():
        async with chat(stored) as c:
            await c.say("/settings")
            await c.press("st:feature:deal_alerts")
            menu = [cmd.command for cmd in c.session.sent("SetMyCommands")[-1].commands]
            assert "alerts" not in menu and "active" in menu
            await c.say("/alerts")
            assert "Оповещения о выгоде выключены" in c.session.texts()[-1]
            deals.add_rule(c.app.conn, Mode.RECEIVE, 500, "USD", "RUB", "balanced", 0.1, 720)
            assert await _deals_job(c).job() == "off"

    run(scenario())
