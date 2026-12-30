#!/usr/bin/env python3
"""
Coaching Management Portal — Safe Online SQLite Backup Utility (`scripts/backup_database.py`)
Creates timestamped, integrity-verified backups of BOTH the main database and the
dedicated examination database (`storage/as_exams.sqlite3`) with SHA-256 checksums.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import sqlite3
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


def backup_database(db_path: Path, out_dir: Path) -> Path:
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

    digest = sha256_file(dest)
    checksum_file = dest.with_suffix(".sqlite3.sha256")
    checksum_file.write_text(f"{digest}  {dest.name}\n", encoding="utf-8")
    try:
        os.chmod(dest, 0o600)
        os.chmod(checksum_file, 0o600)
    except OSError:
        pass
    print(f"Backup created & verified: {dest} ({dest.stat().st_size:,} bytes)")
    print(f"SHA-256: {digest}")
    return dest


def prune_old_backups(out_dir: Path, keep: int) -> int:
    """Keep only the newest `keep` backups per database prefix (along with their .sha256 files)."""
    if keep <= 0 or not out_dir.exists():
        return 0
    groups: dict[str, List[Path]] = {}
    for fp in out_dir.glob("*_backup_*.sqlite3"):
        prefix = fp.name.split("_backup_", 1)[0]
        groups.setdefault(prefix, []).append(fp)
    removed = 0
    for _prefix, files in groups.items():
        files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        for old in files[keep:]:
            try:
                old.unlink()
                sha_f = old.with_suffix(".sqlite3.sha256")
                if sha_f.exists():
                    sha_f.unlink()
                removed += 1
            except OSError:
                pass
    return removed


def main() -> int:
    parser = argparse.ArgumentParser(description="Create verified online backups of portal & exam SQLite DBs.")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB, help="Source main SQLite database path")
    parser.add_argument("--exam-db", type=Path, default=DEFAULT_EXAM_DB, help="Source exam SQLite database path")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="Backup destination directory")
    parser.add_argument("--keep", type=int, default=14, help="Number of rolling backups to keep per DB (0 = keep all)")
    parser.add_argument("--skip-exam-db", action="store_true", help="Skip backing up the dedicated exam DB")
    args = parser.parse_args()
    try:
        targets: List[Path] = [args.db.resolve()]
        if not args.skip_exam_db and args.exam_db.exists():
            targets.append(args.exam_db.resolve())
        for t in targets:
            backup_database(t, args.out.resolve())
        pruned = prune_old_backups(args.out.resolve(), int(args.keep))
        if pruned:
            print(f"Pruned {pruned} old backup file(s) (retention keep={args.keep}).")
        return 0
    except Exception as exc:
        print(f"Backup failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
