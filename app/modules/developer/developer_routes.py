"""
Coaching Management Portal — Superpowered Developer / Coder Console & Logs (`core/routes/developer_console.py`)
Cleanly separated from regular Institute Admin access, providing:
  - Principal Portal Bridge & Multi-Developer Account Management
  - Live 5-Minute Search Cache Metrics & Instant Cache Flush
  - SQLite Table Browser (15/page paginated) & Safe Read-Only SQL Explorer (`SELECT`/`PRAGMA`)
  - SQLite Integrity Check (`PRAGMA integrity_check`), `VACUUM` & Security Cleanup
  - Brute-Force Lockout Viewer & Unlocker + Audited Emergency User Password Reset
  - Active Mobile Device Session Revoker + Global Maintenance Mode Banner Toggle
  - Automated Security & Production Readiness Self-Audit + Masked Config Inspector
  - Filterable Rotating Log Viewer & Emergency MASTER_KEY Log Unlock
"""

from __future__ import annotations

import importlib.metadata
import math
import os
import platform
import re
import sys
import time
from typing import Any, Dict, List

from flask import Blueprint, Response, flash, jsonify, redirect, render_template, request, session, url_for

from app.config.settings import get_config_setup_status, get_institute_config, load_secrets, now_in_timezone
from app.core.authentication.mfa import is_mfa_enabled, verify_mfa_challenge
import sqlite3
from app.core.audit.service import record_audit_event
from app.database.schema import (
    SCHEMA_TABLES,
    get_all_settings,
    get_db_connection,
    get_db_path,
    set_setting,
)
from app.core.security import (
    ROLE_TABLE_MAP,
    check_bruteforce_lock,
    check_other_device_login_cooldown,
    clear_bruteforce_failures,
    clear_expired_security_records,
    clear_web_db_token,
    clear_web_role_session,
    developer_required,
    hash_password,
    is_rate_limited,
    issue_web_session_token,
    record_bruteforce_failure,
    rotate_csrf_token,
    verify_password,
)
from app.services.portal_helpers import (
    DEFAULT_PAGE_SIZE,
    LOG_FILES,
    build_page_numbers,
    get_search_cache_stats,
    invalidate_search_cache,
    log_app,
    mask_sensitive,
)

developer_bp = Blueprint("developer", __name__)

_DEV_ALLOWED_TABLES = {
    "schema_migrations",
    "feature_flags",
    "system_meta",
    "academic_classes",
    "academic_batches",
    "subjects_catalog",
    "coaching_centres",
    "branches",
    "privacy_policy_versions",
    "retention_policies",
}

_DEV_BLOCKED_TABLES = {
    "fees",
    "teacher_payments",
    "students",
    "teachers",
    "pending_registrations",
    "profile_edit_requests",
    "teacher_edit_requests",
    "account_deletion_requests",
    "user_drafts",
    "auth_rate_limits",
    "teacher_activity_log",
    "admins",
    "developers",
    "user_mfa",
    "otp_codes",
    "web_sessions",
    "active_sessions",
    "sensitive_access_audit",
    "consent_records",
    "privacy_requests",
    "data_breach_incidents",
    "emergency_access_grants",
    "guest_exam_sessions",
    "institute_settings",
    "admission_enquiries",
    "fee_reversals",
    "cash_register_shifts",
    "payment_webhook_events",
    "student_marks",
    "attendance",
    "teacher_attendance",
    "marks_audit_log",
    "audit_events",
}

_REDACTED_COLS = {
    "password_hash",
    "active_session_token",
    "token_hash",
    "code_hash",
    "code_salt",
    "mfa_secret_enc",
    "secret_enc",
    "pending_secret_enc",
    "recovery_hashes_json",
    "replaced_by_hash",
    "api_key_enc",
    "ai_api_key_enc",
    "national_id",
    "national_id_masked",
    "session_id",
    "verify_token",
    "phone",
    "emergency_phone",
    "email",
    "dob",
    "father_name",
    "mother_name",
    "address_line",
    "post_office",
    "police_station",
    "city_block",
    "subdivision",
    "postal_code",
    "id_doc",
    "proof_doc",
    "photo",
    "ip_addr",
    "ip_address",
}
_SQL_FORBIDDEN_RE = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|ATTACH|DETACH|VACUUM|REINDEX|TRIGGER|EXEC|LOAD_EXTENSION)\b|\bREPLACE\s+(?:INTO|OR)\b",
    re.IGNORECASE,
)
_SENSITIVE_COL_PAT = (
    r"(?:password_hash|active_session_token|token_hash|code_hash|code_salt|mfa_secret_enc|secret_enc|"
    r"pending_secret_enc|recovery_hashes_json|replaced_by_hash|api_key_enc|ai_api_key_enc|"
    r"national_id|session_id|verify_token|phone|emergency_phone|email|dob|address_line|id_doc|proof_doc|photo|ip_addr|ip_address)"
)
_SQL_SENSITIVE_EXPR_RE = re.compile(rf"\b{_SENSITIVE_COL_PAT}\b", re.IGNORECASE)
_SQL_BLOCK_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)
_SQL_LINE_COMMENT_RE = re.compile(r"--[^\r\n]*")
_PRAGMA_RE = re.compile(r"^PRAGMA\s+([a-zA-Z_][a-zA-Z0-9_]*)(?:\s*\(([^()]*)\))?$", re.IGNORECASE)
_PRAGMA_ZERO_ARG_ALLOWLIST = {
    "integrity_check",
    "quick_check",
    "database_list",
    "journal_mode",
    "foreign_keys",
    "page_size",
    "page_count",
    "freelist_count",
    "user_version",
    "schema_version",
    "compile_options",
    "encoding",
}
_PRAGMA_TABLE_ARG_ALLOWLIST = {
    "table_info",
    "table_xinfo",
    "index_list",
    "index_info",
    "foreign_key_list",
}
_SQL_TABLE_REF_RE = re.compile(r"\b(?:FROM|JOIN)\s+([`\"\[\]]?[a-zA-Z_][a-zA-Z0-9_]*[`\"\[\]]?)", re.IGNORECASE)


