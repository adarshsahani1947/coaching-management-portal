"""
Coaching Management Portal — Security, Sessions, RBAC & Module Guard (`app/core/security.py`)
Implements:
  - PBKDF2-SHA256 password hashing & verification (preserving significant whitespace)
  - CSRF token management
  - SQLite-backed sliding-window rate limiting (+ optional Redis hook) & account+IP exponential brute-force lockouts
  - Strict role-isolated web session resolution (`pending_student` separated from approved `student`)
  - Upload magic-byte verification, Pillow decompression-bomb guard, EXIF stripping, SVG rejection, and CSV formula sanitization
  - Full-stack `@require_module(module_key)` enforcement (Web redirect + API 403 JSON)
  - HMAC-SHA256 verification tokens & short-lived signed exam media URLs
"""

from __future__ import annotations

import hashlib
import hmac
import io
import json as _json
import logging
import os
import re
import secrets as py_secrets
import sqlite3
import time
import zipfile
from functools import wraps
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlencode, urlsplit

from flask import current_app, flash, jsonify, redirect, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename

from app.config.settings import load_secrets, now_in_timezone, resolve_flask_secret_key
from app.database.schema import get_db_connection, get_module_flags

_sec_log = logging.getLogger("as_security")

# Block image decompression bombs globally whenever Pillow is available
try:
    from PIL import Image as _PILImage, ImageOps as _PILImageOps

    _PILImage.MAX_IMAGE_PIXELS = 25_000_000
except ImportError:
    _PILImage = None  # type: ignore[assignment]
    _PILImageOps = None  # type: ignore[assignment]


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


ROLE_TABLE_MAP = {
    "admin": "admins",
    "teacher": "teachers",
    "student": "students",
    "developer": "developers",
}

_RATE_BUCKETS: Dict[str, List[float]] = {}  # Retained only as fallback if DB unavailable

_SVG_SCRIPT_RE = re.compile(
    r"(<svg\b|<script\b|<!entity\b|javascript\s*:|\bon[a-z]+\s*=|<foreignobject\b)",
    re.IGNORECASE,
)

_CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def sanitize_csv_cell(value: Any) -> Any:
    """Neutralize spreadsheet formula injection (CSV/Excel DDE/macro prefixes) on exported strings."""
    if value is None:
        return ""
    if isinstance(value, (int, float, bool)):
        return value
    s = str(value)
    if s and s[0] in _CSV_FORMULA_PREFIXES:
        return "'" + s
    return s


def get_password_hash_method() -> str:
    """Use fast PBKDF2 only under AS_ENV=testing; keep Werkzeug's strong default in production."""
    if (os.environ.get("AS_ENV") or "").strip().lower() == "testing":
        return "pbkdf2:sha256:10000"
    return "pbkdf2:sha256"


def hash_password(plain_password: str) -> str:
    """Hash a password with PBKDF2-SHA256 without stripping leading/trailing characters."""
    if not plain_password or not plain_password.strip():
        return ""
    return generate_password_hash(plain_password, method=get_password_hash_method(), salt_length=16)


def verify_password(stored_hash: str, plain_password: str) -> bool:
    """Verify password against stored hash without silently mutating whitespace."""
    if not stored_hash or not plain_password or not plain_password.strip():
        return False
    try:
        return bool(check_password_hash(stored_hash, plain_password))
    except (ValueError, TypeError) as exc:
        _sec_log.warning("Password verification failed due to malformed hash: %s", exc)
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
    """Verify binary signature matches declared extension and reject disguised/scripted payloads."""
    if not data or len(data) < 4:
        return False
    e = (ext or "").lower().strip()
    if e and not e.startswith("."):
        e = "." + e

    # Explicitly reject SVG uploads and active script markup
    if e in (".svg", ".svgz", ".html", ".htm", ".js", ".xml"):
        return False
    head_sample = data[:4096].decode("utf-8", errors="ignore")
    if e in (".jpg", ".jpeg", ".png", ".webp", ".gif", ".pdf") and _SVG_SCRIPT_RE.search(head_sample):
        if e != ".pdf":
            return False

    if e in (".jpg", ".jpeg"):
        return data.startswith(b"\xff\xd8\xff")
    if e == ".png":
        return data.startswith(b"\x89PNG\r\n\x1a\n")
    if e == ".webp":
        return len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    if e == ".gif":
        return data.startswith((b"GIF87a", b"GIF89a"))
    if e == ".pdf":
        return data.lstrip()[:5] == b"%PDF-"
    if e in (".xlsx", ".zip"):
        if not data.startswith(b"PK\x03\x04"):
            return False
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                total_uncompressed = 0
                for info in zf.infolist():
                    if info.file_size < 0 or ".." in info.filename or info.filename.startswith("/"):
                        return False
                    total_uncompressed += info.file_size
                    if total_uncompressed > 50 * 1024 * 1024:
                        return False
            return True
        except (zipfile.BadZipFile, OSError, ValueError):
            return False
    if e == ".csv":
        if b"\x00" in data[:4096]:
            return False
        try:
            data.decode("utf-8-sig")
            return True
        except UnicodeDecodeError:
            return False
    return False


