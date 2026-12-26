"""
Server-Side Web Session Lifecycle Manager (`app/core/sessions.py`)

Eliminates reliance on browser-close events or client-side timers:
  - Every authenticated browser login creates a row in `web_sessions`.
  - Idle timeout (`expires_at_ts`) is enforced strictly on the server clock.
  - Sliding expiration throttles DB writes (once per 20s) to stay lightweight on SQLite.
  - Logout, account disable, and password changes revoke server-side sessions immediately.
  - Expired rows are opportunistically purged on new session creation.
"""

from __future__ import annotations

import hashlib
import secrets
import time
from typing import Any, Dict, Optional, Tuple

from app.config.settings import get_institute_config
from app.database.schema import get_db_connection

_ROLE_TABLE = {
    "admin": "admins",
    "teacher": "teachers",
    "student": "students",
    "developer": "developers",
}

_TOUCH_THROTTLE_SEC = 20.0
_CLEANUP_INTERVAL_SEC = 300.0
_LAST_CLEANUP_TS = 0.0


def _ua_hash(user_agent: str) -> str:
    if not user_agent:
        return ""
    return hashlib.sha256(user_agent.encode("utf-8", errors="ignore")).hexdigest()[:24]


def _default_idle_timeout_sec() -> int:
    try:
        cfg = get_institute_config()
        val = int(cfg.get("INACTIVITY_TIMEOUT_SEC", 600))
        return max(60, min(86400, val))
    except Exception:
        return 600


def purge_expired_web_sessions(conn: Any = None, *, force: bool = False) -> int:
    """Remove expired or revoked session rows older than 1 hour."""
    global _LAST_CLEANUP_TS
    now = time.time()
    if not force and (now - _LAST_CLEANUP_TS) < _CLEANUP_INTERVAL_SEC:
        return 0
    _LAST_CLEANUP_TS = now
    owns = conn is None
    c = conn or get_db_connection()
    try:
        cur = c.execute(
            "DELETE FROM web_sessions WHERE expires_at_ts < ? OR (revoked = 1 AND last_activity_ts < ?)",
            (now - 300.0, now - 3600.0),
        )
        if owns:
            c.commit()
        return int(cur.rowcount or 0)
    except Exception:
        return 0
    finally:
        if owns:
            c.close()


def create_server_session(
    user_role: str,
    user_id: int,
    *,
    tenant_id: int = 1,
    idle_timeout_sec: Optional[int] = None,
    ip_addr: str = "",
    user_agent: str = "",
    revoke_others: bool = False,
    conn: Any = None,
) -> str:
    """Create a cryptographically random server-side session and return its `session_id`."""
    sid = f"ws_{secrets.token_urlsafe(32)}"
    now = time.time()
    ttl = int(idle_timeout_sec if idle_timeout_sec is not None else _default_idle_timeout_sec())
    exp = now + max(60, ttl)
    owns = conn is None
    c = conn or get_db_connection()
    try:
        if revoke_others:
            c.execute(
                "UPDATE web_sessions SET revoked = 1 WHERE user_role = ? AND user_id = ? AND revoked = 0",
                (user_role, int(user_id)),
            )
        c.execute(
            """
            INSERT INTO web_sessions
                (session_id, user_role, user_id, tenant_id, created_at_ts, last_activity_ts, expires_at_ts, revoked, ip_addr, user_agent_hash)
            VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
            """,
            (sid, user_role, int(user_id), int(tenant_id or 1), now, now, exp, (ip_addr or "")[:64], _ua_hash(user_agent)),
        )
        purge_expired_web_sessions(conn=c)
        if owns:
            c.commit()
        return sid
    finally:
        if owns:
            c.close()


def validate_and_touch_server_session(
    session_id: str,
    user_role: str,
    user_id: int,
    *,
    idle_timeout_sec: Optional[int] = None,
    slide: bool = True,
    now_ts: Optional[float] = None,
) -> Tuple[bool, str, int]:
    """
    Validate a server-side web session against the authoritative server clock.

    Returns `(is_valid, reason, remaining_sec)`.
    """
    if not session_id:
        return False, "missing", 0
    now = float(now_ts if now_ts is not None else time.time())
    ttl = int(idle_timeout_sec if idle_timeout_sec is not None else _default_idle_timeout_sec())
    conn = get_db_connection()
    try:
        row = conn.execute(
            "SELECT user_role, user_id, last_activity_ts, expires_at_ts, revoked FROM web_sessions WHERE session_id = ?",
            (session_id,),
        ).fetchone()
        if not row:
            return False, "not_found", 0
        if int(row["revoked"] or 0) != 0:
            return False, "revoked", 0
        if str(row["user_role"]) != str(user_role) or int(row["user_id"]) != int(user_id):
            return False, "mismatch", 0
        exp = float(row["expires_at_ts"] or 0.0)
        if now >= exp:
            conn.execute("UPDATE web_sessions SET revoked = 1 WHERE session_id = ?", (session_id,))
            conn.commit()
            return False, "expired", 0

        # Ensure account has not been disabled/suspended
        tbl = _ROLE_TABLE.get(user_role)
        if tbl in ("students", "teachers"):
            acc = conn.execute(f"SELECT status FROM {tbl} WHERE id = ?", (int(user_id),)).fetchone()  # nosec B608
            if not acc or str(acc["status"] or "Active") in ("Disabled", "Suspended", "Inactive", "Rejected"):
                conn.execute("UPDATE web_sessions SET revoked = 1 WHERE session_id = ?", (session_id,))
                conn.commit()
                return False, "account_disabled", 0

        remaining = max(0, int(exp - now))
        last_act = float(row["last_activity_ts"] or 0.0)
        if slide and (now - last_act) >= _TOUCH_THROTTLE_SEC:
            new_exp = now + ttl
            conn.execute(
                "UPDATE web_sessions SET last_activity_ts = ?, expires_at_ts = ? WHERE session_id = ?",
                (now, new_exp, session_id),
            )
            conn.commit()
            remaining = ttl
        return True, "ok", remaining
    except Exception:
        # Fail closed on unexpected session errors? Return False so protected data stays safe.
        return False, "error", 0
    finally:
        conn.close()


def revoke_server_session(session_id: str) -> bool:
    """Revoke a single server-side web session."""
    if not session_id:
        return False
    conn = get_db_connection()
    try:
        cur = conn.execute("UPDATE web_sessions SET revoked = 1 WHERE session_id = ?", (session_id,))
        conn.commit()
        return int(cur.rowcount or 0) > 0
    except Exception:
        return False
    finally:
        conn.close()


def revoke_all_user_web_sessions(user_role: str, user_id: int) -> int:
    """Revoke all server-side browser sessions for a user (password change / disable / logout-all)."""
    conn = get_db_connection()
    try:
        cur = conn.execute(
            "UPDATE web_sessions SET revoked = 1 WHERE user_role = ? AND user_id = ? AND revoked = 0",
            (user_role, int(user_id)),
        )
        conn.commit()
        return int(cur.rowcount or 0)
    except Exception:
        return 0
    finally:
        conn.close()


def get_active_session_count(conn: Any = None) -> int:
    """Return count of currently active, unexpired web sessions for Developer telemetry."""
    owns = conn is None
    c = conn or get_db_connection()
    try:
        row = c.execute(
            "SELECT COUNT(*) FROM web_sessions WHERE revoked = 0 AND expires_at_ts > ?",
            (time.time(),),
        ).fetchone()
        return int(row[0] if row else 0)
    except Exception:
        return 0
    finally:
        if owns:
            c.close()
