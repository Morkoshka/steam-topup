"""Exchange rates of real money: what a payment in one currency is worth in another.

Sources, both free and without a key:
  cbr          the Central Bank of Russia, XML_daily.asp: rubles per unit of each currency
  open_er_api  open.er-api.com: 1 USD in each currency, updated daily
Rates are stored in fx_rates as "1 base = rate quote". A pair is looked up directly, inverted, or crossed through USD
or RUB; for RUB pairs the Central Bank comes first.
"""

import sqlite3
import xml.etree.ElementTree as ET
from datetime import UTC, datetime, timedelta

import httpx

CBR_URL = "https://www.cbr.ru/scripts/XML_daily.asp"
OPEN_ER_API_URL = "https://open.er-api.com/v6/latest/USD"
SOURCES = ("cbr", "open_er_api")  # preference order
PIVOTS = ("USD", "RUB")
MAX_AGE = timedelta(days=3)  # the Central Bank does not publish on weekends

Rate = tuple[str, str, float, str]  # base, quote, rate, source


class FxError(Exception):
    pass


def parse_cbr(xml: bytes) -> list[Rate]:
    root = ET.fromstring(xml)  # the declaration names windows-1251, ElementTree decodes it
    rates = []
    for valute in root.iter("Valute"):
        code = valute.findtext("CharCode")
        value = valute.findtext("VunitRate") or ""
        if not value:  # old answers have only Value per Nominal units
            nominal = int(valute.findtext("Nominal") or 1)
            value = str(float((valute.findtext("Value") or "0").replace(",", ".")) / nominal)
        rate = float(value.replace(",", "."))
        if code and rate > 0:
            rates.append((code, "RUB", rate, "cbr"))
    if not rates:
        raise FxError("cbr: no rates in the answer")
    return rates


def parse_open_er_api(payload: dict) -> list[Rate]:
    if payload.get("result") != "success":
        raise FxError(f"open_er_api: result={payload.get('result')!r}")
    base = payload["base_code"]
    return [(base, code, float(rate), "open_er_api") for code, rate in payload["rates"].items() if code != base]


async def fetch(http: httpx.AsyncClient) -> list[Rate]:
    """Rates from every source that answers. Fails only when none does."""
    rates: list[Rate] = []
    errors = []
    try:
        r = await http.get(CBR_URL)
        r.raise_for_status()
        rates += parse_cbr(r.content)
    except (httpx.HTTPError, ET.ParseError, FxError, ValueError) as e:
        errors.append(f"cbr: {e}")
    try:
        r = await http.get(OPEN_ER_API_URL)
        r.raise_for_status()
        rates += parse_open_er_api(r.json())
    except (httpx.HTTPError, FxError, ValueError, KeyError) as e:
        errors.append(f"open_er_api: {e}")
    if not rates:
        raise FxError("; ".join(errors))
    return rates


def save(conn: sqlite3.Connection, rates: list[Rate], at: datetime | None = None) -> None:
    at_iso = (at or datetime.now(UTC)).astimezone(UTC).isoformat(timespec="seconds")
    with conn:
        conn.executemany(
            "INSERT INTO fx_rates (base, quote, rate, source, fetched_at) VALUES (?, ?, ?, ?, ?)",
            [(*r, at_iso) for r in rates],
        )


async def refresh(conn: sqlite3.Connection, http: httpx.AsyncClient) -> int:
    rates = await fetch(http)
    save(conn, rates)
    return len(rates)


def _latest(conn: sqlite3.Connection, since: datetime, until: datetime | None = None) -> dict[tuple[str, str], float]:
    """The latest rate of every pair fetched from `since` to `until`, the preferred source winning over a less
    preferred one."""
    until = until or datetime.now(UTC) + timedelta(days=1)
    rows = conn.execute(
        "SELECT base, quote, rate, source FROM fx_rates WHERE fetched_at >= ? AND fetched_at <= ? ORDER BY fetched_at",
        (since.astimezone(UTC).isoformat(timespec="seconds"), until.astimezone(UTC).isoformat(timespec="seconds")),
    ).fetchall()
    best: dict[tuple[str, str], tuple[int, float]] = {}
    for r in rows:  # oldest first, so a newer row of the same source replaces an older one
        rank = SOURCES.index(r["source"]) if r["source"] in SOURCES else len(SOURCES)
        pair = (r["base"], r["quote"])
        if pair not in best or rank <= best[pair][0]:
            best[pair] = (rank, r["rate"])
    return {pair: rate for pair, (_, rate) in best.items()}


def rate(
    conn: sqlite3.Connection, base: str, quote: str, max_age: timedelta = MAX_AGE, at: datetime | None = None
) -> float:
    """1 `base` = rate `quote`, from stored rates no older than `max_age`: at the moment `at`, now by default."""
    if base == quote:
        return 1.0
    table = _latest(conn, (at or datetime.now(UTC)) - max_age, at)

    def direct(a: str, b: str) -> float | None:
        if a == b:
            return 1.0
        if (a, b) in table:
            return table[(a, b)]
        if (b, a) in table:
            return 1 / table[(b, a)]
        return None

    found = direct(base, quote)
    if found is not None:
        return found
    for pivot in PIVOTS:
        a, b = direct(base, pivot), direct(pivot, quote)
        if a is not None and b is not None:
            return a * b
    raise FxError(f"no exchange rate {base}/{quote}: run a refresh of fx rates")


async def ensure(
    conn: sqlite3.Connection, http: httpx.AsyncClient, currencies: set[str], fresh: timedelta = MAX_AGE
) -> None:
    """Make sure every currency of `currencies` converts to USD by rates younger than `fresh`, refreshing if not."""
    try:
        for c in currencies:
            rate(conn, c, "USD", fresh)
        return
    except FxError:
        pass
    await refresh(conn, http)
    for c in currencies:
        rate(conn, c, "USD")  # still missing after a refresh: the sources do not know it


def convert(conn: sqlite3.Connection, amount: int, src: str, dst: str) -> int:
    """`amount` in hundredths of `src` to hundredths of `dst` at the exchange rate."""
    return round(amount * rate(conn, src, dst))
