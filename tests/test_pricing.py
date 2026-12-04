import math
from datetime import UTC, datetime, timedelta

import pytest
from conftest import json_fixture

from steam_topup import pricing
from steam_topup.models import Level, OrderBook, PricePoint
from steam_topup.steam.fees import seller_receives
from steam_topup.steam.market import PriceHistory, parse_orderbook, parse_price_history

NOW = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)


def book(buy, sell=()):
    return OrderBook(
        "X",
        "USD",
        tuple(Level(p, q) for p, q in buy),
        tuple(Level(p, q) for p, q in sell),
        sum(q for _, q in buy),
        sum(q for _, q in sell),
        NOW,
    )


def history(prices, start=NOW - timedelta(days=30), step=timedelta(days=1), volume=10):
    points = tuple(PricePoint(start + i * step, p, volume) for i, p in enumerate(prices))
    return PriceHistory("X", "USD", points, NOW)


def test_instant_walks_the_book():
    b = book([(253, 2), (230, 1), (200, 5)])
    units = pricing.instant_units(b, 4)
    assert units == [220, 220, seller_receives(230), seller_receives(200)]
    assert pricing.instant_revenue(b, 4) == sum(units)


def test_instant_stops_when_the_visible_orders_run_out():
    assert pricing.instant_units(book([(253, 2)]), 5) == [220, 220]
    assert pricing.instant_units(book([]), 3) == []


def test_instant_converts_each_level_before_the_fee():
    b = parse_orderbook(json_fixture("steam_orderbook.json"), "Revolution Case", NOW)  # EUR, best buy 0.10

    def to_rub(price):
        return round(price * 89.36)

    assert pricing.instant_units(b, 1, to_wallet=to_rub) == [seller_receives(894)]


def test_listing_one_step_below_the_cheapest():
    b = book([(200, 1)], [(254, 3)])
    assert pricing.listing_price(b) == 253
    assert pricing.listing_unit(b) == 220
    assert pricing.listing_revenue(b, 3) == 660


def test_listing_is_capped_by_the_recent_sales():
    b = book([(200, 1)], [(300, 3)])
    assert pricing.listing_unit(b) == seller_receives(299)
    assert pricing.listing_unit(b, cap=254) == seller_receives(254)
    assert pricing.listing_unit(b, cap=400) == seller_receives(299)
    # never below what the best buy order pays
    assert pricing.listing_unit(b, cap=150) == seller_receives(200)


def test_recent_high_takes_the_last_day():
    hourly = history([500, 240, 250, 230], start=NOW - timedelta(hours=30), step=timedelta(hours=10))
    assert pricing.recent_high(hourly) == 250  # the 500 is 30 hours older than the last point
    assert pricing.recent_high(history([])) is None


def test_listing_without_listings_falls_back_to_the_best_buy():
    assert pricing.listing_unit(book([(253, 1)])) == 220
    assert pricing.listing_unit(book([])) == 0


def test_daily_sales_counts_back_from_the_last_point():
    h = history([100] * 48, start=NOW - timedelta(days=5), step=timedelta(hours=1), volume=7)
    assert pricing.daily_sales(h) == 24 * 7
    assert pricing.daily_sales(history([])) == 0


def test_daily_sales_of_the_saved_history():
    h = parse_price_history(json_fixture("steam_price_history.json"), "Revolution Case", NOW)
    last = h.points[-1].at
    assert pricing.daily_sales(h) == sum(p.volume for p in h.points if p.at > last - timedelta(days=1)) > 0


def test_buy_depth():
    assert pricing.buy_depth(book([(100, 5), (96, 3), (90, 10)])) == 8
    assert pricing.buy_depth(book([])) == 0


def test_listing_days():
    assert pricing.listing_days(5, 100) == 0.05
    assert pricing.listing_days(5, 0) is None


def test_volatility_of_a_flat_price_is_zero():
    assert pricing.volatility(history([100] * 20)) == 0


def test_volatility_grows_with_the_moves():
    calm = pricing.volatility(history([100, 101] * 10))
    wild = pricing.volatility(history([100, 120] * 10))
    assert calm is not None and wild is not None
    assert 0 < calm < wild
    # the price jumps by ln(1.2) up or down every day: that spread, scaled to a week
    assert wild == pytest.approx(math.log(1.2) * math.sqrt(7), rel=0.01)


def test_volatility_needs_a_few_days():
    assert pricing.volatility(history([100, 110, 100])) is None


def test_daily_prices_take_the_median_of_each_day():
    h = history([100, 200, 300, 50], start=NOW - timedelta(hours=3), step=timedelta(hours=1))
    assert pricing.daily_prices(h) == [150]
