#!/usr/bin/env python3
"""
CLI Key Rotation Helper (`scripts/rotate_encryption_key.py`)

Re-encrypts all `enc:v1:...` columns across the SQLite database from
`--old-key` to `--new-key` atomically, with dry-run verification support.

Usage:
    python3 scripts/rotate_encryption_key.py --old-key <OLD> --new-key <NEW> [--dry-run]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.core.encryption_service import is_encrypted_value, rotate_encrypted_value
from app.database.schema import get_db_connection

_ROTATION_TARGETS = [
    ("students", "id", "national_id", "pii"),
    ("pending_registrations", "id", "national_id", "pii"),
    ("profile_edit_requests", "id", "national_id", "pii"),
    ("teachers", "id", "national_id", "pii"),
    ("teacher_edit_requests", "id", "national_id", "pii"),
    ("user_mfa", "id", "secret_enc", "mfa"),
    ("user_mfa", "id", "pending_secret_enc", "mfa"),
    ("institute_settings", "setting_key", "setting_value", "ai_key"),
]


def rotate_database_keys(old_key: str, new_key: str, *, dry_run: bool = False, db_path: str | None = None) -> int:
    import sqlite3
    if not old_key or not new_key:
        raise ValueError("Both old_key and new_key must be non-empty.")
    if old_key == new_key:
        raise ValueError("old_key and new_key must differ.")

    conn = get_db_connection(db_path=db_path, reuse_request=False)
    updated_total = 0
    try:
        if not dry_run:
            conn.execute("BEGIN IMMEDIATE")
        for table, pk_col, col, purpose in _ROTATION_TARGETS:
            try:
                rows = conn.execute(f"SELECT {pk_col}, {col} FROM {table} WHERE {col} LIKE 'enc:v1:%'").fetchall()  # nosec B608
            except sqlite3.OperationalError as exc:
                if "no such table" in str(exc).lower() or "no such column" in str(exc).lower():
                    continue
                raise
            for r in rows:
                old_val = str(r[col] or "")
                if not is_encrypted_value(old_val):
                    continue
                new_val = rotate_encrypted_value(old_val, old_secret=old_key, new_secret=new_key, purpose=purpose)
                if not dry_run:
                    conn.execute(f"UPDATE {table} SET {col} = ? WHERE {pk_col} = ?", (new_val, r[pk_col]))  # nosec B608
                updated_total += 1
        try:
            mfa_rec_cnt = int(
                conn.execute("SELECT COUNT(*) FROM user_mfa WHERE enabled = 1 AND TRIM(COALESCE(recovery_hashes_json,'')) NOT IN ('', '[]')").fetchone()[0]
            )
            if mfa_rec_cnt > 0:
                print(
                    f"WARNING: {mfa_rec_cnt} enrolled MFA user(s) have recovery codes hashed under the old key. "
                    "Ask those users to regenerate MFA recovery codes after rotation.",
                    file=sys.stderr,
                )
        except sqlite3.OperationalError:
            pass
        if not dry_run:
            conn.commit()
    except Exception:
        if not dry_run:
            conn.rollback()
        raise
    finally:
        conn.close()
    return updated_total


def main() -> int:
    parser = argparse.ArgumentParser(description="Rotate AS_DATA_ENCRYPTION_KEY across encrypted DB columns.")
    parser.add_argument("--old-key", required=True, help="Previous AS_DATA_ENCRYPTION_KEY value")
    parser.add_argument("--new-key", required=True, help="New AS_DATA_ENCRYPTION_KEY value")
    parser.add_argument("--db-path", default="", help="Optional path to SQLite DB (defaults to AS_DB_PATH)")
    parser.add_argument("--dry-run", action="store_true", help="Verify decryption/re-encryption without modifying DB")
    args = parser.parse_args()

    count = rotate_database_keys(
        args.old_key,
        args.new_key,
        dry_run=args.dry_run,
        db_path=(args.db_path or None),
    )
    mode = "DRY-RUN verified" if args.dry_run else "Rotated"
    print(f"{mode}: {count} encrypted field(s).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
