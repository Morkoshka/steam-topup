from datetime import UTC, datetime

import pytest

from steam_topup.candidates import Candidate, Payment, Source
from steam_topup.config import Profile
from steam_topup.models import Mode, Offer, OrderBook, Sale
from steam_topup.planner import Request, choose, optimize, to_plan

NOW = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
EMPTY_BOOK = OrderBook("X", "USD", (), (), 0, 0, NOW)


def profile(item_share=1.0, penalty=0.0):
    return Profile(margin=0.05, min_daily_sales=0, max_volume_share=1.0, max_item_share=item_share,
                   volatility_penalty=penalty)  # fmt: skip


def offer(name, market="lisskins", price=100):
    return Offer(market, name, price, "USD", 1000, f"https://{market}/{name}")


def cand(name, cost, revenue, units=10, market="lisskins", stock=1000, max_qty=1000, vol=None, extra=(), listing=None):
    sources = (Source(offer(name, market, round(cost)), cost, stock), *extra)
    marginal = revenue if isinstance(revenue, tuple) else (revenue,) * units
    return Candidate(name, sources, marginal, listing or max(marginal), 1000, max_qty, vol, EMPTY_BOOK)


def qty(sel):
    result = {}
    for p in sel.picks:
        result[p.candidate.name] = result.get(p.candidate.name, 0) + p.qty
    return result


def test_receive_takes_the_best_ratio_first():
    sel = optimize([cand("A", 100, 130), cand("B", 100, 120)], Mode.RECEIVE, 500, profile())
    assert qty(sel) == {"A": 4}
    assert sel.revenue == 520 and sel.cost == 400


def test_receive_respects_the_item_share():
    # one item may bring at most 60% of 500: two A, then B
    sel = optimize([cand("A", 100, 130), cand("B", 100, 120)], Mode.RECEIVE, 500, profile(item_share=0.6))
    assert qty(sel) == {"A": 2, "B": 2}
    assert sel.revenue == 500


def test_receive_reports_what_it_could_not_reach():
    sel = optimize([cand("A", 100, 130), cand("B", 100, 120)], Mode.RECEIVE, 500, profile(item_share=0.5))
    assert qty(sel) == {"A": 1, "B": 2}
    assert sel.revenue < 500


def test_receive_closes_the_gap_with_a_cheap_item():
    # after two A the gap is 10: a whole third A costs 100, one C costs 20
    sel = optimize([cand("A", 100, 130), cand("C", 20, 22)], Mode.RECEIVE, 270, profile())
    assert qty(sel) == {"A": 2, "C": 1}
    assert sel.cost == 220


def test_receive_drops_units_it_does_not_need():
    # E has the best ratio and goes first, but once two A are in, E is not needed
    sel = optimize([cand("A", 100, 130), cand("E", 10, 15, units=3)], Mode.RECEIVE, 250, profile())
    assert qty(sel) == {"A": 2}


def test_receive_walks_down_the_book():
    # the first two units sell at 150, the rest at 101: after two A, B is better
    a = cand("A", 100, (150, 150, 101, 101, 101))
    sel = optimize([a, cand("B", 100, 120)], Mode.RECEIVE, 500, profile())
    assert qty(sel) == {"A": 2, "B": 2}


def test_volume_cap_and_stock():
    sel = optimize([cand("A", 100, 130, max_qty=2), cand("B", 100, 120, stock=1)], Mode.RECEIVE, 1000, profile())
    assert qty(sel) == {"A": 2, "B": 1}


def test_one_name_on_two_markets_shares_the_book():
    cheap_then_dear = cand("A", 100, (150, 140, 130), stock=1, extra=(Source(offer("A", "avan", 110), 110.0, 5),))
    sel = optimize([cheap_then_dear], Mode.RECEIVE, 400, profile())
    by_market = {p.market: (p.qty, p.revenue) for p in sel.picks}
    assert by_market == {"lisskins": (1, 150), "avan": (2, 270)}
    only_avan = optimize([cheap_then_dear], Mode.RECEIVE, 400, profile(), {"avan"})
    assert {p.market for p in only_avan.picks} == {"avan"}


def test_volatility_penalty_changes_the_order():
    items = [cand("Wild", 100, 130, vol=0.5), cand("Calm", 100, 120, vol=0.01)]
    assert qty(optimize(items, Mode.RECEIVE, 120, profile(penalty=0.0))) == {"Wild": 1}
    assert qty(optimize(items, Mode.RECEIVE, 120, profile(penalty=1.0))) == {"Calm": 1}


def test_spend_fills_the_budget():
    items = [cand("A", 100, 130), cand("B", 100, 120), cand("C", 30, 33)]
    sel = optimize(items, Mode.SPEND, 1050, profile(item_share=0.5))
    assert qty(sel) == {"A": 5, "B": 5, "C": 1}
    assert sel.cost <= 1050


PAYS = {"lisskins": Payment("lisskins", "lisskins_sbp", 1.0, 0), "avan": Payment("avan", "avan_sbp", 1.0, 0)}


def test_choose_prefers_one_market():
    items = [cand("A", 100, 130), cand("B", 101, 130, market="avan")]
    choice = choose(items, Mode.RECEIVE, 500, profile(), PAYS, ["lisskins", "avan"])
    assert choice.best is choice.options["lisskins"]
    assert set(choice.options) == {"lisskins", "avan", "mixed"}


def test_choose_mixes_markets_when_it_pays():
    # each market alone runs out of its only item: the goal needs both
    items = [cand("A", 100, 130, units=2), cand("B", 100, 130, units=2, market="avan")]
    choice = choose(items, Mode.RECEIVE, 500, profile(), PAYS, ["lisskins", "avan"])
    assert choice.best is choice.options["mixed"]
    assert choice.best.markets == ("avan", "lisskins")


