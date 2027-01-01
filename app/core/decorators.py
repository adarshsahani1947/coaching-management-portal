"""
AS Institute Portal — Unified, Request-Scoped Route Decorators
(`app/core/decorators.py`)

Eliminates duplicated auth, role, permission, feature-flag, rate-limit,
validation, and audit boilerplate across blueprints without redundant DB queries.
"""

from __future__ import annotations

from functools import wraps
from typing import Any, Callable, Dict

from flask import flash, g, jsonify, redirect, request, session, url_for

from app.core.features import is_feature_enabled
from app.core.security import (
    get_active_web_session,
    is_api_request,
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
        if role in ("admin", "developer", "teacher", "student"):
            cached_status = getattr(g, "_as_session_status", None)
            if cached_status is None:
                conn = get_db_connection()
                try:
                    row = conn.execute(f"SELECT status FROM {tbl} WHERE id = ?", (int(uid),)).fetchone()  # nosec B608
                except Exception:
                    row = None
                finally:
                    conn.close()
                if not row:
                    g._as_auth_ctx = ctx
                    return ctx
                cached_status = str(row["status"] if row["status"] is not None else "Active")
                g._as_session_status = cached_status
            allowed_statuses = ("Active", "Pending") if role == "student" else ("Active",)
            if cached_status not in allowed_statuses:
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


def _get_cached_admin_row(admin_id: int) -> Dict[str, Any]:
    """Load and cache the authenticated admin row on `flask.g` once per request."""
    cached = getattr(g, "_as_admin_row", None)
    if cached is not None and int(cached.get("id") or 0) == int(admin_id):
        return cached
    conn = get_db_connection()
    try:
        row = conn.execute("SELECT * FROM admins WHERE id = ?", (int(admin_id),)).fetchone()
    except Exception:
        row = None
    finally:
        conn.close()
    admin_row = dict(row) if row else {}
    g._as_admin_row = admin_row
    return admin_row


def admin_permission_required(permission: str) -> Callable:
    """Enforce granular sub-admin RBAC permission from `app.core.policies`."""
    from app.core.policies import admin_has_permission

    def decorator(fn: Callable) -> Callable:
        @wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            ctx = _resolve_request_context()
            if not ctx["authenticated"]:
                return _deny_unauthenticated("admin")
            if ctx["role"] != "admin":
                return _deny_forbidden("Administrator access required.", role=ctx["role"])
            admin_row = _get_cached_admin_row(int(ctx["user_id"]))
            if not admin_has_permission(admin_row, permission):
                return _deny_forbidden(
                    f"Your admin role lacks the '{permission.replace('_', ' ')}' permission.",
                    role="admin",
                )
            return fn(*args, **kwargs)
        return wrapper
    return decorator
