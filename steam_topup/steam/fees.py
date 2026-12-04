"""Steam Community Market fees for CS2, both directions.

On every sale Steam takes 5% for itself and 10% for the game. Each part is computed separately from what the seller
receives, rounded down to the minor unit and never less than one minor unit:

    buyer pays = S + max(1, floor(S * 0.05)) + max(1, floor(S * 0.10))

Amounts are ints in minor units (cents, kopecks) of the wallet currency. Rates are in config.toml, [steam].
"""

from fractions import Fraction
from math import floor

STEAM_FEE = 0.05
GAME_FEE = 0.10
MIN_FEE = 1


def _part(seller: int, rate: float, min_fee: int) -> int:
    # Fraction(str(...)) keeps 0.05 exact, so floor() never lands one unit low on float error
    return max(min_fee, floor(seller * Fraction(str(rate))))


def fees(seller: int, steam_fee: float = STEAM_FEE, game_fee: float = GAME_FEE, min_fee: int = MIN_FEE) -> int:
    """Total fee on a sale where the seller receives `seller`."""
    if seller < 0:
        raise ValueError("seller amount is negative")
    return _part(seller, steam_fee, min_fee) + _part(seller, game_fee, min_fee)


def buyer_pays(seller: int, steam_fee: float = STEAM_FEE, game_fee: float = GAME_FEE, min_fee: int = MIN_FEE) -> int:
    """What the buyer pays so that the seller receives `seller`."""
    return seller + fees(seller, steam_fee, game_fee, min_fee)


def seller_receives(
    buyer: int, steam_fee: float = STEAM_FEE, game_fee: float = GAME_FEE, min_fee: int = MIN_FEE
) -> int:
    """What the seller receives when the buyer pays `buyer`: the largest S with buyer_pays(S) <= buyer.

    Steam searches the same way. Some buyer prices cannot be reached exactly (fees jump by a whole unit), then the
    seller gets the amount of the nearest reachable price below. Returns 0 when `buyer` is below the minimum price.
    """
    if buyer < 0:
        raise ValueError("buyer amount is negative")
    # buyer_pays() never decreases as S grows, so a binary search finds the boundary
    low, high = 0, buyer
    while low < high:
        mid = (low + high + 1) // 2
        if buyer_pays(mid, steam_fee, game_fee, min_fee) <= buyer:
            low = mid
        else:
            high = mid - 1
    return low
