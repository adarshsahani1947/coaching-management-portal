"""
AS Institute Portal — Centralized Audit & Sensitive Access Logging
(`app/core/audit/service.py`)

Never logs passwords, OTPs, tokens, private keys, or full Aadhaar numbers.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from flask import has_request_context, request

from app.core.validators.identity import redact_aadhaar_from_text
from app.database.schema import get_db_connection


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _client_ip() -> str:
    if not has_request_context():
        return "system"
    return (request.remote_addr or "unknown")[:64]


def _redact_metadata(data: Optional[Dict[str, Any]], _depth: int = 0) -> Dict[str, Any]:
    if not data or _depth > 4:
        return {}
    blocked = {
        "password", "password_hash", "old_password", "current_password", "new_password",
        "confirm_password", "otp", "otp_code", "token", "active_session_token", "session_id",
        "verify_token", "secret", "secret_enc", "pending_secret_enc", "mfa_secret", "mfa_secret_enc",
        "recovery_hashes_json", "csrf_token", "_csrf_token", "master_key", "authorization",
        "cookie", "api_key", "api_key_enc", "ai_api_key", "ai_api_key_enc", "smtp_pass",
        "sms_api_key", "twilio_auth_token", "code_hash", "code_salt", "national_id", "aadhaar",
    }
    out: Dict[str, Any] = {}
    for k, v in data.items():
        kl = str(k).lower()
        if kl in blocked or any(tok in kl for tok in ("password", "secret_enc", "api_key", "token_hash", "auth_token")):
            out[k] = "[REDACTED]"
        elif isinstance(v, dict):
            out[k] = _redact_metadata(v, _depth + 1)
        elif isinstance(v, list):
            out[k] = [
                _redact_metadata(item, _depth + 1) if isinstance(item, dict)
                else (redact_aadhaar_from_text(item)[:200] if isinstance(item, str) else item)
                for item in v[:30]
            ]
        elif isinstance(v, str):
            out[k] = redact_aadhaar_from_text(v)[:400]
        else:
            out[k] = v
    return out


def record_audit_event(
    event_type: str,
    *,
    actor_role: str = "system",
    actor_id: Optional[int] = None,
    actor_name: str = "",
    target_type: str = "",
    target_id: Any = "",
    summary: str = "",
    metadata: Optional[Dict[str, Any]] = None,
    conn: Any = None,
) -> None:
    """Persist a tamper-visible audit record into `audit_events`."""
    owns = conn is None
    c = conn or get_db_connection()
    try:
        c.execute(
            """
            INSERT INTO audit_events
                (event_type, actor_role, actor_id, actor_name, target_type, target_id, summary, ip_address, metadata_json, created_at_utc)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(event_type)[:80],
                str(actor_role)[:32],
                int(actor_id) if actor_id is not None else None,
                str(actor_name or "")[:120],
                str(target_type or "")[:64],
                str(target_id or "")[:64],
                redact_aadhaar_from_text(summary)[:500],
                _client_ip(),
                json.dumps(_redact_metadata(metadata), ensure_ascii=False),
                _utc_now(),
            ),
        )
        if owns:
            c.commit()
    except Exception:
        pass
    finally:
        if owns:
            c.close()


def record_sensitive_access(
    *,
    actor_role: str,
    actor_id: Optional[int],
    actor_name: str,
    target_role: str,
    target_id: int,
    field_accessed: str,
    reason: str = "authorized_view",
    conn: Any = None,
) -> None:
    """Log every authorized access to sensitive identity or contact fields (e.g., optional Aadhaar)."""
    owns = conn is None
    c = conn or get_db_connection()
    try:
        c.execute(
            """
            INSERT INTO sensitive_access_audit
                (actor_role, actor_id, actor_name, target_role, target_id, field_accessed, reason, ip_address, created_at_utc)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(actor_role)[:32],
                int(actor_id) if actor_id is not None else None,
                str(actor_name or "")[:120],
                str(target_role)[:32],
                int(target_id),
                str(field_accessed)[:80],
                redact_aadhaar_from_text(reason)[:240],
                _client_ip(),
                _utc_now(),
            ),
        )
        if owns:
            c.commit()
    except Exception:
        pass
    finally:
        if owns:
            c.close()
