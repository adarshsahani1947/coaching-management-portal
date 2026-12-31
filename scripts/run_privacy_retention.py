#!/usr/bin/env python3
"""
Privacy & Retention Purge Job (`scripts/run_privacy_retention.py`)

Enforces DPDP-aligned data minimization & automated cleanup:
  1. Purges expired/consumed OTP codes and expired brute-force/rate-limit entries.
  2. Purges expired/revoked server-side `web_sessions`.
  3. Purges expired guest CBT exam sessions and paused unfinished guest attempts older than 7 days.
  4. Reports pending data-erasure / account-deletion requests awaiting review.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.core.security import clear_expired_security_records
from app.core.sessions import purge_expired_web_sessions
from app.database.schema import get_db_connection
from exam_system.database.connection import get_exam_db_connection


def run_retention_sweep() -> dict:
    sec_stats = clear_expired_security_records()
    web_purged = purge_expired_web_sessions(force=True)
    now_ts = time.time()

    guest_sessions_purged = 0
    guest_attempts_purged = 0
    econn = get_exam_db_connection(reuse_request=False)
    try:
        cur_gs = econn.execute(
            "DELETE FROM guest_exam_sessions WHERE expires_at_ts < ? OR revoked = 1",
            (now_ts - 86400.0,),
        )
        guest_sessions_purged = int(cur_gs.rowcount or 0)
        from exam_system.database.migrations import purge_expired_guest_paused_attempts_conn

        purge_res = purge_expired_guest_paused_attempts_conn(econn, max_age_days=7)
        guest_attempts_purged = int((purge_res or {}).get("attempts_deleted", 0)) if isinstance(purge_res, dict) else int(purge_res or 0)
        econn.commit()
    finally:
        econn.close()

    pending_erasure = 0
    conn = get_db_connection(reuse_request=False)
    try:
        row = conn.execute("SELECT COUNT(*) FROM account_deletion_requests WHERE status = 'Pending'").fetchone()
        pending_erasure = int(row[0] if row else 0)
    finally:
        conn.close()

    return {
        "otps_purged": sec_stats.get("otps_purged", 0),
        "rate_limits_cleared": sec_stats.get("locks_cleared", 0),
        "web_sessions_purged": web_purged,
        "guest_sessions_purged": guest_sessions_purged,
        "paused_guest_attempts_purged": guest_attempts_purged,
        "pending_erasure_requests": pending_erasure,
    }


if __name__ == "__main__":
    print(json.dumps(run_retention_sweep(), indent=2))
