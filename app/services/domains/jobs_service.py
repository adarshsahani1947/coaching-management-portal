"""
SQLite-Backed Background / Batch Job Queue (`app/services/domains/jobs_service.py`)

Allows heavy operations (bulk PDF report cards, mass notifications, large CSV imports)
to be enqueued with progress tracking and executed cleanly by a worker or rate-limited
batch runner without blocking web workers.
"""

from __future__ import annotations

import json
import secrets
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional

from app.database.schema import get_db_connection


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def enqueue_job(
    job_type: str,
    payload: Dict[str, Any],
    *,
    actor_role: str = "admin",
    actor_name: str = "Admin",
    conn: Any = None,
) -> str:
    """Persist a queued job and return its unique `job_uid`."""
    job_uid = f"job_{secrets.token_hex(8)}"
    owns = conn is None
    c = conn or get_db_connection()
    try:
        c.execute(
            """
            INSERT INTO background_jobs (
                job_uid, job_type, payload_json, status, progress_pct,
                actor_role, actor_name, created_at_utc, updated_at_utc
            ) VALUES (?, ?, ?, 'queued', 0, ?, ?, ?, ?)
            """,
            (
                job_uid,
                str(job_type).strip()[:64],
                json.dumps(payload, ensure_ascii=False),
                actor_role,
                actor_name,
                _utc_now(),
                _utc_now(),
            ),
        )
        if owns:
            c.commit()
        return job_uid
    finally:
        if owns:
            c.close()


def get_job_status(job_uid: str, conn: Any = None) -> Optional[Dict[str, Any]]:
    owns = conn is None
    c = conn or get_db_connection()
    try:
        row = c.execute("SELECT * FROM background_jobs WHERE job_uid = ?", (job_uid,)).fetchone()
        return dict(row) if row else None
    finally:
        if owns:
            c.close()


def run_pending_jobs(
    handlers: Dict[str, Callable[[Dict[str, Any]], Dict[str, Any]]],
    *,
    max_jobs: int = 10,
) -> List[Dict[str, Any]]:
    """Process up to `max_jobs` queued jobs atomically with per-job error isolation."""
    results: List[Dict[str, Any]] = []
    conn = get_db_connection(reuse_request=False)
    try:
        rows = conn.execute(
            "SELECT * FROM background_jobs WHERE status = 'queued' ORDER BY id ASC LIMIT ?",
            (max(1, int(max_jobs)),),
        ).fetchall()
        for r in rows:
            jid = int(r["id"])
            juid = str(r["job_uid"])
            jtype = str(r["job_type"])
            handler = handlers.get(jtype)
            if not handler:
                continue
            cur = conn.execute(
                "UPDATE background_jobs SET status = 'running', progress_pct = 10, updated_at_utc = ? WHERE id = ? AND status = 'queued'",
                (_utc_now(), jid),
            )
            conn.commit()
            if cur.rowcount != 1:
                continue
            try:
                payload = json.loads(r["payload_json"] or "{}")
                out = handler(payload)
                conn.execute(
                    "UPDATE background_jobs SET status = 'completed', progress_pct = 100, result_json = ?, updated_at_utc = ? WHERE id = ?",
                    (json.dumps(out, ensure_ascii=False), _utc_now(), jid),
                )
                conn.commit()
                results.append({"job_uid": juid, "status": "completed", "result": out})
            except Exception as exc:  # noqa: BLE001 — isolated job failure recorded cleanly
                conn.execute(
                    "UPDATE background_jobs SET status = 'failed', error_message = ?, updated_at_utc = ? WHERE id = ?",
                    (str(exc)[:500], _utc_now(), jid),
                )
                conn.commit()
                results.append({"job_uid": juid, "status": "failed", "error": str(exc)[:200]})
    finally:
        conn.close()
    return results
