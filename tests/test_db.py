import sqlite3

import pytest

from steam_topup import db

TABLES = {
    "settings",
    "items",
    "market_offers",
    "steam_quotes",
    "steam_quotes_daily",
    "steam_history",
    "steam_history_fetches",
    "fx_rates",
    "steam_rates",
    "deposit_calibrations",
    "topups",
    "topup_items",
    "topup_snapshots",
    "inventory_snapshots",
    "alert_rules",
    "alert_log",
    "steam_hints",
}


def tables(conn):
    return {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def test_creates_whole_schema(tmp_path):
    conn = db.connect(tmp_path / "test.db")
    assert tables(conn) == TABLES
    assert conn.execute("PRAGMA user_version").fetchone()[0] == len(db.MIGRATIONS)
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1


def test_reopen_is_a_no_op(tmp_path):
    path = tmp_path / "test.db"
    db.connect(path).close()
    conn = db.connect(path)
    assert tables(conn) == TABLES


def test_newer_schema_is_refused(tmp_path):
    path = tmp_path / "test.db"
    conn = sqlite3.connect(path)
    conn.execute(f"PRAGMA user_version = {len(db.MIGRATIONS) + 1}")
    conn.close()
    with pytest.raises(RuntimeError, match="newer"):
        db.connect(path)


def test_failed_migration_rolls_back(monkeypatch):
    monkeypatch.setattr(db, "MIGRATIONS", [*db.MIGRATIONS, "CREATE TABLE extra (x); SELECT * FROM missing;"])
    conn = sqlite3.connect(":memory:")
    with pytest.raises(sqlite3.Error):
        db.migrate(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == len(db.MIGRATIONS) - 1
    assert "extra" not in tables(conn)


def test_topup_items_cascade():
    conn = db.connect(":memory:")
    conn.execute(
        "INSERT INTO topups (id, status, mode, target, target_currency, wallet_currency, pay_currency, profile,"
        " cost, instant_revenue, listing_revenue, created_at)"
        " VALUES (1, 'planned', 'receive', 22000, 'USD', 'USD', 'RUB', 'balanced', 1500000, 23100, 24000, 'now')"
    )
    conn.execute(
        "INSERT INTO topup_items (topup_id, market, market_hash_name, qty, unit_price, currency, url)"
        " VALUES (1, 'lisskins', 'AK-47 | Redline (Field-Tested)', 2, 1500, 'USD', 'https://example.com')"
    )
    conn.execute("DELETE FROM topups WHERE id = 1")
    assert conn.execute("SELECT count(*) FROM topup_items").fetchone()[0] == 0
