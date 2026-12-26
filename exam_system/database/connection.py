"""Independent database connection layer for the dedicated Examination System (`exam_system`).

Provides:
  - Dedicated SQLite DB path via `EXAM_DB_PATH` (default `storage/as_exams.sqlite3`).
  - `PRAGMA foreign_keys = ON`, `busy_timeout = 15000`, `synchronous = NORMAL` on EVERY connection.
  - Configurable journal mode via `SQLITE_JOURNAL_MODE` (default WAL).
  - Request-scoped connection reuse via `flask.g` (closed cleanly by `close_request_connections`).
  - Atomic `exam_db_transaction(db_path=None, immediate=False)` context manager.
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Generator, Optional

from app.config.settings import STORAGE_DIR
from app.database.connection import open_sqlite_connection

_DEFAULT_EXAM_DB = os.path.join(STORAGE_DIR, "as_exams.sqlite3")


def get_exam_db_path() -> str:
    """Return configured examination DB path (env `EXAM_DB_PATH` or default `storage/as_exams.sqlite3`)."""
    raw = (os.environ.get("EXAM_DB_PATH") or "").strip()
    return raw or _DEFAULT_EXAM_DB


def get_exam_database_url() -> str:
    """Optional external DSN hook."""
    return (os.environ.get("EXAM_DATABASE_URL") or "").strip()


def get_exam_db_connection(db_path: Optional[str] = None, *, reuse_request: bool = True) -> Any:
    """Open an independent SQLite connection for the Examination database."""
    target = db_path or get_exam_db_path()
    should_reuse = bool(reuse_request and db_path is None)
    return open_sqlite_connection(target, reuse_request=should_reuse)


@contextmanager
def exam_db_transaction(db_path: Optional[str] = None, *, immediate: bool = False) -> Generator[Any, None, None]:
    """Context manager guaranteeing atomic commit/rollback on an isolated Exam DB connection."""
    conn = open_sqlite_connection(db_path or get_exam_db_path(), reuse_request=False)
    try:
        if immediate:
            real_conn = getattr(conn, "_conn", conn)
            real_conn.isolation_level = None
            real_conn.execute("BEGIN IMMEDIATE")
        yield conn
        conn.commit()
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        raise
    finally:
        if hasattr(conn, "real_close"):
            conn.real_close()
        else:
            conn.close()


def exam_db_status(db_path: Optional[str] = None) -> dict[str, Any]:
    """Return lightweight status telemetry without initializing an unused DB."""
    target = db_path or get_exam_db_path()
    exists = os.path.isfile(target)
    if not exists:
        return {"path": target, "exists": False, "size_bytes": 0, "tables": {}}
    conn = open_sqlite_connection(target, reuse_request=False)
    try:
        counts: dict[str, int] = {}
        for tbl in (
            "exam_categories",
            "mock_tests",
            "mock_questions",
            "mock_test_attempts",
            "mock_test_results",
            "guest_exam_sessions",
            "exam_import_batches",
        ):
            try:
                counts[tbl] = int(conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0])  # nosec B608
            except Exception:
                counts[tbl] = 0
        migs: list[str] = []
        try:
            migs = [str(r[0]) for r in conn.execute("SELECT version FROM schema_migrations ORDER BY version").fetchall()]
        except Exception:
            pass
        return {
            "path": target,
            "exists": True,
            "size_bytes": Path(target).stat().st_size,
            "tables": counts,
            "migrations": migs,
        }
    finally:
        if hasattr(conn, "real_close"):
            conn.real_close()
        else:
            conn.close()
