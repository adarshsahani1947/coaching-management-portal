"""
Coaching Management Portal — SQLite Database Connection Layer
(`app/database/connection.py`)

Features:
  - Enforces SQLite foreign_keys=ON, busy_timeout (15s), synchronous=NORMAL on EVERY connection.
  - Configurable journal mode (SQLITE_JOURNAL_MODE=WAL|DELETE; defaults to WAL with safe fallback).
  - Lightweight per-request SQL query counting & latency tracking for N+1 detection.
  - Optional request-scoped connection reuse via `flask.g` to eliminate 10-15x opens per page.
"""

from __future__ import annotations

import os
import sqlite3
import time
from contextlib import contextmanager
from typing import Any, Generator

from flask import g, has_app_context, has_request_context

_JOURNAL_INITIALIZED_PATHS: set[str] = set()


class InstrumentedCursor:
    """Thin proxy counting SQL statements when inside a Flask app context."""

    def __init__(self, real_cursor: sqlite3.Cursor) -> None:
        self._cur = real_cursor

    def execute(self, sql: str, parameters: Any = ()) -> sqlite3.Cursor:
        t0 = time.perf_counter()
        try:
            return self._cur.execute(sql, parameters) if parameters else self._cur.execute(sql)
        finally:
            if has_app_context():
                g._db_query_count = getattr(g, "_db_query_count", 0) + 1
                g._db_query_ms = getattr(g, "_db_query_ms", 0.0) + (time.perf_counter() - t0) * 1000.0

    def executemany(self, sql: str, seq_of_parameters: Any) -> sqlite3.Cursor:
        if has_app_context():
            g._db_query_count = getattr(g, "_db_query_count", 0) + 1
        return self._cur.executemany(sql, seq_of_parameters)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._cur, name)


class InstrumentedConnection:
    """Proxy wrapping sqlite3.Connection with per-request query telemetry."""

    def __init__(self, conn: sqlite3.Connection, *, shared_request_conn: bool = False) -> None:
        self._conn = conn
        self._shared = shared_request_conn

    def execute(self, sql: str, parameters: Any = ()) -> sqlite3.Cursor:
        t0 = time.perf_counter()
        try:
            return self._conn.execute(sql, parameters) if parameters else self._conn.execute(sql)
        finally:
            if has_app_context():
                g._db_query_count = getattr(g, "_db_query_count", 0) + 1
                g._db_query_ms = getattr(g, "_db_query_ms", 0.0) + (time.perf_counter() - t0) * 1000.0

    def executemany(self, sql: str, seq_of_parameters: Any) -> sqlite3.Cursor:
        if has_app_context():
            g._db_query_count = getattr(g, "_db_query_count", 0) + 1
        return self._conn.executemany(sql, seq_of_parameters)

    def cursor(self) -> Any:
        return InstrumentedCursor(self._conn.cursor())

    def close(self) -> None:
        if self._shared:
            # Closed cleanly by Flask teardown_appcontext
            return
        self._conn.close()

    def real_close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "InstrumentedConnection":
        self._conn.__enter__()
        return self

    def __exit__(self, *args: Any) -> Any:
        return self._conn.__exit__(*args)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._conn, name)


def get_database_url() -> str:
    """Return configured DSN hook or empty string for SQLite."""
    return (os.environ.get("DATABASE_URL") or "").strip()


def open_sqlite_connection(target: str, timeout: float = 30.0, *, reuse_request: bool = False) -> Any:
    """Open SQLite connection with foreign_keys=ON, busy_timeout=15s, synchronous=NORMAL."""
    abs_target = os.path.abspath(target)
    if reuse_request and has_request_context():
        pool: dict[str, Any] = getattr(g, "_sqlite_req_conns", {})
        existing = pool.get(abs_target)
        if existing is not None:
            return existing

    parent = os.path.dirname(abs_target)
    if parent:
        os.makedirs(parent, exist_ok=True)
    conn = sqlite3.connect(abs_target, timeout=timeout)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA busy_timeout = 15000;")
    conn.execute("PRAGMA synchronous = NORMAL;")

    if abs_target not in _JOURNAL_INITIALIZED_PATHS:
        default_mode = "DELETE" if os.environ.get("PYTHONANYWHERE_DOMAIN") else "WAL"
        desired_mode = (os.environ.get("SQLITE_JOURNAL_MODE") or default_mode).strip().upper()
        if desired_mode not in ("WAL", "DELETE", "TRUNCATE", "MEMORY"):
            desired_mode = default_mode
        try:
            conn.execute(f"PRAGMA journal_mode = {desired_mode};")
            _JOURNAL_INITIALIZED_PATHS.add(abs_target)
        except sqlite3.OperationalError:
            pass

    wrapped: Any = InstrumentedConnection(conn, shared_request_conn=reuse_request) if has_app_context() else conn
    if reuse_request and has_request_context():
        pool = getattr(g, "_sqlite_req_conns", None)
        if pool is None:
            pool = {}
            g._sqlite_req_conns = pool
        pool[abs_target] = wrapped
    return wrapped


def close_request_connections(_exc: Any = None) -> None:
    """Flask teardown_appcontext hook closing all request-scoped SQLite connections."""
    pool = getattr(g, "_sqlite_req_conns", None)
    if not pool:
        return
    for conn in list(pool.values()):
        try:
            if isinstance(conn, InstrumentedConnection):
                conn.real_close()
            else:
                conn.close()
        except Exception:
            pass
    pool.clear()


@contextmanager
def managed_connection(target: str, *, immediate: bool = False) -> Generator[Any, None, None]:
    conn = open_sqlite_connection(target, reuse_request=False)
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
        if isinstance(conn, InstrumentedConnection):
            conn.real_close()
        else:
            conn.close()