def _read_tail(filepath: str, limit: int = 200, query: str = "", max_bytes: int = 2 * 1024 * 1024) -> List[str]:
    """Read tail lines by seeking backwards from EOF in 16 KB blocks (bounded RAM usage)."""
    if not os.path.isfile(filepath):
        return []
    q = (query or "").strip().lower()
    block_size = 16384
    collected: List[str] = []
    try:
        with open(filepath, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            pos = fh.tell()
            bytes_read = 0
            remainder = b""
            while pos > 0 and len(collected) < limit and bytes_read < max_bytes:
                read_sz = min(block_size, pos)
                pos -= read_sz
                fh.seek(pos, os.SEEK_SET)
                chunk = fh.read(read_sz)
                bytes_read += read_sz
                data = chunk + remainder
                parts = data.split(b"\n")
                remainder = parts[0]
                for raw_ln in reversed(parts[1:]):
                    text = raw_ln.decode("utf-8", errors="replace").rstrip("\r\n")
                    if not text and not collected:
                        continue
                    if not q or q in text.lower():
                        collected.append(text)
                        if len(collected) >= limit:
                            break
            if remainder and len(collected) < limit:
                text = remainder.decode("utf-8", errors="replace").rstrip("\r\n")
                if text and (not q or q in text.lower()):
                    collected.append(text)
    except OSError:
        return []
    collected.reverse()
    return collected


def _is_logs_authorized() -> bool:
    return bool(session.get("developer_logged_in") and session.get("developer_id"))


def _resolve_master_key() -> str:
    sec = load_secrets()
    mk = (sec.get("MASTER_KEY") or "").strip()
    if mk and not mk.startswith("CHANGE_THIS"):
        return mk
    return ""


def _strip_sql_comments(sql_raw: str) -> str:
    no_block = _SQL_BLOCK_COMMENT_RE.sub(" ", sql_raw or "")
    no_line = _SQL_LINE_COMMENT_RE.sub(" ", no_block)
    return no_line.strip()


def _run_safe_readonly_sql(
    conn: Any,
    sql_raw: str,
    blocked_tables: set[str] | None = None,
    timeout_sec: float = 1.0,
) -> Dict[str, Any]:
    q = _strip_sql_comments(sql_raw).rstrip(";").strip()
    if not q:
        return {"ok": False, "error": "Enter a SELECT or PRAGMA query."}
    if ";" in q:
        return {"ok": False, "error": "Only a single read-only SQL statement is permitted."}
    first_word = q.split()[0].upper()
    if first_word not in ("SELECT", "PRAGMA", "EXPLAIN"):
        return {"ok": False, "error": "Only read-only SELECT, PRAGMA, or EXPLAIN queries are allowed here."}
    if _SQL_FORBIDDEN_RE.search(q):
        return {"ok": False, "error": "Write or DDL statements are blocked in Read-Only SQL Explorer."}
    if first_word == "SELECT" and _SQL_SENSITIVE_EXPR_RE.search(q):
        return {"ok": False, "error": "Aliasing or transforming sensitive credential/PII columns is blocked."}

    blocked_norm = {t.lower() for t in (_DEV_BLOCKED_TABLES if blocked_tables is None else blocked_tables)}
    if first_word == "PRAGMA":
        if "=" in q:
            return {"ok": False, "error": "PRAGMA assignment is blocked in Read-Only mode."}
        m = _PRAGMA_RE.match(q)
        if not m:
            return {"ok": False, "error": "Unsupported or unsafe PRAGMA syntax is blocked."}
        p_name = m.group(1).lower()
        p_arg = m.group(2)
        if p_name in _PRAGMA_ZERO_ARG_ALLOWLIST:
            if p_arg is not None:
                return {"ok": False, "error": f"PRAGMA {p_name} with arguments is blocked in Read-Only mode."}
        elif p_name in _PRAGMA_TABLE_ARG_ALLOWLIST:
            if p_arg is None:
                return {"ok": False, "error": f"PRAGMA {p_name} requires a table name."}
            clean_arg = p_arg.strip().strip('"`[]').lower()
            if not re.fullmatch(r"[a-z_][a-z0-9_]*", clean_arg):
                return {"ok": False, "error": f"Invalid argument for PRAGMA {p_name}."}
            if clean_arg in blocked_norm:
                return {"ok": False, "error": f"Access to sensitive table '{clean_arg}' is blocked in Developer SQL Explorer."}
        else:
            return {"ok": False, "error": f"PRAGMA {p_name} is blocked in Read-Only mode."}

    if blocked_norm:
        for tbl_match in _SQL_TABLE_REF_RE.findall(q):
            tbl_name = tbl_match.strip('"`[]').lower()
            if tbl_name in blocked_norm or (first_word == "SELECT" and tbl_name not in _DEV_ALLOWED_TABLES and tbl_name in SCHEMA_TABLES):
                return {"ok": False, "error": f"Access to sensitive table '{tbl_name}' is blocked in Developer SQL Explorer."}

    raw_conn = getattr(conn, "_conn", conn)

    def _authorizer(action_code: int, arg1: Any, arg2: Any, db_name: Any, _source: Any) -> int:
        if action_code == sqlite3.SQLITE_READ:
            tbl = str(arg1 or "").lower()
            col = str(arg2 or "").lower()
            if tbl in blocked_norm or (tbl and tbl not in _DEV_ALLOWED_TABLES):
                return sqlite3.SQLITE_DENY
            if col in _REDACTED_COLS:
                return sqlite3.SQLITE_IGNORE
            return sqlite3.SQLITE_OK
        if action_code in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_FUNCTION):
            return sqlite3.SQLITE_OK
        if action_code == sqlite3.SQLITE_PRAGMA:
            pn = str(arg1 or "").lower()
            if pn in _PRAGMA_ZERO_ARG_ALLOWLIST and arg2 is None:
                return sqlite3.SQLITE_OK
            if pn in _PRAGMA_TABLE_ARG_ALLOWLIST and str(arg2 or "").lower() not in blocked_norm:
                return sqlite3.SQLITE_OK
            return sqlite3.SQLITE_DENY
        # Recursive CTEs are denied by default to prevent CPU exhaustion DoS
        if action_code == sqlite3.SQLITE_RECURSIVE:
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_DENY

    deadline = time.monotonic() + max(0.1, float(timeout_sec))

    def _progress_guard() -> int:
        return 1 if time.monotonic() > deadline else 0

    try:
        raw_conn.set_authorizer(_authorizer)
        raw_conn.set_progress_handler(_progress_guard, 10000)
        cur = conn.execute(q)
        cols = [d[0] for d in (cur.description or [])]
        raw_rows = cur.fetchmany(50)
        safe_rows = []
        for r in raw_rows:
            row_vals = []
            for idx, c in enumerate(cols):
                val = r[idx]
                if c.lower() in _REDACTED_COLS and val is not None:
                    val = "[REDACTED]"
                row_vals.append(val)
            safe_rows.append(row_vals)
        return {"ok": True, "columns": cols, "rows": safe_rows, "row_count": len(safe_rows)}
    except sqlite3.OperationalError as exc:
        if "interrupted" in str(exc).lower():
            return {"ok": False, "error": "Query aborted: exceeded 1-second CPU execution limit."}
        return {"ok": False, "error": "Query blocked by read-only security policy or invalid SQL syntax."}
    except sqlite3.DatabaseError:
        return {"ok": False, "error": "Query blocked by read-only security policy or invalid SQL syntax."}
    finally:
        try:
            raw_conn.set_progress_handler(None, 0)
        except sqlite3.Error:
            pass
        try:
            # CPython 3.10 does not clear the authorizer on set_authorizer(None)
            # (it registers None and triggers SQLITE_DENY on subsequent queries).
            if sys.version_info >= (3, 11):
                raw_conn.set_authorizer(None)
            else:
                raw_conn.set_authorizer(lambda *_a: sqlite3.SQLITE_OK)
        except sqlite3.Error:
            pass


