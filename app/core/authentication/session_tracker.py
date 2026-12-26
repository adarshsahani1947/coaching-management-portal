"""
Coaching Management Portal — Strict Server-Side Single-Device Session Tracker
(`core/session_tracker.py`)

Security properties:
  - Generates cryptographically secure random tokens (`secrets.token_urlsafe(32)`).
  - Stores ONLY SHA-256 hashes of session tokens in SQLite (`active_sessions.token_hash`).
  - Constant-time token hash comparison (`hmac.compare_digest`).
  - All timestamps stored in UTC ISO-8601 and formatted to `Asia/Kolkata` for display.
  - Atomic SQLite transactions enforce single active session per `(user_role, user_id)`.
  - Explicit proxy-header trust configuration (`trust_proxy_headers`) before honoring `X-Forwarded-For`.
  - Clean revocation trail (`logout_time_utc`, `revocation_reason`).
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional, Tuple
from zoneinfo import ZoneInfo

from flask import request

from app.database.schema import get_db_connection

IST_TZ = ZoneInfo("Asia/Kolkata")
VALID_ROLES = ("student", "teacher", "admin", "developer")


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _fmt_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_utc(raw: str) -> Optional[datetime]:
    s = (raw or "").strip()
    if not s:
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def format_ist(raw_utc: str) -> str:
    dt = _parse_utc(raw_utc)
    if not dt:
        return raw_utc or ""
    return dt.astimezone(IST_TZ).strftime("%d %b %Y, %I:%M %p IST")


def hash_session_token(raw_token: str) -> str:
    return hashlib.sha256((raw_token or "").encode("utf-8")).hexdigest()


def ensure_session_tables() -> None:
    """Safely ensure `active_sessions` exists without destructive changes."""
    conn = get_db_connection()
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS active_sessions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                user_role TEXT NOT NULL CHECK (user_role IN ('student', 'teacher', 'admin', 'developer')),
                token_hash TEXT NOT NULL UNIQUE,
                ip_address TEXT NOT NULL DEFAULT '',
                user_agent TEXT NOT NULL DEFAULT '',
                login_time_utc TEXT NOT NULL,
                last_activity_utc TEXT NOT NULL,
                expiry_time_utc TEXT NOT NULL,
                logout_time_utc TEXT,
                is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
                revocation_reason TEXT DEFAULT ''
            );
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_active_sessions_user ON active_sessions (user_role, user_id, is_active);"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_active_sessions_expiry ON active_sessions (is_active, expiry_time_utc);"
        )
        conn.commit()
    finally:
        conn.close()


def get_session_config() -> Dict[str, Any]:
    defaults = {
        "timeout_seconds": 600,
        "warning_seconds": 120,
        "force_login_enabled": True,
        "trust_proxy_headers": True,
    }
    conn = get_db_connection()
    try:
        rows = conn.execute(
            """
            SELECT setting_key, setting_value FROM institute_settings
            WHERE setting_key IN (
                'session_timeout_seconds', 'session_warning_seconds',
                'session_force_login_enabled', 'trust_proxy_headers'
            )
            """
        ).fetchall()
        kv = {r["setting_key"]: r["setting_value"] for r in rows}
        try:
            defaults["timeout_seconds"] = max(120, min(86400, int(kv.get("session_timeout_seconds", 600))))
        except (TypeError, ValueError):
            pass
        try:
            defaults["warning_seconds"] = max(30, min(600, int(kv.get("session_warning_seconds", 120))))
        except (TypeError, ValueError):
            pass
        defaults["force_login_enabled"] = str(kv.get("session_force_login_enabled", "1")).strip() == "1"
        defaults["trust_proxy_headers"] = str(kv.get("trust_proxy_headers", "1")).strip() == "1"
        return defaults
    except Exception:
        return defaults
    finally:
        conn.close()


def resolve_client_ip(trust_proxy: Optional[bool] = None) -> str:
    """Resolve client IP without blindly trusting arbitrary X-Forwarded-For values."""
    if trust_proxy is None:
        trust_proxy = bool(get_session_config().get("trust_proxy_headers", True))
    if trust_proxy:
        xff = (request.headers.get("X-Forwarded-For") or "").strip()
        if xff:
            # First IP in trusted proxy chain
            return xff.split(",")[0].strip()[:64]
    return (request.remote_addr or "unknown")[:64]


def get_active_session(user_role: str, user_id: int) -> Optional[Dict[str, Any]]:
    if user_role not in VALID_ROLES:
        return None
    ensure_session_tables()
    now_str = _fmt_utc(_now_utc())
    conn = get_db_connection()
    try:
        # Expire stale active rows lazily
        conn.execute(
            """
            UPDATE active_sessions
            SET is_active = 0, logout_time_utc = ?, revocation_reason = 'expired'
            WHERE is_active = 1 AND expiry_time_utc <= ?
            """,
            (now_str, now_str),
        )
        conn.commit()
        row = conn.execute(
            """
            SELECT * FROM active_sessions
            WHERE user_role = ? AND user_id = ? AND is_active = 1
            ORDER BY id DESC LIMIT 1
            """,
            (user_role, int(user_id)),
        ).fetchone()
        if not row:
            return None
        d = dict(row)
        d["expiry_ist"] = format_ist(d["expiry_time_utc"])
        d["login_ist"] = format_ist(d["login_time_utc"])
        return d
    finally:
        conn.close()


def create_server_session(
    user_role: str,
    user_id: int,
    *,
    force_login: bool = False,
    ip_address: Optional[str] = None,
    user_agent: Optional[str] = None,
) -> Tuple[Optional[str], Optional[Dict[str, Any]]]:
    """
    Atomically create a strict single-device server session.
    Returns `(raw_token, None)` on success, or `(None, existing_session_info)` when
    an active session already exists and `force_login=False`.
    """
    if user_role not in VALID_ROLES:
        raise ValueError(f"Invalid user role: {user_role}")

    ensure_session_tables()
    cfg = get_session_config()
    now_dt = _now_utc()
    now_str = _fmt_utc(now_dt)
    expiry_str = _fmt_utc(now_dt + timedelta(seconds=cfg["timeout_seconds"]))
    ip = (ip_address or resolve_client_ip(cfg["trust_proxy_headers"]))[:64]
    ua = (user_agent or request.headers.get("User-Agent") or "")[:300]

    raw_token = secrets.token_urlsafe(32)
    tok_hash = hash_session_token(raw_token)

    conn = get_db_connection()
    try:
        conn.execute("BEGIN IMMEDIATE;")
        # Clear any expired rows for this user
        conn.execute(
            """
            UPDATE active_sessions
            SET is_active = 0, logout_time_utc = ?, revocation_reason = 'expired'
            WHERE user_role = ? AND user_id = ? AND is_active = 1 AND expiry_time_utc <= ?
            """,
            (now_str, user_role, int(user_id), now_str),
        )
        existing = conn.execute(
            """
            SELECT * FROM active_sessions
            WHERE user_role = ? AND user_id = ? AND is_active = 1
            ORDER BY id DESC LIMIT 1
            """,
            (user_role, int(user_id)),
        ).fetchone()

        if existing and not force_login:
            conn.rollback()
            info = dict(existing)
            info["expiry_ist"] = format_ist(info["expiry_time_utc"])
            info["login_ist"] = format_ist(info["login_time_utc"])
            return None, info

        if existing and force_login:
            conn.execute(
                """
                UPDATE active_sessions
                SET is_active = 0, logout_time_utc = ?, revocation_reason = 'force_login_takeover'
                WHERE user_role = ? AND user_id = ? AND is_active = 1
                """,
                (now_str, user_role, int(user_id)),
            )

        conn.execute(
            """
            INSERT INTO active_sessions (
                user_id, user_role, token_hash, ip_address, user_agent,
                login_time_utc, last_activity_utc, expiry_time_utc, is_active, revocation_reason
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, '')
            """,
            (int(user_id), user_role, tok_hash, ip, ua, now_str, now_str, expiry_str),
        )
        conn.commit()
        return raw_token, None
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def validate_and_touch_session(
    raw_token: str,
    user_role: str,
    user_id: int,
    *,
    touch: bool = True,
) -> Dict[str, Any]:
    """Validate raw session token against hashed DB record and optionally slide expiry."""
    if not raw_token or user_role not in VALID_ROLES:
        return {"valid": False, "reason": "missing_session"}

    ensure_session_tables()
    tok_hash = hash_session_token(raw_token)
    cfg = get_session_config()
    now_dt = _now_utc()
    now_str = _fmt_utc(now_dt)

    conn = get_db_connection()
    try:
        row = conn.execute(
            """
            SELECT * FROM active_sessions
            WHERE user_role = ? AND user_id = ? AND token_hash = ?
            LIMIT 1
            """,
            (user_role, int(user_id), tok_hash),
        ).fetchone()
        if not row or not hmac.compare_digest(row["token_hash"], tok_hash):
            return {"valid": False, "reason": "not_found"}
        if int(row["is_active"]) != 1:
            return {"valid": False, "reason": row["revocation_reason"] or "revoked"}

        exp_dt = _parse_utc(row["expiry_time_utc"])
        if not exp_dt or exp_dt <= now_dt:
            conn.execute(
                """
                UPDATE active_sessions
                SET is_active = 0, logout_time_utc = ?, revocation_reason = 'expired'
                WHERE id = ?
                """,
                (now_str, row["id"]),
            )
            conn.commit()
            return {"valid": False, "reason": "expired"}

        new_exp_dt = now_dt + timedelta(seconds=cfg["timeout_seconds"]) if touch else exp_dt
        new_exp_str = _fmt_utc(new_exp_dt)
        if touch:
            conn.execute(
                "UPDATE active_sessions SET last_activity_utc = ?, expiry_time_utc = ? WHERE id = ?",
                (now_str, new_exp_str, row["id"]),
            )
            conn.commit()

        remaining = max(0, int((new_exp_dt - now_dt).total_seconds()))
        return {
            "valid": True,
            "session_id": row["id"],
            "ip_address": row["ip_address"],
            "login_time_utc": row["login_time_utc"],
            "expiry_time_utc": new_exp_str,
            "expiry_ist": format_ist(new_exp_str),
            "remaining_seconds": remaining,
            "warning_seconds": cfg["warning_seconds"],
            "warn": remaining <= cfg["warning_seconds"],
            "server_time_utc": now_str,
        }
    finally:
        conn.close()


def revoke_session(raw_token: str, reason: str = "logout") -> bool:
    if not raw_token:
        return False
    ensure_session_tables()
    tok_hash = hash_session_token(raw_token)
    now_str = _fmt_utc(_now_utc())
    conn = get_db_connection()
    try:
        cur = conn.execute(
            """
            UPDATE active_sessions
            SET is_active = 0, logout_time_utc = ?, revocation_reason = ?
            WHERE token_hash = ? AND is_active = 1
            """,
            (now_str, (reason or "logout")[:64], tok_hash),
        )
        conn.commit()
        return (cur.rowcount or 0) > 0
    finally:
        conn.close()
