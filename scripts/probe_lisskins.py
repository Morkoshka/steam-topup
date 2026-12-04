"""Разведка: что значат поля is_internal, delivery_type и unlock_at в выгрузке Lis-skins.

Полная выгрузка весит ~720 МБ, а частичную загрузку (Range) Cloudflare не поддерживает.
Поэтому читаем её потоком и разбираем регулярным выражением, не загружая в память целиком.
Только стандартная библиотека.

    curl -o full.json https://lis-skins.com/market_export_json/api_csgo_full.json
    py -3 scripts/probe_lisskins.py --file full.json
"""

from __future__ import annotations

import argparse
import codecs
import collections
import json
import re
import statistics
import time
import urllib.request

FULL_URL = "https://lis-skins.com/market_export_json/api_csgo_full.json"
MIN_URL = "https://lis-skins.com/market_export_json/csgo.json"
UA = {"User-Agent": "Mozilla/5.0"}

ITEM_RE = re.compile(
    r'"name":"((?:[^"\\]|\\.)*)","price":([\d.]+),"unlock_at":(null|"[^"]*"),'
    r'.{0,400}?"is_internal":(true|false),"delivery_type":(\d+)'
)
TAIL = 4000


def open_source(path: str | None):
    if path:
        return open(path, "rb")
    return urllib.request.urlopen(urllib.request.Request(FULL_URL, headers=UA), timeout=600)


def stream_rows(max_mb: float, path: str | None = None):
    decoder = codecs.getincrementaldecoder("utf-8")("replace")
    buf = ""
    read = 0
    with open_source(path) as r:
        while True:
            chunk = r.read(1 << 20)
            final = not chunk or (max_mb and read >= max_mb * 1024 * 1024)
            read += len(chunk)
            buf += decoder.decode(chunk, final=bool(final))
            last = 0
            for m in ITEM_RE.finditer(buf):
                if not final and m.end() > len(buf) - TAIL:
                    break
                last = m.end()
                yield (
                    json.loads(f'"{m.group(1)}"'),
                    float(m.group(2)),
                    None if m.group(3) == "null" else m.group(3).strip('"'),
                    m.group(4) == "true",
                    int(m.group(5)),
                )
            buf = buf[last:] if last else buf[-TAIL:]
            if final:
                print(f"прочитано {read / 1024 / 1024:.0f} МБ")
                return


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-mb", type=float, default=0, help="остановиться после N МБ (0 = весь файл)")
    ap.add_argument("--file", help="заранее скачанная выгрузка (сервер отдаёт её медленно, curl надёжнее)")
    args = ap.parse_args()

    t0 = time.time()
    combo = collections.Counter()
    examples: dict[tuple, list[str]] = collections.defaultdict(list)
    unlock_samples: list[str] = []
    min_price: dict[str, dict[tuple[bool, int], float]] = collections.defaultdict(dict)
    count_by_kind: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)

    for name, price, unlock_at, internal, dtype in stream_rows(args.max_mb, args.file):
        locked = unlock_at is not None
        combo[(internal, dtype, locked)] += 1
        if len(examples[(internal, dtype, locked)]) < 3:
            examples[(internal, dtype, locked)].append(
                f"{name} — ${price}" + (f", unlock_at {unlock_at}" if locked else "")
            )
        if locked:
            if len(unlock_samples) < 5:
                unlock_samples.append(unlock_at)
            continue
        k = (internal, dtype)
        cur = min_price[name].get(k)
        min_price[name][k] = price if cur is None else min(cur, price)
        count_by_kind[name][k] += 1

    print(f"за {time.time() - t0:.0f} с, предметов: {sum(combo.values())}, разных названий: {len(min_price)}")
    print("\n(is_internal, delivery_type, есть unlock_at) -> штук")
    for key, n in combo.most_common():
        print(f"  {key}: {n}")
    print("\nпримеры:")
    for key, ex in examples.items():
        for e in ex:
            print(f"  {key}: {e}")
    if unlock_samples:
        print("\nпримеры unlock_at:", unlock_samples)

    kinds = sorted({k for d in min_price.values() for k in d})
    for a in kinds:
        for b in kinds:
            if a >= b:
                continue
            ratios = [d[b] / d[a] for d in min_price.values() if a in d and b in d]
            if len(ratios) >= 5:
                print(
                    f"\nминимальная цена {b} / {a}: медиана {statistics.median(ratios):.3f} по {len(ratios)} названиям"
                )

    # С какой группой совпадает минимальная цена из короткой выгрузки csgo.json
    with urllib.request.urlopen(urllib.request.Request(MIN_URL, headers=UA), timeout=120) as r:
        mins = {x["name"]: x for x in json.loads(r.read())}
    match = collections.Counter()
    for name, d in min_price.items():
        if name not in mins:
            match["нет в csgo.json"] += 1
            continue
        overall = min(d.values())
        best = [k for k, v in d.items() if abs(v - overall) < 1e-9]
        if abs(mins[name]["price"] - overall) < 1e-9:
            match["совпадает с общим минимумом"] += 1
            if len(d) > 1:
                match[f"минимум у группы {best[0]} при нескольких группах"] += 1
        else:
            match["не совпадает"] += 1
            inner = d.get((True, 1))
            if inner is not None and abs(mins[name]["price"] - inner) < 1e-9:
                match["совпадает с минимумом группы (True, 1)"] += 1
        total_qty = sum(count_by_kind[name].values())
        if mins[name]["count"] == total_qty:
            match["count = все разблокированные"] += 1
    print("\ncsgo.json против полной выгрузки:")
    for k, v in match.most_common():
        print(f"  {k}: {v}")


if __name__ == "__main__":
    main()
