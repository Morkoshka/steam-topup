"""Разведка: запросы к Торговой площадке Steam без входа в аккаунт и их лимиты.

Проверяет три запроса (адреса новой Торговой площадки, декабрь 2026):
  1. /market/orderbook?q=Load -> стаканы заказов на покупку и продажу;
  2. /market/actions?q=QueryPriceHistory -> история цен по дням;
  3. /market/priceoverview -> минимальная цена, медиана, продажи за сутки в нужной валюте.
Старые itemordershistogram и item_nameid со страницы предмета больше не работают.

Затем делает серию запросов к одному адресу с заданной скоростью и останавливается на первом 429.
Лимиты у адресов разные: priceoverview выдал 429 уже после десятка запросов, стакан выдержал
опрос раз в 5 секунд. С домашнего адреса запускать бережно, на VPS можно искать реальный лимит:

    py -3 scripts/probe_steam.py --series orderbook --rate 12 --count 20
    python3 scripts/probe_steam.py --skip-histogram --series orderbook --rate 30 --count 300
    python3 scripts/probe_steam.py --skip-histogram --series priceoverview --currency 5 --rate 10 --count 100

Коды валют Steam: 1 USD, 3 EUR, 5 RUB, 37 KZT (полный список в steam/market.py).
"""

from __future__ import annotations

import argparse
import json
import time
import urllib.error
import urllib.parse
import urllib.request

UA = {"User-Agent": "Mozilla/5.0", "Accept-Language": "en-US,en;q=0.9"}
BASE = "https://steamcommunity.com/market"
ITEMS = [
    "Revolution Case",
    "Kilowatt Case",
    "Fracture Case",
    "AK-47 | Slate (Field-Tested)",
    "Glock-18 | Vogue (Field-Tested)",
    "Sticker | Natus Vincere (Holo) | Stockholm 2021",
    "Desert Eagle | Printstream (Field-Tested)",
    "M4A1-S | Leaded Glass (Factory New)",
]


def get(url: str) -> tuple[int, bytes, float]:
    t = time.time()
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30) as r:
            return r.status, r.read(), time.time() - t
    except urllib.error.HTTPError as e:
        return e.code, e.read(), time.time() - t


def qp(name: str) -> str:
    return urllib.parse.quote(json.dumps([730, name], ensure_ascii=False))


def orderbook(name: str) -> None:
    """Стакан заказов. Валюту выбрать нельзя: Steam отдаёт её по стране IP-адреса (без входа)."""
    status, body, dt = get(f"{BASE}/orderbook?q=Load&qp={qp(name)}")
    if status != 200:
        print(f"  стакан: {status}, {dt:.1f} с")
        return
    d = json.loads(body)["data"]["data"]
    buy, sell = d["rgCompactBuyOrders"], d["rgCompactSellOrders"]
    print(
        f"  стакан: {status}, {dt:.1f} с, валюта {d['eCurrency']}, лучший заказ {d['amtMaxBuyOrder']}, "
        f"минимальный лот {d['amtMinSellOrder']} (в минимальных единицах), "
        f"заказов {d['cBuyOrders']}, лотов {d['cSellOrders']}"
    )
    buy_levels = list(zip(buy[::2], buy[1::2], strict=False))
    print(f"    заказы на покупку [цена, штук]: {buy_levels[:4]}, уровней {len(buy) // 2}")
    print(f"    лоты [цена, штук]: {list(zip(sell[::2], sell[1::2], strict=False))[:4]}, уровней {len(sell) // 2}")


def pricehistory(name: str) -> None:
    status, body, dt = get(f"{BASE}/actions?q=QueryPriceHistory&qp={qp(name)}")
    if status != 200:
        print(f"  история: {status}, {dt:.1f} с")
        return
    d = json.loads(body)["data"]
    prices = d["prices"]
    step = [prices[i + 1]["time"] - prices[i]["time"] for i in range(len(prices) - 1)]
    print(
        f"  история: {status}, {dt:.1f} с, валюта {d['ecurrency']}, точек {len(prices)}, "
        f"шаг в начале {step[0] if step else '-'} с, в конце {step[-1] if step else '-'} с"
    )
    print(f"    последние точки: {prices[-3:]}")


def series_url(kind: str, name: str, currency: int) -> str:
    if kind == "orderbook":
        return f"{BASE}/orderbook?q=Load&qp={qp(name)}"
    if kind == "pricehistory":
        return f"{BASE}/actions?q=QueryPriceHistory&qp={qp(name)}"
    q = urllib.parse.urlencode({"appid": 730, "currency": currency, "market_hash_name": name})
    return f"{BASE}/priceoverview/?{q}"


def series_request(kind: str, name: str, currency: int) -> tuple[int, float, str]:
    status, body, dt = get(series_url(kind, name, currency))
    text = body.decode("utf-8", "replace")
    # The orderbook and history answers are large; for them only the size matters here
    return status, dt, text[:160] if kind == "priceoverview" else f"{len(body)} байт"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--currency", type=int, default=1)
    ap.add_argument("--series", choices=["orderbook", "pricehistory", "priceoverview"], default="orderbook")
    ap.add_argument("--rate", type=float, default=12, help="запросов в минуту")
    ap.add_argument("--count", type=int, default=20, help="сколько запросов в серии")
    ap.add_argument("--skip-histogram", action="store_true", help="не проверять стакан и историю")
    args = ap.parse_args()

    if not args.skip_histogram:
        for name in ITEMS[:3]:
            print(name)
            orderbook(name)
            pricehistory(name)
            time.sleep(3)

    print(f"\nсерия {args.series}: {args.count} запросов, {args.rate}/мин, валюта {args.currency}")
    t0 = time.time()
    for i in range(args.count):
        name = ITEMS[i % len(ITEMS)]
        status, dt, body = series_request(args.series, name, args.currency)
        print(f"  #{i + 1:3d} +{time.time() - t0:6.1f} с  {status}  {dt:.2f} с  {name}: {body}")
        if status == 429:
            print(f"  429 после {i + 1} запросов за {time.time() - t0:.0f} с")
            break
        time.sleep(max(0.0, 60 / args.rate - dt))


if __name__ == "__main__":
    main()