def sanitize_and_reencode_image(data: bytes, ext: str) -> Tuple[Optional[bytes], Optional[str]]:
    """
    Validate a raster image against Pillow decompression-bomb limits and re-encode
    it cleanly so all EXIF, GPS, ICC, and trailing polyglot bytes are stripped.
    """
    e = (ext or "").lower().strip()
    if e not in (".jpg", ".jpeg", ".png", ".webp"):
        return data, None
    if _PILImage is None:
        return data, None
    try:
        with _PILImage.open(io.BytesIO(data)) as img:
            img.load()
            if _PILImageOps is not None:
                try:
                    img = _PILImageOps.exif_transpose(img)
                except (OSError, ValueError, TypeError):
                    pass
            # Copy pixel data into a clean Image object (strips all EXIF/info metadata)
            if e in (".jpg", ".jpeg"):
                if img.mode not in ("RGB", "L"):
                    img = img.convert("RGB")
                clean = _PILImage.new(img.mode, img.size)
                clean.putdata(list(img.getdata()))
                out = io.BytesIO()
                clean.save(out, format="JPEG", quality=88, optimize=True)
                return out.getvalue(), None
            if e == ".png":
                mode = "RGBA" if img.mode in ("RGBA", "LA", "P") else "RGB"
                conv = img.convert(mode)
                clean = _PILImage.new(conv.mode, conv.size)
                clean.putdata(list(conv.getdata()))
                out = io.BytesIO()
                clean.save(out, format="PNG", optimize=True)
                return out.getvalue(), None
            if e == ".webp":
                mode = "RGBA" if img.mode in ("RGBA", "LA", "P") else "RGB"
                conv = img.convert(mode)
                clean = _PILImage.new(conv.mode, conv.size)
                clean.putdata(list(conv.getdata()))
                out = io.BytesIO()
                clean.save(out, format="WEBP", quality=88)
                return out.getvalue(), None
    except _PILImage.DecompressionBombError:
        return None, "Uploaded image exceeds safe pixel dimensions (decompression bomb blocked)."
    except (OSError, ValueError, TypeError) as exc:
        _sec_log.warning("Image sanitization rejected upload (%s): %s", e, exc)
        return None, "Uploaded image is corrupted or unreadable."
    return data, None


def clear_expired_security_records() -> Dict[str, int]:
    """Purge expired OTP codes, rate-limit windows, and expired brute-force lockout rows."""
    now_ts = time.time()
    conn = get_db_connection()
    try:
        c1 = conn.execute("DELETE FROM otp_codes WHERE expires_ts < ? OR consumed = 1", (now_ts - 300,))
        c2 = conn.execute(
            "DELETE FROM auth_rate_limits WHERE (locked_until_ts > 0 AND locked_until_ts < ?) "
            "OR (locked_until_ts = 0 AND first_attempt_ts < ?)",
            (now_ts, now_ts - 7200.0),
        )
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
    safe = secure_filename(os.path.basename(filename or ""))
    if not safe:
        return None
    real_base = os.path.realpath(base_dir)
    real_target = os.path.realpath(os.path.join(real_base, safe))
    if not (real_target == real_base or real_target.startswith(real_base + os.sep)):
        return None
    return real_target


