"""AvanMarket: the site's internal catalog API, it answers without a browser (DDoS-Guard covers only the HTML).

  /v1/api/users/catalog?app_id=730&currency=1&limitPage=56&page=N&sort=5&long_distance=false
    currency      1 USD, 2 RUB
    sort=5        most profitable against Steam first; 1 cheapest, 2 most expensive
    long_distance false: only instant delivery from the market's bots. Without it a third of a page are "up to 12 h"
                  offers of other sellers (checked 04.12.2026)
    name, price_min, price_max   filters; at most 50 pages per query, the rest is cut by price
One row per name: the cheapest offer and `sell_items_count`, the count of offers at any price in the filter. So the
number of items at the cheapest price is known only when every offer has that price, or by asking `depth()`.
Rows also carry `steam_price`, the market's idea of the Steam price: `fetch_offers()` keeps it in `steam_hints` to rank
names that have no Steam order book of their own yet.
"""

import asyncio
import urllib.parse
from datetime import UTC, datetime
from typing import Any

import httpx

from steam_topup.config import Market as MarketConfig
from steam_topup.models import Offer

CATALOG_URL = "https://avan.market/v1/api/users/catalog"
ITEM_URL = "https://avan.market/en/market/cs/{slug}"
HEADERS = {"User-Agent": "Mozilla/5.0"}
CURRENCY_CODES = {"USD": 1, "RUB": 2}
PAGE_SIZE = 56
PAGES = 15  # the profitable sort: for +30% the first 10-15 pages are enough
PAUSE = 0.7  # seconds between pages, the site answers a page in about that time


class AvanError(Exception):
    pass


def _cents(value: Any) -> int:
    return round(float(value) * 100)


def _when(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def parse_catalog(payload: Any, currency: str, now: datetime) -> list[Offer]:
    """Offers of one catalog page. Rows without an offer or with a delivery of up to 12 hours are dropped."""
    try:
        rows = payload["data"]
    except (KeyError, TypeError):
        raise AvanError("catalog: no data in the answer") from None
    offers: dict[str, Offer] = {}
    for row in rows:
        sell = row.get("sell_item")
        if not sell or sell.get("long_distance"):
            continue
        name = row["full_name"]
        price = _cents(sell["sell_price"])
        count = int(row.get("sell_items_count") or 0)
        one_price = row.get("min_sell_price") == row.get("max_sell_price")
        unhold = _when(sell.get("unhold_at"))
        offer = Offer(
            market="avan",
            market_hash_name=name,
            price=price,
            currency=currency,
            qty=count if one_price else 1,  # more at this price: ask depth()
            url=ITEM_URL.format(slug=urllib.parse.quote(row["slugified_name"], safe="-&'")),
            unlock_at=unhold if unhold and unhold > now else None,
            bot_owned=True,
        )
        # Doppler phases share one Steam name: keep the cheapest
        if name not in offers or offer.price < offers[name].price:
            offers[name] = offer
    return list(offers.values())


def parse_steam_prices(payload: Any) -> dict[str, int]:
    """`steam_price` of each row: what the market shows as the Steam price, minor units of the catalog currency."""
    prices: dict[str, int] = {}
    for row in payload.get("data") or []:
        try:
            price = _cents(row.get("steam_price") or 0)
        except (TypeError, ValueError):
            continue
        if price > 0 and row.get("full_name"):
            prices.setdefault(row["full_name"], price)
    return prices


class Avan:
    id = "avan"

    def __init__(self, config: MarketConfig, http: httpx.AsyncClient, pages: int = PAGES, pause: float = PAUSE) -> None:
        if config.currency not in CURRENCY_CODES:
            raise AvanError(f"markets.avan.currency: AvanMarket shows prices in {', '.join(CURRENCY_CODES)}")
        self.config = config
        self.currency = config.currency
        self.http = http
        self.pages = pages
        self.pause = pause
        self.steam_hints: dict[str, int] = {}  # filled by fetch_offers(), minor units of `currency`

    async def _page(self, page: int, **filters: Any) -> dict[str, Any]:
        params = {
            "app_id": 730,
            "currency": CURRENCY_CODES[self.currency],
            "limitPage": PAGE_SIZE,
            "page": page,
            "long_distance": "false",
            **filters,
        }
        r = await self.http.get(CATALOG_URL, params=params, headers=HEADERS, timeout=30)
        r.raise_for_status()
        return r.json()

    async def fetch_offers(self) -> list[Offer]:
        """The first `pages` pages of the profitable sort."""
        offers: dict[str, Offer] = {}
        self.steam_hints = {}
        for page in range(1, self.pages + 1):
            if page > 1:
                await asyncio.sleep(self.pause)
            payload = await self._page(page, sort=5)
            for name, price in parse_steam_prices(payload).items():
                self.steam_hints.setdefault(name, price)
            for offer in parse_catalog(payload, self.currency, datetime.now(UTC)):
                if offer.market_hash_name not in offers or offer.price < offers[offer.market_hash_name].price:
                    offers[offer.market_hash_name] = offer
            if not payload.get("next_page"):
                break
        return list(offers.values())

    async def search(self, name: str) -> Offer | None:
        """The cheapest instant offer of exactly `name`."""
        payload = await self._page(1, name=name)
        found = [o for o in parse_catalog(payload, self.currency, datetime.now(UTC)) if o.market_hash_name == name]
        return found[0] if found else None

    async def depth(self, name: str, max_price: int) -> int:
        """How many instant offers of `name` cost at most `max_price` (minor units of the market currency)."""
        payload = await self._page(1, name=name, price_max=f"{max_price / 100:.2f}")
        for row in payload.get("data", []):
            if row.get("full_name") == name:
                return int(row.get("sell_items_count") or 0)
        return 0
