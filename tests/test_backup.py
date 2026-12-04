import gzip
import importlib.util
import os
import sqlite3
import time
from contextlib import closing
from datetime import date
from pathlib import Path

from steam_topup import db

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("backup", ROOT / "deploy" / "backup.py")
backup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(backup)


def test_backup_is_a_gzipped_consistent_copy(tmp_path):
    source = tmp_path / "steam_topup.db"
    conn = db.connect(source)
    conn.execute("INSERT INTO settings (key, value, updated_at) VALUES ('k', '1', 'now')")
    conn.commit()  # WAL: the row is in the -wal file, the copy must still have it

    target = backup.backup(source, tmp_path / "backups", today=date(2026, 12, 4))
    conn.close()
    assert target.name == "steam_topup-2026-12-04.db.gz"
    plain = tmp_path / "restored.db"
    plain.write_bytes(gzip.decompress(target.read_bytes()))
    with closing(sqlite3.connect(plain)) as restored:
        assert restored.execute("SELECT value FROM settings WHERE key = 'k'").fetchone() == ("1",)
    assert [p.name for p in (tmp_path / "backups").iterdir()] == [target.name]  # no temporary files left


def test_old_backups_are_removed(tmp_path):
    source = tmp_path / "steam_topup.db"
    db.connect(source).close()
    folder = tmp_path / "backups"
    folder.mkdir()
    old, recent = folder / "steam_topup-2026-11-01.db.gz", folder / "steam_topup-2026-12-01.db.gz"
    for path, days in ((old, 20), (recent, 3)):
        path.write_bytes(b"")
        at = time.time() - days * 86400
        os.utime(path, (at, at))
    backup.backup(source, folder, keep_days=14, today=date(2026, 12, 4))
    assert sorted(p.name for p in folder.iterdir()) == [recent.name, "steam_topup-2026-12-04.db.gz"]