def _max_lockout_seconds() -> int:
    sec = load_secrets()
    raw = (os.environ.get("BRUTEFORCE_MAX_LOCKOUT_SECONDS") or sec.get("BRUTEFORCE_MAX_LOCKOUT_SECONDS") or "900").strip()
    try:
        return max(120, min(86400, int(raw)))
    except ValueError:
        return 900


MAX_LOCKOUT_SECONDS = 900  # Default upper cap; dynamically honored via _max_lockout_seconds()

_REDIS_CLIENT: Any = None
_REDIS_CHECKED = False


def _get_redis_client() -> Any:
    """Optional Redis client hook when REDIS_URL is configured for multi-node scaling."""
    global _REDIS_CLIENT, _REDIS_CHECKED
    if _REDIS_CHECKED:
        return _REDIS_CLIENT
    _REDIS_CHECKED = True
    url = (os.environ.get("REDIS_URL") or "").strip()
    if not url:
        return None
    try:
        import redis  # type: ignore[import-not-found]

        _REDIS_CLIENT = redis.from_url(url, socket_connect_timeout=1.5, socket_timeout=1.5)
    except (ImportError, OSError, ValueError) as exc:
        _sec_log.warning("REDIS_URL set but Redis unavailable; falling back to SQLite rate limits: %s", exc)
        _REDIS_CLIENT = None
    return _REDIS_CLIENT


def is_rate_limited_with_remaining(scope: str, max_attempts: int = 20, window_sec: int = 120) -> Tuple[bool, int]:
    """SQLite-backed (with optional Redis hook) rate limiter returning `(is_limited, remaining_seconds)`."""
    win = max(10, min(3600, int(window_sec or 120)))
    remote = request.remote_addr or "local"
    scope_key = f"rl:{scope}:{remote}"
    now_ts = time.time()

    rcli = _get_redis_client()
    if rcli is not None:
        try:
            pipe = rcli.pipeline()
            pipe.incr(scope_key)
            pipe.ttl(scope_key)
            cnt, ttl_val = pipe.execute()
            if int(cnt) == 1 or int(ttl_val) < 0:
                rcli.expire(scope_key, win)
                ttl_val = win
            if int(cnt) > max_attempts:
                return True, max(1, min(win, int(ttl_val)))
            return False, 0
        except OSError as exc:
            _sec_log.warning("Redis rate-limit error, using SQLite fallback: %s", exc)

    now_str = now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")
    conn = get_db_connection()
    try:
        row = conn.execute(
            "SELECT attempts, first_attempt_ts FROM auth_rate_limits WHERE scope_key = ?",
            (scope_key,),
        ).fetchone()
        if row and (now_ts - float(row["first_attempt_ts"] or 0.0)) < win:
            attempts = int(row["attempts"] or 0)
            first_ts = float(row["first_attempt_ts"] or now_ts)
            if attempts >= max_attempts:
                rem = max(1, min(win, int(win - (now_ts - first_ts))))
                return True, rem
            attempts += 1
        else:
            attempts = 1
            first_ts = now_ts
        conn.execute(
            """
            INSERT INTO auth_rate_limits (scope_key, attempts, first_attempt_ts, locked_until_ts, updated_at)
            VALUES (?, ?, ?, 0, ?)
            ON CONFLICT(scope_key) DO UPDATE SET
                attempts = excluded.attempts,
                first_attempt_ts = excluded.first_attempt_ts,
                locked_until_ts = 0,
                updated_at = excluded.updated_at
            """,
            (scope_key, attempts, first_ts, now_str),
        )
        conn.commit()
        return False, 0
    except sqlite3.Error as exc:
        _sec_log.warning("SQLite rate-limit error for %s: %s", scope_key, exc)
        bucket = [t for t in _RATE_BUCKETS.get(scope_key, []) if now_ts - t < win]
        if len(bucket) >= max_attempts:
            _RATE_BUCKETS[scope_key] = bucket
            return True, max(1, min(win, int(win - (now_ts - bucket[0]))))
        bucket.append(now_ts)
        _RATE_BUCKETS[scope_key] = bucket
        return False, 0
    finally:
        conn.close()


