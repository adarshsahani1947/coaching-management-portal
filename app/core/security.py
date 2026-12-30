"""
Coaching Management Portal — Security, Sessions, RBAC & Module Guard (`app/core/security.py`)
Implements:
  - PBKDF2-SHA256 password hashing & verification
  - CSRF token management
  - SQLite-backed brute-force lockout + rate limiting
  - Server-side web session lifecycle with configurable inactivity timeout
  - Full-stack `@require_module(module_key)` enforcement (Web redirect + API 403 JSON)
  - Signed tamper-evident QR verification tokens
"""

from __future__ import annotations

import hashlib
import hmac
import json as _json
import secrets as py_secrets
import time
from functools import wraps
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlsplit


def safe_json_for_script(obj: Any) -> str:
    """
    Serialize JSON safely for embedding inside `<script type="application/json">...|safe</script>`.
    Escapes `<`, `>`, `&`, and JS line separators to prevent `</script>` tag breakout (Stored XSS).
    """
    raw = _json.dumps(obj, ensure_ascii=False)
    return (
        raw.replace("&", "\\u0026")
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )

from flask import current_app, flash, jsonify, redirect, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

from app.config.settings import load_secrets, now_in_timezone, resolve_flask_secret_key
from app.database.schema import get_db_connection, get_module_flags

ROLE_TABLE_MAP = {
    "admin": "admins",
    "teacher": "teachers",
    "student": "students",
    "developer": "developers",
}

_RATE_BUCKETS: Dict[str, List[float]] = {}


def hash_password(plain_password: str) -> str:
    pw = (plain_password or "").strip()
    if not pw:
        return ""
    return generate_password_hash(pw, method="pbkdf2:sha256", salt_length=16)


def verify_password(stored_hash: str, plain_password: str) -> bool:
    if not stored_hash or not plain_password:
        return False
    pw = plain_password.strip()
    try:
        return bool(check_password_hash(stored_hash, pw))
    except Exception:
        return False


def get_csrf_token() -> str:
    tok = session.get("_csrf_token")
    if not tok:
        tok = py_secrets.token_urlsafe(32)
        session["_csrf_token"] = tok
    return tok


def rotate_csrf_token() -> str:
    tok = py_secrets.token_urlsafe(32)
    session["_csrf_token"] = tok
    return tok


def validate_file_magic_bytes(data: bytes, ext: str) -> bool:
    """Verify binary file signature matches the declared extension to block disguised uploads."""
    if not data or len(data) < 4:
        return False
    e = (ext or "").lower()
    if e in (".jpg", ".jpeg"):
        return data.startswith(b"\xff\xd8\xff")
    if e == ".png":
        return data.startswith(b"\x89PNG\r\n\x1a\n")
    if e == ".webp":
        return len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    if e == ".pdf":
        return data.lstrip()[:5] == b"%PDF-"
    return False


def clear_expired_security_records() -> Dict[str, int]:
    """Purge expired OTP codes and expired brute-force lockout rows."""
    now_ts = time.time()
    conn = get_db_connection()
    try:
        c1 = conn.execute("DELETE FROM otp_codes WHERE expires_ts < ? OR consumed = 1", (now_ts - 300,))
        c2 = conn.execute("DELETE FROM auth_rate_limits WHERE locked_until_ts > 0 AND locked_until_ts < ?", (now_ts,))
        conn.commit()
        return {"otps_purged": int(c1.rowcount or 0), "locks_cleared": int(c2.rowcount or 0)}
    finally:
        conn.close()


def is_api_request() -> bool:
    if request.path.startswith("/api/"):
        return True
    if request.is_json:
        return True
    if request.headers.get("X-Requested-With", "").lower() == "xmlhttprequest":
        return True
    accept = (request.headers.get("Accept") or "").lower()
    return "application/json" in accept and "text/html" not in accept


def is_safe_redirect(target: str) -> bool:
    if not target:
        return False
    if "\\" in target or "\r" in target or "\n" in target or "\x00" in target:
        return False
    if target.startswith("//"):
        return False
    parts = urlsplit(target)
    return not parts.scheme and not parts.netloc and target.startswith("/")


