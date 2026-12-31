#!/usr/bin/env python3
"""
Automated Backup Restore Verification Utility (`scripts/verify_backup_restore.py`)

Restores a `.sqlite3` or Fernet-encrypted `.sqlite3.enc` backup into an isolated
temporary directory, verifies its SHA-256 checksum (if present), runs SQLite
`PRAGMA integrity_check` and table sanity checks, and cleans up automatically.

Usage:
    python3 scripts/verify_backup_restore.py storage/backups/as_institute_backup_*.sqlite3
    BACKUP_ENCRYPTION_KEY=... python3 scripts/verify_backup_restore.py storage/backups/as_institute_backup_*.sqlite3.enc
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import os
import sqlite3
import sys
import tempfile
from pathlib import Path

from cryptography.fernet import Fernet


def _fernet_from_key(raw_key: str) -> Fernet:
    digest = hashlib.sha256(f"as-backup::{raw_key.strip()}".encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def verify_backup_file(backup_path: Path, *, encryption_key: str = "") -> dict:
    if not backup_path.is_file():
        raise FileNotFoundError(f"Backup file not found: {backup_path}")

    # Verify sidecar SHA-256 checksum when present
    sha_sidecar = Path(str(backup_path) + ".sha256")
    if sha_sidecar.is_file():
        expected = sha_sidecar.read_text(encoding="utf-8").strip().split()[0].lower()
        h = hashlib.sha256()
        with backup_path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                h.update(chunk)
        actual = h.hexdigest().lower()
        if actual != expected:
            raise RuntimeError(f"SHA-256 mismatch: expected={expected}, actual={actual}")

    with tempfile.TemporaryDirectory(prefix="cmp_restore_verify_") as tmp:
        target_db = Path(tmp) / "restored.sqlite3"
        raw = backup_path.read_bytes()
        if backup_path.name.endswith(".enc"):
            key = (encryption_key or os.environ.get("BACKUP_ENCRYPTION_KEY") or "").strip()
            if not key:
                raise RuntimeError("BACKUP_ENCRYPTION_KEY is required to verify encrypted .enc backups.")
            raw = _fernet_from_key(key).decrypt(raw)
        target_db.write_bytes(raw)

        conn = sqlite3.connect(str(target_db))
        try:
            ic = conn.execute("PRAGMA integrity_check;").fetchall()
            if not (len(ic) == 1 and str(ic[0][0]).lower() == "ok"):
                raise RuntimeError(f"PRAGMA integrity_check failed: {ic}")
            tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
            if not tables:
                raise RuntimeError("Restored SQLite database contains zero tables.")
            return {"ok": True, "file": str(backup_path), "table_count": len(tables), "integrity": "ok"}
        finally:
            conn.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify SQLite backup integrity via temporary restore test.")
    parser.add_argument("backup_file", type=Path, help="Path to .sqlite3 or .sqlite3.enc backup file")
    parser.add_argument("--key", default="", help="Optional BACKUP_ENCRYPTION_KEY for .enc files")
    args = parser.parse_args()
    try:
        res = verify_backup_file(args.backup_file.resolve(), encryption_key=args.key)
        print(f"RESTORE VERIFIED: {res['file']} ({res['table_count']} tables, integrity={res['integrity']})")
        return 0
    except Exception as exc:
        print(f"RESTORE VERIFICATION FAILED: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