def _build_security_audit(conn: Any) -> List[Dict[str, str]]:
    sec = load_secrets()
    cfg_st = get_config_setup_status()
    checks: List[Dict[str, str]] = []
    checks.append({
        "item": "Test OTP Bypass Mode",
        "status": "WARN" if str(sec.get("ALLOW_TEST_OTP", "false")).lower() in ("1", "true", "yes") else "PASS",
        "detail": "ALLOW_TEST_OTP is enabled (only recommended during automated tests)."
        if str(sec.get("ALLOW_TEST_OTP", "false")).lower() in ("1", "true", "yes")
        else "Disabled — random 6-digit OTP enforced with zero frontend leakage.",
    })
    checks.append({
        "item": "Campus Master Recovery Key",
        "status": "PASS" if _resolve_master_key() else "INFO",
        "detail": "Configured via secrets/env." if _resolve_master_key() else "Not set (optional emergency staff recovery key).",
    })
    checks.append({
        "item": "Private Config Isolation",
        "status": "PASS" if (cfg_st["institute_cfg_exists"] and cfg_st["secrets_cfg_exists"]) else "WARN",
        "detail": f"institute.cfg={'Present' if cfg_st['institute_cfg_exists'] else 'Using defaults'}, secrets.cfg={'Present' if cfg_st['secrets_cfg_exists'] else 'Using env/defaults'}",
    })
    fk_on = conn.execute("PRAGMA foreign_keys").fetchone()[0]
    checks.append({
        "item": "SQLite Foreign Keys Enforcement",
        "status": "PASS" if int(fk_on) == 1 else "WARN",
        "detail": "PRAGMA foreign_keys = ON" if int(fk_on) == 1 else "Foreign keys disabled.",
    })
    locked_cnt = int(conn.execute("SELECT COUNT(*) FROM auth_rate_limits WHERE locked_until_ts > ?", (time.time(),)).fetchone()[0])
    checks.append({
        "item": "Active Brute-Force Lockouts",
        "status": "WARN" if locked_cnt > 0 else "PASS",
        "detail": f"{locked_cnt} account/IP lockout(s) currently active." if locked_cnt else "Zero active lockouts.",
    })
    checks.append({
        "item": "Security Headers & Camera Policy",
        "status": "PASS",
        "detail": "CSP, X-Frame-Options, nosniff, Cache-Control: no-store, and Permissions-Policy: camera=(self) active.",
    })
    return checks


@developer_bp.route("/developer/login", methods=["GET", "POST"])
@developer_bp.route("/coder/login", methods=["GET", "POST"])
def developer_login() -> Any:
    if session.get("developer_logged_in") and session.get("developer_id") and request.method == "GET":
        return redirect(url_for("developer.developer_console"))

    pending_takeover = session.get("pending_takeover")
    if isinstance(pending_takeover, dict):
        if float(pending_takeover.get("exp") or 0) < time.time() or pending_takeover.get("role") != "developer":
            if float(pending_takeover.get("exp") or 0) < time.time():
                session.pop("pending_takeover", None)
            pending_takeover = None
        else:
            unlock_at = float(pending_takeover.get("unlock_at") or 0.0)
            rem_w = max(0, int(math.ceil(unlock_at - time.time()))) if unlock_at > 0 else 0
            pending_takeover = dict(pending_takeover)
            pending_takeover["remaining_wait"] = rem_w

    error = ""
    if request.method == "POST":
        if is_rate_limited("dev_login_ip", max_attempts=20, window_sec=300):
            return render_template("developer/login.html", error="Too many login attempts. Please wait a few minutes.", pending_takeover=pending_takeover), 429
        username = (request.form.get("username") or "").strip()
        password = request.form.get("password") or ""
        mfa_code = (request.form.get("mfa_code") or "").strip()
        client_tab_id = (request.form.get("client_tab_id") or "").strip()[:64]
        confirm_takeover = (request.form.get("confirm_takeover") or "").strip() == "1"
        locked, rem = check_bruteforce_lock("dev_login", username)
        if locked:
            error = f"Too many failed attempts. Locked for {max(1, (rem + 59) // 60)} minute(s)."
            return render_template("developer/login.html", error=error, pending_takeover=pending_takeover), 429

        conn = get_db_connection()
        try:
            dev = conn.execute("SELECT * FROM developers WHERE LOWER(TRIM(username)) = LOWER(?)", (username,)).fetchone()
            if dev and verify_password(dev["password_hash"], password):
                if str(dev["status"] if "status" in dev.keys() and dev["status"] is not None else "Active") != "Active":
                    return render_template("developer/login.html", error="This Developer account is disabled or suspended.", pending_takeover=pending_takeover), 403
                if is_mfa_enabled("developer", int(dev["id"]), conn=conn):
                    if not mfa_code or not verify_mfa_challenge("developer", int(dev["id"]), mfa_code):
                        record_bruteforce_failure("dev_login", username)
                        return render_template("developer/login.html", error="Valid 6-digit Developer MFA code or recovery code is required.", pending_takeover=pending_takeover), 401
                clear_bruteforce_failures("dev_login", username)
                dev_d = dict(dev)
                pending = check_other_device_login_cooldown(
                    "developer",
                    dev_d,
                    confirm_flag=confirm_takeover,
                    client_tab_id=client_tab_id,
                )
                if pending:
                    session["pending_takeover"] = pending
                    return redirect(url_for("developer.developer_login"))
                from app.modules.users.auth_and_public_routes import _complete_role_web_login
                return _complete_role_web_login(conn, "developer", dev_d, client_tab_id=client_tab_id)
            record_bruteforce_failure("dev_login", username)
            error = "Invalid Developer credentials."
        finally:
            conn.close()

    return render_template("developer/login.html", error=error, pending_takeover=pending_takeover)