def verify_csrf_for_request() -> bool:
    """Validate CSRF token from form body or X-CSRFToken / X-CSRF-Token headers."""
    if current_app.config.get("WTF_CSRF_DISABLED"):
        return True
    sent = (
        request.form.get("csrf_token")
        or request.form.get("_csrf_token")
        or request.headers.get("X-CSRFToken")
        or request.headers.get("X-CSRF-Token")
        or ""
    ).strip()
    expected = session.get("_csrf_token") or ""
    return bool(expected and sent and hmac.compare_digest(sent, expected))


def safe_path_within(base_dir: str, filename: str) -> Optional[str]:
    """Resolve `filename` inside `base_dir` and reject any path traversal attempt."""
    import os
    from werkzeug.utils import secure_filename
    safe = secure_filename(os.path.basename(filename or ""))
    if not safe:
        return None
    real_base = os.path.realpath(base_dir)
    real_target = os.path.realpath(os.path.join(real_base, safe))
    if not (real_target == real_base or real_target.startswith(real_base + os.sep)):
        return None
    return real_target


MAX_LOCKOUT_SECONDS = 120


def is_rate_limited_with_remaining(scope: str, max_attempts: int = 20, window_sec: int = 120) -> Tuple[bool, int]:
    """Rate limit helper returning `(is_limited, remaining_seconds)` honoring requested `window_sec`."""
    win = max(10, min(3600, int(window_sec or 120)))
    key = f"{scope}:{request.remote_addr or 'local'}"
    now_ts = time.time()
    if len(_RATE_BUCKETS) > 2000:
        stale = [k for k, v in _RATE_BUCKETS.items() if not v or (now_ts - v[-1]) > 3600]
        for k in stale:
            _RATE_BUCKETS.pop(k, None)
    bucket = [t for t in _RATE_BUCKETS.get(key, []) if now_ts - t < win]
    if len(bucket) >= max_attempts:
        rem = max(1, min(win, int(win - (now_ts - bucket[0]))))
        _RATE_BUCKETS[key] = bucket
        return True, rem
    bucket.append(now_ts)
    _RATE_BUCKETS[key] = bucket
    return False, 0


def is_rate_limited(scope: str, max_attempts: int = 20, window_sec: int = 120) -> bool:
    limited, _ = is_rate_limited_with_remaining(scope, max_attempts=max_attempts, window_sec=window_sec)
    return limited


def check_bruteforce_lock(scope: str, identifier: str) -> Tuple[bool, int]:
    key = f"{scope}:{(identifier or '').strip().lower()}:{request.remote_addr or 'local'}"
    conn = get_db_connection()
    try:
        row = conn.execute("SELECT locked_until_ts FROM auth_rate_limits WHERE scope_key = ?", (key,)).fetchone()
        if not row:
            return False, 0
        rem = int(float(row["locked_until_ts"] or 0) - time.time())
        if rem <= 0:
            return False, 0
        return True, min(rem, MAX_LOCKOUT_SECONDS)
    finally:
        conn.close()


def record_bruteforce_failure(scope: str, identifier: str) -> Tuple[bool, int, int]:
    sec = load_secrets()
    max_att = int(sec.get("BRUTEFORCE_MAX_ATTEMPTS", "5") or 5)
    raw_lock = int(sec.get("BRUTEFORCE_LOCKOUT_SECONDS", str(MAX_LOCKOUT_SECONDS)) or MAX_LOCKOUT_SECONDS)
    lock_sec = max(15, min(MAX_LOCKOUT_SECONDS, raw_lock))
    key = f"{scope}:{(identifier or '').strip().lower()}:{request.remote_addr or 'local'}"
    now_ts = time.time()
    now_str = now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")
    conn = get_db_connection()
    try:
        row = conn.execute("SELECT attempts, first_attempt_ts FROM auth_rate_limits WHERE scope_key = ?", (key,)).fetchone()
        attempts = 1
        first_ts = now_ts
        if row and (now_ts - float(row["first_attempt_ts"] or 0)) <= lock_sec:
            attempts = int(row["attempts"] or 0) + 1
            first_ts = float(row["first_attempt_ts"] or now_ts)
        locked_until = (now_ts + lock_sec) if attempts >= max_att else 0.0
        conn.execute(
            """
            INSERT INTO auth_rate_limits (scope_key, attempts, first_attempt_ts, locked_until_ts, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(scope_key) DO UPDATE SET
                attempts = excluded.attempts,
                first_attempt_ts = excluded.first_attempt_ts,
                locked_until_ts = excluded.locked_until_ts,
                updated_at = excluded.updated_at
            """,
            (key, attempts, first_ts, locked_until, now_str),
        )
        conn.commit()
        return locked_until > now_ts, max(0, max_att - attempts), lock_sec
    finally:
        conn.close()


