"""Разведка: видно ли в открытом инвентаре Steam, когда у предмета кончается защита обмена.

Нужен профиль с открытым инвентарём, где есть предметы CS2, полученные обменом за последние 7 дней.
Пароль не нужен, только ссылка на профиль или SteamID64.

    py -3 scripts/probe_inventory.py https://steamcommunity.com/id/<имя>/
    py -3 scripts/probe_inventory.py 7656119xxxxxxxxxx --dump inventory.json

Печатает предметы, которые нельзя передать или продать, и все строки описаний,
где упоминаются защита, блокировка или дата. С --dump сохраняет ответ Steam целиком.
"""

from __future__ import annotations

import argparse
import json
import re
import urllib.request

UA = {"User-Agent": "Mozilla/5.0", "Accept-Language": "en-US,en;q=0.9"}
HINT = re.compile(r"protect|trade|tradable|market|after|until|hold|lock|\d{4}", re.I)


def get(url: str) -> bytes:
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30) as r:
        return r.read()


def steamid64(profile: str) -> str:
    if re.fullmatch(r"\d{17}", profile):
        return profile
    m = re.search(r"/profiles/(\d{17})", profile)
    if m:
        return m.group(1)
    m = re.search(r"/id/([^/?#]+)", profile)
    vanity = m.group(1) if m else profile
    xml = get(f"https://steamcommunity.com/id/{vanity}/?xml=1").decode("utf-8", "replace")
    m = re.search(r"<steamID64>(\d{17})</steamID64>", xml)
    if not m:
        raise SystemExit("не удалось узнать SteamID64 по ссылке")
    return m.group(1)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("profile", help="ссылка на профиль или SteamID64")
    ap.add_argument("--dump", help="сохранить ответ Steam в файл")
    args = ap.parse_args()

    sid = steamid64(args.profile)
    raw = get(f"https://steamcommunity.com/inventory/{sid}/730/2?l=english&count=2000")
    data = json.loads(raw)
    if args.dump:
        with open(args.dump, "wb") as f:
            f.write(raw)

    descs = {(d["classid"], d["instanceid"]): d for d in data.get("descriptions", [])}
    assets = data.get("assets", [])
    print(f"SteamID64 {sid}: предметов {len(assets)}, описаний {len(descs)}")
    print(f"поля ответа: {sorted(data)}")
    if assets:
        print(f"поля предмета (asset): {sorted(assets[0])}")
    if descs:
        print(f"поля описания: {sorted(next(iter(descs.values())))}")

    shown = 0
    for a in assets:
        d = descs.get((a["classid"], a["instanceid"]), {})
        if d.get("tradable", 1) and d.get("marketable", 1):
            continue
        shown += 1
        if shown > 15:
            continue
        print(f"\n{d.get('market_hash_name')}: tradable={d.get('tradable')} marketable={d.get('marketable')}")
        extra = {
            k: v
            for k, v in {**a, **d}.items()
            if k
            not in {
                "appid",
                "contextid",
                "assetid",
                "classid",
                "instanceid",
                "amount",
                "currency",
                "icon_url",
                "icon_url_large",
                "descriptions",
                "actions",
                "market_actions",
                "tags",
                "name",
                "market_name",
                "market_hash_name",
                "name_color",
                "background_color",
                "type",
                "commodity",
                "tradable",
                "marketable",
                "market_tradable_restriction",
                "market_marketable_restriction",
                "owner_actions",
            }
        }
        if extra:
            print(f"  прочие поля: {extra}")
        for key in ("market_tradable_restriction", "market_marketable_restriction"):
            if key in d:
                print(f"  {key}: {d[key]}")
        for block in ("descriptions", "owner_descriptions"):
            for line in d.get(block) or []:
                text = line.get("value", "")
                if HINT.search(text):
                    print(f"  {block}: {text[:200]}")
    print(f"\nнельзя передать или продать: {shown} шт.")


if __name__ == "__main__":
    main()
