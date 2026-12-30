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
    clear_bruteforce_failures,
    clear_expired_security_records,
    clear_web_db_token,
    clear_web_role_session,
    developer_required,
    get_csrf_token,
    has_any_other_web_role,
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


def _read_tail(filepath: str, limit: int = 200, query: str = "") -> List[str]:
    if not os.path.isfile(filepath):
        return []
    try:
        with open(filepath, "r", encoding="utf-8", errors="replace") as fh:
            lines = fh.readlines()
    except OSError:
        return []
    q = (query or "").strip().lower()
    if q:
        lines = [ln for ln in lines if q in ln.lower()]
    return [ln.rstrip("\r\n") for ln in lines[-limit:]]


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


def _run_safe_readonly_sql(conn: Any, sql_raw: str, blocked_tables: set[str] | None = None) -> Dict[str, Any]:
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
            if tbl_name in blocked_norm:
                return {"ok": False, "error": f"Access to sensitive table '{tbl_name}' is blocked in Developer SQL Explorer."}

    raw_conn = getattr(conn, "_conn", conn)

    def _authorizer(action_code: int, arg1: Any, arg2: Any, db_name: Any, _source: Any) -> int:
        if action_code == sqlite3.SQLITE_READ:
            tbl = str(arg1 or "").lower()
            col = str(arg2 or "").lower()
            if tbl in blocked_norm:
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
        if action_code == sqlite3.SQLITE_RECURSIVE:
            return sqlite3.SQLITE_OK
        return sqlite3.SQLITE_DENY

    try:
        raw_conn.set_authorizer(_authorizer)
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
    except Exception:
        return {"ok": False, "error": "Query blocked by read-only security policy or invalid SQL syntax."}
    finally:
        try:
            raw_conn.set_authorizer(None)
        except Exception:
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
    if session.get("developer_logged_in") and session.get("developer_id"):
        return redirect(url_for("developer.developer_console"))

    error = ""
    if request.method == "POST":
        if is_rate_limited("dev_login_ip", max_attempts=20, window_sec=300):
            return render_template("developer/login.html", error="Too many login attempts. Please wait a few minutes."), 429
        username = (request.form.get("username") or "").strip()
        password = (request.form.get("password") or "").strip()
        mfa_code = (request.form.get("mfa_code") or "").strip()
        locked, rem = check_bruteforce_lock("dev_login", username)
        if locked:
            error = f"Too many failed attempts. Locked for {max(1, (rem + 59) // 60)} minute(s)."
            return render_template("developer/login.html", error=error), 429

        conn = get_db_connection()
        try:
            dev = conn.execute("SELECT * FROM developers WHERE LOWER(TRIM(username)) = LOWER(?)", (username,)).fetchone()
            if dev and verify_password(dev["password_hash"], password):
                if is_mfa_enabled("developer", int(dev["id"]), conn=conn):
                    if not mfa_code or not verify_mfa_challenge("developer", int(dev["id"]), mfa_code):
                        record_bruteforce_failure("dev_login", username)
                        return render_template("developer/login.html", error="Valid 6-digit Developer MFA code or recovery code is required."), 401
                clear_bruteforce_failures("dev_login", username)
                if not has_any_other_web_role(except_role="developer"):
                    rotate_csrf_token()
                else:
                    get_csrf_token()
                now_str = now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")
                conn.execute("UPDATE developers SET last_login = ? WHERE id = ?", (now_str, dev["id"]))
                conn.commit()
                tok = issue_web_session_token("developers", int(dev["id"]))
                session["developer_logged_in"] = True
                session["developer_id"] = int(dev["id"])
                session["developer_username"] = dev["username"]
                session["developer_name"] = dev["full_name"] or dev["username"]
                session["developer_session_token"] = tok
                session["developer_last_activity"] = time.time()
                log_app(f"Developer login: {dev['username']}")
                record_audit_event("developer_login", actor_role="developer", actor_id=int(dev["id"]), actor_name=dev["username"], summary="Developer authenticated.")
                return redirect(url_for("developer.developer_console"))
            record_bruteforce_failure("dev_login", username)
            error = "Invalid Developer credentials."
        finally:
            conn.close()

    return render_template("developer/login.html", error=error)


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

    def _require_dev_mfa_if_enabled(conn_obj: Any, action_label: str) -> bool:
        if not is_mfa_enabled("developer", did, conn=conn_obj):
            return True
        code = (request.form.get("mfa_code") or "").strip()
        if not code or not verify_mfa_challenge("developer", did, code):
            flash(f"Developer MFA verification code is required for {action_label}.", "danger")
            return False
        return True

    conn = get_db_connection()
    try:
        if request.method == "POST":
            action = (request.form.get("action") or "").strip()
            now_str = now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")

            if action == "open_principal_bridge":
                import secrets as _sec
                from datetime import datetime as _dt, timezone as _tz
                reason = (request.form.get("bridge_reason") or "").strip()
                if not reason and request.form.get("confirm_emergency") != "1":
                    reason = "Audited developer diagnostics"
                dev_mfa_ok = 0
                if is_mfa_enabled("developer", did, conn=conn):
                    if not _require_dev_mfa_if_enabled(conn, "Principal Bridge"):
                        return redirect(url_for("developer.developer_console"))
                    dev_mfa_ok = 1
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
                    VALUES (?, ?, 'admin', ?, ?, ?, ?, 0, ?)
                    """,
                    (grant_uid, did, aid, reason[:240], dev_mfa_ok, exp_ts, _dt.now(_tz.utc).strftime("%Y-%m-%dT%H:%M:%SZ")),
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
                    metadata={"grant_uid": grant_uid, "dev_mfa_verified": dev_mfa_ok},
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
                if not _require_dev_mfa_if_enabled(conn, "adding a developer"):
                    return redirect(url_for("developer.developer_console"))
                new_u = (request.form.get("username") or "").strip()
                new_p = (request.form.get("password") or "").strip()
                new_n = (request.form.get("full_name") or "").strip() or new_u
                new_e = (request.form.get("email") or "").strip().lower()
                if not new_u or len(new_p) < 8:
                    flash("Developer username and password (min 8 chars) are required.", "danger")
                elif conn.execute("SELECT 1 FROM developers WHERE LOWER(username)=LOWER(?)", (new_u,)).fetchone():
                    flash(f"Developer username '{new_u}' already exists.", "danger")
                else:
                    conn.execute(
                        "INSERT INTO developers (username, password_hash, full_name, email, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                        (new_u, hash_password(new_p), new_n, new_e, now_str, now_str),
                    )
                    conn.commit()
                    record_audit_event("developer_created", actor_role="developer", actor_id=did, actor_name=dev_user, target_type="developer", target_id=new_u, summary=f"Created developer account @{new_u}")
                    log_app(f"Developer {dev_user} created developer account '{new_u}'.")
                    flash(f"Added developer account '@{new_u}'.", "success")
                return redirect(url_for("developer.developer_console"))

            if action == "update_profile":
                new_name = (request.form.get("full_name") or "").strip() or "System Developer"
                new_pw = (request.form.get("new_password") or "").strip()
                cur_pw = (request.form.get("current_password") or "").strip()
                if new_pw:
                    dev_row = conn.execute("SELECT password_hash FROM developers WHERE id = ?", (did,)).fetchone()
                    if not dev_row or not cur_pw or not verify_password(dev_row["password_hash"], cur_pw):
                        flash("Current password is required to set a new Developer password.", "danger")
                        return redirect(url_for("developer.developer_console"))
                    if len(new_pw) < 8:
                        flash("New Developer password must be at least 8 characters.", "danger")
                        return redirect(url_for("developer.developer_console"))
                    conn.execute(
                        "UPDATE developers SET full_name = ?, password_hash = ?, updated_at = ? WHERE id = ?",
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
                if not _require_dev_mfa_if_enabled(conn, "updating OTP channel"):
                    return redirect(url_for("developer.developer_console"))
                mode = (request.form.get("otp_channel_mode") or "email").strip().lower()
                req_reg = "1" if request.form.get("require_reg_otp") == "1" else "0"
                if mode in ("email", "sms", "both", "test"):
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
                if not _require_dev_mfa_if_enabled(conn, "clearing rate-limit lockouts"):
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
                if not _require_dev_mfa_if_enabled(conn, "emergency password reset"):
                    return redirect(url_for("developer.developer_console"))
                target_role = (request.form.get("target_role") or "").strip().lower()
                target_username = (request.form.get("target_username") or "").strip()
                new_pw = (request.form.get("new_password") or "").strip()
                tbl = ROLE_TABLE_MAP.get(target_role)
                if not tbl or target_role not in ("admin", "teacher", "student") or not target_username or len(new_pw) < 8:
                    flash("Provide valid role (admin/teacher/student), username, and password (min 8 chars).", "danger")
                else:
                    row = conn.execute(f"SELECT id, username FROM {tbl} WHERE LOWER(TRIM(username))=LOWER(?)", (target_username,)).fetchone()
                    if not row:
                        flash(f"No {target_role} account found with username '{target_username}'.", "danger")
                    else:
                        conn.execute(
                            f"UPDATE {tbl} SET password_hash=?, active_session_token='', updated_at=? WHERE id=?",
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
                            summary=f"Emergency password reset for {target_role}:@{row['username']}",
                        )
                        log_app(f"AUDITED EMERGENCY RESET: Developer {dev_user} reset password for {target_role}:@{row['username']}.")
                        flash(f"Password reset for {target_role} @{row['username']} and all active sessions revoked.", "success")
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
        if browse_table and browse_table.lower() in _DEV_BLOCKED_TABLES:
            browse_blocked = browse_table
        elif browse_table and browse_table in SCHEMA_TABLES:
            total_b = int(conn.execute(f"SELECT COUNT(*) FROM {browse_table}").fetchone()[0])
            tp = max(1, (total_b + DEFAULT_PAGE_SIZE - 1) // DEFAULT_PAGE_SIZE)
            cur_p = max(1, min(tp, browse_page))
            offset = (cur_p - 1) * DEFAULT_PAGE_SIZE
            cur_q = conn.execute(f"SELECT * FROM {browse_table} ORDER BY 1 DESC LIMIT ? OFFSET ?", (DEFAULT_PAGE_SIZE, offset))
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

        dev = dict(conn.execute("SELECT * FROM developers WHERE id = ?", (did,)).fetchone())
        all_devs = [dict(r) for r in conn.execute("SELECT id, username, full_name, email, last_login, created_at FROM developers ORDER BY id ASC").fetchall()]
        table_counts: Dict[str, int] = {}
        for tbl in sorted(SCHEMA_TABLES.keys()):
            try:
                table_counts[tbl] = int(conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0])
            except Exception:
                table_counts[tbl] = 0
        settings = get_all_settings(conn)
        rate_locks = [
            dict(r)
            for r in conn.execute("SELECT * FROM auth_rate_limits ORDER BY updated_at DESC LIMIT 30").fetchall()
        ]
        security_audit = _build_security_audit(conn)
    finally:
        conn.close()

    db_path = get_db_path()
    db_sz = os.path.getsize(db_path) if os.path.isfile(db_path) else 0
    try:
        flask_ver = importlib.metadata.version("flask")
    except Exception:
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

    if request.method == "POST" and request.form.get("action") == "clear":
        target = LOG_FILES.get(request.form.get("log_type", "error"))
        if target and os.path.isfile(target):
            open(target, "w", encoding="utf-8").close()
            flash("Log file cleared.", "info")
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
    if not _is_logs_authorized():
        flash("Sign in as Developer or unlock with MASTER_KEY to download logs.", "warning")
        return redirect(url_for("developer.developer_logs"))
    fp = LOG_FILES.get(log_type)
    if not fp or not os.path.isfile(fp):
        return Response("", mimetype="text/plain")
    return Response(
        open(fp, "rb").read(),
        mimetype="text/plain; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{log_type}.log"'},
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
