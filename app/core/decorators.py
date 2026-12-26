"""
AS Institute Portal — Unified, Request-Scoped Route Decorators
(`app/core/decorators.py`)

Eliminates duplicated auth, role, permission, feature-flag, rate-limit,
validation, and audit boilerplate across blueprints without redundant DB queries.
"""

from __future__ import annotations

from functools import wraps
from typing import Any, Callable, Dict, Iterable, Optional, Sequence, Tuple

from flask import flash, g, jsonify, redirect, request, session, url_for

from app.core.audit.service import record_audit_event
from app.core.features import is_feature_enabled
from app.core.security import (
    ROLE_TABLE_MAP,
    get_active_web_session,
    is_api_request,
    is_rate_limited,
    is_safe_redirect,
    verify_csrf_for_request,
)
from app.database.schema import get_db_connection


def _resolve_request_context() -> Dict[str, Any]:
    """Resolve and cache authenticated actor on `flask.g` once per request."""
    cached = getattr(g, "_as_auth_ctx", None)
    if cached is not None:
        return cached

    ctx: Dict[str, Any] = {"authenticated": False, "role": "", "user_id": None, "name": "", "via": "", "user": None}

    # Check multi-role Web session (student, teacher, admin, developer)
    role, uid, _, _, tbl = get_active_web_session()
    if role and uid and tbl:
        if role == "teacher" and session.get("teacher_pending"):
            g._as_auth_ctx = ctx
            return ctx
        name = str(
            session.get(f"{role}_name")
            or session.get(f"{role}_username")
            or role.title()
        )
        ctx = {"authenticated": True, "role": role, "user_id": int(uid), "name": name, "via": "web", "user": None}

    g._as_auth_ctx = ctx
    return ctx


def get_current_actor() -> Dict[str, Any]:
    return _resolve_request_context()


def _deny_unauthenticated(preferred_role: str = "student") -> Any:
    if is_api_request():
        return jsonify({"ok": False, "data": None, "error": "Authentication required."}), 401
    flash("Please sign in to access this page.", "warning")
    if preferred_role == "developer":
        return redirect(url_for("developer.developer_login"))
    return redirect(url_for("public.portal_home", role=preferred_role))


def _deny_forbidden(message: str = "You do not have permission to perform this action.", role: str = "") -> Any:
    if is_api_request():
        return jsonify({"ok": False, "data": None, "error": message}), 403
    flash(message, "danger")
    if role == "admin":
        return redirect(url_for("admin.admin_dashboard"))
    if role == "teacher":
        return redirect(url_for("teacher.teacher_dashboard"))
    if role == "student":
        return redirect(url_for("student.student_dashboard"))
    if role == "developer":
        return redirect(url_for("developer.developer_console"))
    return redirect(url_for("public.portal_home"))


def login_required(fn: Callable) -> Callable:
    @wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        ctx = _resolve_request_context()
        if not ctx["authenticated"]:
            return _deny_unauthenticated()
        return fn(*args, **kwargs)
    return wrapper


def roles_required(*roles: str) -> Callable:
    allowed = {r.strip().lower() for r in roles}

    def decorator(fn: Callable) -> Callable:
        @wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            ctx = _resolve_request_context()
            if not ctx["authenticated"]:
                hint = next(iter(allowed), "student")
                return _deny_unauthenticated(hint)
            if ctx["role"] not in allowed:
                return _deny_forbidden(
                    f"Access restricted to roles: {', '.join(sorted(allowed))}.",
                    role=ctx["role"],
                )
            if ctx["via"] == "web" and request.path.startswith("/api/v1/") and request.method in ("POST", "PUT", "PATCH", "DELETE"):
                if not verify_csrf_for_request():
                    return jsonify({"ok": False, "data": None, "error": "Invalid or missing CSRF token."}), 400
            return fn(*args, **kwargs)
        return wrapper
    return decorator