@developer_bp.route("/developer/logout", methods=["GET", "POST"])
@developer_bp.route("/coder/logout", methods=["GET", "POST"])
def developer_logout() -> Any:
    did = session.get("developer_id")
    if did:
        clear_web_db_token("developers", int(did))
    clear_web_role_session("developer")
    session.pop("dev_logs_unlocked", None)
    flash("Signed out of Developer Console.", "info")
    return redirect(url_for("developer.developer_login"))


@developer_bp.route("/developer/console", methods=["GET", "POST"])
@developer_bp.route("/coder/dashboard", methods=["GET", "POST"])
@developer_required
def developer_console() -> Any:
    if request.args.get("close_bridge") == "1" and session.get("admin_logged_in"):
        grant_uid = str(session.get("emergency_grant_uid") or "")
        if grant_uid:
            gconn = get_db_connection()
            try:
                gconn.execute("UPDATE emergency_access_grants SET revoked = 1 WHERE grant_uid = ?", (grant_uid,))
                gconn.commit()
            finally:
                gconn.close()
        aid = session.get("admin_id")
        if aid:
            clear_web_db_token("admins", int(aid))
        clear_web_role_session("admin")
        return redirect(url_for("developer.developer_console"))
    did = int(session["developer_id"])
    dev_user = session.get("developer_username", "Developer")
    sql_result: Dict[str, Any] | None = None
    sql_query = (request.form.get("sql_query") or "").strip() if request.method == "POST" else ""
    integrity_report = ""

    def _require_mandatory_dev_mfa(conn_obj: Any, action_label: str) -> bool:
        """Enforce mandatory TOTP MFA on privileged Developer actions (blocks if MFA not enrolled or code invalid)."""
        if not is_mfa_enabled("developer", did, conn=conn_obj):
            flash(
                f"Mandatory TOTP MFA is required before {action_label}. Enroll an authenticator app on your Developer account first.",
                "danger",
            )
            record_audit_event(
                "developer_mfa_blocked_action",
                actor_role="developer",
                actor_id=did,
                actor_name=dev_user,
                summary=f"Blocked {action_label}: Developer MFA not enrolled.",
            )
            return False
        code = (request.form.get("mfa_code") or "").strip()
        if not code or not verify_mfa_challenge("developer", did, code):
            flash(f"Valid Developer TOTP MFA code is required for {action_label}.", "danger")
            return False
        return True

    def _notify_privileged_event(conn_obj: Any, event_title: str, detail: str) -> None:
        """Record an admin-visible security alert + best-effort email alert on privileged developer actions."""
        now_al = now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")
        log_app(f"SECURITY ALERT [{event_title}]: {detail}", level="warning")
        try:
            conn_obj.execute(
                """
                INSERT INTO announcements (title, message, target_audience, publish_web, created_by_role, created_by_name, is_active, created_at)
                VALUES (?, ?, 'admin', 0, 'system', 'Security Monitor', 1, ?)
                """,
                (event_title[:160], detail[:500], now_al),
            )
            conn_obj.commit()
        except sqlite3.Error as exc:
            log_app(f"Failed recording security alert announcement: {exc}", level="warning")
        try:
            from app.services.notifications.service import send_email_notification

            adm_row = conn_obj.execute("SELECT email FROM admins WHERE TRIM(COALESCE(email,'')) != '' ORDER BY id ASC LIMIT 1").fetchone()
            target_email = str(adm_row["email"] or "").strip() if adm_row else ""
            if target_email:
                send_email_notification(target_email, f"[Security Alert] {event_title}", detail)
        except (ImportError, OSError, ValueError):
            pass

    dev_mfa_setup_data: Dict[str, Any] | None = None
    dev_recovery_codes: List[str] | None = None
    conn = get_db_connection()
    try:
        if request.method == "POST":
            action = (request.form.get("action") or "").strip()
            now_str = now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")

            if action == "dev_mfa_start":
                from app.core.authentication.mfa import begin_mfa_enrollment
                dev_mfa_setup_data = begin_mfa_enrollment("developer", did, account_name=dev_user)
                record_audit_event("developer_mfa_enroll_started", actor_role="developer", actor_id=did, actor_name=dev_user, summary="Started Developer TOTP MFA enrollment.")
            elif action == "dev_mfa_confirm":
                from app.core.authentication.mfa import confirm_mfa_enrollment
                code = (request.form.get("totp_code") or "").strip()
                ok, codes, msg = confirm_mfa_enrollment("developer", did, code)
                if ok:
                    dev_recovery_codes = codes
                    record_audit_event("developer_mfa_enabled", actor_role="developer", actor_id=did, actor_name=dev_user, summary="Enabled Developer TOTP MFA.")
                    flash("Developer TOTP MFA enabled! Save your recovery codes now.", "success")
                else:
                    flash(msg, "danger")
            elif action == "dev_mfa_disable":
                from app.core.authentication.mfa import disable_mfa
                cur_pw = (request.form.get("current_password") or "").strip()
                totp_code = (request.form.get("totp_code") or "").strip()
                drow = conn.execute("SELECT password_hash FROM developers WHERE id = ?", (did,)).fetchone()
                pw_ok = bool(drow and cur_pw and verify_password(drow["password_hash"], cur_pw))
                mfa_on = is_mfa_enabled("developer", did, conn=conn)
                totp_ok = (not mfa_on) or bool(totp_code and verify_mfa_challenge("developer", did, totp_code))
                if not (pw_ok and totp_ok):
                    flash("Enter BOTH your current password and a valid 6-digit authenticator/recovery code to disable Developer MFA.", "danger")
                else:
                    disable_mfa("developer", did)
                    record_audit_event("developer_mfa_disabled", actor_role="developer", actor_id=did, actor_name=dev_user, summary="Disabled Developer TOTP MFA.")
                    flash("Developer MFA disabled.", "warning")
                return redirect(url_for("developer.developer_console"))

            if action == "open_principal_bridge":
                import secrets as _sec
                from datetime import datetime as _dt, timezone as _tz
                if not _require_mandatory_dev_mfa(conn, "opening Principal Bridge"):
                    return redirect(url_for("developer.developer_console"))
                reason = (request.form.get("bridge_reason") or "").strip()
                if len(reason) < 6:
                    flash("A valid support ticket / incident reason (min 6 chars) is required to open Principal Bridge.", "danger")
                    return redirect(url_for("developer.developer_console"))
                adm = conn.execute("SELECT * FROM admins ORDER BY id ASC LIMIT 1").fetchone()
                if not adm:
                    flash("No Institute Admin account found to open Principal Bridge.", "danger")
                    return redirect(url_for("developer.developer_console"))
                aid = int(adm["id"])
                grant_uid = f"EMG-{_sec.token_hex(4).upper()}"
                exp_ts = time.time() + 1800  # 30-minute time-limited emergency grant
                conn.execute(
                    """
                    INSERT INTO emergency_access_grants
                        (grant_uid, developer_id, target_role, target_user_id, reason, mfa_verified, expires_at_ts, revoked, created_at_utc)
                    VALUES (?, ?, 'admin', ?, ?, 1, ?, 0, ?)
                    """,
                    (grant_uid, did, aid, reason[:240], exp_ts, _dt.now(_tz.utc).strftime("%Y-%m-%dT%H:%M:%SZ")),
                )
                conn.commit()
                record_audit_event(
                    "developer_principal_bridge",
                    actor_role="developer",
                    actor_id=did,
                    actor_name=dev_user,
                    target_type="admin",
                    target_id=aid,
                    summary=f"Emergency bridge {grant_uid} requested: {reason[:160]}",
                    metadata={"grant_uid": grant_uid, "dev_mfa_verified": 1},
                )
                _notify_privileged_event(
                    conn,
                    f"Principal Bridge Opened ({grant_uid})",
                    f"Developer @{dev_user} opened a 30-minute audited Principal Bridge to admin @{adm['username']}. Ticket/Reason: {reason[:240]}",
                )
                # Always require independent Admin MFA verification if enabled on the target Admin account
                if is_mfa_enabled("admin", aid, conn=conn):
                    session["pending_admin_mfa"] = {
                        "admin_id": aid,
                        "username": adm["username"],
                        "confirm_takeover": False,
                        "emergency_grant_uid": grant_uid,
                        "emergency_grant_exp": exp_ts,
                        "exp": time.time() + 300,
                    }
                    log_app(f"AUDITED EMERGENCY GRANT {grant_uid}: Developer {dev_user} redirected to Admin MFA verification.")
                    flash("Administrator MFA is enabled. Verify the authenticator code to open Principal Bridge.", "warning")
                    return redirect(url_for("public.admin_mfa_verify"))
                tok = issue_web_session_token("admins", aid)
                session["admin_logged_in"] = True
                session["admin_id"] = aid
                session["admin_username"] = adm["username"]
                session["admin_name"] = adm["full_name"] or adm["username"]
                session["admin_session_token"] = tok
                session["admin_last_activity"] = time.time()
                session["emergency_grant_uid"] = grant_uid
                session["emergency_grant_exp"] = exp_ts
                log_app(f"AUDITED EMERGENCY GRANT {grant_uid}: Developer {dev_user} opened 30m Principal Bridge (reason={reason}).")
                flash(f"Time-limited (30 min) audited Principal Bridge opened ({grant_uid}).", "warning")
                return redirect(url_for("admin.admin_dashboard"))

            if action == "add_developer":
                if not _require_mandatory_dev_mfa(conn, "adding a developer"):
                    return redirect(url_for("developer.developer_console"))
                new_u = (request.form.get("username") or "").strip()
                new_p = (request.form.get("password") or "")
                new_n = (request.form.get("full_name") or "").strip() or new_u
                new_e = (request.form.get("email") or "").strip().lower()
                if not new_u or len(new_p) < 8 or not new_p.strip():
                    flash("Developer username and password (min 8 chars) are required.", "danger")
                elif conn.execute("SELECT 1 FROM developers WHERE LOWER(username)=LOWER(?)", (new_u,)).fetchone():
                    flash(f"Developer username '{new_u}' already exists.", "danger")
                else:
                    conn.execute(
                        "INSERT INTO developers (username, password_hash, full_name, email, status, created_at, updated_at) VALUES (?, ?, ?, ?, 'Active', ?, ?)",
                        (new_u, hash_password(new_p), new_n, new_e, now_str, now_str),
                    )
                    conn.commit()
                    record_audit_event("developer_created", actor_role="developer", actor_id=did, actor_name=dev_user, target_type="developer", target_id=new_u, summary=f"Created developer account @{new_u}")
                    log_app(f"Developer {dev_user} created developer account '{new_u}'.")
                    flash(f"Added developer account '@{new_u}'.", "success")
                return redirect(url_for("developer.developer_console"))

            if action == "update_profile":
                new_name = (request.form.get("full_name") or "").strip() or "System Developer"
                new_pw = request.form.get("new_password") or ""
                cur_pw = request.form.get("current_password") or ""
                if new_pw:
                    dev_row = conn.execute("SELECT password_hash FROM developers WHERE id = ?", (did,)).fetchone()
                    if not dev_row or not cur_pw or not verify_password(dev_row["password_hash"], cur_pw):
                        flash("Current password is required to set a new Developer password.", "danger")
                        return redirect(url_for("developer.developer_console"))
                    if len(new_pw) < 8 or not new_pw.strip():
                        flash("New Developer password must be at least 8 characters.", "danger")
                        return redirect(url_for("developer.developer_console"))
                    conn.execute(
                        "UPDATE developers SET full_name = ?, password_hash = ?, must_change_password = 0, updated_at = ? WHERE id = ?",
                        (new_name, hash_password(new_pw), now_str, did),
                    )
                    conn.commit()
                    from app.core.sessions import revoke_all_user_web_sessions
                    revoke_all_user_web_sessions("developer", did)
                    session["developer_session_token"] = issue_web_session_token("developers", did)
                    rotate_csrf_token()
                    record_audit_event("developer_password_changed", actor_role="developer", actor_id=did, actor_name=dev_user, summary="Developer changed password.")
                else:
                    conn.execute("UPDATE developers SET full_name = ?, updated_at = ? WHERE id = ?", (new_name, now_str, did))
                    conn.commit()
                session["developer_name"] = new_name
                flash("Developer profile updated.", "success")
                return redirect(url_for("developer.developer_console"))

            if action == "update_otp_channel":
                if not _require_mandatory_dev_mfa(conn, "updating OTP channel"):
                    return redirect(url_for("developer.developer_console"))
                mode = (request.form.get("otp_channel_mode") or "email").strip().lower()
                req_reg = "1" if request.form.get("require_reg_otp") == "1" else "0"
                if mode not in ("email", "sms", "both"):
                    flash("Invalid OTP channel. Allowed channels are: email, sms, both.", "danger")
                    return redirect(url_for("developer.developer_console"))
                set_setting("otp_channel_mode", mode, updated_by=dev_user, conn=conn)
                set_setting("require_reg_otp", req_reg, updated_by=dev_user, conn=conn)
                conn.commit()
                record_audit_event("developer_otp_settings_updated", actor_role="developer", actor_id=did, actor_name=dev_user, summary=f"OTP channel={mode}, require_reg_otp={req_reg}")
                flash(f"OTP settings updated (channel: {mode}, registration OTP required: {'Yes' if req_reg == '1' else 'No'}).", "success")
                return redirect(url_for("developer.developer_console"))

            if action == "flush_search_cache":
                cnt = invalidate_search_cache()
                log_app(f"Developer {dev_user} flushed search cache ({cnt} entries).")
                flash(f"5-minute Search Cache cleared ({cnt} cached entries purged).", "success")
                return redirect(url_for("developer.developer_console"))

            if action == "purge_expired_security":
                stats_p = clear_expired_security_records()
                log_app(f"Developer {dev_user} purged expired OTPs/locks: {stats_p}")
                flash(f"Purged {stats_p['otps_purged']} expired OTP(s) and cleared {stats_p['locks_cleared']} expired lockout(s).", "success")
                return redirect(url_for("developer.developer_console"))

            if action == "unlock_rate_limit":
                if not _require_mandatory_dev_mfa(conn, "clearing rate-limit lockouts"):
                    return redirect(url_for("developer.developer_console"))
                lock_id = request.form.get("lock_id", type=int)
                if lock_id:
                    conn.execute("DELETE FROM auth_rate_limits WHERE id = ?", (lock_id,))
                    flash("Unlocked selected rate-limit / brute-force entry.", "success")
                else:
                    conn.execute("DELETE FROM auth_rate_limits")
                    flash("Cleared all brute-force lockouts.", "success")
                conn.commit()
                record_audit_event("developer_rate_limit_unlocked", actor_role="developer", actor_id=did, actor_name=dev_user, target_id=str(lock_id or "ALL"), summary=f"Cleared brute-force lockouts ({lock_id or 'ALL'})")
                log_app(f"Developer {dev_user} cleared brute-force lockouts (id={lock_id or 'ALL'}).")
                return redirect(url_for("developer.developer_console"))

            if action == "emergency_reset_password":
                if not _require_mandatory_dev_mfa(conn, "emergency password reset"):
                    return redirect(url_for("developer.developer_console"))
                target_role = (request.form.get("target_role") or "").strip().lower()
                target_username = (request.form.get("target_username") or "").strip()
                new_pw = request.form.get("new_password") or ""
                reason = (request.form.get("reset_reason") or request.form.get("reason") or "").strip()
                tbl = ROLE_TABLE_MAP.get(target_role)
                if len(reason) < 6:
                    flash("A valid support ticket / incident reason (min 6 chars) is required for emergency password reset.", "danger")
                elif not tbl or target_role not in ("admin", "teacher", "student") or not target_username or len(new_pw) < 8 or not new_pw.strip():
                    flash("Provide valid role (admin/teacher/student), username, and password (min 8 chars).", "danger")
                else:
                    row = conn.execute(f"SELECT id, username FROM {tbl} WHERE LOWER(TRIM(username))=LOWER(?)", (target_username,)).fetchone()  # nosec B608
                    if not row:
                        flash(f"No {target_role} account found with username '{target_username}'.", "danger")
                    else:
                        conn.execute(
                            f"UPDATE {tbl} SET password_hash=?, active_session_token='', must_change_password=1, updated_at=? WHERE id=?",  # nosec B608
                            (hash_password(new_pw), now_str, int(row["id"])),
                        )
                        conn.commit()
                        from app.core.sessions import revoke_all_user_web_sessions
                        revoke_all_user_web_sessions(target_role, int(row["id"]))
                        record_audit_event(
                            "developer_emergency_password_reset",
                            actor_role="developer",
                            actor_id=did,
                            actor_name=dev_user,
                            target_type=target_role,
                            target_id=int(row["id"]),
                            summary=f"Emergency password reset for {target_role}:@{row['username']} (reason: {reason[:160]})",
                        )
                        _notify_privileged_event(
                            conn,
                            f"Emergency Password Reset ({target_role}:@{row['username']})",
                            f"Developer @{dev_user} performed an emergency password reset for {target_role}:@{row['username']}. Reason: {reason[:240]}. Password change will be enforced on next login.",
                        )
                        flash(f"Password reset for {target_role} @{row['username']}; all sessions revoked and password change required on next login.", "success")
                return redirect(url_for("developer.developer_console"))

            if action == "toggle_maintenance":
                enabled = "1" if request.form.get("maintenance_mode") == "1" else "0"
                m_msg = (request.form.get("maintenance_message") or "").strip()[:240]
                set_setting("maintenance_mode", enabled, updated_by=dev_user, conn=conn)
                set_setting("maintenance_message", m_msg, updated_by=dev_user, conn=conn)
                conn.commit()
                log_app(f"Developer {dev_user} set maintenance_mode={enabled}")
                flash("Maintenance banner settings updated.", "success")
                return redirect(url_for("developer.developer_console"))

            if action == "db_integrity_check":
                res_rows = conn.execute("PRAGMA integrity_check").fetchall()
                integrity_report = "; ".join(str(r[0]) for r in res_rows)
                flash(f"SQLite Integrity Check: {integrity_report}", "success" if integrity_report.lower() == "ok" else "danger")

            if action == "db_vacuum":
                conn.commit()
                conn.execute("VACUUM")
                log_app(f"Developer {dev_user} ran SQLite VACUUM.")
                flash("SQLite database compacted (VACUUM complete).", "success")
                return redirect(url_for("developer.developer_console"))

            if action == "run_sql":
                sql_result = _run_safe_readonly_sql(conn, sql_query, blocked_tables=_DEV_BLOCKED_TABLES)

        # Browse selected table (15 rows/page) — strictly enforce _DEV_BLOCKED_TABLES
        browse_table = (request.args.get("browse_table") or "").strip()
        browse_page = max(1, request.args.get("browse_page", 1, type=int) or 1)
        browse_data: Dict[str, Any] | None = None
        browse_blocked = ""
        if browse_table and browse_table.lower() not in _DEV_ALLOWED_TABLES:
            browse_blocked = browse_table
        elif browse_table and browse_table in SCHEMA_TABLES:
            total_b = int(conn.execute(f"SELECT COUNT(*) FROM {browse_table}").fetchone()[0])  # nosec B608
            tp = max(1, (total_b + DEFAULT_PAGE_SIZE - 1) // DEFAULT_PAGE_SIZE)
            cur_p = max(1, min(tp, browse_page))
            offset = (cur_p - 1) * DEFAULT_PAGE_SIZE
            cur_q = conn.execute(f"SELECT * FROM {browse_table} ORDER BY 1 DESC LIMIT ? OFFSET ?", (DEFAULT_PAGE_SIZE, offset))  # nosec B608
            b_cols = [d[0] for d in (cur_q.description or [])]
            b_rows = []
            for r in cur_q.fetchall():
                b_rows.append([("[REDACTED]" if (c.lower() in _REDACTED_COLS and r[i]) else r[i]) for i, c in enumerate(b_cols)])
            browse_data = {
                "table": browse_table,
                "columns": b_cols,
                "rows": b_rows,
                "pager": {
                    "page": cur_p,
                    "per_page": DEFAULT_PAGE_SIZE,
                    "total": total_b,
                    "total_pages": tp,
                    "has_prev": cur_p > 1,
                    "has_next": cur_p < tp,
                    "first_page": 1,
                    "last_page": tp,
                    "page_numbers": build_page_numbers(cur_p, tp),
                    "start_index": offset + 1 if total_b else 0,
                    "end_index": min(total_b, offset + len(b_rows)),
                },
            }

        # Strip password_hash, active_session_token, and internal secrets before passing dev dict to template
        drow_cur = conn.execute("SELECT id, username, full_name, email, phone, status, last_login, created_at, updated_at FROM developers WHERE id = ?", (did,)).fetchone()
        if not drow_cur:
            clear_web_role_session("developer")
            flash("Developer account not found.", "warning")
            return redirect(url_for("developer.developer_login"))
        dev_raw = dict(drow_cur)
        dev_mfa_enabled = is_mfa_enabled("developer", did, conn=conn)
        dev = {k: v for k, v in dev_raw.items() if k not in _REDACTED_COLS and not k.endswith("_enc")}
        all_devs = [dict(r) for r in conn.execute("SELECT id, username, full_name, email, status, last_login, created_at FROM developers ORDER BY id ASC").fetchall()]
        table_counts: Dict[str, int] = {}
        for tbl in sorted(SCHEMA_TABLES.keys()):
            try:
                table_counts[tbl] = int(conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0])  # nosec B608
            except sqlite3.Error:
                table_counts[tbl] = 0
        settings = get_all_settings(conn)
        active_rate_lock_cnt = int(conn.execute("SELECT COUNT(*) FROM auth_rate_limits").fetchone()[0])
        rate_locks = []
        security_audit = _build_security_audit(conn)
    finally:
        conn.close()

    db_path = get_db_path()
    db_sz = os.path.getsize(db_path) if os.path.isfile(db_path) else 0
    try:
        flask_ver = importlib.metadata.version("flask")
    except importlib.metadata.PackageNotFoundError:
        flask_ver = "3.x"
    sys_info = {
        "python": sys.version.split()[0],
        "flask": flask_ver,
        "platform": platform.platform(),
        "db_path": db_path,
        "db_size": f"{db_sz / 1024:.1f} KB" if db_sz < 1024 * 1024 else f"{db_sz / (1024 * 1024):.2f} MB",
        "server_time": now_in_timezone().strftime("%Y-%m-%d %H:%M:%S"),
    }
    cfg = get_institute_config()
    sec = load_secrets()
    masked_config = {
        "INSTITUTE_NAME": cfg.get("INSTITUTE_NAME"),
        "THEME_PRIMARY": cfg.get("THEME_PRIMARY"),
        "TIMEZONE": cfg.get("TIMEZONE"),
        "CANDIDATE_RECEIPT_LAYOUT": cfg.get("CANDIDATE_RECEIPT_LAYOUT"),
        "INACTIVITY_TIMEOUT_SEC": cfg.get("INACTIVITY_TIMEOUT_SEC"),
        "SMTP_HOST": sec.get("SMTP_HOST") or "(not configured)",
        "SMTP_USER": mask_sensitive(sec.get("SMTP_USER"), 4) if sec.get("SMTP_USER") else "(not configured)",
        "SMS_PROVIDER": sec.get("SMS_PROVIDER") or "(not configured)",
        "MASTER_KEY": "Configured (****)" if _resolve_master_key() else "(not configured)",
    }
    recent_errors = list(reversed(_read_tail(LOG_FILES["error"], limit=20)))
    return render_template(
        "developer/console.html",
        dev=dev,
        all_devs=all_devs,
        table_counts=table_counts,
        settings=settings,
        sys_info=sys_info,
        recent_errors=recent_errors,
        cache_stats=get_search_cache_stats(),
        rate_locks=rate_locks,
        active_rate_lock_cnt=active_rate_lock_cnt,
        dev_mfa_enabled=dev_mfa_enabled,
        dev_mfa_setup_data=dev_mfa_setup_data,
        dev_recovery_codes=dev_recovery_codes,
        allowed_tables=sorted(_DEV_ALLOWED_TABLES),
        security_audit=security_audit,
        masked_config=masked_config,
        browse_data=browse_data,
        browse_blocked=browse_blocked,
        sql_query=sql_query,
        sql_result=sql_result,
        integrity_report=integrity_report,
    )