def is_rate_limited(scope: str, max_attempts: int = 20, window_sec: int = 120) -> bool:
    limited, _ = is_rate_limited_with_remaining(scope, max_attempts=max_attempts, window_sec=window_sec)
    return limited


def _bruteforce_keys(scope: str, identifier: str) -> Tuple[str, str]:
    ident = (identifier or "").strip().lower()
    ip_key = f"{scope}:{ident}:{request.remote_addr or 'local'}"
    acct_key = f"{scope}:acct:{ident}"
    return ip_key, acct_key


def check_bruteforce_lock(scope: str, identifier: str) -> Tuple[bool, int]:
    """Check both IP+identifier and account-level brute-force lockouts."""
    ip_key, acct_key = _bruteforce_keys(scope, identifier)
    cap = _max_lockout_seconds()
    now_ts = time.time()
    conn = get_db_connection()
    try:
        rows = conn.execute(
            "SELECT locked_until_ts FROM auth_rate_limits WHERE scope_key IN (?, ?)",
            (ip_key, acct_key),
        ).fetchall()
        max_rem = 0
        for row in rows:
            rem = int(float(row["locked_until_ts"] or 0.0) - now_ts)
            if rem > max_rem:
                max_rem = rem
        if max_rem <= 0:
            return False, 0
        return True, min(max_rem, cap)
    finally:
        conn.close()


def _upsert_bruteforce_key(
    conn: Any,
    key: str,
    max_att: int,
    base_lock: int,
    cap_lock: int,
    now_ts: float,
    now_str: str,
) -> Tuple[bool, int, int]:
    row = conn.execute(
        "SELECT attempts, first_attempt_ts, locked_until_ts FROM auth_rate_limits WHERE scope_key = ?",
        (key,),
    ).fetchone()
    attempts = 1
    first_ts = now_ts
    # Keep rolling window wide enough (at least 15m or cap_lock) so exponential backoff escalates
    window = max(900, cap_lock)
    if row and (now_ts - float(row["first_attempt_ts"] or 0.0)) <= window:
        attempts = int(row["attempts"] or 0) + 1
        first_ts = float(row["first_attempt_ts"] or now_ts)

    locked_until = 0.0
    eff_lock = base_lock
    if attempts >= max_att:
        # Exponential backoff: tier 1 = base_lock, tier 2 = 2x, tier 3 = 4x ... up to cap_lock
        over = max(0, attempts - max_att)
        eff_lock = min(cap_lock, int(base_lock * (2 ** min(over, 6))))
        locked_until = now_ts + eff_lock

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
    return locked_until > now_ts, max(0, max_att - attempts), eff_lock


def record_bruteforce_failure(scope: str, identifier: str) -> Tuple[bool, int, int]:
    """Record failed auth for BOTH IP+identifier and account-level lockout with exponential backoff."""
    sec = load_secrets()
    max_att = max(3, int(sec.get("BRUTEFORCE_MAX_ATTEMPTS", "5") or 5))
    cap_lock = _max_lockout_seconds()
    raw_base = int(sec.get("BRUTEFORCE_LOCKOUT_SECONDS", "120") or 120)
    base_lock = max(30, min(cap_lock, raw_base))
    ip_key, acct_key = _bruteforce_keys(scope, identifier)
    now_ts = time.time()
    now_str = now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")
    conn = get_db_connection()
    try:
        ip_locked, ip_rem_att, ip_lock_sec = _upsert_bruteforce_key(
            conn, ip_key, max_att, base_lock, cap_lock, now_ts, now_str
        )
        # Account-level lockout triggers slightly higher threshold (max_att * 2) to resist distributed IP spray
        acct_locked, acct_rem_att, acct_lock_sec = _upsert_bruteforce_key(
            conn, acct_key, max_att * 2, base_lock, cap_lock, now_ts, now_str
        )
        conn.commit()
        return (
            bool(ip_locked or acct_locked),
            min(ip_rem_att, acct_rem_att),
            max(ip_lock_sec, acct_lock_sec) if (ip_locked or acct_locked) else base_lock,
        )
    finally:
        conn.close()


