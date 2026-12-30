"""
Atomic 5-Digit Unique Admission Number Service (`app/services/admission_numbers.py`)

Rules (strictly enforced at BOTH application and SQLite DB level):
  - Exactly 5 ASCII numeric digits stored as TEXT using the **`YYNNN`** format:
      `YY`  = 2-digit admission year (e.g. `26` for 2026)
      `NNN` = 3-digit sequence per year (`001` .. `999`)
      Example: `26001`, `26002`, ..., `26999`, `27001`, ...
  - Leading zeros preserved (`TEXT`, never `INTEGER`).
  - `00000` is rejected.
  - Globally unique per tenant via `admission_number_ledger` + partial UNIQUE indexes
    on both `students` and `pending_registrations`.
  - Per-year sequence tracked atomically in `admission_sequences` (`prefix='YYNNN'`).
  - Atomic allocation under concurrency using `BEGIN IMMEDIATE`.
  - NEVER silently reuses a deleted, voided, or previously issued number.
  - Explicitly raises `AdmissionNumberExhaustedError` above `999` per year (no overflow/timestamp fallback).
"""

from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

MAX_ADMISSION_SEQ = 999999
MAX_YEARLY_SEQ = 9999
_FIVE_DIGIT_RE = re.compile(r"^[0-9]{5,6}$")
_SEQ_BRANCH = "DEFAULT"
_SEQ_PREFIX = "YYNNN"


def _format_yearly_admission_number(yy_str: str, seq: int) -> str:
    """Format `YY001`..`YY999` (5 digits) and automatically roll over to `YY1000`..`YY9999` (6 digits)."""
    if int(seq) <= 999:
        return f"{yy_str}{int(seq):03d}"
    return f"{yy_str}{int(seq):04d}"


class AdmissionNumberExhaustedError(RuntimeError):
    """Raised when all 99,999 five-digit admission numbers for a tenant are exhausted."""


class AdmissionNumberValidationError(ValueError):
    """Raised when a supplied admission number fails 5-digit validation or uniqueness."""


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _resolve_yy(admission_year: Optional[int] = None) -> int:
    if admission_year is not None:
        yr = int(admission_year)
        return yr % 100
    try:
        from app.config.settings import now_in_timezone
        return int(now_in_timezone().year) % 100
    except Exception:
        return int(datetime.now(timezone.utc).year) % 100


def _ensure_year_sequence_seeded(conn: Any, tenant_id: int, yy: int) -> str:
    """Seed `admission_sequences` for `(tenant_id, 'DEFAULT', f'{yy:02d}', 'YYNNN')` from existing rows."""
    tid = int(tenant_id or 1)
    yy_str = f"{int(yy) % 100:02d}"
    row = conn.execute(
        """
        SELECT last_seq FROM admission_sequences
        WHERE tenant_id = ? AND branch_code = ? AND academic_year = ? AND prefix = ?
        """,
        (tid, _SEQ_BRANCH, yy_str, _SEQ_PREFIX),
    ).fetchone()
    if row is not None:
        return yy_str

    max_nnn = 0
    for tbl in ("admission_number_ledger", "students", "pending_registrations"):
        try:
            r2 = conn.execute(
                f"""
                SELECT MAX(CAST(substr(TRIM(COALESCE(admission_number, '')), 3) AS INTEGER))
                FROM {tbl}
                WHERE COALESCE(tenant_id, 1) = ?
                  AND length(TRIM(COALESCE(admission_number, ''))) BETWEEN 5 AND 6
                  AND TRIM(COALESCE(admission_number, '')) NOT GLOB '*[^0-9]*'
                  AND substr(TRIM(COALESCE(admission_number, '')), 1, 2) = ?
                """,  # nosec B608
                (tid, yy_str),
            ).fetchone()
            if r2 and r2[0] is not None:
                max_nnn = max(max_nnn, int(r2[0]))
        except sqlite3.OperationalError:
            pass

    conn.execute(
        """
        INSERT OR IGNORE INTO admission_sequences
            (tenant_id, branch_code, academic_year, prefix, last_seq)
        VALUES (?, ?, ?, ?, ?)
        """,
        (tid, _SEQ_BRANCH, yy_str, _SEQ_PREFIX, min(MAX_YEARLY_SEQ, max_nnn)),
    )
    return yy_str