def permission_required(perm_flag: str) -> Callable:
    """Enforce fine-grained teacher/role permission columns loaded once per request."""
    def decorator(fn: Callable) -> Callable:
        @wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            ctx = _resolve_request_context()
            if not ctx["authenticated"]:
                return _deny_unauthenticated()
            if ctx["role"] == "admin":
                return fn(*args, **kwargs)
            if ctx["role"] != "teacher":
                return _deny_forbidden("Insufficient permissions for this operation.", role=ctx["role"])
            perms = getattr(g, "_as_teacher_perms", None)
            if perms is None:
                conn = get_db_connection()
                try:
                    row = conn.execute("SELECT * FROM teachers WHERE id = ?", (ctx["user_id"],)).fetchone()
                    perms = dict(row) if row else {}
                finally:
                    conn.close()
                g._as_teacher_perms = perms
            if int(perms.get(perm_flag) or 0) != 1:
                return _deny_forbidden(f"Permission '{perm_flag}' is disabled for your account.", role="teacher")
            return fn(*args, **kwargs)
        return wrapper
    return decorator


def feature_required(flag_key: str) -> Callable:
    """Enforce Admin Control Center feature flag at the backend route/API level."""
    def decorator(fn: Callable) -> Callable:
        @wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            ctx = _resolve_request_context()
            role = ctx["role"] if ctx["authenticated"] else None
            if not is_feature_enabled(flag_key, role=role):
                msg = f"The '{flag_key.replace('_', ' ')}' feature is currently disabled by Institute Administration."
                if is_api_request():
                    return jsonify({"ok": False, "data": None, "error": msg, "feature_disabled": flag_key}), 403
                flash(msg, "warning")
                return redirect(url_for("public.portal_home"))
            return fn(*args, **kwargs)
        return wrapper
    return decorator


def rate_limit(scope: str, *, max_attempts: int = 30, window_sec: int = 300) -> Callable:
    def decorator(fn: Callable) -> Callable:
        @wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            if is_rate_limited(scope, max_attempts=max_attempts, window_sec=window_sec):
                if is_api_request():
                    return jsonify({"ok": False, "data": None, "error": "Too many requests. Please try again shortly."}), 429
                flash("Too many requests. Please wait a few minutes and try again.", "warning")
                ref = request.referrer or url_for("public.portal_home")
                return redirect(ref if is_safe_redirect(ref) else url_for("public.portal_home"))
            return fn(*args, **kwargs)
        return wrapper
    return decorator


def validate_request(required_fields: Sequence[str] = (), *, json_only: bool = False) -> Callable:
    """Validate required fields on JSON or form request payloads cleanly."""
    def decorator(fn: Callable) -> Callable:
        @wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            if json_only and not request.is_json:
                return jsonify({"ok": False, "error": "Expected application/json payload."}), 415
            payload = (request.get_json(silent=True) or {}) if request.is_json else request.form
            missing = [f for f in required_fields if str(payload.get(f) or "").strip() == ""]
            if missing:
                msg = f"Missing required field(s): {', '.join(missing)}"
                if is_api_request():
                    return jsonify({"ok": False, "data": None, "error": msg}), 400
                flash(msg, "danger")
                ref = request.referrer or url_for("public.portal_home")
                return redirect(ref if is_safe_redirect(ref) else url_for("public.portal_home"))
            return fn(*args, **kwargs)
        return wrapper
    return decorator


def audit_action(event_type: str, *, target_type: str = "") -> Callable:
    """Automatically emit an audit log record after successful state-changing execution."""
    def decorator(fn: Callable) -> Callable:
        @wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            resp = fn(*args, **kwargs)
            status_code = resp[1] if isinstance(resp, tuple) and len(resp) > 1 and isinstance(resp[1], int) else getattr(resp, "status_code", 200)
            if status_code < 400:
                ctx = _resolve_request_context()
                target_id = kwargs.get("student_id") or kwargs.get("id") or kwargs.get("exam_id") or kwargs.get("flag_key") or ""
                record_audit_event(
                    event_type,
                    actor_role=ctx["role"] or "guest",
                    actor_id=ctx["user_id"],
                    actor_name=ctx["name"],
                    target_type=target_type,
                    target_id=target_id,
                    summary=f"{request.method} {request.path} -> HTTP {status_code}",
                )
            return resp
        return wrapper
    return decorator
