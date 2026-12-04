"""SQLite storage. Migrations are numbered by PRAGMA user_version.

The whole planned schema is created in migration 1, so later stages fill tables instead of editing the schema at
the same time. A schema change is a new migration at the end of MIGRATIONS, never an edit of an old one.

Conventions: money is INTEGER in minor units with a currency column next to it; times are ISO 8601 TEXT in UTC;
lists and nested data are JSON TEXT.
"""

import sqlite3
from pathlib import Path

SCHEMA_V1 = """
-- Values changed in /settings, stored on top of config.toml
CREATE TABLE settings (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL,  -- JSON
    updated_at TEXT NOT NULL
);

CREATE TABLE items (
    market_hash_name TEXT PRIMARY KEY,
    category         TEXT,               -- e.g. "rifle", "case", "sticker"
    marketable       INTEGER NOT NULL DEFAULT 1,  -- 0: cannot be sold on the Steam Community Market
    first_seen_at    TEXT NOT NULL
);

-- The latest snapshot of market prices: one row per market and item
CREATE TABLE market_offers (
    market           TEXT NOT NULL,
    market_hash_name TEXT NOT NULL,
    price            INTEGER NOT NULL,
    currency         TEXT NOT NULL,
    qty              INTEGER NOT NULL,
    url              TEXT NOT NULL,
    unlock_at        TEXT,               -- the market's own trade lock, NULL: none
    bot_owned        INTEGER NOT NULL,
    fetched_at       TEXT NOT NULL,
    PRIMARY KEY (market, market_hash_name)
);
CREATE INDEX market_offers_name ON market_offers (market_hash_name);

-- Order book snapshots. Detailed ones are kept 90 days, then folded into steam_quotes_daily
CREATE TABLE steam_quotes (
    id               INTEGER PRIMARY KEY,
    market_hash_name TEXT NOT NULL,
    currency         TEXT NOT NULL,
    best_buy         INTEGER,
    best_sell        INTEGER,
    buy_count        INTEGER NOT NULL,
    sell_count       INTEGER NOT NULL,
    buy_levels       TEXT NOT NULL,      -- JSON [[price, qty], ...], best first
    sell_levels      TEXT NOT NULL,
    fetched_at       TEXT NOT NULL
);
CREATE INDEX steam_quotes_name_time ON steam_quotes (market_hash_name, fetched_at);

CREATE TABLE steam_quotes_daily (
    market_hash_name TEXT NOT NULL,
    day              TEXT NOT NULL,      -- YYYY-MM-DD, UTC
    currency         TEXT NOT NULL,
    best_buy_min     INTEGER,
    best_buy_max     INTEGER,
    best_buy_avg     INTEGER,
    best_sell_min    INTEGER,
    best_sell_max    INTEGER,
    best_sell_avg    INTEGER,
    samples          INTEGER NOT NULL,
    PRIMARY KEY (market_hash_name, day, currency)
);

-- Steam price history cache: median price and volume per period
CREATE TABLE steam_history (
    market_hash_name TEXT NOT NULL,
    currency         TEXT NOT NULL,
    at               TEXT NOT NULL,
    median_price     INTEGER NOT NULL,
    volume           INTEGER NOT NULL,
    PRIMARY KEY (market_hash_name, currency, at)
);
CREATE TABLE steam_history_fetches (
    market_hash_name TEXT NOT NULL,
    currency         TEXT NOT NULL,
    fetched_at       TEXT NOT NULL,
    PRIMARY KEY (market_hash_name, currency)
);

-- Exchange rates: 1 base = rate quote
CREATE TABLE fx_rates (
    id         INTEGER PRIMARY KEY,
    base       TEXT NOT NULL,
    quote      TEXT NOT NULL,
    rate       REAL NOT NULL,
    source     TEXT NOT NULL,            -- "cbr", "open_er_api"
    fetched_at TEXT NOT NULL
);
CREATE INDEX fx_rates_pair_time ON fx_rates (base, quote, fetched_at);

-- Steam's internal rates: 1 USD = rate currency, from priceoverview in two currencies
CREATE TABLE steam_rates (
    id         INTEGER PRIMARY KEY,
    currency   TEXT NOT NULL,
    rate       REAL NOT NULL,
    fetched_at TEXT NOT NULL
);
CREATE INDEX steam_rates_currency_time ON steam_rates (currency, fetched_at);

-- "Paid 15 000 ₽, received $165.20": the real rate of a market and payment method
CREATE TABLE deposit_calibrations (
    id                INTEGER PRIMARY KEY,
    market            TEXT NOT NULL,
    payment_method    TEXT NOT NULL,
    paid              INTEGER NOT NULL,
    paid_currency     TEXT NOT NULL,
    received          INTEGER NOT NULL,
    received_currency TEXT NOT NULL,
    created_at        TEXT NOT NULL
);

CREATE TABLE topups (
    id               INTEGER PRIMARY KEY,
    status           TEXT NOT NULL,      -- models.TopupStatus
    mode             TEXT NOT NULL,      -- models.Mode
    target           INTEGER NOT NULL,
    target_currency  TEXT NOT NULL,
    wallet_currency  TEXT NOT NULL,
    pay_currency     TEXT NOT NULL,
    profile          TEXT NOT NULL,
    cost             INTEGER NOT NULL,   -- planned payment, pay_currency
    instant_revenue  INTEGER NOT NULL,   -- planned, wallet_currency
    listing_revenue  INTEGER NOT NULL,
    paid             INTEGER,            -- what was really paid, pay_currency
    received         INTEGER,            -- what really reached the wallet, wallet_currency
    created_at       TEXT NOT NULL,
    bought_at        TEXT,
    sellable_at      TEXT,
    closed_at        TEXT,
    last_warning     TEXT                -- JSON of the last shortage warning, to repeat it only on change
);
CREATE INDEX topups_status ON topups (status);

CREATE TABLE topup_items (
    id               INTEGER PRIMARY KEY,
    topup_id         INTEGER NOT NULL REFERENCES topups (id) ON DELETE CASCADE,
    market           TEXT NOT NULL,
    market_hash_name TEXT NOT NULL,
    qty              INTEGER NOT NULL,
    unit_price       INTEGER NOT NULL,
    currency         TEXT NOT NULL,
    url              TEXT NOT NULL,
    asset_ids        TEXT NOT NULL DEFAULT '[]',  -- JSON, found in the inventory
    acquired_at      TEXT,               -- when the items appeared in the inventory
    tradable_at      TEXT                -- end of Trade Protection
);
CREATE INDEX topup_items_topup ON topup_items (topup_id);

-- Re-pricing of a top-up while waiting for Trade Protection
CREATE TABLE topup_snapshots (
    id              INTEGER PRIMARY KEY,
    topup_id        INTEGER NOT NULL REFERENCES topups (id) ON DELETE CASCADE,
    taken_at        TEXT NOT NULL,
    currency        TEXT NOT NULL,       -- wallet currency
    instant_revenue INTEGER NOT NULL,
    listing_revenue INTEGER NOT NULL,
    details         TEXT NOT NULL        -- JSON per item
);
CREATE INDEX topup_snapshots_topup ON topup_snapshots (topup_id, taken_at);

CREATE TABLE inventory_snapshots (
    id        INTEGER PRIMARY KEY,
    steamid64 TEXT NOT NULL,
    topup_id  INTEGER REFERENCES topups (id) ON DELETE CASCADE,
    taken_at  TEXT NOT NULL,
    items     TEXT NOT NULL              -- JSON [{asset_id, market_hash_name, tradable_at}, ...]
);
CREATE INDEX inventory_snapshots_topup ON inventory_snapshots (topup_id);

-- "Target $220, balanced profile, tell me at +35% and above"
CREATE TABLE alert_rules (
    id               INTEGER PRIMARY KEY,
    mode             TEXT NOT NULL,
    target           INTEGER NOT NULL,
    target_currency  TEXT NOT NULL,
    pay_currency     TEXT NOT NULL,
    profile          TEXT NOT NULL,
    min_profit       REAL NOT NULL,      -- 0.35 is +35%
    cooldown_minutes INTEGER NOT NULL,
    enabled          INTEGER NOT NULL DEFAULT 1,
    created_at       TEXT NOT NULL
);

CREATE TABLE alert_log (
    id      INTEGER PRIMARY KEY,
    rule_id INTEGER NOT NULL REFERENCES alert_rules (id) ON DELETE CASCADE,
    sent_at TEXT NOT NULL,
    profit  REAL NOT NULL,
    details TEXT NOT NULL                -- JSON of the plan that triggered it
);
CREATE INDEX alert_log_rule_time ON alert_log (rule_id, sent_at);
"""