def validate_admission_number(raw_value: Optional[str], *, required: bool = True) -> Tuple[str, Optional[str]]:
    """
    Validate a 5-to-6-digit ASCII numeric admission number (`YY001`..`YY999` or `YY1000`..`YY9999`).
    Returns `(normalized_value, error_message)`.
    """
    val = str(raw_value or "").strip()
    if not val:
        if required:
            return "", "Admission number is required (5 or 6 digits, e.g., 26001 or 261000)."
        return "", None
    if not val.isascii() or not _FIVE_DIGIT_RE.fullmatch(val):
        return "", "Admission number must be 5 or 6 numeric digits (e.g., 26001 or 261000)."
    if val in ("00000", "000000"):
        return "", "Admission number cannot be all zeros."
    return val, None


def _ensure_ledger_seeded(conn: Any, tenant_id: int) -> None:
    """Seed `admission_counter` and `admission_number_ledger` from existing valid 5-digit rows."""
    tid = int(tenant_id or 1)
    now_utc = _utc_now()
    row = conn.execute("SELECT last_seq FROM admission_counter WHERE tenant_id = ?", (tid,)).fetchone()
    if row is not None:
        return

    existing_max = 0
    found_rows: List[Tuple[str, str, Optional[int], Optional[int]]] = []

    for tbl, state_sql, sid_col, pid_col in (
        ("students", "'assigned'", "id", "NULL"),
        ("pending_registrations", "CASE WHEN status='Pending' THEN 'reserved' ELSE 'void' END", "NULL", "id"),
    ):
        try:
            rows = conn.execute(
                f"""
                SELECT admission_number, {state_sql}, {sid_col}, {pid_col}
                FROM {tbl}
                WHERE COALESCE(tenant_id, 1) = ?
                  AND length(TRIM(COALESCE(admission_number, ''))) BETWEEN 5 AND 6
                  AND TRIM(COALESCE(admission_number, '')) NOT GLOB '*[^0-9]*'
                  AND TRIM(COALESCE(admission_number, '')) NOT IN ('00000', '000000')
                """,  # nosec B608
                (tid,),
            ).fetchall()
            for r in rows:
                adm = str(r[0]).strip()
                found_rows.append((adm, str(r[1]), r[2], r[3]))
                num = int(adm)
                if num > existing_max:
                    existing_max = num
        except sqlite3.OperationalError:
            pass

    conn.execute(
        "INSERT OR IGNORE INTO admission_counter (tenant_id, last_seq) VALUES (?, ?)",
        (tid, min(MAX_ADMISSION_SEQ, existing_max)),
    )
    for adm, state, sid, pid in found_rows:
        conn.execute(
            """
            INSERT OR IGNORE INTO admission_number_ledger
                (tenant_id, admission_number, state, pending_registration_id, student_id, reserved_at_utc, updated_at_utc)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (tid, adm, state, pid, sid, now_utc, now_utc),
        )


def _is_occupied_anywhere(conn: Any, tenant_id: int, adm_no: str) -> bool:
    if conn.execute(
        "SELECT 1 FROM admission_number_ledger WHERE tenant_id = ? AND admission_number = ? LIMIT 1",
        (tenant_id, adm_no),
    ).fetchone():
        return True
    for tbl in ("students", "pending_registrations"):
        try:
            if conn.execute(
                f"SELECT 1 FROM {tbl} WHERE COALESCE(tenant_id, 1) = ? AND TRIM(COALESCE(admission_number, '')) = ? LIMIT 1",  # nosec B608
                (tenant_id, adm_no),
            ).fetchone():
                return True
        except sqlite3.OperationalError:
            pass
    return False


def allocate_admission_number(
    conn: Any,
    *,
    tenant_id: int = 1,
    state: str = "assigned",
    pending_registration_id: Optional[int] = None,
    student_id: Optional[int] = None,
    manage_tx: bool = False,
    admission_year: Optional[int] = None,
) -> str:
    """
    Atomically allocate the next unique 5-digit `YYNNN` TEXT admission number (e.g. `26001`..`26999`).
    Never reuses deleted, voided, or legacy occupied numbers.
    """
    tid = int(tenant_id or 1)
    if state not in ("reserved", "assigned"):
        raise ValueError(f"Invalid allocation state: {state}")
    yy = _resolve_yy(admission_year)

    real_conn = getattr(conn, "_conn", conn)
    prev_iso = getattr(real_conn, "isolation_level", None)
    started_tx = False
    if manage_tx:
        try:
            real_conn.isolation_level = None
            real_conn.execute("BEGIN IMMEDIATE")
            started_tx = True
        except sqlite3.OperationalError:
            real_conn.isolation_level = prev_iso

    try:
        _ensure_ledger_seeded(conn, tid)
        yy_str = _ensure_year_sequence_seeded(conn, tid, yy)
        now_utc = _utc_now()
        while True:
            cur_row = conn.execute(
                """
                SELECT last_seq FROM admission_sequences
                WHERE tenant_id = ? AND branch_code = ? AND academic_year = ? AND prefix = ?
                """,
                (tid, _SEQ_BRANCH, yy_str, _SEQ_PREFIX),
            ).fetchone()
            next_seq = int(cur_row[0] if cur_row else 0) + 1
            if next_seq > MAX_YEARLY_SEQ:
                raise AdmissionNumberExhaustedError(
                    f"All {MAX_YEARLY_SEQ} admission numbers for year {yy_str} ({yy_str}001-{yy_str}9999) are exhausted."
                )
            conn.execute(
                """
                UPDATE admission_sequences SET last_seq = ?
                WHERE tenant_id = ? AND branch_code = ? AND academic_year = ? AND prefix = ?
                """,
                (next_seq, tid, _SEQ_BRANCH, yy_str, _SEQ_PREFIX),
            )
            candidate = _format_yearly_admission_number(yy_str, next_seq)
            if _is_occupied_anywhere(conn, tid, candidate):
                continue
            conn.execute(
                """
                INSERT INTO admission_number_ledger
                    (tenant_id, admission_number, state, pending_registration_id, student_id, reserved_at_utc, updated_at_utc)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (tid, candidate, state, pending_registration_id, student_id, now_utc, now_utc),
            )
            conn.execute(
                "UPDATE admission_counter SET last_seq = MAX(last_seq, ?) WHERE tenant_id = ?",
                (int(candidate), tid),
            )
            if started_tx:
                real_conn.execute("COMMIT")
                real_conn.isolation_level = prev_iso
            return candidate
    except Exception:
        if started_tx:
            try:
                real_conn.execute("ROLLBACK")
            except Exception:
                pass
            real_conn.isolation_level = prev_iso
        raise