def clear_bruteforce_failures(scope: str, identifier: str) -> None:
    key = f"{scope}:{(identifier or '').strip().lower()}:{request.remote_addr or 'local'}"
    conn = get_db_connection()
    try:
        conn.execute("DELETE FROM auth_rate_limits WHERE scope_key = ?", (key,))
        conn.commit()
    finally:
        conn.close()


# ------------------------------------------------------------------------------
# Web Browser Sessions (Strict 10-Minute Inactivity Timeout)
# ------------------------------------------------------------------------------
def _infer_route_role() -> Optional[str]:
    try:
        path = (request.path or "").lower()
    except RuntimeError:
        return None
    if path.startswith("/admin"):
        return "admin"
    if path.startswith("/teacher"):
        return "teacher"
    if path.startswith("/student"):
        return "student"
    if path.startswith("/developer") or path.startswith("/coder") or path.startswith("/dev/"):
        return "developer"
    try:
        q_role = (request.args.get("role") or "").strip().lower()
        if q_role in ("admin", "teacher", "student", "developer"):
            return q_role
        if request.is_json:
            body = request.get_json(silent=True) or {}
            b_role = str(body.get("role") or "").strip().lower()
            if b_role in ("admin", "teacher", "student", "developer"):
                return b_role
        ref = (request.referrer or "").lower()
        if "/admin/" in ref:
            return "admin"
        if "/teacher/" in ref:
            return "teacher"
        if "/student/" in ref:
            return "student"
        if "/developer/" in ref or "/coder/" in ref or "/dev/" in ref:
            return "developer"
    except Exception:
        pass
    return None


def _session_tuple_for_role(role: str) -> Tuple[Optional[str], Optional[int], Optional[str], Optional[str], Optional[str]]:
    if role == "admin" and session.get("admin_logged_in") and session.get("admin_id"):
        return ("admin", int(session["admin_id"]), "admin_session_token", "admin_last_activity", "admins")
    if role == "teacher" and session.get("teacher_id"):
        return ("teacher", int(session["teacher_id"]), "teacher_session_token", "teacher_last_activity", "teachers")
    if role == "student":
        if session.get("student_id"):
            return ("student", int(session["student_id"]), "student_session_token", "student_last_activity", "students")
        if session.get("pending_reg_id"):
            return ("student", int(session["pending_reg_id"]), None, "student_last_activity", None)
    if role == "developer" and session.get("developer_logged_in") and session.get("developer_id"):
        return ("developer", int(session["developer_id"]), "developer_session_token", "developer_last_activity", "developers")
    return (None, None, None, None, None)


def get_active_web_session(preferred_role: Optional[str] = None) -> Tuple[Optional[str], Optional[int], Optional[str], Optional[str], Optional[str]]:
    """
    Route-aware multi-role browser session resolver.
    Allows Admin, Teacher, Student, and Developer to stay signed in simultaneously
    in separate tabs of the same browser without clobbering one another.
    """
    target = (preferred_role or _infer_route_role() or "").strip().lower()
    if target in ("admin", "teacher", "student", "developer"):
        hit = _session_tuple_for_role(target)
        if hit[0]:
            return hit
    for fallback in ("admin", "teacher", "student", "developer"):
        hit = _session_tuple_for_role(fallback)
        if hit[0]:
            return hit
    return (None, None, None, None, None)


def has_any_other_web_role(except_role: str = "") -> bool:
    for r in ("admin", "teacher", "student", "developer"):
        if r != except_role and _session_tuple_for_role(r)[0]:
            return True
    return False