# Stage 3: Steam prices that a market shows next to its offers (AvanMarket's steam_price). A rough hint, used only to
# rank names that have no order book of their own in steam_quotes yet
SCHEMA_V2 = """
CREATE TABLE steam_hints (
    market_hash_name TEXT NOT NULL,
    source           TEXT NOT NULL,      -- market id
    price            INTEGER NOT NULL,   -- Steam's price as the market shows it
    currency         TEXT NOT NULL,
    fetched_at       TEXT NOT NULL,
    PRIMARY KEY (market_hash_name, source)
);
"""

MIGRATIONS: list[str] = [SCHEMA_V1, SCHEMA_V2]


def connect(path: Path | str) -> sqlite3.Connection:
    """Open the database and bring its schema up to date."""
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    if str(path) != ":memory:":
        conn.execute("PRAGMA journal_mode = WAL")
    migrate(conn)
    return conn


def migrate(conn: sqlite3.Connection) -> int:
    """Apply missing migrations, each in its own transaction. Returns the schema version."""
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version > len(MIGRATIONS):
        raise RuntimeError(f"database schema {version} is newer than this code ({len(MIGRATIONS)})")
    for number, script in enumerate(MIGRATIONS[version:], start=version + 1):
        # executescript() commits first and runs outside a transaction, so wrap it in one explicitly
        try:
            conn.executescript(f"BEGIN;\n{script}\nPRAGMA user_version = {number};\nCOMMIT;")
        except sqlite3.Error:
            if conn.in_transaction:
                conn.rollback()
            raise
    return len(MIGRATIONS)
