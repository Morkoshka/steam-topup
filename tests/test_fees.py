import pytest

from steam_topup.steam.fees import buyer_pays, fees, seller_receives


@pytest.mark.parametrize(
    ("seller", "buyer"),
    [
        (22000, 25300),  # receive $220.00: sell for $253.00
        (100, 115),  # $1.00 -> $1.15
        (1, 3),  # the cheapest sale: one cent to the seller and one to each fee
        (2, 4),
        (18, 20),  # $0.18 -> $0.20: 5% rounds to zero, the minimum of one cent applies
        (19, 21),
        (20, 23),
        (10000, 11500),  # 100.00 ₽ -> 115.00 ₽
        (8696, 9999),  # 434.8 -> 434, 869.6 -> 869
    ],
)
def test_buyer_pays(seller, buyer):
    assert buyer_pays(seller) == buyer
    assert seller_receives(buyer) == seller


@pytest.mark.parametrize(
    ("buyer", "seller"),
    [
        (0, 0),
        (2, 0),  # below the minimum price
        (22, 19),  # no S gives exactly $0.22, the nearest lower reachable price is $0.21
        (114, 99),  # $0.99 + $0.04 + $0.09 = $1.12, while $1.00 already costs $1.15
    ],
)
def test_unreachable_buyer_price(buyer, seller):
    assert seller_receives(buyer) == seller


def test_round_trip():
    for seller in range(1, 30000):
        assert seller_receives(buyer_pays(seller)) == seller


def test_seller_receives_is_the_largest():
    for buyer in range(3, 5000):
        seller = seller_receives(buyer)
        assert buyer_pays(seller) <= buyer < buyer_pays(seller + 1)


def test_fee_parts_are_rounded_separately():
    # 5% of 0.30 is 1.5 -> 1, 10% is 3 -> 3: total 4, not floor(0.30 * 0.15) = 4.5 -> 4 by luck; 0.33 shows it
    assert fees(33) == 1 + 3  # 1.65 -> 1, 3.3 -> 3
    assert fees(39) == 1 + 3  # 1.95 -> 1, 3.9 -> 3, while floor(39 * 0.15) = 5


def test_custom_rates():
    assert buyer_pays(10000, steam_fee=0.05, game_fee=0.0) == 10000 + 500 + 1  # each part keeps its minimum
    assert buyer_pays(10000, steam_fee=0.05, game_fee=0.0, min_fee=0) == 10500


def test_negative():
    with pytest.raises(ValueError):
        buyer_pays(-1)
    with pytest.raises(ValueError):
        seller_receives(-1)
