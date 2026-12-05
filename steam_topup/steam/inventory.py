"""The owner's public CS2 inventory: a snapshot when a top-up is bought, then the new items found against it.

What the probe of 05.12.2026 showed (`scripts/probe_inventory.py`, docs/plan.md, "Разведка"):

- An item under Trade Protection is not in the public inventory at all: the owner sees it with the "Trade Protected"
  badge, anyone else (and this bot, which has no login) does not. It shows up when the protection is over, so finding
  a bought item here means it can be sold.
- `market_tradable_restriction` / `market_marketable_restriction` are 7 on every item: the general rule, not the
  end of protection of one item. Nothing in the answer tells when protection ends.
- Steam answers this endpoint with 429 to some clients that the browser gets through from the same address. A failure
  here never stops tracking: the end of protection is counted from "Bought" anyway.
"""

import json
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from steam_topup.steam.client import Priority, SteamClient, SteamError

APP_ID = 730
CONTEXT_ID = 2
PAGE = 2000  # Steam answers 400 to larger pages


class InventoryError(SteamError):
    """The inventory cannot be read: private, unknown profile or an answer we do not understand."""


@dataclass(frozen=True, slots=True)
class InventoryItem:
    asset_id: str
    market_hash_name: str
    tradable: bool
    marketable: bool


def parse_page(payload: Any) -> tuple[list[InventoryItem], str | None]:
    """One page of `/inventory/{steamid64}/730/2`: the items and the asset id to go on from, None on the last page."""
    if not isinstance(payload, dict) or payload.get("success") not in (1, True):
        raise InventoryError("the inventory answer is not a success: private or unknown profile?")
    descriptions = {(d["classid"], d["instanceid"]): d for d in payload.get("descriptions") or []}
    items = []
    for asset in payload.get("assets") or []:
        desc = descriptions.get((asset["classid"], asset["instanceid"]))
        if desc is None:
            continue
        items.append(
            InventoryItem(
                asset_id=str(asset["assetid"]),
                market_hash_name=desc["market_hash_name"],
                tradable=bool(desc.get("tradable")),
                marketable=bool(desc.get("marketable")),
            )
        )
    more = payload.get("more_items") and payload.get("last_assetid")
    return items, str(more) if more else None


async def fetch(client: SteamClient, steamid64: str, priority: Priority = Priority.TRACKING) -> list[InventoryItem]:
    """Every CS2 item of the public inventory, page by page."""
    items: list[InventoryItem] = []
    start: str | None = None
    while True:
        params: dict[str, Any] = {"l": "english", "count": PAGE}
        if start:
            params["start_assetid"] = start
        payload = await client.get_json(
            "inventory", f"/inventory/{steamid64}/{APP_ID}/{CONTEXT_ID}", params, priority=priority, use_cache=False
        )
        page, start = parse_page(payload)
        items += page
        if start is None:
            return items


def _iso(at: datetime) -> str:
    return at.astimezone(UTC).isoformat(timespec="seconds")


def save_snapshot(
    conn: sqlite3.Connection, steamid64: str, topup_id: int, items: Iterable[InventoryItem], at: datetime
) -> None:
    rows = [{"asset_id": i.asset_id, "market_hash_name": i.market_hash_name} for i in items]
    with conn:
        conn.execute(
            "INSERT INTO inventory_snapshots (steamid64, topup_id, taken_at, items) VALUES (?, ?, ?, ?)",
            (steamid64, topup_id, _iso(at), json.dumps(rows, ensure_ascii=False)),
        )


def snapshot_assets(conn: sqlite3.Connection, topup_id: int) -> set[str] | None:
    """Asset ids of the first snapshot of the top-up, None when there is none yet."""
    row = conn.execute(
        "SELECT items FROM inventory_snapshots WHERE topup_id = ? ORDER BY taken_at, id LIMIT 1", (topup_id,)
    ).fetchone()
    if row is None:
        return None
    return {r["asset_id"] for r in json.loads(row["items"])}


def find_new(
    before: set[str], now: Iterable[InventoryItem], wanted: dict[str, int], taken: set[str] = frozenset()
) -> dict[str, list[InventoryItem]]:
    """Items that were not in the snapshot, by name, at most `wanted[name]` of each.

    `taken` are asset ids already given to other top-ups. Newer assets (larger ids) come first, as the bought ones are
    the latest to arrive.
    """
    found: dict[str, list[InventoryItem]] = {}
    for item in sorted(now, key=lambda i: int(i.asset_id) if i.asset_id.isdigit() else 0, reverse=True):
        name = item.market_hash_name
        if name not in wanted or item.asset_id in before or item.asset_id in taken:
            continue
        got = found.setdefault(name, [])
        if len(got) < wanted[name]:
            got.append(item)
    return found
