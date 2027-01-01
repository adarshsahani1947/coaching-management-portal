"""
AS Institute Portal — DPDP Act 2023 / Rules 2025 Privacy & Compliance Module
(`app/modules/privacy/routes.py`)

Implements:
  - Versioned Privacy Policy viewer (English & Hindi)
  - Authenticated Data Principal Privacy Center:
      * Purpose-specific consent records & withdrawal
      * Personal-data Access / Correction / Erasure / Grievance requests
      * Personal data export (JSON & ReportLab PDF)
  - Admin Privacy & Grievance Console:
      * Manage DSAR / Grievance queue
      * Manage retention policies
      * Log CERT-In / DPBI breach incidents
      * Review sensitive identity-document access audit trail
"""

from __future__ import annotations

import json
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Dict

from flask import Blueprint, Response, flash, jsonify, redirect, render_template, request, url_for

from app.config.settings import get_institute_config
from app.core.audit.service import record_audit_event
from app.core.decorators import admin_permission_required, feature_required, get_current_actor, login_required, roles_required
from app.database.schema import get_db_connection
from app.services.pagination import PaginationParams, paginate_query, to_template_pager
from app.services.pdf.pdf_reports_service import build_privacy_data_export_pdf

privacy_bp = Blueprint("privacy", __name__)

CONSENT_PURPOSES = [
    ("portal_account", "Core Portal Account & Academic Delivery", "legitimate_service_delivery"),
    ("optional_identity_doc", "Optional Identity Document Retention (Aadhaar / Alt ID)", "consent"),
    ("sms_email_alerts", "Attendance, Fee & Exam Alerts (Email/SMS/Push)", "consent"),
    ("analytics_improvement", "Anonymized Academic Progress Analytics", "consent"),
    ("minor_educational_processing", "Under-18 Guardian-Authorized Educational Processing", "verifiable_parental_consent"),
]

_ROLE_PROFILE_SQL = {
    "student": "SELECT id, username, name, father_name, mother_name, dob, gender, email, phone, admission_number, roll_number, school_class, batch, stream, academic_session, address_line, post_office, district, state, postal_code, id_type, national_id_masked, is_minor, guardian_consent_status, status FROM students WHERE id = ?",
    "teacher": "SELECT id, username, full_name, dob, gender, email, phone, subject, qualification, id_type, national_id_masked, address_line, district, state, postal_code, status FROM teachers WHERE id = ?",
    "admin": "SELECT id, username, full_name, email, phone, address_line, district, state, postal_code FROM admins WHERE id = ?",
    "developer": "SELECT id, username, full_name, email, phone, last_login, created_at FROM developers WHERE id = ?",
}


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@privacy_bp.route("/privacy/policy")
def privacy_policy_versioned() -> Any:
    conn = get_db_connection()
    try:
        active_pol = conn.execute("SELECT * FROM privacy_policy_versions WHERE is_active = 1 ORDER BY id DESC LIMIT 1").fetchone()
        versions = [dict(r) for r in conn.execute("SELECT version, title, effective_date, is_active FROM privacy_policy_versions ORDER BY id DESC").fetchall()]
        dpo_name = conn.execute("SELECT setting_value FROM institute_settings WHERE setting_key='dpo_contact_name'").fetchone()
        dpo_email = conn.execute("SELECT setting_value FROM institute_settings WHERE setting_key='dpo_contact_email'").fetchone()
    finally:
        conn.close()
    cfg = get_institute_config()
    inst_name = str(cfg.get("INSTITUTE_NAME") or "Coaching Institute")
    fallback_email = str(cfg.get("INSTITUTE_EMAIL") or "")
    raw_dpo_email = str(dpo_email[0] if dpo_email and dpo_email[0] else "").strip()
    if raw_dpo_email.endswith(".example"):
        raw_dpo_email = fallback_email
    raw_pol = dict(active_pol) if active_pol else {}
    for pk in ("summary_en", "full_text_en", "summary_hi", "full_text_hi"):
        if raw_pol.get(pk):
            raw_pol[pk] = (
                str(raw_pol[pk])
                .replace("AS Institute", inst_name)
                .replace("AS संस्थान", inst_name)
                .replace("privacy@asinstitute.example", raw_dpo_email or f"{inst_name} Administration Office")
            )
    return render_template(
        "privacy/policy.html",
        policy=raw_pol,
        versions=versions,
        dpo_name=dpo_name[0] if dpo_name else "Data Protection & Grievance Officer",
        dpo_email=raw_dpo_email,
    )


