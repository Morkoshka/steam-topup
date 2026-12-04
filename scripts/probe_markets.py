"""Разведка: каталоги AvanMarket и Tradeit.gg, которые отвечают без браузера.

Официальных API у них нет, это внутренние адреса сайтов (проверено 04.12.2026):
  AvanMarket  /v1/api/users/catalog: app_id=730, currency (1 USD, 2 RUB), limitPage (до ~56),
              page (не больше 50 страниц на запрос), sort (1 дешевле, 2 дороже, 5 выгоднее
              относительно Steam), price_min, price_max, name. HTML закрыт DDoS-Guard, API нет.
  Tradeit.gg  /api/v2/inventory/data: gameId=730, offset, limit, searchValue. Цены в центах,
              storePrice = цена покупки, tradeLockDay = через сколько дней предмет можно передать.

    py -3 scripts/probe_markets.py --pages 3
"""

from __future__ import annotations

import argparse
import json
import time
import urllib.parse
import urllib.request

UA = {"User-Agent": "Mozilla/5.0"}


def get_json(url: str) -> dict:
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30) as r:
        return json.loads(r.read())


def avan(pages: int) -> None:
    print("AvanMarket, сортировка «выгоднее относительно Steam», USD")
    for page in range(1, pages + 1):
        q = urllib.parse.urlencode({"app_id": 730, "currency": 1, "limitPage": 56, "sort": 5, "page": page})
        t = time.time()
        d = get_json(f"https://avan.market/v1/api/users/catalog?{q}")
        items = d["data"]
        print(f"  стр. {page}: {len(items)} шт. из {d['count']} ({time.time() - t:.1f} с)")
        for it in items[:3]:
            sell = it.get("sell_item") or {}
            print(
                f"    {it['full_name']}: цена {sell.get('sell_price')}, Steam {it.get('steam_price')}, "
                f"скидка {it.get('profit_percentage')}%, в наличии {it.get('sell_items_count')}, "
                f"unhold_at {sell.get('unhold_at')}"
            )
        time.sleep(1)


def tradeit(name: str) -> None:
    print(f"\nTradeit.gg: {name}")
    q = urllib.parse.urlencode(
        {"gameId": 730, "offset": 0, "limit": 5, "sortType": "Popularity", "searchValue": name, "fresh": "true"}
    )
    d = get_json(f"https://tradeit.gg/api/v2/inventory/data?{q}")
    for it in d.get("items", [])[:3]:
        print(
            f"  {it['name']}: storePrice {it.get('storePrice')} ц., sitePrice {it.get('sitePrice')} ц., "
            f"tradeLockDay {it.get('tradeLockDay')}, tradedAt {it.get('tradedAt')}"
        )
    print(f"  counts: {d.get('counts')}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pages", type=int, default=2)
    ap.add_argument("--name", default="Revolution Case")
    args = ap.parse_args()
    avan(args.pages)
    tradeit(args.name)


if __name__ == "__main__":
    main()
