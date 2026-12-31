#!/usr/bin/env python3
"""
Coaching Management Portal — Exam Media Migration CLI (`scripts/migrate_exam_media_to_files.py`)
Moves inline base64 / SVG images stored inside `storage/as_exams.sqlite3` into
content-addressed files under `storage/exam_media/` and runs `VACUUM` to shrink the DB.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from exam_system.database.connection import get_exam_db_path
from exam_system.services.media_storage import get_exam_media_dir, migrate_exam_db_media_to_files


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Extract inline base64/SVG images from as_exams.sqlite3 into storage/exam_media/ and VACUUM."
    )
    parser.add_argument("--db", default="", help="Path to exam SQLite DB (default: EXAM_DB_PATH / storage/as_exams.sqlite3)")
    parser.add_argument("--media-dir", default="", help="Destination media directory (default: storage/exam_media)")
    parser.add_argument("--no-vacuum", action="store_true", help="Skip SQLite VACUUM after migration")
    args = parser.parse_args()

    db_path = os.path.abspath(args.db) if args.db else get_exam_db_path()
    media_dir = os.path.abspath(args.media_dir) if args.media_dir else get_exam_media_dir(db_path=db_path)

    if not os.path.isfile(db_path):
        print(f"Exam DB not found: {db_path}", file=sys.stderr)
        return 1

    res = migrate_exam_db_media_to_files(db_path=db_path, media_dir=media_dir, vacuum=not args.no_vacuum)
    before_mb = res["size_before_bytes"] / (1024 * 1024)
    after_mb = res["size_after_bytes"] / (1024 * 1024)
    saved_mb = res["saved_bytes"] / (1024 * 1024)
    print(f"Exam DB: {res['db_path']}")
    print(f"Media Dir: {res['media_dir']} ({res['unique_media_files']} file(s))")
    print(
        f"Updated rows -> questions={res['questions_updated']}, options={res['options_updated']}, "
        f"figures={res['figures_updated']}, attempts={res['attempts_updated']} "
        f"(snapshot refs replaced={res['snapshot_refs_replaced']})"
    )
    print(f"DB size: {before_mb:.2f} MB -> {after_mb:.2f} MB (saved {saved_mb:.2f} MB)")
    print(f"PRAGMA integrity_check: {'OK' if res['integrity_ok'] else 'FAILED'}")
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
