"""
Coaching Management Portal — Platform Audit Extensions Blueprint
(`core/routes/platform_extensions.py`)

Adds without removing or altering any legacy route:
  - /admin/appearance (GET/POST): Admin/Developer allowlisted Theme Customizer
  - /api/appearance/preference (POST): User-level appearance preference override
  - /api/session-status (GET): Authoritative server-side session status & IST expiry
  - /api/geo/cascade (GET): Bihar Rural/Urban address hierarchy JSON
  - Canonical informative URL aliases: /dashboard, /admin/settings, /admin/examinations,
    /teacher/batches
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional, Tuple

from flask import Blueprint, flash, jsonify, redirect, render_template, request, session, url_for

from app.modules.administration.theme_appearance_service import (
    ALLOWED_FONTS,
    ALLOWED_PRESETS,
    ALLOWED_RADII,
    ALLOWED_SIDEBAR_STATES,
    ALLOWED_SPACING,
    ALLOWED_THEME_MODES,
    get_effective_appearance,
    get_institute_appearance,
    get_user_appearance_raw,
    save_institute_appearance,
    save_user_appearance,
)
from app.core.india_geography_data import get_geo_cascade_dict
from app.core.authentication.session_tracker import format_ist, get_session_config, validate_and_touch_session

platform_ext_bp = Blueprint("platform_ext", __name__)


def _current_user() -> Tuple[Optional[str], Optional[int]]:
    """Resolve authenticated user strictly via unified multi-role session resolver."""
    from app.core.security import get_active_web_session
    role, uid, _, _, _ = get_active_web_session()
    if role and uid:
        if role == "pending_student":
            return None, None
        if role == "student" and not session.get("student_id"):
            return None, None
        if role == "teacher" and session.get("teacher_pending"):
            return None, None
        return role, int(uid)
    return None, None


def _is_admin_or_dev() -> bool:
    role, uid = _current_user()
    return role in ("admin", "developer") and uid is not None


@platform_ext_bp.route("/dashboard")
def canonical_dashboard() -> Any:
    role, _uid = _current_user()
    if role == "admin":
        return redirect(url_for("admin.admin_dashboard"))
    if role == "developer":
        return redirect(url_for("developer.developer_console"))
    if role == "teacher":
        return redirect(url_for("teacher.teacher_dashboard"))
    if role == "student":
        return redirect(url_for("student.student_dashboard"))
    return redirect(url_for("public.portal_home"))





@platform_ext_bp.route("/admin/theme-settings")
def admin_theme_settings_alias() -> Any:
    return redirect(url_for("platform_ext.admin_appearance"), code=302)


@platform_ext_bp.route("/admin/appearance", methods=["GET", "POST"])
def admin_appearance() -> Any:
    if not _is_admin_or_dev():
        flash("Please sign in as Admin or Developer to manage appearance settings.", "danger")
        return redirect(url_for("public.portal_home"))

    role, uid = _current_user()
    if request.method == "POST":
        actor = f"{role}:{uid}"
        save_institute_appearance(request.form.to_dict(), updated_by=actor)
        from app.core.audit.service import record_audit_event
        record_audit_event(
            "appearance_updated",
            actor_role=role or "admin",
            actor_id=uid,
            actor_name=actor,
            summary="Updated institute appearance settings.",
        )
        flash("Appearance settings saved safely using allowlisted values.", "success")
        return redirect(url_for("platform_ext.admin_appearance"))

    current = get_institute_appearance()
    return render_template(
        "admin/appearance.html",
        appearance=current,
        allowed_modes=ALLOWED_THEME_MODES,
        allowed_presets=ALLOWED_PRESETS,
        allowed_fonts=ALLOWED_FONTS,
        allowed_spacing=ALLOWED_SPACING,
        allowed_sidebar_states=ALLOWED_SIDEBAR_STATES,
        allowed_radii=ALLOWED_RADII,
    )


@platform_ext_bp.route("/api/appearance/preference", methods=["GET", "POST"])
def api_user_appearance_preference() -> Any:
    role, uid = _current_user()
    if not role or not uid:
        return jsonify({"ok": False, "error": "Authentication required."}), 401

    inst = get_institute_appearance()
    allow_override = inst.get("theme_allow_user_override") == "1"

    if request.method == "GET":
        return jsonify({
            "ok": True,
            "allow_override": allow_override,
            "presets": ALLOWED_PRESETS,
            "institute": inst,
            "preference": get_user_appearance_raw(role, uid),
            "effective": get_effective_appearance(role, uid),
        })

    if not allow_override:
        return jsonify({"ok": False, "error": "User-level theme overrides are disabled by Admin."}), 403

    payload = request.get_json(silent=True) or request.form.to_dict() or {}
    saved = save_user_appearance(role, uid, payload)
    eff = get_effective_appearance(role, uid)
    return jsonify({"ok": True, "preference": saved, "effective": eff})


@platform_ext_bp.route("/api/session-status", methods=["GET"])
def api_session_status() -> Any:
    role, uid = _current_user()
    now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if not role or not uid:
        return jsonify({
            "authenticated": False,
            "server_time_utc": now_utc,
            "server_time_ist": format_ist(now_utc),
        }), 200

    cfg = get_session_config()
    sid = session.get(f"{role}_sid") or ""
    if sid:
        from datetime import timedelta
        from app.core.sessions import validate_and_touch_server_session

        ok, reason, remaining = validate_and_touch_server_session(sid, role, int(uid), slide=False)
        if ok:
            exp_utc = (datetime.now(timezone.utc) + timedelta(seconds=remaining)).strftime("%Y-%m-%dT%H:%M:%SZ")
            return jsonify({
                "authenticated": True,
                "role": role,
                "server_time_utc": now_utc,
                "server_time_ist": format_ist(now_utc),
                "expiry_time_utc": exp_utc,
                "expiry_ist": format_ist(exp_utc),
                "remaining_seconds": remaining,
                "warning_seconds": cfg["warning_seconds"],
                "warn": remaining <= cfg["warning_seconds"],
                "tracked": True,
            })
        return jsonify({
            "authenticated": False,
            "reason": reason,
            "server_time_utc": now_utc,
            "server_time_ist": format_ist(now_utc),
        }), 200

    raw_token = session.get("_as_session_token") or ""
    if raw_token:
        status = validate_and_touch_session(raw_token, role, uid, touch=False)
        if status.get("valid"):
            return jsonify({
                "authenticated": True,
                "role": role,
                "server_time_utc": status["server_time_utc"],
                "server_time_ist": format_ist(status["server_time_utc"]),
                "expiry_time_utc": status["expiry_time_utc"],
                "expiry_ist": status["expiry_ist"],
                "remaining_seconds": status["remaining_seconds"],
                "warning_seconds": status["warning_seconds"],
                "warn": status["warn"],
                "ip_address": status["ip_address"],
                "tracked": True,
            })
        return jsonify({
            "authenticated": False,
            "reason": status.get("reason", "invalid"),
            "server_time_utc": now_utc,
        }), 200

    # Legacy session fallback (compatibility with existing browser login cookies)
    return jsonify({
        "authenticated": True,
        "role": role,
        "server_time_utc": now_utc,
        "server_time_ist": format_ist(now_utc),
        "remaining_seconds": cfg["timeout_seconds"],
        "warning_seconds": cfg["warning_seconds"],
        "warn": False,
        "tracked": False,
    })


@platform_ext_bp.route("/api/geo/cascade", methods=["GET"])
def api_geo_cascade() -> Any:
    return jsonify({"ok": True, "geo": get_geo_cascade_dict()})


@platform_ext_bp.route("/api/ui/sidebar-prefs", methods=["GET", "POST"])
def api_ui_sidebar_prefs() -> Any:
    """Persist per-user sidebar customization (collapsed, pinned, hidden, order, collapsedGroups)."""
    import json
    from app.database.schema import db_transaction, get_db_connection

    role, uid = _current_user()
    if not role or not uid:
        return jsonify({"ok": False, "error": "Authentication required."}), 401

    if request.method == "GET":
        conn = get_db_connection()
        try:
            row = conn.execute(
                "SELECT prefs_json FROM user_sidebar_preferences WHERE user_role = ? AND user_id = ?",
                (role, int(uid)),
            ).fetchone()
        finally:
            conn.close()
        prefs = {}
        if row and row["prefs_json"]:
            try:
                prefs = json.loads(row["prefs_json"])
            except Exception:
                prefs = {}
        return jsonify({"ok": True, "prefs": prefs})

    raw = request.get_json(silent=True) or {}
    clean_str_list = lambda val: [str(x)[:64] for x in (val if isinstance(val, list) else [])][:80]
    prefs = {
        "collapsed": bool(raw.get("collapsed", False)),
        "pinned": clean_str_list(raw.get("pinned")),
        "hidden": clean_str_list(raw.get("hidden")),
        "order": clean_str_list(raw.get("order")),
        "collapsedGroups": clean_str_list(raw.get("collapsedGroups")),
    }
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with db_transaction() as conn:
        conn.execute(
            """
            INSERT INTO user_sidebar_preferences (user_role, user_id, prefs_json, updated_at_utc)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(user_role, user_id) DO UPDATE SET
                prefs_json = excluded.prefs_json,
                updated_at_utc = excluded.updated_at_utc
            """,
            (role, int(uid), json.dumps(prefs), now_iso),
        )
    return jsonify({"ok": True, "prefs": prefs})