def clear_web_role_session(role: str) -> None:
    sid = str(session.get(f"{role}_sid") or "")
    if sid:
        try:
            from app.core.sessions import revoke_server_session
            revoke_server_session(sid)
        except Exception:
            pass
    prefixes = {
        "admin": ("admin_logged_in", "admin_id", "admin_username", "admin_name", "admin_session_token", "admin_last_activity", "admin_sid", "pending_admin_mfa", "emergency_grant_uid", "emergency_grant_exp"),
        "teacher": ("teacher_id", "teacher_username", "teacher_name", "teacher_session_token", "teacher_last_activity", "teacher_sid", "teacher_pending"),
        "student": ("student_id", "student_username", "student_name", "student_session_token", "student_last_activity", "student_sid", "student_pending", "pending_reg_id"),
        "developer": ("developer_logged_in", "developer_id", "developer_username", "developer_name", "developer_session_token", "developer_last_activity", "developer_sid", "dev_logs_unlocked"),
    }
    for k in prefixes.get(role, ()):
        session.pop(k, None)


_TABLE_TO_ROLE = {v: k for k, v in ROLE_TABLE_MAP.items()}


def issue_web_session_token(table: str, user_id: int) -> str:
    if table not in ROLE_TABLE_MAP.values():
        raise ValueError(f"Invalid session table: {table}")
    token = py_secrets.token_urlsafe(32)
    now_ts = time.time()
    conn = get_db_connection()
    try:
        conn.execute(
            f"UPDATE {table} SET active_session_token = ?, active_session_last_seen = ? WHERE id = ?",
            (token, now_ts, int(user_id)),
        )
        conn.commit()
    finally:
        conn.close()
    role = _TABLE_TO_ROLE.get(table)
    if role:
        from app.core.sessions import create_server_session
        ua = (request.headers.get("User-Agent") or "") if request else ""
        ip = (request.remote_addr or "") if request else ""
        sid = create_server_session(role, int(user_id), ip_addr=ip, user_agent=ua)
        session[f"{role}_sid"] = sid
    return token


def touch_web_session_activity(table: str, user_id: int, now_ts: Optional[float] = None) -> None:
    if table not in ROLE_TABLE_MAP.values():
        return
    ts = float(now_ts if now_ts is not None else time.time())
    conn = get_db_connection()
    try:
        conn.execute(f"UPDATE {table} SET active_session_last_seen = ? WHERE id = ?", (ts, int(user_id)))
        conn.commit()
    except Exception:
        pass
    finally:
        conn.close()


def clear_web_db_token(table: str, user_id: int) -> None:
    if table not in ROLE_TABLE_MAP.values():
        return
    conn = get_db_connection()
    try:
        conn.execute(
            f"UPDATE {table} SET active_session_token = '', active_session_last_seen = 0 WHERE id = ?",
            (int(user_id),),
        )
        conn.commit()
    finally:
        conn.close()
    role = _TABLE_TO_ROLE.get(table)
    if role:
        try:
            from app.core.sessions import revoke_all_user_web_sessions
            revoke_all_user_web_sessions(role, int(user_id))
        except Exception:
            pass


def get_actor_label(role: str) -> Tuple[str, str]:
    if role == "admin":
        return (session.get("admin_name") or session.get("admin_username") or "Admin", "Admin")
    if role == "teacher":
        return (session.get("teacher_name") or session.get("teacher_username") or "Teacher", "Teacher")
    if role == "developer":
        return (session.get("developer_name") or session.get("developer_username") or "Developer", "Developer")
    return (session.get("student_name") or "Student", "Student")


# ------------------------------------------------------------------------------
# Signed Public Verification Tokens (Receipts & Admit Cards)
# ------------------------------------------------------------------------------
def generate_verify_token(prefix: str, entity_id: int) -> str:
    """Generate a compact, unforgeable verification token stored with the entity."""
    sec = resolve_flask_secret_key()
    nonce = py_secrets.token_hex(4)
    raw = f"{prefix}:{int(entity_id)}:{nonce}:{sec}".encode("utf-8")
    sig = hashlib.sha256(raw).hexdigest()[:12].upper()
    return f"{prefix.upper()}-{int(entity_id)}-{nonce.upper()}-{sig}"


