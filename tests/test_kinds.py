from datetime import UTC, datetime

import pytest

from steam_topup import settings
from steam_topup.candidates import Estimate, _usable, arrange
from steam_topup.config import Config, ConfigError, Kinds, parse
from steam_topup.kinds import KINDS, kind
from steam_topup.models import Mode, Offer, Sale
from steam_topup.planner import optimize
from tests.test_planner import cand, profile, qty

CASE, SKIN = "Gamma Case", "AK-47 | Redline (Field-Tested)"


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Dreams & Nightmares Case", "case"),
        ("CS:GO Weapon Case 2", "case"),
        ("Sealed Dead Hand Terminal", "case"),
        ("Copenhagen 2024 Legends Sticker Capsule", "capsule"),
        ("Austin 2025 Mirage Souvenir Package", "capsule"),
        ("Katowice 2019 Legends (Holo-Foil)", "capsule"),
        ("Community Graffiti Box 1", "capsule"),
        ("StatTrak™ AK-47 | Redline (Field-Tested)", "skin"),
        ("★ Karambit | Doppler (Factory New)", "knife"),
        ("★ Karambit", "knife"),
        ("★ Sport Gloves | Vice (Minimal Wear)", "knife"),
        ("Sticker | Natus Vincere | Paris 2023", "sticker"),
        ("Patch | Metal Skill Group", "patch"),
        ("Sealed Graffiti | Lambda (Violent Violet)", "graffiti"),
        ("'Two Times' McCoy | TACP Cavalry", "agent"),
        ("Music Kit | Daniel Sadowski, Crimson Assault", "other"),
        ("Charm | Baby Karat T", "other"),
        ("Name Tag", "other"),
        ("Paris 2023 Viewer Pass", "other"),
    ],
)
def test_kind(name, expected):
    assert kind(name) == expected


def test_excluded_kinds_are_not_candidates():
    config = Config(kinds=Kinds(excluded=["sticker"]))
    now = datetime.now(UTC)
    assert not _usable(Offer("lisskins", "Sticker | Foo", 10, "USD", 5, "u"), config, now)
    assert _usable(Offer("lisskins", CASE, 10, "USD", 5, "u"), config, now)


def test_arrange_interleaves_or_keeps_only_the_preferred():
    names = ["A | B (Field-Tested)", "C | D (Field-Tested)", "E | F (Field-Tested)", "X Case", "Y Case"]
    ranked = [Estimate(n, (), 1.0, "none") for n in names]
    order = [e.name for e in arrange(ranked, Kinds(preferred=["case"]))]
    assert order == ["X Case", names[0], "Y Case", names[1], names[2]]
    only = [e.name for e in arrange(ranked, Kinds(preferred=["case"], preferred_share=1.0))]
    assert only == ["X Case", "Y Case"]
    assert arrange(ranked, Kinds()) == ranked


def test_receive_fills_the_preferred_share_first():
    cands = [cand(CASE, 100, 110), cand(SKIN, 100, 150)]
    assert qty(optimize(cands, Mode.RECEIVE, 1000, profile())) == {SKIN: 7}
    # 8 cases bring 880 of the 800 asked, one skin closes the gap; no case may be dropped below the share
    assert qty(optimize(cands, Mode.RECEIVE, 1000, profile(), kinds=Kinds(preferred=["case"]))) == {CASE: 8, SKIN: 1}
    only = Kinds(preferred=["case"], preferred_share=1.0)
    assert qty(optimize(cands, Mode.RECEIVE, 1000, profile(), kinds=only)) == {CASE: 10}


def test_spend_fills_the_preferred_share_of_the_budget():
    cands = [cand(CASE, 100, 110), cand(SKIN, 100, 150)]
    sel = optimize(cands, Mode.SPEND, 1000, profile(), kinds=Kinds(preferred=["case"], preferred_share=0.5))
    assert qty(sel) == {CASE: 5, SKIN: 5}
    assert sel.preferred_share(Mode.SPEND, Sale.INSTANT, Kinds(preferred=["case"])) == 0.5


def test_too_few_preferred_items_still_make_a_set():
    cands = [cand(CASE, 100, 110, units=3), cand(SKIN, 100, 150)]
    sel = optimize(cands, Mode.RECEIVE, 1000, profile(), kinds=Kinds(preferred=["case"]))
    assert qty(sel)[CASE] == 3 and sel.revenue >= 1000


def test_cycle_kind(conn):
    config = Config()
    assert settings.cycle_kind(config, conn, "case") == "preferred"
    assert settings.cycle_kind(config, conn, "case") == "excluded"
    assert settings.effective(config, conn).kinds == Kinds(excluded=["case"], preferred=[], preferred_share=0.8)
    assert settings.cycle_kind(config, conn, "case") == "allowed"
    for k in KINDS[:-1]:
        settings.cycle_kind(config, conn, k)
        settings.cycle_kind(config, conn, k)
    # the last allowed kind cannot be excluded: it goes back to allowed
    assert settings.cycle_kind(config, conn, KINDS[-1]) == "preferred"
    assert settings.cycle_kind(config, conn, KINDS[-1]) == "allowed"


def test_cycle_preferred_share(conn):
    config = Config()
    assert [settings.cycle_preferred_share(config, conn) for _ in range(3)] == [0.6, 1.0, 0.8]


@pytest.mark.parametrize(
    ("key", "value"),
    [("kinds.excluded", ["hat"]), ("kinds.preferred", "case"), ("kinds.preferred_share", 0), ("kinds.other", 1)],
)
def test_bad_kind_settings(conn, key, value):
    with pytest.raises(settings.SettingsError):
        settings.put(conn, key, value, Config())


@pytest.mark.parametrize(
    "kinds",
    [{"excluded": ["hat"]}, {"excluded": ["case"], "preferred": ["case"]}, {"preferred_share": 1.5}],
)
def test_bad_kinds_config(kinds):
    with pytest.raises(ConfigError):
        parse({"kinds": kinds})