@privacy_bp.route("/privacy/center", methods=["GET", "POST"])
@login_required
def privacy_center() -> Any:
    actor = get_current_actor()
    role, uid, name = actor["role"], int(actor["user_id"]), actor["name"]
    conn = get_db_connection()
    try:
        if request.method == "POST":
            action = (request.form.get("action") or "").strip()
            now = _utc_now()

            if action == "update_consent":
                purpose_key = (request.form.get("purpose_key") or "").strip()
                new_status = "granted" if request.form.get("status") == "granted" else "withdrawn"
                valid_keys = {k: basis for k, _, basis in CONSENT_PURPOSES}
                if purpose_key not in valid_keys:
                    flash("Invalid consent purpose.", "danger")
                else:
                    conn.execute(
                        """
                        INSERT INTO consent_records
                            (user_role, user_id, purpose_key, legal_basis, policy_version, status, source, ip_address, created_at_utc, updated_at_utc)
                        VALUES (?, ?, ?, ?, '2.0.0-DPDP', ?, 'privacy_center', ?, ?, ?)
                        """,
                        (role, uid, purpose_key, valid_keys[purpose_key], new_status, (request.remote_addr or "")[:64], now, now),
                    )
                    conn.commit()
                    record_audit_event("consent_updated", actor_role=role, actor_id=uid, actor_name=name, summary=f"Consent '{purpose_key}' set to {new_status}.")
                    flash(f"Consent preference for '{purpose_key}' updated to {new_status}.", "success")
                return redirect(url_for("privacy.privacy_center"))

            if action == "submit_request":
                req_type = (request.form.get("request_type") or "access").strip().lower()
                if req_type not in ("access", "correction", "erasure", "grievance", "portability"):
                    req_type = "grievance"
                subject = (request.form.get("subject") or "").strip()[:160]
                details = (request.form.get("details") or "").strip()[:2000]
                if not subject:
                    flash("Please provide a brief subject for your privacy request.", "danger")
                else:
                    req_uid = f"PRV-{secrets.token_hex(4).upper()}"
                    due = (datetime.now(timezone.utc) + timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
                    conn.execute(
                        """
                        INSERT INTO privacy_requests
                            (request_uid, user_role, user_id, request_type, subject, details, status, created_at_utc, updated_at_utc, due_at_utc)
                        VALUES (?, ?, ?, ?, ?, ?, 'open', ?, ?, ?)
                        """,
                        (req_uid, role, uid, req_type, subject, details, now, now, due),
                    )
                    conn.commit()
                    record_audit_event("privacy_request_submitted", actor_role=role, actor_id=uid, actor_name=name, target_type="privacy_request", target_id=req_uid, summary=f"Submitted {req_type} request.")
                    flash(f"Privacy request {req_uid} submitted. Response target: within 30 days.", "success")
                return redirect(url_for("privacy.privacy_center"))

        # Load latest consent status per purpose
        latest_consents: Dict[str, Dict[str, Any]] = {}
        for r in conn.execute(
            "SELECT * FROM consent_records WHERE user_role = ? AND user_id = ? ORDER BY id ASC",
            (role, uid),
        ).fetchall():
            latest_consents[str(r["purpose_key"])] = dict(r)

        my_requests = [
            dict(r) for r in conn.execute(
                "SELECT * FROM privacy_requests WHERE user_role = ? AND user_id = ? ORDER BY id DESC LIMIT 30",
                (role, uid),
            ).fetchall()
        ]
        active_pol = conn.execute("SELECT version, title, effective_date FROM privacy_policy_versions WHERE is_active = 1 ORDER BY id DESC LIMIT 1").fetchone()
    finally:
        conn.close()

    return render_template(
        "privacy/center.html",
        actor=actor,
        purposes=CONSENT_PURPOSES,
        latest_consents=latest_consents,
        my_requests=my_requests,
        policy=dict(active_pol) if active_pol else {},
    )


@privacy_bp.route("/privacy/export.<fmt>")
@login_required
@feature_required("data_exports")
def privacy_export_data(fmt: str) -> Any:
    fmt_clean = (fmt or "json").strip().lower()
    if fmt_clean not in ("json", "pdf"):
        return jsonify({"ok": False, "error": "Unsupported export format. Use json or pdf."}), 400
    from app.core.security import is_rate_limited
    if is_rate_limited("privacy_export", max_attempts=10, window_sec=300):
        return jsonify({"ok": False, "error": "Too many export requests. Please wait."}), 429
    actor = get_current_actor()
    role, uid, name = actor["role"], int(actor["user_id"]), actor["name"]
    sql = _ROLE_PROFILE_SQL.get(role)
    if not sql:
        return jsonify({"ok": False, "error": "Export unavailable for role."}), 400
    conn = get_db_connection()
    try:
        prof = conn.execute(sql, (uid,)).fetchone()
        profile_dict = dict(prof) if prof else {}
        consents = [dict(r) for r in conn.execute("SELECT purpose_key, legal_basis, policy_version, status, updated_at_utc FROM consent_records WHERE user_role = ? AND user_id = ? ORDER BY id DESC", (role, uid)).fetchall()]
        reqs = [dict(r) for r in conn.execute("SELECT request_uid, request_type, subject, status, created_at_utc FROM privacy_requests WHERE user_role = ? AND user_id = ? ORDER BY id DESC", (role, uid)).fetchall()]
    finally:
        conn.close()

    record_audit_event("privacy_data_exported", actor_role=role, actor_id=uid, actor_name=name, summary=f"Self-service personal data exported as {fmt_clean}.")
    if fmt_clean == "pdf":
        pdf_bytes = build_privacy_data_export_pdf(role, profile_dict, consents, reqs, get_institute_config())
        return Response(pdf_bytes, mimetype="application/pdf", headers={"Content-Disposition": 'attachment; filename="my_personal_data_export.pdf"'})

    return Response(
        json.dumps({"role": role, "profile": profile_dict, "consents": consents, "privacy_requests": reqs, "exported_at_utc": _utc_now()}, indent=2, ensure_ascii=False),
        mimetype="application/json",
        headers={"Content-Disposition": 'attachment; filename="my_personal_data_export.json"'},
    )


@privacy_bp.route("/admin/privacy", methods=["GET", "POST"])
@roles_required("admin")
@admin_permission_required("manage_settings")
def admin_privacy_console() -> Any:
    actor = get_current_actor()
    admin_name = actor["name"]
    conn = get_db_connection()
    try:
        if request.method == "POST":
            action = (request.form.get("action") or "").strip()
            now = _utc_now()

            if action == "update_request_status":
                req_id = request.form.get("request_id", type=int)
                new_status = (request.form.get("status") or "in_review").strip().lower()
                notes = (request.form.get("resolution_notes") or "").strip()[:1000]
                if new_status in ("open", "in_review", "resolved", "rejected") and req_id:
                    cur = conn.execute(
                        "UPDATE privacy_requests SET status = ?, resolution_notes = ?, handled_by = ?, updated_at_utc = ? WHERE id = ?",
                        (new_status, notes, admin_name, now, req_id),
                    )
                    if cur.rowcount == 1:
                        conn.commit()
                        record_audit_event("privacy_request_updated", actor_role="admin", actor_id=actor["user_id"], actor_name=admin_name, target_type="privacy_request", target_id=req_id, summary=f"Set status to {new_status}.")
                        flash("Privacy request status updated.", "success")
                    else:
                        flash("Privacy request not found.", "warning")

            elif action == "log_breach":
                sev = (request.form.get("severity") or "medium").strip().lower()
                sev_clean = sev if sev in ("low", "medium", "high", "critical") else "medium"
                summary = (request.form.get("summary") or "").strip()[:500]
                est = max(0, request.form.get("affected_records_est", 0, type=int) or 0)
                if summary:
                    inc_uid = f"INC-{secrets.token_hex(4).upper()}"
                    conn.execute(
                        """
                        INSERT INTO data_breach_incidents
                            (incident_uid, severity, summary, affected_records_est, contained_status, detected_at_utc, reported_by, created_at_utc)
                        VALUES (?, ?, ?, ?, 'investigating', ?, ?, ?)
                        """,
                        (inc_uid, sev_clean, summary, est, now, admin_name, now),
                    )
                    conn.commit()
                    record_audit_event("breach_incident_logged", actor_role="admin", actor_id=actor["user_id"], actor_name=admin_name, target_type="breach", target_id=inc_uid, summary=f"Logged {sev_clean} incident.")
                    flash(f"Incident {inc_uid} logged. Remember CERT-In 6-hour & DPDP notification assessment.", "warning")

            elif action == "update_retention":
                cat = (request.form.get("data_category") or "").strip()
                days = request.form.get("retention_days", 365, type=int) or 365
                if cat == "security_logs":
                    days = max(365, days)  # Minimum 1-year log retention (CERT-In / DPDP Rules 2025)
                days = max(1, min(3650, days))
                cur = conn.execute(
                    "UPDATE retention_policies SET retention_days = ?, updated_by = ?, updated_at_utc = ? WHERE data_category = ?",
                    (days, admin_name, now, cat),
                )
                if cur.rowcount == 1:
                    conn.commit()
                    record_audit_event("retention_policy_updated", actor_role="admin", actor_id=actor["user_id"], actor_name=admin_name, target_type="retention_policy", target_id=cat, summary=f"Set '{cat}' retention to {days} days.")
                    flash(f"Retention policy '{cat}' updated to {days} days.", "success")
                else:
                    flash(f"Unknown retention policy category '{cat}'.", "danger")

            return redirect(url_for("privacy.admin_privacy_console"))

        pg = PaginationParams.from_request_args(request.args, default_per_page=15, allowed_sort_fields=("id", "created_at_utc", "status"))
        dsar_res = paginate_query(
            conn,
            table_sql="privacy_requests",
            pagination=pg,
            allowed_sort_map={"id": "id", "created_at_utc": "created_at_utc", "status": "status"},
            default_sort_expr="id",
            default_sort_order="DESC",
        )
        breaches = [dict(r) for r in conn.execute("SELECT * FROM data_breach_incidents ORDER BY id DESC LIMIT 20").fetchall()]
        retentions = [dict(r) for r in conn.execute("SELECT * FROM retention_policies ORDER BY data_category ASC").fetchall()]
        sens_logs = [dict(r) for r in conn.execute("SELECT * FROM sensitive_access_audit ORDER BY id DESC LIMIT 30").fetchall()]
    finally:
        conn.close()

    return render_template(
        "admin/privacy_console.html",
        dsar_items=dsar_res.items,
        dsar_pager=to_template_pager(dsar_res),
        breaches=breaches,
        retentions=retentions,
        sensitive_logs=sens_logs,
    )
