"""Lis-skins: the official JSON exports of the market.

  api_csgo_full.json  every offer: 1.2 M rows, 1.5 GB (about 230 MB with gzip). No Range support, so it is parsed as a
                      stream, one offer at a time, and only per-name totals are kept.
  csgo.json           the cheapest price and the count per name over all sellers, 5 MB: a quick signal that prices
                      moved, and the item page URLs (they are not in the full export).

Only `is_internal=true` offers are taken: the market's own bots, delivered at once (scripts/probe_lisskins.py
compares the groups). Offers with `unlock_at` are still locked on the market's side and are skipped as well. Prices
are USD.
"""

import codecs
import json
import re
import urllib.parse
from collections import defaultdict
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import httpx

from steam_topup.config import Market as MarketConfig
from steam_topup.models import Offer

FULL_URL = "https://lis-skins.com/market_export_json/api_csgo_full.json"
QUICK_URL = "https://lis-skins.com/market_export_json/csgo.json"
ITEM_URL = "https://lis-skins.com/market/csgo/{slug}/"
HEADERS = {"User-Agent": "Mozilla/5.0", "Accept-Encoding": "gzip"}

# Skins of one name differ by float and stickers, so their prices differ a little. Offers up to this share above the
# cheapest one count as one offer whose price is the highest of them: the cost is never understated.
PRICE_BAND = 0.01

# Lis-skins names Doppler knives and gloves with their phase ("★ Karambit | Doppler Phase 2 (Factory New)"), Steam
# without it. Buy orders on Steam take any phase, so phases fold into Steam's name and the cheapest one counts.
# Only right after "Doppler": "Emerald Pinstripe", "Ruby Poison Dart" and the sticker "Doppler Poison Frog" stay.
_PHASE = re.compile(r"\b((?:Gamma )?Doppler) (?:Phase [1-4]|Ruby|Sapphire|Black Pearl|Emerald)(?= \(|$)")


def steam_name(name: str) -> str:
    """The market_hash_name Steam knows for a Lis-skins name."""
    return _PHASE.sub(r"\1", name)


class LisSkinsError(Exception):
    pass


@dataclass(frozen=True, slots=True)
class QuickRow:
    price: int  # cents, the cheapest over all sellers
    count: int
    url: str


def slug_url(name: str) -> str:
    """Fallback page URL when the quick export has no row for the name. Lis-skins drops some symbols (™), so this
    is only right for plain names."""
    slug = re.sub(r"[\s|()'\"/:.,!?+]+", "-", name.lower()).strip("-")
    return ITEM_URL.format(slug=urllib.parse.quote(slug, safe="&-"))


def parse_quick(payload: Any) -> dict[str, QuickRow]:
    if not isinstance(payload, list):
        raise LisSkinsError("csgo.json: expected a list")
    return {r["name"]: QuickRow(round(r["price"] * 100), int(r["count"]), r["url"]) for r in payload}


async def iter_offers(chunks: AsyncIterator[bytes]) -> AsyncIterator[dict[str, Any]]:
    """Offers of the full export one by one, from its bytes as they arrive: {"items": [{...}, {...}, ...]}."""
    decoder = codecs.getincrementaldecoder("utf-8")()
    parser = json.JSONDecoder()
    buf = ""
    pos = 0
    in_items = False
    done = False
    async for chunk in chunks:
        buf = buf[pos:] + decoder.decode(chunk)
        pos = 0
        if not in_items:
            m = re.search(r'"items"\s*:\s*\[', buf)
            if not m:
                buf = buf[-64:]  # the key may be split between chunks
                continue
            in_items, pos = True, m.end()
        while not done:
            while pos < len(buf) and buf[pos] in " \t\r\n,":
                pos += 1
            if pos >= len(buf):
                break
            if buf[pos] == "]":
                done = True
                break
            try:
                obj, end = parser.raw_decode(buf, pos)
            except json.JSONDecodeError:
                if len(buf) - pos > 1 << 20:  # no offer is a megabyte long: the data is broken, not cut
                    raise LisSkinsError(f"api_csgo_full.json: broken JSON near {buf[pos : pos + 80]!r}") from None
                break  # the offer continues in the next chunk
            pos = end
            yield obj
        if done:
            return
    raise LisSkinsError("api_csgo_full.json ended before the list of offers did")


class _Totals:
    """Prices of the usable offers per Steam name, folded into one Offer per name at the end. Each price keeps the
    Lis-skins name it came from, for the page URL."""

    def __init__(self) -> None:
        self.prices: dict[str, list[tuple[int, str]]] = defaultdict(list)
        self.seen = 0
        self.skipped_external = 0
        self.skipped_locked = 0

    def add(self, offer: dict[str, Any]) -> None:
        self.seen += 1
        if not offer.get("is_internal"):
            self.skipped_external += 1
            return
        if offer.get("unlock_at"):
            self.skipped_locked += 1
            return
        name = offer["name"]
        self.prices[steam_name(name)].append((round(offer["price"] * 100), name))

    def offers(self, currency: str, urls: dict[str, QuickRow]) -> list[Offer]:
        result = []
        for name, prices in self.prices.items():
            cheapest, page = min(prices)
            band = [p for p, _ in prices if p <= cheapest * (1 + PRICE_BAND)]
            row = urls.get(page)
            result.append(
                Offer(
                    market="lisskins",
                    market_hash_name=name,
                    price=max(band),
                    currency=currency,
                    qty=len(band),
                    url=row.url if row else slug_url(page),
                    unlock_at=None,
                    bot_owned=True,
                )
            )
        return result


class LisSkins:
    id = "lisskins"
    currency = "USD"

    def __init__(self, config: MarketConfig, http: httpx.AsyncClient) -> None:
        if config.currency != self.currency:
            raise LisSkinsError(f"markets.lisskins.currency: Lis-skins exports prices in USD, not {config.currency}")
        self.config = config
        self.http = http
        self.last_stats: dict[str, int] = {}

    async def fetch_quick(self) -> dict[str, QuickRow]:
        r = await self.http.get(QUICK_URL, headers=HEADERS, timeout=120)
        r.raise_for_status()
        return parse_quick(r.json())

    async def fetch_offers(self) -> list[Offer]:
        urls = await self.fetch_quick()
        totals = _Totals()
        async with self.http.stream("GET", FULL_URL, headers=HEADERS, timeout=httpx.Timeout(60, read=300)) as r:
            r.raise_for_status()
            async for offer in iter_offers(r.aiter_bytes(1 << 20)):
                totals.add(offer)
        self.last_stats = {
            "offers": totals.seen,
            "external": totals.skipped_external,
            "locked": totals.skipped_locked,
            "names": len(totals.prices),
        }
        return totals.offers(self.currency, urls)
