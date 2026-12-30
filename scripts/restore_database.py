#!/usr/bin/env python3
"""
Coaching Management Portal — Safe SQLite Restore Utility (`scripts/restore_database.py`)
Verifies SHA-256 checksum (when `.sha256` sidecar exists), checks backup integrity,
backs up the current target DB before overwriting, and cleans stale `-wal`/`-shm` files.
"""

from __future__ import annotations

import argparse
import hashlib
import shutil
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def restore_database(backup_path: Path, target_path: Path, *, allow_no_checksum: bool = False) -> None:
    import os
    if not backup_path.exists():
        raise FileNotFoundError(f"Backup file not found: {backup_path}")
    if backup_path.resolve() == target_path.resolve():
        raise RuntimeError("Backup path and target path must be different files.")

    sidecar = backup_path.with_suffix(".sqlite3.sha256")
    if sidecar.exists():
        expected = sidecar.read_text(encoding="utf-8").strip().split()[0]
        actual = sha256_file(backup_path)
        if actual.lower() != expected.lower():
            raise RuntimeError(f"SHA-256 mismatch! Expected {expected}, got {actual}")
        print(f"Checksum verified: {actual}")
    elif not allow_no_checksum:
        raise RuntimeError(f"Missing checksum sidecar {sidecar}. Pass --allow-no-checksum to override explicitly.")

    conn = sqlite3.connect(f"file:{backup_path}?mode=ro", uri=True)
    try:
        rows = conn.execute("PRAGMA integrity_check;").fetchall()
        if not (len(rows) == 1 and str(rows[0][0]).lower() == "ok"):
            raise RuntimeError(f"Backup integrity check FAILED: {rows}")
    finally:
        conn.close()

    if target_path.exists():
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        safety = target_path.with_name(f"{target_path.stem}.pre_restore_{ts}.sqlite3")
        shutil.copy2(target_path, safety)
        try:
            os.chmod(safety, 0o600)
        except OSError:
            pass
        print(f"Pre-restore safety copy saved: {safety}")

    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_dest = target_path.with_name(f".{target_path.name}.restore_tmp")
    shutil.copy2(backup_path, tmp_dest)
    try:
        os.chmod(tmp_dest, 0o600)
    except OSError:
        pass
    os.replace(tmp_dest, target_path)
    for suffix in ("-wal", "-shm"):
        stale = Path(f"{target_path}{suffix}")
        if stale.exists():
            stale.unlink()

    v_conn = sqlite3.connect(f"file:{target_path}?mode=ro", uri=True)
    try:
        v_rows = v_conn.execute("PRAGMA integrity_check;").fetchall()
        if not (len(v_rows) == 1 and str(v_rows[0][0]).lower() == "ok"):
            raise RuntimeError(f"Post-restore integrity check FAILED: {v_rows}")
    finally:
        v_conn.close()
    print(f"Restored & verified {backup_path} -> {target_path}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Restore a verified SQLite backup safely.")
    parser.add_argument("backup", type=Path, help="Path to backup .sqlite3 file")
    parser.add_argument("target", type=Path, help="Destination live .sqlite3 file")
    parser.add_argument("--allow-no-checksum", action="store_true", help="Proceed even if .sha256 sidecar is absent")
    args = parser.parse_args()
    try:
        restore_database(args.backup.resolve(), args.target.resolve(), allow_no_checksum=args.allow_no_checksum)
        return 0
    except Exception as exc:
        print(f"Restore failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
