"""
Immutable Fee Ledger, Cash Register Lock & Idempotent Payment Webhook Service
(`app/services/domains/fees_service.py`)

Implements Phase 3 Admin Finance upgrades:
  - Immutable fee ledger adjustments/refunds as reversing entries (never silently mutating historical rows).
  - Daily cash-register shift lock & reconciliation.
  - Idempotent UPI/payment-gateway webhook verification with HMAC-SHA256 signature check.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
from typing import Any, Dict, Optional, Tuple

from app.config.settings import load_secrets, now_in_timezone
from app.core.audit.service import record_audit_event
from app.database.schema import get_db_connection


def record_fee_reversal(
    fee_id: int,
    *,
    reason: str,
    actor_name: str,
    actor_id: int,
    conn: Any = None,
) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
    """
    Create an immutable reversing/refund ledger entry linked to an existing Paid fee row
    instead of silently deleting or mutating historical receipts.
    """
    clean_reason = (reason or "").strip()
    if len(clean_reason) < 4:
        return False, "Provide a reversal/refund reason (min 4 characters).", None

    owns = conn is None
    c = conn or get_db_connection()
    try:
        orig = c.execute("SELECT * FROM fees WHERE id = ?", (int(fee_id),)).fetchone()
        if not orig:
            return False, "Original fee entry not found.", None
        if str(orig["status"] or "") != "Paid":
            return False, "Only Paid fee entries can be reversed.", None

        # Prevent duplicate reversal of the same entry
        dup = c.execute(
            "SELECT id FROM fee_ledger_adjustments WHERE original_fee_id = ? AND adjustment_type = 'reversal'",
            (int(fee_id),),
        ).fetchone()
        if dup:
            return False, "This fee entry has already been reversed.", None

        now_str = now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")
        rev_ref = f"REV-{int(fee_id)}-{secrets.token_hex(3).upper()}"
        amount = -abs(float(orig["amount"] or 0.0))
        c.execute(
            """
            INSERT INTO fee_ledger_adjustments (
                original_fee_id, student_id, adjustment_ref, adjustment_type,
                amount_delta, reason, actor_id, actor_name, created_at
            ) VALUES (?, ?, ?, 'reversal', ?, ?, ?, ?, ?)
            """,
            (
                int(fee_id),
                int(orig["student_id"]),
                rev_ref,
                round(amount, 2),
                clean_reason[:240],
                int(actor_id),
                actor_name[:120],
                now_str,
            ),
        )
        record_audit_event(
            "fee_ledger_reversal",
            actor_role="admin",
            actor_id=actor_id,
            actor_name=actor_name,
            target_type="fee",
            target_id=int(fee_id),
            summary=f"Recorded immutable reversal {rev_ref} ({amount:.2f}) for fee #{fee_id}: {clean_reason[:140]}",
        )
        if owns:
            c.commit()
        return True, f"Immutable reversal entry {rev_ref} recorded.", {
            "adjustment_ref": rev_ref,
            "original_fee_id": int(fee_id),
            "amount_delta": round(amount, 2),
        }
    finally:
        if owns:
            c.close()


def lock_cash_register_shift(
    register_date: str,
    *,
    declared_cash: float,
    notes: str,
    actor_id: int,
    actor_name: str,
    conn: Any = None,
) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
    """Lock daily cash register shift with expected vs declared cash variance tracking."""
    dt = (register_date or "").strip()[:10]
    if len(dt) != 10:
        return False, "Invalid register date (YYYY-MM-DD required).", None

    owns = conn is None
    c = conn or get_db_connection()
    try:
        existing = c.execute("SELECT id FROM cash_register_locks WHERE register_date = ?", (dt,)).fetchone()
        if existing:
            return False, f"Cash register for {dt} is already locked.", None

        row = c.execute(
            "SELECT COALESCE(SUM(amount), 0) AS cash_total FROM fees WHERE status = 'Paid' AND payment_date = ? AND LOWER(COALESCE(payment_mode,'')) = 'cash'",
            (dt,),
        ).fetchone()
        expected_cash = round(float(row["cash_total"] or 0.0), 2)
        adj_row = c.execute(
            "SELECT COALESCE(SUM(amount_delta), 0) AS rev_total FROM fee_ledger_adjustments WHERE substr(created_at, 1, 10) = ?",
            (dt,),
        ).fetchone()
        expected_net = round(expected_cash + float(adj_row["rev_total"] or 0.0), 2)
        decl = round(float(declared_cash or 0.0), 2)
        variance = round(decl - expected_net, 2)
        now_str = now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")
        c.execute(
            """
            INSERT INTO cash_register_locks (
                register_date, expected_cash, declared_cash, variance,
                notes, locked_by_id, locked_by_name, locked_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (dt, expected_net, decl, variance, (notes or "").strip()[:300], int(actor_id), actor_name[:120], now_str),
        )
        record_audit_event(
            "cash_register_locked",
            actor_role="admin",
            actor_id=actor_id,
            actor_name=actor_name,
            target_type="cash_register",
            target_id=dt,
            summary=f"Locked cash register {dt}: expected={expected_net:.2f}, declared={decl:.2f}, variance={variance:.2f}",
        )
        if owns:
            c.commit()
        return True, f"Cash register locked for {dt}.", {
            "register_date": dt,
            "expected_cash": expected_net,
            "declared_cash": decl,
            "variance": variance,
        }
    finally:
        if owns:
            c.close()


def verify_and_record_payment_webhook(
    raw_body: bytes,
    signature_header: str,
    event_id: str,
    payload: Dict[str, Any],
    *,
    conn: Any = None,
) -> Tuple[bool, str, int]:
    """
    Verify HMAC-SHA256 webhook signature (`PAYMENT_WEBHOOK_SECRET`) and guarantee
    idempotent processing via `payment_webhook_events(event_id UNIQUE)`.
    """
    sec = load_secrets()
    secret = (os.environ.get("PAYMENT_WEBHOOK_SECRET") or sec.get("PAYMENT_WEBHOOK_SECRET") or "").strip()
    if not secret:
        return False, "Payment webhook secret is not configured.", 503
    expected_sig = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    if not signature_header or not hmac.compare_digest(expected_sig, signature_header.strip().lower()):
        return False, "Invalid webhook signature.", 403
    clean_ev = (event_id or "").strip()[:120]
    if not clean_ev:
        return False, "Missing event_id.", 400

    owns = conn is None
    c = conn or get_db_connection()
    try:
        already = c.execute("SELECT id FROM payment_webhook_events WHERE event_id = ?", (clean_ev,)).fetchone()
        if already:
            return True, "Duplicate event already processed (idempotent no-op).", 200
        now_str = now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")
        c.execute(
            """
            INSERT INTO payment_webhook_events (event_id, provider, status, amount, reference_no, received_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                clean_ev,
                str(payload.get("provider") or "upi")[:40],
                str(payload.get("status") or "captured")[:32],
                float(payload.get("amount") or 0.0),
                str(payload.get("reference_no") or "")[:80],
                now_str,
            ),
        )
        if owns:
            c.commit()
        return True, "Webhook verified and recorded.", 200
    finally:
        if owns:
            c.close()
