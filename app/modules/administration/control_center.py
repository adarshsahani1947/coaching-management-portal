"""
AS Institute Portal — Comprehensive Admin Control Center
(`app/modules/administration/control_center.py`)

Features:
  - 26 database-backed, role-scoped, audited feature flags with immutable history.
  - Configurable system policies (upload limit, session timeout, minor threshold,
    attendance warning, late fee fine, exam release policy, AI exam lockout, retention, DPO).
  - Security-critical controls are NEVER exposed as disableable flags.
  - Full REST API (`/api/v1/admin/features` GET/POST) matching web UI enforcement.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List

from flask import Blueprint, flash, jsonify, redirect, render_template, request, url_for

from app.config.feature_catalog import ALL_ROLES, FEATURE_FLAG_MAP, POLICY_DEFINITIONS
from app.core.audit.service import record_audit_event
from app.core.authentication.mfa import begin_mfa_enrollment, confirm_mfa_enrollment, disable_mfa, get_mfa_status
from app.core.decorators import get_current_actor, roles_required
from app.core.features import get_all_feature_flags, get_feature_flag_history, set_feature_flag
from app.database.schema import get_db_connection, get_setting, set_setting

control_bp = Blueprint("control_center", __name__)


def _validate_policy_value(spec: Dict[str, Any], raw: Any) -> str:
    ptype = spec.get("type", "str")
    if ptype == "bool":
        return "1" if str(raw).strip().lower() in ("1", "true", "on", "yes") else "0"
    if ptype == "int":
        try:
            v = int(float(raw))
        except (TypeError, ValueError):
            v = int(spec["default"])
        return str(max(int(spec.get("min", 0)), min(int(spec.get("max", 99999)), v)))
    if ptype == "float":
        try:
            v = float(raw)
        except (TypeError, ValueError):
            v = float(spec["default"])
        return str(round(max(float(spec.get("min", 0)), min(float(spec.get("max", 99999)), v)), 2))
    if ptype == "choice":
        val = str(raw or spec["default"]).strip()
        return val if val in (spec.get("choices") or []) else str(spec["default"])
    return str(raw or spec["default"]).strip()[:180]


@control_bp.route("/admin/control-center", methods=["GET", "POST"])
@roles_required("admin")
def admin_control_center() -> Any:
    actor = get_current_actor()
    admin_name = actor["name"]
    admin_id = int(actor["user_id"])

    if request.method == "POST":
        action = (request.form.get("action") or "save_flags").strip()

        if action == "toggle_single_flag":
            key = (request.form.get("flag_key") or "").strip()
            enabled = request.form.get("enabled") == "1"
            roles = request.form.getlist("allowed_roles") or None
            if key in FEATURE_FLAG_MAP:
                set_feature_flag(key, enabled, allowed_roles=roles, changed_by=admin_name, changed_role="admin")
                record_audit_event("feature_flag_updated", actor_role="admin", actor_id=admin_id, actor_name=admin_name, target_type="feature_flag", target_id=key, summary=f"Set '{key}' = {enabled}")
                flash(f"Feature '{FEATURE_FLAG_MAP[key]['title']}' {'enabled' if enabled else 'disabled'}.", "success")

        elif action == "save_all_flags":
            for key, meta in FEATURE_FLAG_MAP.items():
                enabled = request.form.get(f"flag_{key}") == "1"
                roles = request.form.getlist(f"roles_{key}")
                if not roles:
                    roles = list(meta["allowed_roles"])
                set_feature_flag(key, enabled, allowed_roles=roles, changed_by=admin_name, changed_role="admin")
            record_audit_event("feature_flags_bulk_saved", actor_role="admin", actor_id=admin_id, actor_name=admin_name, summary="Bulk updated control center feature flags.")
            flash("All feature flags saved and applied across Web and API.", "success")

        elif action == "save_policies":
            conn = get_db_connection()
            try:
                for pspec in POLICY_DEFINITIONS:
                    raw = request.form.get(f"policy_{pspec['key']}", pspec["default"])
                    val = _validate_policy_value(pspec, raw)
                    set_setting(pspec["key"], val, updated_by=admin_name, conn=conn)
                conn.commit()
            finally:
                conn.close()
            record_audit_event("policies_updated", actor_role="admin", actor_id=admin_id, actor_name=admin_name, summary="Updated system policies in Admin Control Center.")
            flash("System policies saved safely.", "success")

        elif action == "mfa_start":
            setup = begin_mfa_enrollment("admin", admin_id, admin_name)
            return render_template("admin/mfa_setup.html", setup=setup)

        elif action == "mfa_confirm":
            code = (request.form.get("totp_code") or "").strip()
            ok, codes, msg = confirm_mfa_enrollment("admin", admin_id, code)
            if ok:
                record_audit_event("admin_mfa_enabled", actor_role="admin", actor_id=admin_id, actor_name=admin_name, summary="Enabled TOTP MFA.")
                return render_template("admin/mfa_setup.html", recovery_codes=codes, msg=msg)
            flash(msg, "danger")

        elif action == "mfa_disable":
            disable_mfa("admin", admin_id)
            record_audit_event("admin_mfa_disabled", actor_role="admin", actor_id=admin_id, actor_name=admin_name, summary="Disabled TOTP MFA.")
            flash("MFA disabled for your account.", "warning")

        return redirect(url_for("control_center.admin_control_center"))

    flags = get_all_feature_flags(bypass_cache=True)
    grouped_flags: Dict[str, List[Dict[str, Any]]] = {}
    for spec in flags.values():
        grouped_flags.setdefault(spec["category"], []).append(spec)

    conn = get_db_connection()
    try:
        kv = {
            str(r["setting_key"]): str(r["setting_value"] or "")
            for r in conn.execute("SELECT setting_key, setting_value FROM institute_settings").fetchall()
        }
        policies = []
        for pspec in POLICY_DEFINITIONS:
            item = dict(pspec)
            item["value"] = kv.get(pspec["key"], str(pspec["default"]))
            policies.append(item)
        history = get_feature_flag_history(limit=35, conn=conn)
        mfa = get_mfa_status("admin", admin_id, conn=conn)
    finally:
        conn.close()

    return render_template(
        "admin/control_center.html",
        grouped_flags=grouped_flags,
        all_roles=ALL_ROLES,
        policies=policies,
        history=history,
        mfa=mfa,
    )


@control_bp.route("/api/v1/admin/features", methods=["GET"])
@roles_required("admin", "developer")
def api_list_features() -> Any:
    flags = get_all_feature_flags(bypass_cache=True)
    return jsonify({"ok": True, "data": {"features": list(flags.values()), "history": get_feature_flag_history(20)}, "error": None})


@control_bp.route("/api/v1/admin/features/<flag_key>", methods=["POST", "PATCH"])
@roles_required("admin")
def api_toggle_feature(flag_key: str) -> Any:
    if flag_key not in FEATURE_FLAG_MAP:
        return jsonify({"ok": False, "data": None, "error": f"Unknown feature flag '{flag_key}'."}), 404
    body = request.get_json(silent=True) or {}
    if "enabled" not in body:
        return jsonify({"ok": False, "data": None, "error": "Boolean field 'enabled' is required."}), 400
    actor = get_current_actor()
    updated = set_feature_flag(
        flag_key,
        bool(body["enabled"]),
        allowed_roles=body.get("allowed_roles") if isinstance(body.get("allowed_roles"), list) else None,
        config=body.get("config") if isinstance(body.get("config"), dict) else None,
        changed_by=actor["name"],
        changed_role="admin",
    )
    record_audit_event("feature_flag_updated_api", actor_role="admin", actor_id=actor["user_id"], actor_name=actor["name"], target_type="feature_flag", target_id=flag_key, summary=f"API set '{flag_key}' = {updated['enabled']}")
    return jsonify({"ok": True, "data": updated, "error": None})
