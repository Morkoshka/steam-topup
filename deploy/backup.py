"""Daily copy of the database: backups/steam_topup-<date>.db.gz, the last KEEP_DAYS days are kept.

SQLite's backup API gives a consistent copy while collect (or the bot) keeps writing; the copy is then gzipped, the
order books in it shrink several times. The database path comes from config.toml (general.db_path).

Usage: python deploy/backup.py [--keep DAYS]
"""

import argparse
import gzip
import shutil
import sqlite3
import sys
import tempfile
import time
from contextlib import closing
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from steam_topup.config import load  # noqa: E402 - after the path is set

BACKUP_DIR = ROOT / "backups"
KEEP_DAYS = 14


def backup(db_path: Path, backup_dir: Path, keep_days: int = KEEP_DAYS, today: date | None = None) -> Path:
    backup_dir.mkdir(exist_ok=True)
    target = backup_dir / f"steam_topup-{today or date.today()}.db.gz"
    with tempfile.TemporaryDirectory(dir=backup_dir) as tmp:
        plain = Path(tmp) / "copy.db"
        with closing(sqlite3.connect(f"{db_path.as_uri()}?mode=ro", uri=True)) as source:
            with closing(sqlite3.connect(plain)) as copy:
                source.backup(copy)
        partial = target.with_suffix(".gz.part")
        with plain.open("rb") as src, gzip.open(partial, "wb", compresslevel=6) as dst:
            shutil.copyfileobj(src, dst, 1 << 20)
        partial.replace(target)

    oldest_allowed = time.time() - keep_days * 86400
    for old in backup_dir.glob("steam_topup-*.db.gz"):
        if old != target and old.stat().st_mtime < oldest_allowed:
            old.unlink()
            print(f"Removed {old}")
    return target


def main() -> None:
    parser = argparse.ArgumentParser(description="Copy the database to backups/, gzipped")
    parser.add_argument("--keep", type=int, default=KEEP_DAYS, metavar="DAYS", help="days of copies to keep")
    args = parser.parse_args()
    db_path = load().db_path
    if not db_path.exists():
        sys.exit(f"no database at {db_path}")
    target = backup(db_path, BACKUP_DIR, args.keep)
    print(f"Saved {target} ({target.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