def clear_bruteforce_failures(scope: str, identifier: str) -> None:
    ip_key, acct_key = _bruteforce_keys(scope, identifier)
    conn = get_db_connection()
    try:
        conn.execute("DELETE FROM auth_rate_limits WHERE scope_key IN (?, ?)", (ip_key, acct_key))
        conn.commit()
    finally:
        conn.close()


# ------------------------------------------------------------------------------
# Web Browser Sessions (Strict Role Isolation + Inactivity Timeout)
# ------------------------------------------------------------------------------
def _infer_route_role() -> Optional[str]:
    """Infer target role strictly from request path prefix (never from Referer, query, or JSON body)."""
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
    return None


def _session_tuple_for_role(role: str) -> Tuple[Optional[str], Optional[int], Optional[str], Optional[str], Optional[str]]:
    if role == "admin" and session.get("admin_logged_in") and session.get("admin_id"):
        return ("admin", int(session["admin_id"]), "admin_session_token", "admin_last_activity", "admins")
    if role == "teacher" and session.get("teacher_id"):
        return ("teacher", int(session["teacher_id"]), "teacher_session_token", "teacher_last_activity", "teachers")
    if role in ("student", "pending_student"):
        if session.get("student_id") and role == "student":
            return ("student", int(session["student_id"]), "student_session_token", "student_last_activity", "students")
        if session.get("pending_reg_id") and not session.get("student_id"):
            return ("pending_student", int(session["pending_reg_id"]), None, "student_last_activity", None)
    if role == "developer" and session.get("developer_logged_in") and session.get("developer_id"):
        return ("developer", int(session["developer_id"]), "developer_session_token", "developer_last_activity", "developers")
    return (None, None, None, None, None)


def get_active_web_session(preferred_role: Optional[str] = None) -> Tuple[Optional[str], Optional[int], Optional[str], Optional[str], Optional[str]]:
    """
    Route-aware multi-role browser session resolver.
    Pending student applicants strictly return role='pending_student' (NEVER 'student').
    """
    target = (preferred_role or _infer_route_role() or "").strip().lower()
    if target in ("admin", "teacher", "student", "pending_student", "developer"):
        hit = _session_tuple_for_role(target)
        if hit[0]:
            return hit
    for fallback in ("admin", "teacher", "student", "developer"):
        hit = _session_tuple_for_role(fallback)
        if hit[0]:
            return hit
    return (None, None, None, None, None)


def has_any_other_web_role(except_role: str = "") -> bool:
    norm_ex = "student" if except_role == "pending_student" else except_role
    for r in ("admin", "teacher", "student", "developer"):
        if r != norm_ex and _session_tuple_for_role(r)[0]:
            return True
    return False


def clear_web_role_session(role: str) -> None:
    norm_role = "student" if role == "pending_student" else role
    sid = str(session.get(f"{norm_role}_sid") or "")
    if sid:
        try:
            from app.core.sessions import revoke_server_session

            revoke_server_session(sid)
        except (ImportError, sqlite3.Error) as exc:
            _sec_log.warning("Failed revoking server session %s: %s", sid, exc)
    prefixes = {
        "admin": ("admin_logged_in", "admin_id", "admin_username", "admin_name", "admin_session_token", "admin_last_activity", "admin_sid", "admin_tab_id", "pending_admin_mfa", "emergency_grant_uid", "emergency_grant_exp"),
        "teacher": ("teacher_id", "teacher_username", "teacher_name", "teacher_session_token", "teacher_last_activity", "teacher_sid", "teacher_tab_id", "teacher_pending"),
        "student": ("student_id", "student_username", "student_name", "student_session_token", "student_last_activity", "student_sid", "student_tab_id", "student_pending", "pending_reg_id"),
        "developer": ("developer_logged_in", "developer_id", "developer_username", "developer_name", "developer_session_token", "developer_last_activity", "developer_sid", "developer_tab_id", "dev_logs_unlocked"),
    }
    for k in prefixes.get(norm_role, ()):
        session.pop(k, None)


_TABLE_TO_ROLE = {v: k for k, v in ROLE_TABLE_MAP.items()}


