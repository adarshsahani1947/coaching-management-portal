"""
AS Institute Portal — TOTP Multi-Factor Authentication (MFA) Manager
(`app/core/authentication/mfa.py`)
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Tuple

from app.core.encryption_service import (
    build_totp_provisioning_uri,
    decrypt_sensitive,
    encrypt_sensitive,
    generate_recovery_codes,
    generate_totp_secret,
    verify_and_consume_recovery_code,
    verify_totp_code_with_step,
)
from app.database.schema import get_db_connection


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def get_mfa_status(user_role: str, user_id: int, conn: Any = None) -> Dict[str, Any]:
    owns = conn is None
    c = conn or get_db_connection()
    try:
        row = c.execute(
            "SELECT enabled, enrolled_at_utc, last_used_at_utc, recovery_hashes_json FROM user_mfa WHERE user_role = ? AND user_id = ?",
            (user_role, int(user_id)),
        ).fetchone()
        if not row:
            return {"enabled": False, "enrolled_at_utc": "", "last_used_at_utc": "", "recovery_remaining": 0}
        try:
            rem = len(json.loads(row["recovery_hashes_json"] or "[]"))
        except Exception:
            rem = 0
        return {
            "enabled": bool(int(row["enabled"] or 0)),
            "enrolled_at_utc": str(row["enrolled_at_utc"] or ""),
            "last_used_at_utc": str(row["last_used_at_utc"] or ""),
            "recovery_remaining": rem,
        }
    finally:
        if owns:
            c.close()


def is_mfa_enabled(user_role: str, user_id: int, conn: Any = None) -> bool:
    return bool(get_mfa_status(user_role, user_id, conn=conn)["enabled"])


def _ensure_pending_secret_col(conn: Any) -> None:
    try:
        cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(user_mfa)").fetchall()}
        if "pending_secret_enc" not in cols:
            conn.execute("ALTER TABLE user_mfa ADD COLUMN pending_secret_enc TEXT DEFAULT ''")
            conn.commit()
    except Exception:
        pass


def begin_mfa_enrollment(user_role: str, user_id: int, account_name: str, issuer: str = "AS Institute") -> Dict[str, Any]:
    """Generate a new encrypted TOTP secret staged in `pending_secret_enc` (never disables active MFA)."""
    secret_b32 = generate_totp_secret()
    enc = encrypt_sensitive(secret_b32, purpose="mfa")
    now = _utc_now()
    conn = get_db_connection()
    try:
        _ensure_pending_secret_col(conn)
        existing = conn.execute(
            "SELECT enabled FROM user_mfa WHERE user_role = ? AND user_id = ?",
            (user_role, int(user_id)),
        ).fetchone()
        if existing and int(existing["enabled"] or 0) == 1:
            conn.execute(
                "UPDATE user_mfa SET pending_secret_enc = ? WHERE user_role = ? AND user_id = ?",
                (enc, user_role, int(user_id)),
            )
        else:
            conn.execute(
                """
                INSERT INTO user_mfa (user_role, user_id, secret_enc, pending_secret_enc, enabled, recovery_hashes_json, enrolled_at_utc, last_used_at_utc)
                VALUES (?, ?, ?, ?, 0, '[]', ?, '')
                ON CONFLICT(user_role, user_id) DO UPDATE SET
                    secret_enc = excluded.secret_enc,
                    pending_secret_enc = excluded.pending_secret_enc,
                    enabled = 0,
                    enrolled_at_utc = excluded.enrolled_at_utc
                """,
                (user_role, int(user_id), enc, enc, now),
            )
        conn.commit()
    finally:
        conn.close()
    return {
        "secret": secret_b32,
        "provisioning_uri": build_totp_provisioning_uri(secret_b32, account_name, issuer=issuer),
    }


def confirm_mfa_enrollment(user_role: str, user_id: int, code: str) -> Tuple[bool, List[str], str]:
    """Verify the first TOTP token from pending secret, activate MFA, and issue single-use recovery codes."""
    conn = get_db_connection()
    try:
        _ensure_pending_secret_col(conn)
        row = conn.execute(
            "SELECT secret_enc, COALESCE(pending_secret_enc, '') AS pending_secret_enc FROM user_mfa WHERE user_role = ? AND user_id = ?",
            (user_role, int(user_id)),
        ).fetchone()
        if not row:
            return False, [], "MFA enrollment has not been started."
        cand_enc = str(row["pending_secret_enc"] or row["secret_enc"] or "")
        secret_b32 = decrypt_sensitive(cand_enc, purpose="mfa")
        ok_totp, matched_step = verify_totp_code_with_step(secret_b32, code)
        if not ok_totp:
            return False, [], "Invalid 6-digit authenticator code. Please try again."
        plain_codes, hashed_codes = generate_recovery_codes(8)
        conn.execute(
            """
            UPDATE user_mfa
            SET secret_enc = ?, pending_secret_enc = '', enabled = 1,
                recovery_hashes_json = ?, enrolled_at_utc = ?, last_used_at_utc = ?, last_used_step = ?
            WHERE user_role = ? AND user_id = ?
            """,
            (cand_enc, json.dumps(hashed_codes), _utc_now(), _utc_now(), int(matched_step or 0), user_role, int(user_id)),
        )
        conn.commit()
        return True, plain_codes, "MFA enabled successfully. Save these recovery codes safely."
    finally:
        conn.close()


def verify_mfa_challenge(user_role: str, user_id: int, code_or_recovery: str) -> bool:
    """Verify either a 6-digit TOTP token or a single-use recovery code."""
    conn = get_db_connection()
    try:
        row = conn.execute(
            "SELECT secret_enc, enabled, recovery_hashes_json, COALESCE(last_used_step, 0) AS last_used_step FROM user_mfa WHERE user_role = ? AND user_id = ?",
            (user_role, int(user_id)),
        ).fetchone()
        if not row or not int(row["enabled"] or 0):
            return False
        secret_b32 = decrypt_sensitive(str(row["secret_enc"] or ""), purpose="mfa")
        ok_totp, matched_step = verify_totp_code_with_step(secret_b32, code_or_recovery)
        if ok_totp and matched_step is not None:
            last_step = int(row["last_used_step"] or 0)
            if matched_step <= last_step:
                # Reject replayed TOTP code within the same/previous 30s step window
                return False
            conn.execute(
                "UPDATE user_mfa SET last_used_at_utc = ?, last_used_step = ? WHERE user_role = ? AND user_id = ?",
                (_utc_now(), int(matched_step), user_role, int(user_id)),
            )
            conn.commit()
            return True
        try:
            hashes = json.loads(row["recovery_hashes_json"] or "[]")
        except Exception:
            hashes = []
        ok, remaining = verify_and_consume_recovery_code(code_or_recovery, hashes)
        if ok:
            conn.execute(
                "UPDATE user_mfa SET recovery_hashes_json = ?, last_used_at_utc = ? WHERE user_role = ? AND user_id = ?",
                (json.dumps(remaining), _utc_now(), user_role, int(user_id)),
            )
            conn.commit()
            return True
        return False
    finally:
        conn.close()


def disable_mfa(user_role: str, user_id: int) -> None:
    conn = get_db_connection()
    try:
        conn.execute("UPDATE user_mfa SET enabled = 0, recovery_hashes_json = '[]' WHERE user_role = ? AND user_id = ?", (user_role, int(user_id)))
        conn.commit()
    finally:
        conn.close()
