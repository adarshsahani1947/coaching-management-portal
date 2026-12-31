#!/usr/bin/env python3
"""
Explicit Advisory-Locked Database Migration Runner (`scripts/migrate_db.py`)

Runs idempotent schema migrations for BOTH the Main Portal SQLite DB and the
Examination SQLite DB under an exclusive POSIX file lock (`fcntl.flock`) so
multi-worker WSGI startups never race on `init_db()` / `init_exam_db()`.

Usage:
    python3 scripts/migrate_db.py
    SKIP_STARTUP_MIGRATIONS=1 gunicorn -c gunicorn.conf.py wsgi:application
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config.settings import STORAGE_DIR


def run_locked_migrations() -> dict:
    lock_path = Path(STORAGE_DIR) / ".migrations.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+", encoding="utf-8") as lock_fh:
        try:
            import fcntl

            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
        except ImportError:
            pass
        try:
            from app.database.schema import get_db_path, init_db
            from exam_system.database.connection import get_exam_db_path
            from exam_system.database.migrations import init_exam_db

            init_db()
            init_exam_db()
            return {
                "ok": True,
                "main_db": get_db_path(),
                "exam_db": get_exam_db_path(),
            }
        finally:
            try:
                import fcntl

                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
            except ImportError:
                pass


if __name__ == "__main__":
    res = run_locked_migrations()
    print(f"Migrations completed cleanly: main={res['main_db']} exam={res['exam_db']}")
