"""steam/inventory.py on a saved answer: the shape of a real public inventory of 05.12.2026, ids and names replaced."""

import asyncio
import copy
from datetime import UTC, datetime

import httpx
import pytest
from conftest import json_fixture

from steam_topup.steam import inventory
from steam_topup.steam.client import SteamClient
from steam_topup.steam.inventory import InventoryError, InventoryItem

SID = "76561197960287930"
NOW = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)


def test_parse_page():
    items, more = inventory.parse_page(json_fixture("steam_inventory.json"))
    assert more is None
    assert [i.asset_id for i in items] == ["50000000005", "50000000004", "50000000003", "40000000002", "30000000001"]
    case = items[0]
    assert case.market_hash_name == "Revolution Case" and case.tradable and case.marketable
    assert not items[2].tradable and not items[2].marketable


@pytest.mark.parametrize("payload", [None, {"success": False}, {"success": 0, "Error": "private"}, []])
def test_parse_page_rejects(payload):
    with pytest.raises(InventoryError):
        inventory.parse_page(payload)


def test_fetch_goes_through_pages(fast_steam):
    first = copy.deepcopy(json_fixture("steam_inventory.json"))
    second = copy.deepcopy(first)
    first["assets"] = first["assets"][:2]
    first.update(more_items=1, last_assetid="50000000004")
    second["assets"] = second["assets"][2:]
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == f"/inventory/{SID}/730/2"
        seen.append(request.url.params.get("start_assetid"))
        return httpx.Response(200, json=second if request.url.params.get("start_assetid") else first)

    async def go():
        async with SteamClient(fast_steam, transport=httpx.MockTransport(handler)) as client:
            return await inventory.fetch(client, SID)

    items = asyncio.run(go())
    assert seen == [None, "50000000004"]
    assert len(items) == 5


def test_snapshot_and_find_new(conn):
    conn.execute(
        "INSERT INTO topups (id, status, mode, target, target_currency, wallet_currency, pay_currency, profile, cost,"
        " instant_revenue, listing_revenue, created_at) VALUES (1, 'bought', 'receive', 1, 'USD', 'USD', 'RUB', 'b',"
        " 1, 1, 1, '2026-12-05T12:00:00+00:00')"
    )
    assert inventory.snapshot_assets(conn, 1) is None
    old = [InventoryItem("40000000002", "Revolution Case", True, True)]
    inventory.save_snapshot(conn, SID, 1, old, NOW)
    before = inventory.snapshot_assets(conn, 1)
    assert before == {"40000000002"}

    items, _ = inventory.parse_page(json_fixture("steam_inventory.json"))
    found = inventory.find_new(before, items, {"Revolution Case": 3, "Kilowatt Case": 1})
    # two new cases; the old one stays out even though one more is wanted
    assert [i.asset_id for i in found["Revolution Case"]] == ["50000000005", "50000000004"]
    assert "Kilowatt Case" not in found

    one = inventory.find_new(before, items, {"Revolution Case": 1}, taken={"50000000005"})
    assert [i.asset_id for i in one["Revolution Case"]] == ["50000000004"]