def test_choose_counts_the_minimum_deposit():
    items = [cand("A", 100, 130, units=4), cand("B", 90, 130, units=1, market="avan")]
    cheap = choose(items, Mode.RECEIVE, 500, profile(), PAYS, ["lisskins", "avan"])
    assert cheap.best is cheap.options["mixed"]
    pays = {**PAYS, "avan": Payment("avan", "avan_sbp", 1.0, 500)}
    dear = choose(items, Mode.RECEIVE, 500, profile(), pays, ["lisskins", "avan"])
    assert dear.best is dear.options["lisskins"]
    assert dear.options["mixed"].deposits(pays) == {"lisskins": 300, "avan": 500}


def test_choose_shows_the_closest_when_nothing_reaches():
    choice = choose([cand("A", 100, 130, units=2)], Mode.RECEIVE, 500, profile(), PAYS, ["lisskins"])
    assert choice.best is not None and choice.best.revenue == 260


def test_to_plan():
    items = [cand("A", 100, 130), cand("B", 100, 120)]
    sel = optimize(items, Mode.RECEIVE, 500, profile(item_share=0.6))
    req = Request(Mode.RECEIVE, 50000, "USD", "USD", "RUB", "balanced")
    plan = to_plan(sel, req, {"lisskins": Payment("lisskins", None, 1.0, 0)}, 7)
    assert [(i.market_hash_name, i.qty, i.instant_revenue, i.listing_revenue) for i in plan.items] == [
        ("A", 2, 260, 260),
        ("B", 2, 240, 240),
    ]
    assert plan.cost == 400 and plan.instant_revenue == 500 and plan.markets == ("lisskins",)
    assert (plan.sellable_at - plan.created_at).days == 7


@pytest.mark.parametrize("mode", [Mode.RECEIVE, Mode.SPEND])
def test_nothing_to_pick(mode):
    assert optimize([], mode, 500, profile()).picks == ()


def test_units_that_do_not_pay_are_never_taken():
    # A sells at 150 then 90: at a value of 1.0 only the first unit brings more than its cost of 100
    a = cand("A", 100, (150, 90, 90), extra=(Source(offer("A", "avan", 160), 160.0, 5),))
    sel = optimize([a, cand("B", 100, 120)], Mode.RECEIVE, 500, profile(), value=1.0)
    assert qty(sel) == {"A": 1, "B": 3}
    # on AvanMarket alone A costs 160 and brings at most 150: not taken at all
    assert "A" not in qty(
        optimize([a, cand("B", 100, 120, market="avan")], Mode.RECEIVE, 500, profile(), {"avan"}, 1.0)
    )


def test_tiny_lines_go_when_it_costs_little():
    # T has the best ratio but brings 1% of the goal: without it the set costs the same 1000
    items = [cand("A", 100, 130, units=20), cand("T", 10, 14, units=1)]
    sel = optimize(items, Mode.RECEIVE, 1300, profile())
    assert qty(sel) == {"A": 10}


def test_tiny_lines_stay_when_they_save_money():
    # without T the goal needs a whole extra A: 10 dearer than with T
    items = [cand("A", 100, 130, units=20), cand("T", 10, 14, units=1)]
    sel = optimize(items, Mode.RECEIVE, 1310, profile())
    assert qty(sel) == {"A": 10, "T": 1}


def test_listing_sale_covers_the_goal_with_fewer_units():
    # A sells at 110 into the buy orders and at 130 listed: listed, 4 units cover 500 where at once it takes 5
    items = [cand("A", 100, 110, listing=130)]
    assert qty(optimize(items, Mode.RECEIVE, 500, profile())) == {"A": 5}
    sel = optimize(items, Mode.RECEIVE, 500, profile(), sale=Sale.LISTING)
    assert qty(sel) == {"A": 4}
    assert sel.listing_revenue == sel.income(Sale.LISTING) == 520 and sel.revenue == sel.income(Sale.INSTANT) == 440


def test_listing_sale_ranks_by_the_listing_price():
    # at once B is better, listed A is: B's buy orders are close to its listings, A's are far below
    items = [cand("A", 100, 105, listing=140), cand("B", 100, 120, listing=125)]
    assert qty(optimize(items, Mode.RECEIVE, 480, profile())) == {"B": 4}
    assert qty(optimize(items, Mode.RECEIVE, 480, profile(), sale=Sale.LISTING)) == {"A": 4}


def test_listing_sale_keeps_the_volume_and_stock_limits():
    # A may sell 2 a day and B has 1 in stock: 450 listed, the other 150 take 2 units of C
    items = [
        cand("A", 100, 110, listing=150, max_qty=2),
        cand("B", 100, 110, listing=150, stock=1),
        cand("C", 100, 110, listing=120),
    ]
    sel = optimize(items, Mode.RECEIVE, 600, profile(), sale=Sale.LISTING)
    assert qty(sel) == {"A": 2, "B": 1, "C": 2}


def test_listing_units_beyond_the_buy_orders_bring_nothing_at_once():
    # the buy orders take 2 units, listings are not limited by them: 5 units, of which only 2 sell at once
    sel = optimize([cand("A", 100, 110, units=2, listing=130)], Mode.RECEIVE, 600, profile(), sale=Sale.LISTING)
    assert qty(sel) == {"A": 5}
    assert sel.listing_revenue == 650 and sel.revenue == 220


def test_choose_by_the_listing_sale():
    items = [cand("A", 100, 110, listing=130)]
    choice = choose(items, Mode.RECEIVE, 500, profile(), PAYS, ["lisskins"], sale=Sale.LISTING)
    assert choice.best is not None and choice.best.income(Sale.LISTING) == 520
