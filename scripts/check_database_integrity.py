#!/usr/bin/env python3
"""
Coaching Management Portal — SQLite Integrity & Health Check (`scripts/check_database_integrity.py`)
Validates BOTH the main database and the dedicated examination database (`as_exams.sqlite3`).
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_DB = Path(os.environ.get("AS_DB_PATH") or os.environ.get("INSTITUTE_DB_PATH") or (BASE_DIR / "storage" / "as_institute.sqlite3"))
DEFAULT_EXAM_DB = Path(os.environ.get("EXAM_DB_PATH") or (BASE_DIR / "storage" / "as_exams.sqlite3"))


def check_db(db_path: Path) -> bool:
    if not db_path.exists():
        print(f"ERROR: Database not found at {db_path}", file=sys.stderr)
        return False

    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.execute("PRAGMA foreign_keys = ON;")
    try:
        integrity = conn.execute("PRAGMA integrity_check;").fetchall()
        integrity_ok = len(integrity) == 1 and integrity[0][0] == "ok"
        print(f"Database: {db_path} ({db_path.stat().st_size:,} bytes)")
        print(f"  Integrity Check: {'OK' if integrity_ok else integrity}")

        fk_issues = conn.execute("PRAGMA foreign_key_check;").fetchall()
        print(f"  Foreign Key Issues: {len(fk_issues)}")
        for issue in fk_issues[:10]:
            print(f"    - {issue}")

        journal_mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
        print(f"  Journal Mode: {journal_mode}")

        tables = [
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            ).fetchall()
        ]
        print(f"  Total User Tables: {len(tables)}")
        total_rows = 0
        for t in tables:
            safe_t = str(t).replace('"', '""')
            cnt = conn.execute(f'SELECT COUNT(*) FROM "{safe_t}"').fetchone()[0]
            total_rows += cnt
        print(f"  Total Rows: {total_rows}")

        if "schema_migrations" in tables:
            migs = conn.execute("SELECT version, name, applied_at_utc FROM schema_migrations ORDER BY version").fetchall()
            print(f"  Applied Migrations ({len(migs)}):")
            for v, name, ts in migs:
                print(f"    - {v}: {name} ({ts})")
        else:
            print("  Applied Migrations: (schema_migrations table not yet created)")

        return integrity_ok and len(fk_issues) == 0
    finally:
        conn.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Run integrity checks on portal & exam SQLite databases.")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB, help="Path to main SQLite database")
    parser.add_argument("--exam-db", type=Path, default=DEFAULT_EXAM_DB, help="Path to exam SQLite database")
    parser.add_argument("--skip-exam-db", action="store_true")
    args = parser.parse_args()

    ok = check_db(args.db.resolve())
    if not args.skip_exam_db and args.exam_db.exists():
        ok = check_db(args.exam_db.resolve()) and ok
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