def check_other_device_login_cooldown(
    role: str,
    user_row: Dict[str, Any],
    *,
    confirm_flag: bool = False,
    client_tab_id: str = "",
    now_ts: Optional[float] = None,
) -> Optional[Dict[str, Any]]:
    """
    Enforce 2-minute (configurable `OTHER_DEVICE_LOGIN_WAIT_SEC`, default 120s) cooldown
    for ALL roles (`admin`, `teacher`, `student`, `developer`) when an account is already
    actively logged in on another device, browser, or tab:
      - If no active session token exists -> allow immediately.
      - If >= 2 minutes have elapsed since the other session's `active_session_last_seen` ->
        allow immediately (closes stale/abandoned session without making user wait 10 minutes).
      - If same browser AND same tab (`own_tok == existing_tok` and matching `tab_id`) -> allow.
      - Otherwise (active within 2 minutes on another tab, browser, or device) -> return
        pending takeover payload with strict `unlock_at` timestamp (2-min countdown).
    """
    import math
    from app.config.settings import get_institute_config

    existing_tok = str(user_row.get("active_session_token") or "").strip()
    if not existing_tok or confirm_flag:
        return None

    cfg = get_institute_config()
    wait_sec = int(cfg.get("OTHER_DEVICE_LOGIN_WAIT_SEC", 120))
    if wait_sec <= 0:
        return None

    now = float(now_ts if now_ts is not None else time.time())
    last_seen = float(user_row.get("active_session_last_seen") or 0.0)
    elapsed = max(0.0, now - last_seen) if last_seen > 0 else 0.0

    # Once >= 2 minutes have elapsed since the other session's last activity, allow login cleanly
    if last_seen > 0 and elapsed >= wait_sec:
        return None

    tok_key = f"{role}_session_token"
    own_tok = str(session.get(tok_key) or "").strip()
    sub_tab = (client_tab_id or "").strip()[:64]
    saved_tab = str(session.get(f"{role}_tab_id") or "").strip()[:64]
    if own_tok and hmac.compare_digest(existing_tok, own_tok):
        # Same browser & same tab -> allow; different tab of same browser -> enforce 2-min cooldown
        if not sub_tab or not saved_tab or hmac.compare_digest(sub_tab, saved_tab):
            return None

    rem_wait = max(1, min(wait_sec, int(math.ceil(wait_sec - elapsed)))) if last_seen > 0 else wait_sec
    unlock_at = now + rem_wait
    disp = str(user_row.get("full_name") or user_row.get("name") or user_row.get("username") or role.title())
    mins, secs = divmod(rem_wait, 60)
    return {
        "role": role,
        "user_id": int(user_row["id"]),
        "username": str(user_row.get("username") or ""),
        "display_name": disp,
        "token": py_secrets.token_urlsafe(24),
        "unlock_at": unlock_at,
        "wait_seconds": rem_wait,
        "remaining_wait": rem_wait,
        "client_tab_id": sub_tab,
        "exp": unlock_at + 300.0,
        "message": (
            f"This {role.title()} account ({disp}) is currently active on another tab, browser, or device. "
            f"You can sign in here after the 2-minute cooldown ({mins:02d}:{secs:02d} remaining), "
            f"which will safely close the other session."
        ),
    }