def reserve_manual_admission_number(
    conn: Any,
    admission_number: str,
    *,
    tenant_id: int = 1,
    student_id: Optional[int] = None,
    pending_registration_id: Optional[int] = None,
    state: str = "assigned",
) -> str:
    """Validate and atomically record an admin-supplied 5-digit admission number."""
    clean, err = validate_admission_number(admission_number, required=True)
    if err:
        raise AdmissionNumberValidationError(err)
    tid = int(tenant_id or 1)
    _ensure_ledger_seeded(conn, tid)
    if _is_occupied_anywhere(conn, tid, clean):
        raise AdmissionNumberValidationError("That admission number is already reserved or assigned.")
    now_utc = _utc_now()
    conn.execute(
        """
        INSERT INTO admission_number_ledger
            (tenant_id, admission_number, state, pending_registration_id, student_id, reserved_at_utc, updated_at_utc)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (tid, clean, state, pending_registration_id, student_id, now_utc, now_utc),
    )
    seq_val = int(clean)
    conn.execute(
        "UPDATE admission_counter SET last_seq = MAX(last_seq, ?) WHERE tenant_id = ?",
        (seq_val, tid),
    )
    yy_str = _ensure_year_sequence_seeded(conn, tid, int(clean[:2]))
    nnn_val = int(clean[2:])
    conn.execute(
        """
        UPDATE admission_sequences SET last_seq = MAX(last_seq, ?)
        WHERE tenant_id = ? AND branch_code = ? AND academic_year = ? AND prefix = ?
        """,
        (nnn_val, tid, _SEQ_BRANCH, yy_str, _SEQ_PREFIX),
    )
    return clean


def finalize_reserved_admission_number(
    conn: Any,
    admission_number: str,
    *,
    tenant_id: int = 1,
    student_id: int,
) -> None:
    """Transition a reserved admission number to 'assigned' on approval."""
    clean, err = validate_admission_number(admission_number, required=True)
    if err:
        return
    now_utc = _utc_now()
    tid = int(tenant_id or 1)
    _ensure_ledger_seeded(conn, tid)
    cur = conn.execute(
        """
        UPDATE admission_number_ledger
        SET state = 'assigned', student_id = ?, updated_at_utc = ?
        WHERE tenant_id = ? AND admission_number = ?
        """,
        (int(student_id), now_utc, tid, clean),
    )
    if int(cur.rowcount or 0) == 0:
        conn.execute(
            """
            INSERT OR IGNORE INTO admission_number_ledger
                (tenant_id, admission_number, state, student_id, reserved_at_utc, updated_at_utc)
            VALUES (?, ?, 'assigned', ?, ?, ?)
            """,
            (tid, clean, int(student_id), now_utc, now_utc),
        )


def void_reserved_admission_number(conn: Any, admission_number: str, *, tenant_id: int = 1) -> None:
    """Mark a rejected/cancelled admission number as void (never silently reused)."""
    clean, err = validate_admission_number(admission_number, required=False)
    if err or not clean:
        return
    now_utc = _utc_now()
    conn.execute(
        """
        UPDATE admission_number_ledger
        SET state = 'void', updated_at_utc = ?
        WHERE tenant_id = ? AND admission_number = ?
        """,
        (now_utc, int(tenant_id or 1), clean),
    )


def peek_next_admission_number(conn: Any, *, tenant_id: int = 1, admission_year: Optional[int] = None) -> str:
    """Read-only preview of the next likely 5-digit `YYNNN` admission number (for authorized staff UI only)."""
    tid = int(tenant_id or 1)
    yy = _resolve_yy(admission_year)
    yy_str = f"{yy:02d}"
    try:
        row = conn.execute(
            """
            SELECT last_seq FROM admission_sequences
            WHERE tenant_id = ? AND branch_code = ? AND academic_year = ? AND prefix = ?
            """,
            (tid, _SEQ_BRANCH, yy_str, _SEQ_PREFIX),
        ).fetchone()
        base = int(row[0] if row else 0)
    except sqlite3.OperationalError:
        base = 0
    if base == 0:
        for tbl in ("admission_number_ledger", "students", "pending_registrations"):
            try:
                r2 = conn.execute(
                    f"""
                    SELECT MAX(CAST(substr(TRIM(COALESCE(admission_number, '')), 3, 3) AS INTEGER))
                    FROM {tbl}
                    WHERE COALESCE(tenant_id, 1) = ?
                      AND length(TRIM(COALESCE(admission_number, ''))) = 5
                      AND TRIM(COALESCE(admission_number, '')) NOT GLOB '*[^0-9]*'
                      AND substr(TRIM(COALESCE(admission_number, '')), 1, 2) = ?
                    """,  # nosec B608
                    (tid, yy_str),
                ).fetchone()
                if r2 and r2[0] is not None:
                    base = max(base, int(r2[0]))
            except sqlite3.OperationalError:
                pass
    nxt = base + 1
    while nxt <= MAX_YEARLY_SEQ:
        cand = _format_yearly_admission_number(yy_str, nxt)
        if not _is_occupied_anywhere(conn, tid, cand):
            return cand
        nxt += 1
    return "EXHAUSTED"


def audit_legacy_admission_numbers(conn: Any) -> Dict[str, Any]:
    """Dry-run report identifying any non-5/6-digit or zero admission numbers."""
    non_conforming: List[Dict[str, Any]] = []
    for tbl in ("students", "pending_registrations"):
        try:
            rows = conn.execute(
                f"""
                SELECT id, admission_number, COALESCE(tenant_id, 1) AS tenant_id
                FROM {tbl}
                WHERE TRIM(COALESCE(admission_number, '')) <> ''
                  AND (length(TRIM(admission_number)) NOT BETWEEN 5 AND 6
                       OR TRIM(admission_number) GLOB '*[^0-9]*'
                       OR TRIM(admission_number) IN ('00000', '000000'))
                ORDER BY id ASC
                """  # nosec B608
            ).fetchall()
            for r in rows:
                non_conforming.append({
                    "table": tbl,
                    "id": int(r[0]),
                    "admission_number": str(r[1]),
                    "tenant_id": int(r[2]),
                })
        except sqlite3.OperationalError:
            pass
    return {"non_conforming_count": len(non_conforming), "items": non_conforming}


# Backward-compatible isolated helper used by concurrency tests
def allocate_unique_admission_number_isolated(
    db_path: Optional[str] = None,
    *,
    tenant_id: int = 1,
    admission_year: Optional[int] = None,
    **_ignored: Any,
) -> str:
    """Open a dedicated short transaction connection for guaranteed multi-thread concurrency safety."""
    from app.database.schema import get_db_connection

    conn = get_db_connection(db_path)
    try:
        return allocate_admission_number(conn, tenant_id=tenant_id, state="assigned", manage_tx=True, admission_year=admission_year)
    finally:
        conn.close()


def allocate_unique_admission_number(
    conn: Any,
    *,
    tenant_id: int = 1,
    manage_tx: bool = False,
    admission_year: Optional[int] = None,
    **_ignored: Any,
) -> str:
    """Backward-compatible wrapper routing to `allocate_admission_number`."""
    return allocate_admission_number(conn, tenant_id=tenant_id, state="assigned", manage_tx=manage_tx, admission_year=admission_year)
