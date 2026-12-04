"""Market adapter interface. Each market is one module in markets/ that implements it."""

from typing import Protocol

from steam_topup.models import Offer


class Market(Protocol):
    id: str  # "lisskins"
    currency: str  # currency of the market's prices

    async def fetch_offers(self) -> list[Offer]:
        """The best offer per market_hash_name, only items sold from the market's own bots."""
        ...
