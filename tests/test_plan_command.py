import argparse

import pytest
from test_quote import offline  # noqa: F401 - the fixture: every client answers from tests/fixtures

from steam_topup import cli, db
from steam_topup.commands import plan
from steam_topup.config import Config
from steam_topup.markets.store import replace_offers
from steam_topup.models import Mode, Offer

# Every order book answers like the saved Revolution Case: the best buy order 0.10 EUR, about 40 000 sales a day
NAMES = ["Case A", "Case B", "Case C", "Case D"]


@pytest.fixture
def stored(offline, tmp_path):  # noqa: F811
    conn = db.connect(tmp_path / "test.db")
    replace_offers(
        conn, "lisskins", [Offer("lisskins", n, 4, "USD", 1000, f"https://lis-skins.com/{n}") for n in NAMES]
    )
    replace_offers(conn, "avan", [Offer("avan", "Case E", 3, "USD", 1, "https://avan.market/en/market/cs/case-e")])
    conn.close()
    return offline


def test_plan_receive(stored, capsys):
    assert cli.main([*stored, "plan", "5", "USD"]) == 0
    out = capsys.readouterr().out
    assert "Receive 5.00 USD on the Steam wallet, profile balanced" in out
    assert "Pay:" in out and "RUB" in out
    assert "SHORT" not in out
    assert "https://lis-skins.com/Case A" in out
    # balanced: one item brings at most 40% of the goal, so at least three items
    assert sum(name in out for name in [*NAMES, "Case E"]) >= 3
    assert "Other options:" in out


def test_plan_spend_on_one_market(stored, capsys):
    assert cli.main([*stored, "plan", "--spend", "300", "RUB", "--market", "avan"]) == 0
    out = capsys.readouterr().out
    assert "Spend 300.00 RUB" in out
    assert "Case E" in out and "Case A" not in out  # AvanMarket's depth said 54 items, not 1
    assert "avan.market" in out


def test_plan_cannot_reach(stored, capsys):
    assert cli.main([*stored, "plan", "500", "USD", "--profile", "cautious", "--check", "3"]) == 0
    assert "SHORT by" in capsys.readouterr().out


def test_plan_wallet_limit(stored, capsys):
    assert cli.main([*stored, "plan", "5000", "USD"]) == 1
    assert "at most about 2000 USD" in capsys.readouterr().err


def test_plan_without_offers(offline, capsys):  # noqa: F811
    assert cli.main([*offline, "plan", "5", "USD", "--no-refresh"]) == 1
    assert "no market offers stored" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("text", "minor"), [("220", 22000), ("220.5", 22050), ("15 000", 1500000), ("0,99", 99), ("1.005", 100)]
)
def test_parse_amount(text, minor):
    assert plan.parse_amount(text) == minor


@pytest.mark.parametrize("text", ["abc", "-5", "0", "nan"])
def test_parse_amount_rejects(text):
    with pytest.raises(ValueError):
        plan.parse_amount(text)


def args(*argv):
    parser = argparse.ArgumentParser()
    plan.add_arguments(parser)
    return parser.parse_args(argv)


def test_request_defaults():
    req = plan.request(args("220"), Config())
    assert (req.mode, req.amount, req.currency, req.wallet, req.pay, req.profile) == (
        Mode.RECEIVE,
        22000,
        "USD",
        "USD",
        "RUB",
        "balanced",
    )
    assert req.refresh_markets is None


def test_request_spend_pays_in_its_currency():
    req = plan.request(args("--spend", "15000", "rub", "--no-refresh", "--market", "avan"), Config())
    assert (req.mode, req.amount, req.currency, req.pay, req.markets) == (Mode.SPEND, 1500000, "RUB", "RUB", ("avan",))
    assert req.refresh_markets is False


@pytest.mark.parametrize("argv", [(), ("220", "USD", "--spend", "1", "RUB"), ("220", "--check", "0")])
def test_request_errors(argv):
    with pytest.raises(ValueError):
        plan.request(args(*argv), Config())