def issue_web_session_token(table: str, user_id: int) -> str:
    if table not in ROLE_TABLE_MAP.values():
        raise ValueError(f"Invalid session table: {table}")
    token = py_secrets.token_urlsafe(32)
    now_ts = time.time()
    conn = get_db_connection()
    try:
        conn.execute(
            f"UPDATE {table} SET active_session_token = ?, active_session_last_seen = ? WHERE id = ?",  # nosec B608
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
        sid = create_server_session(role, int(user_id), ip_addr=ip, user_agent=ua, revoke_others=True)
        session[f"{role}_sid"] = sid
    return token


def touch_web_session_activity(table: str, user_id: int, now_ts: Optional[float] = None) -> None:
    if table not in ROLE_TABLE_MAP.values():
        return
    ts = float(now_ts if now_ts is not None else time.time())
    conn = get_db_connection()
    try:
        conn.execute(f"UPDATE {table} SET active_session_last_seen = ? WHERE id = ?", (ts, int(user_id)))  # nosec B608
        conn.commit()
    except sqlite3.Error as exc:
        _sec_log.warning("touch_web_session_activity error (%s/%s): %s", table, user_id, exc)
    finally:
        conn.close()


def clear_web_db_token(table: str, user_id: int) -> None:
    if table not in ROLE_TABLE_MAP.values():
        return
    conn = get_db_connection()
    try:
        conn.execute(
            f"UPDATE {table} SET active_session_token = '', active_session_last_seen = 0 WHERE id = ?",  # nosec B608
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
        except (ImportError, sqlite3.Error) as exc:
            _sec_log.warning("clear_web_db_token revoke failed (%s/%s): %s", role, user_id, exc)


def get_actor_label(role: str) -> Tuple[str, str]:
    if role == "admin":
        return (session.get("admin_name") or session.get("admin_username") or "Admin", "Admin")
    if role == "teacher":
        return (session.get("teacher_name") or session.get("teacher_username") or "Teacher", "Teacher")
    if role == "developer":
        return (session.get("developer_name") or session.get("developer_username") or "Developer", "Developer")
    if role == "pending_student":
        return (session.get("student_name") or "Applicant", "Pending Student")
    return (session.get("student_name") or "Student", "Student")


# ------------------------------------------------------------------------------
# Signed Public Verification Tokens (Receipts, Admit Cards & Exam Media)
# ------------------------------------------------------------------------------
def generate_verify_token(prefix: str, entity_id: int) -> str:
    """Generate a compact, unforgeable HMAC-SHA256 verification token stored with the entity."""
    sec = resolve_flask_secret_key().encode("utf-8")
    nonce = py_secrets.token_hex(4)
    msg = f"{prefix.upper()}:{int(entity_id)}:{nonce}".encode("utf-8")
    sig = hmac.new(sec, msg, hashlib.sha256).hexdigest()[:12].upper()
    return f"{prefix.upper()}-{int(entity_id)}-{nonce.upper()}-{sig}"


def sign_exam_media_url(filename: str, ttl_sec: int = 3600) -> str:
    """Return a short-lived HMAC-signed `/exam-media/<filename>?exp=...&sig=...` URL."""
    clean = os.path.basename(str(filename or "").strip())
    exp = int(time.time()) + max(60, int(ttl_sec))
    sec = resolve_flask_secret_key().encode("utf-8")
    sig = hmac.new(sec, f"exam-media:{clean}:{exp}".encode("utf-8"), hashlib.sha256).hexdigest()[:24]
    return f"/exam-media/{clean}?{urlencode({'exp': exp, 'sig': sig})}"


def verify_exam_media_signature(filename: str, exp_raw: str, sig: str) -> bool:
    """Verify a short-lived HMAC signature on `/exam-media/<filename>`."""
    clean = os.path.basename(str(filename or "").strip())
    if not clean or not exp_raw or not sig:
        return False
    try:
        exp = int(exp_raw)
    except (TypeError, ValueError):
        return False
    if exp < int(time.time()):
        return False
    sec = resolve_flask_secret_key().encode("utf-8")
    expected = hmac.new(sec, f"exam-media:{clean}:{exp}".encode("utf-8"), hashlib.sha256).hexdigest()[:24]
    return hmac.compare_digest(expected, str(sig).strip())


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
                if role == "pending_student":
                    return redirect(url_for("student.application_status"))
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
    """Restrict access strictly to approved students (`session['student_id']`). Pending applicants are blocked."""
    @wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        if session.get("student_id"):
            return fn(*args, **kwargs)
        if session.get("pending_reg_id"):
            msg = "This feature is available only after your admission is approved."
            if is_api_request():
                return jsonify({"ok": False, "data": None, "error": msg}), 403
            flash(msg, "info")
            return redirect(url_for("student.application_status"))
        if is_api_request():
            return jsonify({"ok": False, "data": None, "error": "Student authentication required."}), 401
        flash("Please sign in as Student.", "warning")
        return redirect(url_for("public.portal_home", role="student"))
    return wrapper


def pending_student_or_student_required(fn: Callable) -> Callable:
    """Allow either an approved student OR a pending admission applicant (solely for status/doc upload)."""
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
