"""Kinds of items, told by the market_hash_name: cases, stickers, skins and so on.

The kind decides whether an item may go into a set (config `[kinds]`, /settings): excluded kinds are never offered,
preferred ones make at least `preferred_share` of the set when there are enough of them.
"""

import re

KINDS = ("case", "capsule", "skin", "knife", "sticker", "patch", "graffiti", "agent", "other")

_PREFIXES = (
    ("Sticker | ", "sticker"),
    ("Sealed Graffiti | ", "graffiti"),
    ("Graffiti | ", "graffiti"),
    ("Patch | ", "patch"),
)
_WEAR = re.compile(r"\((Factory New|Minimal Wear|Field-Tested|Well-Worn|Battle-Scarred)\)$")
_CASE = re.compile(r" Case( \d+)?$|^Sealed .* Terminal$")  # terminals are containers too
# Sticker and autograph capsules, souvenir and collection packages, patch packs, graffiti boxes, old sticker sets
# named after a major ("Katowice 2019 Legends (Holo-Foil)")
_CAPSULE = re.compile(r"Capsule|Package|Patch Pack|Box( \d+)?$|Legends|Challengers|Contenders")


def kind(name: str) -> str:
    """The kind of an item by its market_hash_name; "other" for music kits, charms, pins, passes and the like."""
    if name.startswith("★"):
        return "knife"  # knives and gloves
    for prefix, k in _PREFIXES:
        if name.startswith(prefix):
            return k
    if _WEAR.search(name):
        return "skin"
    if _CASE.search(name):
        return "case"
    if _CAPSULE.search(name):
        return "capsule"
    if " | " in name and not name.startswith(("Music Kit", "StatTrak™ Music Kit", "Charm | ")):
        return "agent"
    return "other"