# ------------------------------------------------------------------------------
# Decorators: Role Guards & Full-Stack `@require_module`
# ------------------------------------------------------------------------------
def require_module(module_key: str) -> Callable:
    """
    Enforce Admin module toggle full-stack:
      - API routes (`/api/...`): returns HTTP 403 JSON `{"ok": false, "error": "..."}`
      - Web routes: flashes message and redirects cleanly to active role dashboard or home
    """
    def decorator(fn: Callable) -> Callable:
        @wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            flags = get_module_flags()
            if not flags.get(module_key, True):
                friendly = module_key.replace("module_", "").replace("_", " ").title()
                msg = f"The '{friendly}' service is currently disabled by Institute Administration."
                if is_api_request():
                    return jsonify({"ok": False, "data": None, "error": msg, "module_disabled": module_key}), 403
                flash(msg, "warning")
                role, _, _, _, _ = get_active_web_session()
                if role == "admin":
                    return redirect(url_for("admin.admin_dashboard"))
                if role == "teacher":
                    return redirect(url_for("teacher.teacher_dashboard"))
                if role == "student":
                    return redirect(url_for("student.student_dashboard"))
                return redirect(url_for("public.portal_home"))
            return fn(*args, **kwargs)
        return wrapper
    return decorator


def admin_required(fn: Callable) -> Callable:
    @wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        if not (session.get("admin_logged_in") and session.get("admin_id")):
            if is_api_request():
                return jsonify({"ok": False, "data": None, "error": "Administrator authentication required."}), 401
            flash("Please sign in as Administrator.", "warning")
            return redirect(url_for("public.portal_home", role="admin"))
        return fn(*args, **kwargs)
    return wrapper


def teacher_required(fn: Callable) -> Callable:
    @wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        tid = session.get("teacher_id")
        if not tid:
            if is_api_request():
                return jsonify({"ok": False, "data": None, "error": "Faculty authentication required."}), 401
            flash("Please sign in as Faculty / Teacher.", "warning")
            return redirect(url_for("public.portal_home", role="teacher"))
        if session.get("teacher_pending"):
            msg = "Your faculty account is awaiting Administrator approval."
            if is_api_request():
                return jsonify({"ok": False, "data": None, "error": msg}), 403
            flash(msg, "warning")
            return redirect(url_for("public.portal_home", role="teacher"))
        conn = get_db_connection()
        try:
            row = conn.execute("SELECT status FROM teachers WHERE id = ?", (int(tid),)).fetchone()
        finally:
            conn.close()
        if not row or str(row["status"] or "") != "Active":
            clear_web_role_session("teacher")
            msg = "Your faculty account is not active. Please contact Administration."
            if is_api_request():
                return jsonify({"ok": False, "data": None, "error": msg}), 403
            flash(msg, "warning")
            return redirect(url_for("public.portal_home", role="teacher"))
        return fn(*args, **kwargs)
    return wrapper


def student_required(fn: Callable) -> Callable:
    @wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        if not (session.get("student_id") or session.get("pending_reg_id")):
            if is_api_request():
                return jsonify({"ok": False, "data": None, "error": "Student authentication required."}), 401
            flash("Please sign in as Student.", "warning")
            return redirect(url_for("public.portal_home", role="student"))
        return fn(*args, **kwargs)
    return wrapper


def developer_required(fn: Callable) -> Callable:
    @wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        if not (session.get("developer_logged_in") and session.get("developer_id")):
            if is_api_request():
                return jsonify({"ok": False, "data": None, "error": "Developer authentication required."}), 401
            flash("Please sign in to the Developer Console.", "warning")
            return redirect(url_for("developer.developer_login"))
        return fn(*args, **kwargs)
    return wrapper


def api_ok(data: Any = None, status: int = 200) -> Tuple[Any, int]:
    return jsonify({"ok": True, "data": data, "error": None}), status


def api_err(message: str, status: int = 400, data: Any = None) -> Tuple[Any, int]:
    return jsonify({"ok": False, "data": data, "error": message}), status
