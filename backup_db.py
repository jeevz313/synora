"""Safe online backup for the LifeSync SQLite database.

Usage:
  python backup_db.py
  LIFESYNC_DB=/data/lifesync.db BACKUP_DIR=/data/backups python backup_db.py
"""
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = Path(os.environ.get("LIFESYNC_DB", BASE_DIR / "lifesync.db"))
BACKUP_DIR = Path(os.environ.get("BACKUP_DIR", BASE_DIR / "backups"))
KEEP_COUNT = int(os.environ.get("BACKUP_KEEP", "14"))
IST = timezone(timedelta(hours=5, minutes=30), name="IST")


def backup():
    if not DB_PATH.exists():
        raise SystemExit(f"Database not found: {DB_PATH}")
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(IST).strftime("%Y%m%d-%H%M%S")
    dest = BACKUP_DIR / f"lifesync-{stamp}.db"
    src = sqlite3.connect(DB_PATH, timeout=15.0)
    dst = sqlite3.connect(dest)
    try:
        src.backup(dst)
        print(f"Backup written: {dest} ({dest.stat().st_size} bytes)")
    finally:
        dst.close()
        src.close()
    backups = sorted(BACKUP_DIR.glob("lifesync-*.db"))
    for old in backups[:-KEEP_COUNT] if KEEP_COUNT > 0 else []:
        old.unlink(missing_ok=True)
        print(f"Pruned old backup: {old}")


if __name__ == "__main__":
    backup()
