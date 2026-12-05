"""PNG charts of a top-up: the expected revenue at every re-pricing against the goal, and each item's price.

matplotlib is an optional dependency (requirements-charts.txt): without it the rest of the bot works, `available()`
says False and the chart button answers that it is missing. Data is read from the db first (`load`), the picture is
drawn apart from it (`render`), so the drawing can run in a thread without touching the connection.
"""

import importlib.util
import io
import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime

from steam_topup.models import Sale

MAX_NAME = 32  # longer item names are cut in the legend


def available() -> bool:
    return importlib.util.find_spec("matplotlib") is not None


@dataclass(frozen=True, slots=True)
class Point:
    at: datetime
    instant: int  # wallet currency, minor units
    listing: int
    prices: dict[str, int | None]  # item name -> unit price of the sale, what the buyer pays


@dataclass(frozen=True, slots=True)
class Labels:
    title: str
    listing: str
    instant: str
    goal: str
    sellable: str
    prices: str  # title of the lower chart
    revenue: str  # y axis of the upper chart, with the currency


def load(conn: sqlite3.Connection, topup_id: int, sale: Sale) -> list[Point]:
    """Every re-pricing of the top-up, oldest first."""
    rows = conn.execute(
        "SELECT taken_at, instant_revenue, listing_revenue, details FROM topup_snapshots WHERE topup_id = ?"
        " ORDER BY taken_at, id",
        (topup_id,),
    ).fetchall()
    key = "list_price" if sale is Sale.LISTING else "buy_price"
    return [
        Point(
            at=datetime.fromisoformat(r["taken_at"]),
            instant=r["instant_revenue"],
            listing=r["listing_revenue"],
            prices={d["name"]: d[key] for d in json.loads(r["details"])},
        )
        for r in rows
    ]


def _short(name: str) -> str:
    return name if len(name) <= MAX_NAME else name[: MAX_NAME - 1] + "…"


def render(
    points: list[Point], labels: Labels, sale: Sale, goal: int | None = None, sellable_at: datetime | None = None
) -> bytes:
    """Two charts, one above the other: the revenue of both sales and the goal; each item's price in percent of its
    price at the first re-pricing. Raises RuntimeError without matplotlib, ValueError without points."""
    if not points:
        raise ValueError("no re-pricing to draw")
    try:
        from matplotlib.dates import DateFormatter
        from matplotlib.figure import Figure
        from matplotlib.ticker import PercentFormatter
    except ImportError:
        raise RuntimeError("matplotlib is not installed: pip install -r requirements-charts.txt") from None

    times = [p.at for p in points]
    fig = Figure(figsize=(8, 7), dpi=110, layout="constrained")
    top, bottom = fig.subplots(2, 1, sharex=True)
    for which, values, label in (
        (Sale.LISTING, [p.listing / 100 for p in points], labels.listing),
        (Sale.INSTANT, [p.instant / 100 for p in points], labels.instant),
    ):
        top.plot(times, values, marker="o", markersize=3, label=label, linewidth=2.2 if which is sale else 1.2)
    if goal is not None:
        top.axhline(goal / 100, color="tab:red", linestyle="--", linewidth=1, label=labels.goal)
    if sellable_at is not None and times[0] <= sellable_at:
        for ax in (top, bottom):
            ax.axvline(sellable_at, color="tab:green", linestyle=":", linewidth=1)
        top.plot([], [], color="tab:green", linestyle=":", label=labels.sellable)
    top.set_title(labels.title)
    top.set_ylabel(labels.revenue)
    top.grid(alpha=0.3)
    top.legend(fontsize=8, loc="best")

    names = list(dict.fromkeys(n for p in points for n in p.prices))
    for name in names:
        base = next((p.prices.get(name) for p in points if p.prices.get(name)), None)
        if not base:
            continue
        xs = [p.at for p in points if p.prices.get(name)]
        ys = [p.prices[name] / base - 1 for p in points if p.prices.get(name)]
        bottom.plot(xs, ys, marker="o", markersize=2, linewidth=1, label=_short(name))
    bottom.axhline(0, color="grey", linewidth=0.8)
    bottom.yaxis.set_major_formatter(PercentFormatter(1.0))
    bottom.set_title(labels.prices, fontsize=10)
    bottom.grid(alpha=0.3)
    if names:
        bottom.legend(fontsize=7, loc="best", ncol=2 if len(names) > 6 else 1)
    bottom.xaxis.set_major_formatter(DateFormatter("%d.%m %H:%M"))
    for label in bottom.get_xticklabels():
        label.set_rotation(30)
        label.set_horizontalalignment("right")

    out = io.BytesIO()
    fig.savefig(out, format="png")
    return out.getvalue()
