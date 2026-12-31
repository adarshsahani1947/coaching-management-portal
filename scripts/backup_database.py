#!/usr/bin/env python3
"""
Coaching Management Portal — Safe Online SQLite Backup Utility (`scripts/backup_database.py`)

Features:
  - Timestamped, integrity-verified online SQLite backups of BOTH Main & Exam DBs.
  - SHA-256 checksum sidecar files with 0600 permissions.
  - Optional Fernet at-rest encryption when `BACKUP_ENCRYPTION_KEY` is set (or `--encrypt`).
  - Optional off-site upload hook (`BACKUP_UPLOAD_HOOK_CMD`, e.g., `aws s3 cp {file} s3://bucket/`).
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import os
import shlex
import sqlite3
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import List

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_DB = Path(os.environ.get("AS_DB_PATH") or os.environ.get("INSTITUTE_DB_PATH") or (BASE_DIR / "storage" / "as_institute.sqlite3"))
DEFAULT_EXAM_DB = Path(os.environ.get("EXAM_DB_PATH") or (BASE_DIR / "storage" / "as_exams.sqlite3"))
DEFAULT_OUT = BASE_DIR / "storage" / "backups"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _encrypt_file_fernet(src_path: Path, raw_key: str) -> Path:
    from cryptography.fernet import Fernet

    digest = hashlib.sha256(f"as-backup::{raw_key.strip()}".encode("utf-8")).digest()
    f = Fernet(base64.urlsafe_b64encode(digest))
    enc_path = Path(str(src_path) + ".enc")
    enc_path.write_bytes(f.encrypt(src_path.read_bytes()))
    src_path.unlink()
    return enc_path


def backup_database(db_path: Path, out_dir: Path, *, encryption_key: str = "") -> Path:
    if not db_path.exists():
        raise FileNotFoundError(f"Database file not found: {db_path}")
    out_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    dest = out_dir / f"{db_path.stem}_backup_{ts}.sqlite3"

    src_conn = sqlite3.connect(str(db_path))
    dst_conn = sqlite3.connect(str(dest))
    try:
        src_conn.backup(dst_conn)
        rows = dst_conn.execute("PRAGMA integrity_check;").fetchall()
        if not (len(rows) == 1 and str(rows[0][0]).lower() == "ok"):
            raise RuntimeError(f"Backup integrity check FAILED for {dest}: {rows}")
    except Exception:
        dst_conn.close()
        src_conn.close()
        if dest.exists():
            dest.unlink()
        raise
    else:
        dst_conn.close()
        src_conn.close()

    eff_key = (encryption_key or os.environ.get("BACKUP_ENCRYPTION_KEY") or "").strip()
    if eff_key:
        dest = _encrypt_file_fernet(dest, eff_key)

    digest = sha256_file(dest)
    checksum_file = Path(str(dest) + ".sha256")
    checksum_file.write_text(f"{digest}  {dest.name}\n", encoding="utf-8")
    try:
        os.chmod(dest, 0o600)
        os.chmod(checksum_file, 0o600)
    except OSError:
        pass
    print(f"Backup created & verified: {dest} ({dest.stat().st_size:,} bytes)")
    print(f"SHA-256: {digest}")
    return dest


def run_offsite_upload_hook(file_path: Path, hook_template: str) -> None:
    """Invoke optional off-site upload hook template safely without shell interpolation."""
    cmd_str = (hook_template or "").strip()
    if not cmd_str:
        return
    argv = [tok.replace("{file}", str(file_path)) for tok in shlex.split(cmd_str)]
    res = subprocess.run(argv, check=False, capture_output=True, text=True, timeout=120)
    if res.returncode != 0:
        raise RuntimeError(f"Off-site upload hook failed (rc={res.returncode}): {res.stderr.strip()[:240]}")
    print(f"Off-site upload hook completed for {file_path.name}")


def prune_old_backups(out_dir: Path, keep: int) -> int:
    """Keep only the newest `keep` backups per database prefix (along with their .sha256 files)."""
    if keep <= 0 or not out_dir.exists():
        return 0
    groups: dict[str, List[Path]] = {}
    for pattern in ("*_backup_*.sqlite3", "*_backup_*.sqlite3.enc"):
        for fp in out_dir.glob(pattern):
            prefix = fp.name.split("_backup_", 1)[0]
            groups.setdefault(prefix, []).append(fp)
    removed = 0
    for _prefix, files in groups.items():
        files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        for old in files[keep:]:
            try:
                old.unlink()
                sha_f = Path(str(old) + ".sha256")
                if sha_f.exists():
                    sha_f.unlink()
                removed += 1
            except OSError:
                pass
    return removed


def main() -> int:
    parser = argparse.ArgumentParser(description="Create verified (and optionally encrypted) online SQLite backups.")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB, help="Source main SQLite database path")
    parser.add_argument("--exam-db", type=Path, default=DEFAULT_EXAM_DB, help="Source exam SQLite database path")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="Backup destination directory")
    parser.add_argument("--keep", type=int, default=14, help="Number of rolling backups to keep per DB (0 = keep all)")
    parser.add_argument("--skip-exam-db", action="store_true", help="Skip backing up the dedicated exam DB")
    parser.add_argument("--encryption-key", default="", help="Optional key (defaults to BACKUP_ENCRYPTION_KEY env)")
    parser.add_argument("--upload-hook", default=os.environ.get("BACKUP_UPLOAD_HOOK_CMD", ""), help="Optional off-site upload command using {file}")
    args = parser.parse_args()
    try:
        targets: List[Path] = [args.db.resolve()]
        if not args.skip_exam_db and args.exam_db.exists():
            targets.append(args.exam_db.resolve())
        for t in targets:
            created = backup_database(t, args.out.resolve(), encryption_key=args.encryption_key)
            if args.upload_hook:
                run_offsite_upload_hook(created, args.upload_hook)
        pruned = prune_old_backups(args.out.resolve(), int(args.keep))
        if pruned:
            print(f"Pruned {pruned} old backup file(s) (retention keep={args.keep}).")
        return 0
    except Exception as exc:
        print(f"Backup failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