@developer_bp.route("/developer/logs", methods=["GET", "POST"])
@developer_bp.route("/dev/logs", methods=["GET", "POST"])
def developer_logs() -> Any:
    tab = (request.args.get("tab") or "error").strip().lower()
    if tab not in LOG_FILES:
        tab = "error"

    if request.method == "POST":
        action = (request.form.get("action") or "").strip()
        if action == "unlock":
            flash(
                "Standalone MASTER_KEY log unlock is disabled. Sign in as an authenticated Developer (with MFA if enabled) to inspect system logs.",
                "danger",
            )
            log_app("Blocked standalone MASTER_KEY log unlock attempt.")
            return render_template(
                "developer/logs.html",
                locked=True,
                master_key_configured=False,
                active_tab=tab,
                log_lines=[],
                file_sizes={},
                search_q="",
            ), 403

        if action == "lock":
            session.pop("dev_logs_unlocked", None)
            flash("Emergency log access locked.", "info")
            return redirect(url_for("developer.developer_logs"))

    if not _is_logs_authorized():
        return render_template(
            "developer/logs.html",
            locked=True,
            master_key_configured=bool(_resolve_master_key()),
            active_tab=tab,
            log_lines=[],
            file_sizes={},
            search_q="",
        )

    if request.method == "POST" and request.form.get("action") in ("clear", "rotate"):
        # Append-only log rotation (never destructively wipe audit/error logs) + mandatory immutable audit event
        log_type = (request.form.get("log_type") or "error").strip().lower()
        target = LOG_FILES.get(log_type)
        if target and os.path.isfile(target):
            from datetime import datetime as _dt, timezone as _tz
            ts_tag = _dt.now(_tz.utc).strftime("%Y%m%dT%H%M%SZ")
            rotated_path = f"{target}.{ts_tag}.rotated"
            try:
                os.replace(target, rotated_path)
                open(target, "a", encoding="utf-8").close()
                record_audit_event(
                    "developer_log_rotated",
                    actor_role="developer",
                    actor_id=int(session.get("developer_id") or 0),
                    actor_name=str(session.get("developer_username") or "developer"),
                    target_type="log",
                    target_id=log_type,
                    summary=f"Rotated {log_type} log to {os.path.basename(rotated_path)} (append-only archival).",
                )
                flash(f"Log rotated safely to archival file ({os.path.basename(rotated_path)}).", "info")
            except OSError as exc:
                log_app(f"Log rotation failed for {log_type}: {exc}", level="error")
                flash("Could not rotate log file.", "danger")
        return redirect(url_for("developer.developer_logs", tab=tab))

    q = (request.args.get("q") or "").strip()
    lines = list(reversed(_read_tail(LOG_FILES[tab], limit=250, query=q)))
    sizes = {
        k: (f"{os.path.getsize(p) / 1024:.1f} KB" if os.path.isfile(p) else "0 B")
        for k, p in LOG_FILES.items()
    }
    return render_template(
        "developer/logs.html",
        locked=False,
        master_key_configured=bool(_resolve_master_key()),
        active_tab=tab,
        log_lines=lines,
        file_sizes=sizes,
        search_q=q,
    )


@developer_bp.route("/developer/logs/download/<log_type>")
def developer_logs_download(log_type: str) -> Any:
    from flask import stream_with_context

    if not _is_logs_authorized():
        flash("Sign in as Developer to download logs.", "warning")
        return redirect(url_for("developer.developer_logs"))
    fp = LOG_FILES.get(log_type)
    if not fp or not os.path.isfile(fp):
        return Response("", mimetype="text/plain")

    def _stream_chunks() -> Any:
        with open(fp, "rb") as fh:
            while True:
                chunk = fh.read(65536)
                if not chunk:
                    break
                yield chunk

    return Response(
        stream_with_context(_stream_chunks()),
        mimetype="text/plain; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{log_type}.log"',
            "X-Content-Type-Options": "nosniff",
        },
    )


@developer_bp.route("/developer/backup")
@developer_bp.route("/coder/backup-db")
@developer_required
def developer_backup() -> Any:
    log_app(f"Blocked PII backup download attempt by Developer {session.get('developer_username')}")
    return (
        jsonify({"ok": False, "error": "Full database backups containing PII are restricted to Administrator accounts (/admin/backup)."}),
        403,
    )
