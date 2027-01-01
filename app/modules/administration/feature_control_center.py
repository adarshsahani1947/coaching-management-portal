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

from typing import Any, Dict, List

from flask import Blueprint, flash, jsonify, redirect, render_template, request, url_for

from app.config.feature_catalog import FEATURE_FLAG_MAP, POLICY_DEFINITIONS
from app.core.audit.service import record_audit_event
from app.core.authentication.mfa import begin_mfa_enrollment, confirm_mfa_enrollment, disable_mfa, get_mfa_status
from app.core.decorators import admin_permission_required, get_current_actor, roles_required
from app.core.features import get_all_feature_flags, get_feature_flag_history, set_feature_flag
from app.database.schema import get_db_connection, set_setting

control_bp = Blueprint("control_center", __name__)


def _validate_policy_value(spec: Dict[str, Any], raw: Any) -> str:
    import math
    ptype = spec.get("type", "str")
    if ptype == "bool":
        return "1" if str(raw).strip().lower() in ("1", "true", "on", "yes") else "0"
    if ptype == "int":
        try:
            fv = float(raw)
            v = int(fv) if math.isfinite(fv) else int(spec["default"])
        except (TypeError, ValueError, OverflowError):
            v = int(spec["default"])
        return str(max(int(spec.get("min", 0)), min(int(spec.get("max", 99999)), v)))
    if ptype == "float":
        try:
            fv = float(raw)
            v = fv if math.isfinite(fv) else float(spec["default"])
        except (TypeError, ValueError, OverflowError):
            v = float(spec["default"])
        return str(round(max(float(spec.get("min", 0)), min(float(spec.get("max", 99999)), v)), 2))
    if ptype == "choice":
        val = str(raw or spec["default"]).strip()
        return val if val in (spec.get("choices") or []) else str(spec["default"])
    return str(raw or spec["default"]).strip()[:180]


@control_bp.route("/admin/control-center", methods=["GET", "POST"])
@roles_required("admin")
@admin_permission_required("manage_settings")
def admin_control_center() -> Any:
    from urllib.parse import urlsplit
    from app.config.feature_catalog import ALL_ROLES
    from app.core.authentication.mfa import is_mfa_enabled, verify_mfa_challenge
    from app.core.security import is_rate_limited, verify_password

    actor = get_current_actor()
    admin_name = actor["name"]
    admin_id = int(actor["user_id"])
    valid_roles = set(ALL_ROLES)

    if request.method == "POST":
        action = (request.form.get("action") or "save_flags").strip()

        if action == "toggle_single_flag":
            key = (request.form.get("flag_key") or "").strip()
            enabled = request.form.get("enabled") == "1"
            raw_roles = [r.strip().lower() for r in request.form.getlist("allowed_roles")]
            roles = [r for r in raw_roles if r in valid_roles] or None
            if key in FEATURE_FLAG_MAP:
                set_feature_flag(key, enabled, allowed_roles=roles, changed_by=admin_name, changed_role="admin")
                record_audit_event("feature_flag_updated", actor_role="admin", actor_id=admin_id, actor_name=admin_name, target_type="feature_flag", target_id=key, summary=f"Set '{key}' = {enabled}")
                flash(f"Feature '{FEATURE_FLAG_MAP[key]['title']}' {'enabled' if enabled else 'disabled'}.", "success")

        elif action == "save_all_flags":
            for key, meta in FEATURE_FLAG_MAP.items():
                enabled = request.form.get(f"flag_{key}") == "1"
                raw_roles = [r.strip().lower() for r in request.form.getlist(f"roles_{key}")]
                roles = [r for r in raw_roles if r in valid_roles] or list(meta["allowed_roles"])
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
            if is_rate_limited("admin_mfa_confirm", max_attempts=10, window_sec=300):
                flash("Too many MFA confirmation attempts. Please wait a few minutes.", "danger")
                return redirect(url_for("control_center.admin_control_center"))
            code = (request.form.get("totp_code") or "").strip()
            ok, codes, msg = confirm_mfa_enrollment("admin", admin_id, code)
            if ok:
                record_audit_event("admin_mfa_enabled", actor_role="admin", actor_id=admin_id, actor_name=admin_name, summary="Enabled TOTP MFA.")
                return render_template("admin/mfa_setup.html", recovery_codes=codes, msg=msg)
            flash(msg, "danger")

        elif action == "mfa_disable":
            if is_rate_limited("admin_mfa_disable", max_attempts=10, window_sec=300):
                flash("Too many attempts. Please wait a few minutes.", "danger")
                return redirect(url_for("control_center.admin_control_center"))
            cur_pw = (request.form.get("current_password") or "").strip()
            totp_code = (request.form.get("totp_code") or "").strip()
            conn = get_db_connection()
            try:
                arow = conn.execute("SELECT password_hash FROM admins WHERE id = ?", (admin_id,)).fetchone()
            finally:
                conn.close()
            pw_ok = bool(arow and cur_pw and verify_password(arow["password_hash"], cur_pw))
            mfa_on = is_mfa_enabled("admin", admin_id)
            totp_ok = (not mfa_on) or bool(totp_code and verify_mfa_challenge("admin", admin_id, totp_code))
            if not (pw_ok and totp_ok):
                flash("Enter BOTH your current password and a valid 6-digit authenticator/recovery code to disable MFA.", "danger")
                return redirect(url_for("control_center.admin_control_center"))
            disable_mfa("admin", admin_id)
            record_audit_event("admin_mfa_disabled", actor_role="admin", actor_id=admin_id, actor_name=admin_name, summary="Disabled TOTP MFA.")
            flash("MFA disabled for your account.", "warning")

        elif action == "save_ai_provider":
            from app.core.encryption_service import encrypt_sensitive
            from app.modules.ai_assistant.ai_copilot_service import VALID_AI_PROVIDERS
            provider = (request.form.get("ai_provider") or "auto").strip().lower()
            if provider not in VALID_AI_PROVIDERS:
                provider = "auto"
            model = (request.form.get("ai_model") or "").strip()[:120]
            base_url = (request.form.get("ai_base_url") or "").strip()[:240]
            if base_url:
                import ipaddress, os
                parsed_u = urlsplit(base_url)
                host_l = (parsed_u.hostname or "").lower()
                is_https = parsed_u.scheme.lower() == "https" and bool(host_l)
                allow_local = os.environ.get("ALLOW_LOCAL_OLLAMA", "").strip() == "1"
                is_local = allow_local and parsed_u.scheme.lower() == "http" and host_l in ("localhost", "127.0.0.1")
                is_blocked_ip = False
                if host_l and not is_local:
                    try:
                        ip_obj = ipaddress.ip_address(host_l)
                        if not ip_obj.is_global:
                            is_blocked_ip = True
                    except ValueError:
                        if host_l in ("localhost", "localhost.localdomain") or host_l.endswith(".local"):
                            is_blocked_ip = True
                if (not (is_https or is_local)) or is_blocked_ip:
                    flash("Custom AI Base URL must be a public https:// endpoint (localhost requires ALLOW_LOCAL_OLLAMA=1).", "danger")
                    return redirect(url_for("control_center.admin_control_center"))
            google_grounding = "1" if request.form.get("ai_google_grounding") == "1" else "0"
            free_open = "1" if request.form.get("ai_free_open_llm") == "1" else "0"
            raw_key = (request.form.get("ai_api_key") or "").strip()
            clear_key = request.form.get("clear_ai_api_key") == "1"
            conn = get_db_connection()
            try:
                set_setting("ai_provider", provider, updated_by=admin_name, conn=conn)
                set_setting("ai_model", model, updated_by=admin_name, conn=conn)
                set_setting("ai_base_url", base_url, updated_by=admin_name, conn=conn)
                set_setting("ai_google_grounding", google_grounding, updated_by=admin_name, conn=conn)
                set_setting("ai_free_open_llm", free_open, updated_by=admin_name, conn=conn)
                if clear_key:
                    set_setting("ai_api_key_enc", "", updated_by=admin_name, conn=conn)
                elif raw_key:
                    enc_val = encrypt_sensitive(raw_key, purpose="ai_key")
                    set_setting("ai_api_key_enc", enc_val, updated_by=admin_name, conn=conn)
                conn.commit()
            finally:
                conn.close()
            record_audit_event(
                "ai_provider_updated",
                actor_role="admin",
                actor_id=admin_id,
                actor_name=admin_name,
                summary=f"Updated AI provider to '{provider}' (key_updated={bool(raw_key)}, cleared={clear_key}).",
            )
            flash(f"AI Copilot settings saved (provider: {provider}).", "success")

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

    from app.modules.ai_assistant.ai_copilot_service import AI_PROVIDER_PRESETS, get_ai_engine_info
    return render_template(
        "admin/control_center.html",
        grouped_flags=grouped_flags,
        all_roles=ALL_ROLES,
        policies=policies,
        history=history,
        mfa=mfa,
        ai_cfg=get_ai_engine_info(),
        ai_presets=AI_PROVIDER_PRESETS,
    )


@control_bp.route("/api/v1/admin/features", methods=["GET"])
@roles_required("admin", "developer")
def api_list_features() -> Any:
    flags = get_all_feature_flags(bypass_cache=True)
    return jsonify({"ok": True, "data": {"features": list(flags.values()), "history": get_feature_flag_history(20)}, "error": None})


@control_bp.route("/api/v1/admin/features/<flag_key>", methods=["POST", "PATCH"])
@roles_required("admin")
@admin_permission_required("manage_settings")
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
