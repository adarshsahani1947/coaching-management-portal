"""
Coaching Management Portal — Administrator Portal Blueprint (`core/routes/admin_portal.py`)
Clean RESTful URLs (`/admin/*`) with full-stack `@require_module(...)` guards,
clickable live-count hub cards, live AJAX dossier & fee autocomplete, 12-month fee matrix,
granular teacher permissions & class-teacher assignments, monthly faculty attendance,
printable report cards, CSV/Excel marks export, marks progress tracker, teacher duty handover,
mobile session management, and print-ready Student Digital ID Card.
"""

from __future__ import annotations

import csv
import html
import io
from typing import Any, Dict, List, Optional, Tuple

from flask import Blueprint, Response, flash, jsonify, redirect, render_template, request, session, url_for

from app.config.settings import (
    MODULE_DEFINITIONS,
    PHOTOS_DIR,
    PRIVATE_DOCS_DIR,
    get_default_academic_session,
    get_institute_config,
    now_in_timezone,
)
from app.database.schema import (
    create_online_backup_zip,
    get_all_settings,
    get_db_connection,
    set_setting,
)
from app.core.india_geography_data import normalize_address, validate_address_fields
from app.services.pdf.pdf_receipt_and_marksheet_generator import (
    build_attendance_register_pdf,
    build_candidate_receipts_pdf,
    build_combined_student_and_office_pdf,
    build_monthly_attendance_matrix_pdf,
    build_office_archive_zip,
    build_office_copy_pdf,
    build_student_marksheet_pdf,
)
from app.services.qr_generator import generate_qr_svg
from app.core.decorators import admin_permission_required
from app.core.security import (
    admin_required,
    get_actor_label,
    hash_password,
    require_module,
)
from app.services.portal_helpers import (
    ALLOWED_DOC_EXTS,
    ALLOWED_PHOTO_EXTS,
    EXAM_STREAM_SUBJECT_BUNDLES,
    resolve_per_page,
    MAX_DOC_BYTES,
    MAX_PHOTO_BYTES,
    MONTH_NAMES,
    STUDENT_BATCH_ROLL_ORDER_SQL,
    TEACHER_PERMISSION_FIELDS,
    auto_assign_exam_teachers_from_db,
    build_fee_matrix_ledger,
    build_marks_entry_progress,
    build_marks_sheet,
    build_report_card_dataset,
    build_seating_plan_views,
    build_student_monthly_matrix,
    canonical_subject_match_key,
    check_admission_number_available,
    check_roll_number_available,
    collect_fee_payment,
    compute_fee_ledger_snapshot,
    csv_safe,
    ensure_exam_subject_scoping_schema,
    ensure_student_admit_card,
    format_aadhaar_444,
    format_mobile_10,
    format_subject_scope_label,
    generate_exam_seating_plan,
    generate_next_roll_number,
    get_exam_eligible_students,
    get_fee_row_with_student,
    get_marks_change_window_status,
    get_student_exam_subjects,
    invalidate_search_cache,
    is_female_record,
    list_catalog_subjects,
    list_db_available_classes,
    list_db_available_subjects,
    load_student_exam_subject_overrides,
    log_app,
    mask_aadhaar_value,
    mask_email_value,
    mask_phone_value,
    paginate_items,
    parse_exam_target_classes,
    promote_students_batch,
    reassign_student_exam_seat,
    reassign_teacher_duties,
    release_exam_admit_cards,
    resolve_or_create_subject,
    revert_fee_periods,
    review_marks_change_request,
    safe_float,
    safe_student_contact,
    safe_whatsapp_phone,
    save_marks_entries,
    save_validated_upload,
    search_rows_cached,
    search_students_cached,
    subject_applies_to_student,
    toggle_fee_period_status,
    validate_aadhaar_12,
    validate_phone,
)

admin_bp = Blueprint("admin", __name__, url_prefix="/admin")


@admin_bp.route("/dashboard")
@admin_required
def admin_dashboard() -> Any:
    now = now_in_timezone()
    today = now.strftime("%Y-%m-%d")
    current_period = f"{now.strftime('%B')} {now.year}"
    q = (request.args.get("q") or "").strip()

    conn = get_db_connection()
    try:
        active_st = int(conn.execute("SELECT COUNT(*) FROM students WHERE COALESCE(status,'Active')='Active'").fetchone()[0])
        inactive_st = int(conn.execute("SELECT COUNT(*) FROM students WHERE COALESCE(status,'Active')!='Active'").fetchone()[0])
        present_t = int(conn.execute("SELECT COUNT(DISTINCT student_id) FROM attendance WHERE att_date=? AND status='Present'", (today,)).fetchone()[0])
        absent_t = int(conn.execute("SELECT COUNT(DISTINCT student_id) FROM attendance WHERE att_date=? AND status='Absent'", (today,)).fetchone()[0])
        marked_t = int(conn.execute("SELECT COUNT(DISTINCT student_id) FROM attendance WHERE att_date=?", (today,)).fetchone()[0])
        paid_m = int(conn.execute("SELECT COUNT(DISTINCT student_id) FROM fees WHERE month_year=? AND status='Paid'", (current_period,)).fetchone()[0])
        pend_st = int(conn.execute("SELECT COUNT(*) FROM pending_registrations WHERE status='Pending'").fetchone()[0])
        pend_ed = int(conn.execute("SELECT COUNT(*) FROM profile_edit_requests WHERE status='Pending'").fetchone()[0])
        pend_t = int(conn.execute("SELECT COUNT(*) FROM teachers WHERE status='Pending'").fetchone()[0])
        pend_ted = int(conn.execute("SELECT COUNT(*) FROM teacher_edit_requests WHERE status='Pending'").fetchone()[0])
        tp_row = conn.execute("SELECT COUNT(*) AS c, COALESCE(SUM(CASE WHEN status='Paid' THEN amount ELSE 0 END),0) AS tot FROM teacher_payments").fetchone()

        stats = {
            "active_students": active_st,
            "inactive_students": inactive_st,
            "active_teachers": int(conn.execute("SELECT COUNT(*) FROM teachers WHERE status='Active'").fetchone()[0]),
            "pending_teachers": pend_t + pend_ted,
            "pending_student_regs": pend_st,
            "pending_student_edits": pend_ed,
            "pending_admissions": pend_st + pend_ed + pend_t + pend_ted,
            "present_today": present_t,
            "absent_today": absent_t,
            "not_marked_today": max(0, active_st - marked_t),
            "fees_paid_month": paid_m,
            "fees_unpaid_month": max(0, active_st - paid_m),
            "fees_collected_month": float(conn.execute("SELECT COALESCE(SUM(amount),0) FROM fees WHERE month_year=? AND status='Paid'", (current_period,)).fetchone()[0]),
            "exams_count": int(conn.execute("SELECT COUNT(*) FROM exams").fetchone()[0]),
            "active_exams_count": int(conn.execute("SELECT COUNT(*) FROM exams WHERE status='Active'").fetchone()[0]),
            "pending_marks_requests": int(conn.execute("SELECT COUNT(*) FROM marks_change_requests WHERE status IN ('Pending','Reviewed')").fetchone()[0]),
            "payouts_count": int(tp_row["c"]) if tp_row else 0,
            "payouts_total": float(tp_row["tot"]) if tp_row else 0.0,
            "notices_count": int(conn.execute("SELECT COUNT(*) FROM announcements WHERE is_active=1").fetchone()[0]),
            "audit_count": int(conn.execute("SELECT COUNT(*) FROM marks_audit_log").fetchone()[0])
            + int(conn.execute("SELECT COUNT(*) FROM teacher_activity_log").fetchone()[0]),
            "bus_routes_count": int(conn.execute("SELECT COUNT(*) FROM bus_routes WHERE status='Active'").fetchone()[0]),
        }
        search_results = []
        search_pager = None
        if q:
            page = request.args.get("page", 1, type=int) or 1
            sid_q = (request.args.get("search_id") or "").strip()
            search_pager = search_students_cached(conn, query=q, status="", page=page, per_page=resolve_per_page(request.args), search_id=sid_q)
            search_results = search_pager["items"]
        today_cash = float(
            conn.execute(
                "SELECT COALESCE(SUM(amount),0) FROM fees WHERE status='Paid' AND substr(COALESCE(payment_date,''),1,10)=?",
                (today,),
            ).fetchone()[0]
        )
        due_enquiries = int(
            conn.execute(
                "SELECT COUNT(*) FROM admission_enquiries WHERE status NOT IN ('Joined','Lost') AND (follow_up_date='' OR follow_up_date<=?)",
                (today,),
            ).fetchone()[0]
        )
    finally:
        conn.close()

    from app.modules.examinations.engine.analytics import get_dashboard_error_summary
    from app.modules.productivity.productivity_routes import get_backup_health_summary
    error_summary = get_dashboard_error_summary("admin", int(session.get("admin_id") or 0), limit=8)
    backup_health = get_backup_health_summary()

    return render_template(
        "admin/dashboard.html",
        stats=stats,
        current_period=current_period,
        today_str=today,
        search_q=q,
        search_results=search_results,
        search_pager=search_pager,
        error_summary=error_summary,
        backup_health=backup_health,
        today_cash=today_cash,
        due_enquiries=due_enquiries,
    )


@admin_bp.route("/api/student-search")
@admin_required
def admin_api_student_search() -> Any:
    """5-minute cached typo-tolerant AJAX search (15/page) inside Admin Dashboard Search (with female privacy masking)."""
    q = (request.args.get("q") or "").strip()
    page = request.args.get("page", 1, type=int) or 1
    search_id = (request.args.get("search_id") or "").strip()
    if not q:
        return jsonify({"ok": True, "results": [], "page": 1, "total_pages": 1, "total": 0})
    conn = get_db_connection()
    try:
        pager = search_students_cached(conn, query=q, status="", page=page, per_page=resolve_per_page(request.args), search_id=search_id)
    finally:
        conn.close()
    out = [
        {
            "id": r["id"],
            "name": r["name"],
            "username": r["username"],
            "gender": r.get("gender") or "",
            "is_female": is_female_record(r),
            "phone": mask_phone_value(r.get("phone") or "", r.get("gender") or ""),
            "email": mask_email_value(r.get("email") or "", r.get("gender") or ""),
            "national_id": mask_aadhaar_value(r.get("national_id") or "", r.get("gender") or ""),
            "school_class": r.get("school_class") or "",
            "batch": r.get("batch") or "",
            "admission_number": r.get("admission_number") or "",
            "roll_number": r.get("roll_number") or "",
            "dossier_url": url_for("admin.admin_student_dossier", student_id=r["id"]),
            "fee_url": url_for("admin.admin_fees", q=r["name"]),
            "id_card_url": url_for("admin.admin_student_id_card", student_id=r["id"]),
            "sensitive_url": url_for("admin.admin_api_student_sensitive", student_id=r["id"]),
        }
        for r in pager["items"]
    ]
    return jsonify({
        "ok": True,
        "results": out,
        "page": pager["page"],
        "total_pages": pager["total_pages"],
        "total": pager["total"],
        "page_numbers": pager["page_numbers"],
        "search_id": pager["search_id"],
        "from_cache": pager["from_cache"],
    })


@admin_bp.route("/api/student-sensitive/<int:student_id>")
@admin_required
def admin_api_student_sensitive(student_id: int) -> Any:
    """
    SINGLE AUDITED ENDPOINT where Admin can reveal unmasked female candidate contact details
    via the 'View' button inside Admin Dashboard Search.
    """
    actor, _ = get_actor_label("admin")
    conn = get_db_connection()
    try:
        stu = conn.execute("SELECT * FROM students WHERE id = ?", (student_id,)).fetchone()
    finally:
        conn.close()
    if not stu:
        return jsonify({"ok": False, "error": "Student not found."}), 404
    s = dict(stu)
    # Record sensitive access audit (without printing raw PII/Aadhaar into logs)
    from app.core.audit.service import record_sensitive_access
    from app.core.encryption_service import decrypt_sensitive
    from app.core.validators.identity import mask_identity_number
    record_sensitive_access(
        actor_role="admin",
        actor_id=session.get("admin_id"),
        actor_name=actor,
        target_role="student",
        target_id=student_id,
        field_accessed="student_contact_and_optional_id",
        reason="admin_dashboard_lookup",
    )
    nid_plain = decrypt_sensitive(str(s.get("national_id") or ""))
    nid_display = s.get("national_id_masked") or mask_identity_number(nid_plain)
    log_app(f"ADMIN SENSITIVE CONTACT VIEW: actor={actor} student_id={student_id}")
    return jsonify({
        "ok": True,
        "student": {
            "id": int(s["id"]),
            "name": s.get("name") or "",
            "father_name": s.get("father_name") or "",
            "mother_name": s.get("mother_name") or "",
            "gender": s.get("gender") or "",
            "school_class": s.get("school_class") or "",
            "batch": s.get("batch") or "",
            "admission_number": s.get("admission_number") or "",
            "roll_number": s.get("roll_number") or "",
            "phone": format_mobile_10(s.get("phone") or ""),
            "emergency_phone": format_mobile_10(s.get("emergency_phone") or ""),
            "email": s.get("email") or "",
            "id_type": s.get("id_type") or "none",
            "national_id": nid_display,
            "national_id_masked": nid_display,
            "address_line": s.get("address_line") or "",
            "post_office": s.get("post_office") or "",
            "police_station": s.get("police_station") or "",
            "city_block": s.get("city_block") or "",
            "subdivision": s.get("subdivision") or "",
            "district": s.get("district") or "",
            "state": s.get("state") or "",
            "country": s.get("country") or "",
            "postal_code": s.get("postal_code") or "",
        },
        "audited_by": actor,
    })


# ------------------------------------------------------------------------------
# Modular Service Control Panel & Receipt Settings
# ------------------------------------------------------------------------------
@admin_bp.route("/modules", methods=["GET", "POST"])
@admin_required
@admin_permission_required("manage_settings")
def admin_modules() -> Any:
    actor, _ = get_actor_label("admin")
    conn = get_db_connection()
    try:
        if request.method == "POST":
            action = (request.form.get("action") or "save_modules").strip()
            if action == "preset_fee_only":
                for m in MODULE_DEFINITIONS:
                    set_setting(m["key"], "1" if m["key"] == "module_fees" else "0", updated_by=actor, conn=conn)
                conn.commit()
                flash("Applied Fee-Only Mode preset: only Fees & Receipts is active.", "success")
                return redirect(url_for("admin.admin_modules"))
            if action == "preset_enable_all":
                for m in MODULE_DEFINITIONS:
                    set_setting(m["key"], "1", updated_by=actor, conn=conn)
                conn.commit()
                flash("All institute modules enabled.", "success")
                return redirect(url_for("admin.admin_modules"))

            if action == "save_academic_branding":
                from app.config.settings import parse_csv_options
                norm_classes = ", ".join(parse_csv_options(request.form.get("class_options") or ""))
                norm_batches = ", ".join(parse_csv_options(request.form.get("batch_options") or ""))
                if not norm_classes:
                    flash("Please keep at least one configured Class (e.g., Class 9, Class 10).", "danger")
                    return redirect(url_for("admin.admin_modules"))
                if not norm_batches:
                    flash("Please keep at least one configured Batch (e.g., Morning, Evening).", "danger")
                    return redirect(url_for("admin.admin_modules"))
                set_setting("class_options", norm_classes, updated_by=actor, conn=conn)
                set_setting("batch_options", norm_batches, updated_by=actor, conn=conn)
                for sk in (
                    "institute_name",
                    "institute_name_hi",
                    "institute_full_name",
                    "institute_full_name_hi",
                    "institute_tagline",
                    "institute_tagline_hi",
                    "institute_address",
                    "institute_address_hi",
                    "about_text",
                    "about_text_hi",
                    "courses_and_exams",
                    "courses_and_exams_hi",
                    "portal_highlights",
                    "portal_highlights_hi",
                ):
                    if sk in request.form:
                        set_setting(sk, (request.form.get(sk) or "").strip(), updated_by=actor, conn=conn)
                conn.commit()
                log_app(f"Admin {actor} updated configured classes/batches and bilingual institute info.")
                flash("Configured Classes, Batches & Bilingual Coaching Info saved and applied across the entire portal!", "success")
                return redirect(url_for("admin.admin_modules"))

            for m in MODULE_DEFINITIONS:
                val = "1" if request.form.get(m["key"]) == "1" else "0"
                set_setting(m["key"], val, updated_by=actor, conn=conn)
            for extra_bool in (
                "student_registration_open",
                "teacher_registration_open",
                "auto_archive_office_copy",
                "require_reg_otp",
            ):
                if f"present_{extra_bool}" in request.form or extra_bool in request.form:
                    set_setting(extra_bool, "1" if request.form.get(extra_bool) == "1" else "0", updated_by=actor, conn=conn)
            layout = (request.form.get("receipt_layout") or "2up").strip().lower()
            norm_layout = "1up" if layout in ("1", "1up") else ("3up" if layout in ("3", "3up") else "2up")
            set_setting("receipt_layout", norm_layout, updated_by=actor, conn=conn)
            # Sync overlapping legacy module toggles into feature_flags so both UIs stay aligned
            _sync_map = {
                "module_attendance": ("manual_attendance",),
                "module_qr_scan": ("qr_attendance",),
                "module_exams": ("live_examinations",),
                "module_announcements": ("notifications",),
                "student_registration_open": ("student_registration",),
                "teacher_registration_open": ("teacher_registration",),
            }
            for s_key, f_keys in _sync_map.items():
                if s_key in request.form or f"present_{s_key}" in request.form:
                    en = 1 if request.form.get(s_key) == "1" else 0
                    for fk in f_keys:
                        conn.execute(
                            "UPDATE feature_flags SET enabled = ?, updated_by = ?, updated_at = ? WHERE key = ?",
                            (en, actor, now_in_timezone().strftime("%Y-%m-%d %H:%M:%S"), fk),
                        )
            conn.commit()
            try:
                from app.core.cache import ttl_clear
                from app.core.features import invalidate_feature_cache
                ttl_clear()
                invalidate_feature_cache()
            except Exception:
                pass
            log_app(f"Admin {actor} updated institute module flags.")
            flash("Service module settings saved and applied across the portal.", "success")
            return redirect(url_for("admin.admin_modules"))

        settings = get_all_settings(conn)
    finally:
        conn.close()

    from app.config.settings import build_effective_cfg
    eff_cfg_en, eff_cls, eff_bch = build_effective_cfg(get_institute_config(), settings, "en")
    return render_template(
        "admin/modules.html",
        settings=settings,
        cfg_en=eff_cfg_en,
        configured_classes_str=", ".join(eff_cls),
        configured_batches_str=", ".join(eff_bch),
    )


# ------------------------------------------------------------------------------
# Dedicated Student Hub, Directory, Unpaginated Roster Print, Batch A4 ID Cards
# ------------------------------------------------------------------------------
@admin_bp.route("/student-hub")
@admin_required
def admin_student_hub() -> Any:
    """Dedicated Student Hub webpage opened from the clickable Admin Dashboard Student Hub card."""
    conn = get_db_connection()
    try:
        active_cnt = int(conn.execute("SELECT COUNT(*) FROM students WHERE COALESCE(status,'Active')='Active'").fetchone()[0])
        inactive_cnt = int(conn.execute("SELECT COUNT(*) FROM students WHERE COALESCE(status,'Active')!='Active'").fetchone()[0])
        total_cnt = active_cnt + inactive_cnt
        pending_cnt = int(conn.execute("SELECT COUNT(*) FROM pending_registrations WHERE status='Pending'").fetchone()[0])
        class_counts = [
            dict(r)
            for r in conn.execute(
                """
                SELECT COALESCE(NULLIF(TRIM(school_class), ''), 'Unassigned') AS school_class, COUNT(*) AS cnt
                FROM students WHERE COALESCE(status,'Active')='Active'
                GROUP BY COALESCE(NULLIF(TRIM(school_class), ''), 'Unassigned') ORDER BY school_class ASC
                """
            ).fetchall()
        ]
    finally:
        conn.close()
    return render_template(
        "admin/student_hub.html",
        counts={"active": active_cnt, "inactive": inactive_cnt, "total": total_cnt, "pending": pending_cnt},
        class_counts=class_counts,
    )


@admin_bp.route("/students")
@admin_required
@admin_permission_required("manage_academics")
def admin_students() -> Any:
    q = (request.args.get("q") or "").strip()
    cls_filter = (request.args.get("school_class") or "").strip()
    batch_filter = (request.args.get("batch") or "").strip()
    status_filter = (request.args.get("status") or "Active").strip()
    show_all = request.args.get("show_all") == "1"
    page = request.args.get("page", 1, type=int) or 1
    search_id = (request.args.get("search_id") or "").strip()
    list_loaded = bool(
        q or cls_filter or batch_filter or (request.args.get("status") is not None) or show_all or ("page" in request.args) or search_id
    )

    conn = get_db_connection()
    try:
        total_students_count = int(
            conn.execute("SELECT COUNT(*) FROM students WHERE COALESCE(status,'Active')='Active'").fetchone()[0]
        )
        db_class_names = [c["name"] for c in list_db_available_classes(conn)]
        if list_loaded:
            pager = search_students_cached(
                conn,
                query=q,
                school_class=cls_filter,
                batch=batch_filter,
                status="" if status_filter == "All" else status_filter,
                page=page,
                per_page=resolve_per_page(request.args),
                search_id=search_id,
            )
        else:
            pager = paginate_items([], page=1, per_page=resolve_per_page(request.args))
    finally:
        conn.close()

    return render_template(
        "admin/students.html",
        students=pager["items"],
        pager=pager,
        list_loaded=list_loaded,
        total_students_count=total_students_count,
        db_class_names=db_class_names,
        search_q=q,
        cls_filter=cls_filter,
        batch_filter=batch_filter,
        status_filter=status_filter,
    )


@admin_bp.route("/students/print-list")
@admin_required
def admin_students_print_list() -> Any:
    """
    Printable Student Page List / Roster WITHOUT pagination!
    Supports: scope=all (Whole Institute), scope=class (Particular Class/Batch), scope=selected (comma/multi IDs).
    Zero username printed; female contacts strictly masked.
    """
    scope = (request.args.get("scope") or "all").strip().lower()
    cls_filter = (request.args.get("school_class") or "").strip()
    batch_filter = (request.args.get("batch") or "").strip()
    status_filter = (request.args.get("status") or "Active").strip()
    raw_ids = request.args.getlist("ids") or [(request.args.get("ids") or "")]
    parsed_ids: List[int] = []
    for chunk in raw_ids:
        for tok in str(chunk).split(","):
            tok = tok.strip()
            if tok.isdigit():
                parsed_ids.append(int(tok))

    sql = "SELECT * FROM students WHERE 1=1"
    params: List[Any] = []
    if scope == "selected":
        if not parsed_ids:
            return render_template(
                "print/student_roster_print.html",
                students=[],
                scope_label="Selected Students (0 — none selected)",
                generated_at=now_in_timezone().strftime("%d %b %Y, %I:%M %p"),
            )
        placeholders = ",".join("?" for _ in parsed_ids)
        sql += f" AND id IN ({placeholders})"
        params.extend(parsed_ids)
    else:
        if status_filter and status_filter != "All":
            sql += " AND COALESCE(status,'Active') = ?"
            params.append(status_filter)
        if scope == "class" and cls_filter:
            sql += " AND school_class = ?"
            params.append(cls_filter)
        if batch_filter:
            sql += " AND batch = ?"
            params.append(batch_filter)
    sql += f" ORDER BY {STUDENT_BATCH_ROLL_ORDER_SQL}"

    conn = get_db_connection()
    try:
        rows = [dict(r) for r in conn.execute(sql, tuple(params)).fetchall()]  # nosec B608
    finally:
        conn.close()

    scope_label = (
        f"Selected Students ({len(rows)})"
        if scope == "selected" and parsed_ids
        else (f"{cls_filter} ({batch_filter or 'All Batches'})" if scope == "class" and cls_filter else f"Whole Institute ({status_filter})")
    )
    return render_template(
        "print/student_roster_print.html",
        students=rows,
        scope_label=scope_label,
        generated_at=now_in_timezone().strftime("%d %b %Y, %I:%M %p"),
    )


@admin_bp.route("/id-cards/print")
@admin_required
def admin_id_cards_batch_print() -> Any:
    """
    Dense A4 Batch Student ID Card Print (Whole Institute, Particular Class, Single Student, or Selected List).
    Packs up to 8 crisp ID cards per A4 page cleanly; ZERO username; female contacts masked.
    """
    scope = (request.args.get("scope") or "class").strip().lower()
    cls_filter = (request.args.get("school_class") or "").strip()
    batch_filter = (request.args.get("batch") or "").strip()
    student_id = request.args.get("student_id", type=int) or 0
    raw_ids = request.args.getlist("ids") or [(request.args.get("ids") or "")]
    parsed_ids: List[int] = []
    for chunk in raw_ids:
        for tok in str(chunk).split(","):
            tok = tok.strip()
            if tok.isdigit():
                parsed_ids.append(int(tok))

    sql = "SELECT * FROM students WHERE COALESCE(status,'Active')='Active'"
    params: List[Any] = []
    if scope == "single":
        if not student_id:
            return render_template("print/id_cards_batch_print.html", cards=[], scope_label="Single Student (none selected)")
        sql = "SELECT * FROM students WHERE id = ?"
        params = [student_id]
    elif scope == "selected":
        if not parsed_ids:
            return render_template("print/id_cards_batch_print.html", cards=[], scope_label="Selected Students (none selected)")
        placeholders = ",".join("?" for _ in parsed_ids)
        sql = f"SELECT * FROM students WHERE id IN ({placeholders})"
        params = list(parsed_ids)
    elif scope == "class" and cls_filter:
        sql += " AND school_class = ?"
        params.append(cls_filter)
        if batch_filter:
            sql += " AND batch = ?"
            params.append(batch_filter)
    elif batch_filter:
        sql += " AND batch = ?"
        params.append(batch_filter)
    sql += f" ORDER BY {STUDENT_BATCH_ROLL_ORDER_SQL}"

    conn = get_db_connection()
    try:
        rows = [dict(r) for r in conn.execute(sql, tuple(params)).fetchall()]  # nosec B608
    finally:
        conn.close()

    def _clamp_f(raw: Any, default: float, lo: float, hi: float) -> float:
        try:
            val = float(raw)
        except (TypeError, ValueError):
            return default
        return max(lo, min(hi, round(val, 1)))

    card_w = _clamp_f(request.args.get("card_w"), 85.6, 45.0, 150.0)
    card_h = _clamp_f(request.args.get("card_h"), 54.0, 35.0, 150.0)
    gap_mm = _clamp_f(request.args.get("gap"), 3.0, 0.0, 15.0)
    margin_mm = _clamp_f(request.args.get("margin"), 5.0, 2.0, 20.0)
    paper = (request.args.get("paper") or "A4").strip()
    if paper not in ("A4", "Letter"):
        paper = "A4"
    orient = (request.args.get("orient") or "portrait").strip().lower()
    if orient not in ("portrait", "landscape"):
        orient = "portrait"
    show_cut = (request.args.get("cut") or "1").strip() != "0"

    id_layout = {
        "card_w": card_w,
        "card_h": card_h,
        "gap": gap_mm,
        "margin": margin_mm,
        "paper": paper,
        "orient": orient,
        "cut": show_cut,
    }

    cards = [
        {
            "student": s,
            "qr_svg": generate_qr_svg(f"AS-ID:{s.get('admission_number') or s['id']}", size_px=64),
        }
        for s in rows
    ]
    scope_label = (
        f"Single Student — {rows[0]['name']}" if scope == "single" and rows
        else (f"{cls_filter} ({batch_filter or 'All Batches'})" if scope == "class" and cls_filter
              else (f"Selected ({len(rows)})" if scope == "selected" and parsed_ids else "Whole Institute"))
    )
    return render_template("print/id_cards_batch_print.html", cards=cards, scope_label=scope_label, id_layout=id_layout)


@admin_bp.route("/students/export.csv")
@admin_required
def admin_students_export_csv() -> Any:
    conn = get_db_connection()
    try:
        rows = conn.execute(f"SELECT * FROM students ORDER BY {STUDENT_BATCH_ROLL_ORDER_SQL}").fetchall()  # nosec B608
    finally:
        conn.close()
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Admission No", "Roll No", "Name", "Gender", "Father Name", "Class", "Batch", "Phone", "Email", "Address Line", "Post Office", "Police Station", "City/Block", "Subdivision", "District", "State", "Country", "Postal Code", "Status"])
    for r in rows:
        rd = dict(r)
        sc = safe_student_contact(rd, allow_unmasked=False)
        w.writerow([
            csv_safe(rd.get("admission_number")),
            csv_safe(rd.get("roll_number")),
            csv_safe(rd.get("name")),
            csv_safe(rd.get("gender")),
            csv_safe(rd.get("father_name")),
            csv_safe(rd.get("school_class")),
            csv_safe(rd.get("batch")),
            csv_safe(sc["phone"]),
            csv_safe(sc["email"]),
            csv_safe(rd.get("address_line")),
            csv_safe(rd.get("post_office")),
            csv_safe(rd.get("police_station")),
            csv_safe(rd.get("city_block")),
            csv_safe(rd.get("subdivision")),
            csv_safe(rd.get("district")),
            csv_safe(rd.get("state")),
            csv_safe(rd.get("country")),
            csv_safe(rd.get("postal_code")),
            csv_safe(rd.get("status")),
        ])
    return Response(buf.getvalue(), mimetype="text/csv; charset=utf-8", headers={"Content-Disposition": 'attachment; filename="students_directory.csv"'})


@admin_bp.route("/students/new", methods=["GET", "POST"])
@admin_bp.route("/students/<int:student_id>/edit", methods=["GET", "POST"])
@admin_required
@admin_permission_required("manage_academics")
def admin_student_form(student_id: int | None = None) -> Any:
    cfg = get_institute_config()
    actor, _ = get_actor_label("admin")
    conn = get_db_connection()
    try:
        if student_id:
            s_row = conn.execute("SELECT * FROM students WHERE id = ?", (student_id,)).fetchone()
            if not s_row:
                flash("Student record not found.", "warning")
                return redirect(url_for("admin.admin_students"))
            student = dict(s_row)
        else:
            student = {}
        bus_routes = [dict(r) for r in conn.execute("SELECT * FROM bus_routes WHERE status='Active' ORDER BY route_name ASC").fetchall()]

        if request.method == "POST":
            name = (request.form.get("name") or "").strip().upper()
            name_hi = (request.form.get("name_hi") or "").strip()[:120]
            username = (request.form.get("username") or "").strip()
            father_name = (request.form.get("father_name") or "").strip().upper()
            father_name_hi = (request.form.get("father_name_hi") or "").strip()[:120]
            mother_name = (request.form.get("mother_name") or "").strip().upper()
            mother_name_hi = (request.form.get("mother_name_hi") or "").strip()[:120]
            dob = (request.form.get("dob") or "").strip()
            gender = (request.form.get("gender") or "").strip()
            phone_raw = (request.form.get("phone") or "").strip()
            ephone_raw = (request.form.get("emergency_phone") or "").strip()
            if student_id and is_female_record(student):
                phone = str(student.get("phone") or "") if not phone_raw else None
                emergency_phone = str(student.get("emergency_phone") or "") if not ephone_raw else None
                p_err = ep_err = None
                if phone_raw:
                    phone, p_err = validate_phone(phone_raw, required=False)
                if ephone_raw:
                    emergency_phone, ep_err = validate_phone(ephone_raw, required=False)
            else:
                phone, p_err = validate_phone(phone_raw, required=False)
                emergency_phone, ep_err = validate_phone(ephone_raw, required=False)
            email = (request.form.get("email") or "").strip().lower()
            national_id, nid_err = validate_aadhaar_12(request.form.get("national_id"), required=False)
            from app.core.encryption_service import encrypt_sensitive as _enc_stu_pii
            national_id_enc = _enc_stu_pii(national_id, purpose="pii") if national_id else ""
            school_class = (request.form.get("school_class") or "").strip()
            batch = (request.form.get("batch") or "").strip()
            stream = (request.form.get("stream") or "").strip()
            from app.config.settings import validate_configured_class_batch
            school_class, batch, cb_err = validate_configured_class_batch(
                school_class,
                batch,
                settings=get_all_settings(conn),
                cfg=cfg,
                require_class=False,
                require_batch=False,
                existing_class=str(student.get("school_class") or "") if student_id else "",
                existing_batch=str(student.get("batch") or "") if student_id else "",
            )
            if cb_err:
                flash(cb_err, "danger")
                return render_template("admin/student_form.html", student=request.form, bus_routes=bus_routes, is_edit=bool(student_id)), 400
            academic_session = (request.form.get("academic_session") or get_default_academic_session()).strip()
            admission_date = (request.form.get("admission_date") or now_in_timezone().strftime("%Y-%m-%d")).strip()
            monthly_fee = max(0.0, safe_float(request.form.get("monthly_fee"), 0.0))
            status = (request.form.get("status") or "Active").strip()
            bus_route_id = request.form.get("bus_route_id", type=int) or None
            bus_stop = (request.form.get("bus_stop") or "").strip()
            bus_monthly_fee = max(0.0, safe_float(request.form.get("bus_monthly_fee"), 0.0))
            addr = normalize_address(request.form, fallback=student, default_country=cfg.get("DEFAULT_COUNTRY", "India"))
            address_line_hi = (request.form.get("address_line_hi") if "address_line_hi" in request.form else (student.get("address_line_hi") or "")).strip()[:200]
            addr_err = validate_address_fields(
                addr,
                require_village=("address_line" in request.form),
                require_pin=("postal_code" in request.form and bool((request.form.get("postal_code") or "").strip())),
            )

            if not name or not username or p_err or ep_err or nid_err or addr_err:
                flash(p_err or ep_err or nid_err or addr_err or "Student name and username are required.", "danger")
                return render_template("admin/student_form.html", student=request.form, bus_routes=bus_routes, is_edit=bool(student_id))

            dup_sql = "SELECT id FROM students WHERE LOWER(username)=LOWER(?)" + (" AND id != ?" if student_id else "")
            dup_params = (username, student_id) if student_id else (username,)
            if conn.execute(dup_sql, dup_params).fetchone():
                flash(f"Username '{username}' already exists.", "danger")
                return render_template("admin/student_form.html", student=request.form, bus_routes=bus_routes, is_edit=bool(student_id))

            photo_name, photo_err = save_validated_upload(request.files.get("photo"), username, ALLOWED_PHOTO_EXTS, MAX_PHOTO_BYTES, "Photo", PHOTOS_DIR)
            doc_name, doc_err = save_validated_upload(request.files.get("id_doc"), f"{username}_doc", ALLOWED_DOC_EXTS, MAX_DOC_BYTES, "Supporting Document", PRIVATE_DOCS_DIR)
            if photo_err or doc_err:
                flash(" ".join(e for e in (photo_err, doc_err) if e), "danger")
                return render_template("admin/student_form.html", student=request.form, bus_routes=bus_routes, is_edit=bool(student_id))

            now_str = now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")
            if student_id:
                from app.services.admission_numbers import (
                    AdmissionNumberValidationError,
                    finalize_reserved_admission_number,
                    reserve_manual_admission_number,
                    validate_admission_number,
                )
                adm_raw = (request.form.get("admission_number") or student.get("admission_number") or "").strip()
                adm_no, adm_fmt_err = validate_admission_number(adm_raw, required=True)
                if adm_fmt_err:
                    flash(adm_fmt_err, "danger")
                    return render_template("admin/student_form.html", student=request.form, bus_routes=bus_routes, is_edit=True)
                if adm_no != str(student.get("admission_number") or "").strip():
                    adm_ok, adm_msg = check_admission_number_available(conn, adm_no, exclude_student_id=student_id)
                    if not adm_ok:
                        flash(adm_msg, "danger")
                        return render_template("admin/student_form.html", student=request.form, bus_routes=bus_routes, is_edit=True)
                    try:
                        reserve_manual_admission_number(conn, adm_no, tenant_id=1, student_id=student_id, state="assigned")
                    except AdmissionNumberValidationError as exc:
                        flash(str(exc), "danger")
                        return render_template("admin/student_form.html", student=request.form, bus_routes=bus_routes, is_edit=True)
                roll_no = (request.form.get("roll_number") or student.get("roll_number") or "").strip() or generate_next_roll_number(conn, school_class, batch, exclude_student_id=student_id)
                roll_ok, roll_msg = check_roll_number_available(conn, school_class, batch, roll_no, exclude_student_id=student_id)
                if not roll_ok:
                    flash(roll_msg, "danger")
                    return render_template("admin/student_form.html", student=request.form, bus_routes=bus_routes, is_edit=True)
                new_pw = (request.form.get("password") or "").strip()
                pw_hash = hash_password(new_pw) if len(new_pw) >= 6 else student["password_hash"]
                conn.execute(
                    """
                    UPDATE students SET
                        username=?, password_hash=?, email=?, name=?, name_hi=?, father_name=?, father_name_hi=?, mother_name=?, mother_name_hi=?,
                        dob=?, gender=?, phone=?, emergency_phone=?, national_id=?,
                        roll_number=?, admission_number=?, academic_session=?, batch=?, school_class=?,
                        stream=?, monthly_fee=?, fee_concession_pct=?, fee_concession_amount=?, fee_concession_note=?, admission_date=?,
                        address_line=?, address_line_hi=?, post_office=?, police_station=?, city_block=?, subdivision=?,
                        district=?, state=?, country=?, postal_code=?,
                        photo=?, id_doc=?, status=?, bus_route_id=?, bus_stop=?, bus_monthly_fee=?, updated_at=?
                    WHERE id=?
                    """,
                    (
                        username, pw_hash, email, name, name_hi, father_name, father_name_hi, mother_name, mother_name_hi,
                        dob, gender, phone, emergency_phone, national_id_enc or (student.get("national_id") if not (request.form.get("national_id") or "").strip() else ""),
                        roll_no, adm_no, academic_session, batch, school_class,
                        stream, monthly_fee,
                        max(0.0, min(100.0, safe_float(request.form.get("fee_concession_pct"), 0.0))),
                        max(0.0, safe_float(request.form.get("fee_concession_amount"), 0.0)),
                        (request.form.get("fee_concession_note") or "").strip()[:120],
                        admission_date,
                        addr["address_line"], address_line_hi, addr["post_office"], addr["police_station"], addr["city_block"], addr["subdivision"],
                        addr["district"], addr["state"], addr["country"], addr["postal_code"],
                        photo_name or student.get("photo", ""), doc_name or student.get("id_doc", ""),
                        status, bus_route_id, bus_stop, bus_monthly_fee, now_str, student_id,
                    ),
                )
                finalize_reserved_admission_number(conn, adm_no, tenant_id=1, student_id=student_id)
                if len(new_pw) >= 6:
                    from app.core.sessions import revoke_all_user_web_sessions
                    revoke_all_user_web_sessions("student", student_id)
                conn.commit()
                invalidate_search_cache()
                flash(f"Updated student profile for {name}.", "success")
                return redirect(url_for("admin.admin_student_dossier", student_id=student_id))
            else:
                import secrets as _sec
                raw_pw = (request.form.get("password") or "").strip()
                pw_generated = False
                if not raw_pw:
                    raw_pw = _sec.token_urlsafe(9)
                    pw_generated = True
                from app.services.admission_numbers import (
                    AdmissionNumberExhaustedError,
                    AdmissionNumberValidationError,
                    allocate_admission_number,
                    finalize_reserved_admission_number,
                    reserve_manual_admission_number,
                )
                raw_adm_in = (request.form.get("admission_number") or "").strip()
                try:
                    if raw_adm_in:
                        adm_no = reserve_manual_admission_number(conn, raw_adm_in, tenant_id=1, state="reserved")
                    else:
                        adm_no = allocate_admission_number(conn, tenant_id=1, state="reserved")
                except (AdmissionNumberExhaustedError, AdmissionNumberValidationError) as exc:
                    flash(str(exc), "danger")
                    return render_template("admin/student_form.html", student=request.form, bus_routes=bus_routes, is_edit=False)
                raw_roll_in = (request.form.get("roll_number") or "").strip()
                roll_no = raw_roll_in or generate_next_roll_number(conn, school_class, batch)
                roll_ok, roll_msg = check_roll_number_available(conn, school_class, batch, roll_no)
                if not roll_ok:
                    if raw_roll_in:
                        flash(roll_msg, "danger")
                        return render_template("admin/student_form.html", student=request.form, bus_routes=bus_routes, is_edit=False)
                    roll_no = generate_next_roll_number(conn, school_class, batch)
                cur = conn.execute(
                    """
                    INSERT INTO students (
                        username, password_hash, email, name, name_hi, father_name, father_name_hi, mother_name, mother_name_hi,
                        dob, gender, phone, emergency_phone, national_id,
                        roll_number, admission_number, academic_session, batch, school_class,
                        stream, monthly_fee, fee_concession_pct, fee_concession_amount, fee_concession_note, admission_date,
                        address_line, address_line_hi, post_office, police_station, city_block, subdivision,
                        district, state, country, postal_code,
                        photo, id_doc, status, approved_by_name, approved_by_role,
                        bus_route_id, bus_stop, bus_monthly_fee, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Admin', ?, ?, ?, ?, ?)
                    """,
                    (
                        username, hash_password(raw_pw), email, name, name_hi, father_name, father_name_hi, mother_name, mother_name_hi,
                        dob, gender, phone, emergency_phone, national_id_enc,
                        roll_no, adm_no, academic_session, batch, school_class,
                        stream, monthly_fee,
                        max(0.0, min(100.0, safe_float(request.form.get("fee_concession_pct"), 0.0))),
                        max(0.0, safe_float(request.form.get("fee_concession_amount"), 0.0)),
                        (request.form.get("fee_concession_note") or "").strip()[:120],
                        admission_date,
                        addr["address_line"], address_line_hi, addr["post_office"], addr["police_station"], addr["city_block"], addr["subdivision"],
                        addr["district"], addr["state"], addr["country"], addr["postal_code"],
                        photo_name, doc_name, status, actor,
                        bus_route_id, bus_stop, bus_monthly_fee, now_str, now_str,
                    ),
                )
                finalize_reserved_admission_number(conn, adm_no, tenant_id=1, student_id=int(cur.lastrowid))
                if pw_generated:
                    flash(f"Temporary password generated for @{username}: {raw_pw} (share securely; ask student to change it).", "info")
                new_id = int(cur.lastrowid)
                conn.execute("DELETE FROM user_drafts WHERE role='admin' AND page_key='admin_enroll_student'")
                conn.commit()
                invalidate_search_cache()
                flash(f"Enrolled student {name} (Admission #{adm_no}, Roll #{roll_no}).", "success")
                return redirect(url_for("admin.admin_student_dossier", student_id=new_id))
        from app.modules.productivity.productivity_routes import get_structured_academic_catalog
        acad_cat = get_structured_academic_catalog(conn)
        class_fee_map = acad_cat.get("class_fee_map", {})
    finally:
        conn.close()

    if not student_id and not student:
        prefill = {
            "name": (request.args.get("prefill_name") or "").strip(),
            "name_hi": (request.args.get("prefill_name_hi") or "").strip(),
            "father_name": (request.args.get("prefill_father") or "").strip(),
            "phone": (request.args.get("prefill_phone") or "").strip(),
            "school_class": (request.args.get("prefill_class") or "").strip(),
            "batch": (request.args.get("prefill_batch") or "").strip(),
        }
        if prefill["school_class"] and prefill["school_class"] in class_fee_map:
            prefill["monthly_fee"] = class_fee_map[prefill["school_class"]]
        student = {k: v for k, v in prefill.items() if v not in ("", None)}

    return render_template(
        "admin/student_form.html",
        student=student,
        bus_routes=bus_routes,
        is_edit=bool(student_id),
        class_fee_map=class_fee_map,
    )


@admin_bp.route("/students/<int:student_id>")
@admin_required
def admin_student_dossier(student_id: int) -> Any:
    conn = get_db_connection()
    try:
        stu = conn.execute("SELECT * FROM students WHERE id = ?", (student_id,)).fetchone()
        if not stu:
            flash("Student not found.", "warning")
            return redirect(url_for("admin.admin_students"))
        fees = [dict(r) for r in conn.execute("SELECT * FROM fees WHERE student_id = ? ORDER BY id DESC LIMIT 24", (student_id,)).fetchall()]
        att_rows = conn.execute("SELECT status FROM attendance WHERE student_id = ?", (student_id,)).fetchall()
        att_summary = {
            "present": sum(1 for r in att_rows if r["status"] == "Present"),
            "absent": sum(1 for r in att_rows if r["status"] == "Absent"),
            "leave": sum(1 for r in att_rows if r["status"] == "Leave"),
            "total": len(att_rows),
        }
    finally:
        conn.close()
    return render_template("admin/student_dossier.html", student=dict(stu), fees=fees, att_summary=att_summary)


@admin_bp.route("/students/<int:student_id>/id-card")
@admin_required
def admin_student_id_card(student_id: int) -> Any:
    conn = get_db_connection()
    try:
        stu = conn.execute("SELECT * FROM students WHERE id = ?", (student_id,)).fetchone()
    finally:
        conn.close()
    if not stu:
        flash("Student not found.", "warning")
        return redirect(url_for("admin.admin_students"))
    s = dict(stu)
    qr_svg = generate_qr_svg(f"AS-ID:{s.get('admission_number') or s['id']}", size_px=92)
    return render_template("print/student_id_card_print.html", student=s, qr_svg=qr_svg, is_self=False)


@admin_bp.route("/students/<int:student_id>/print")
@admin_required
def admin_student_selective_print(student_id: int) -> Any:
    """Admin selective single-student print view (toggleable sections + compact A4)."""
    now = now_in_timezone()
    reveal_requested = (request.args.get("reveal") or "").strip() in ("1", "true", "yes")
    actor, actor_role = get_actor_label("admin")
    conn = get_db_connection()
    try:
        stu = conn.execute(
            """
            SELECT s.*, br.route_name AS bus_route_name, br.bus_number AS bus_route_no
            FROM students s
            LEFT JOIN bus_routes br ON br.id = s.bus_route_id
            WHERE s.id = ?
            """,
            (student_id,),
        ).fetchone()
        if not stu:
            flash("Student not found.", "warning")
            return redirect(url_for("admin.admin_students"))
        s = dict(stu)
        is_female = is_female_record(s)
        revealed = False
        if reveal_requested:
            from app.core.audit.service import record_sensitive_access

            record_sensitive_access(
                actor_role=actor_role or "admin",
                actor_id=session.get("admin_id"),
                actor_name=actor,
                target_role="student",
                target_id=student_id,
                field_accessed="selective_print_unmasked_contact",
                reason="admin_selective_student_print",
                conn=conn,
            )
            conn.commit()
            revealed = True

        contact = safe_student_contact(s, allow_unmasked=revealed)
        emergency_phone = (
            format_mobile_10(s.get("emergency_phone") or "")
            if (revealed or not is_female)
            else mask_phone_value(s.get("emergency_phone") or "", s.get("gender") or "")
        )
        contact["emergency_phone"] = emergency_phone

        att_rows = conn.execute(
            "SELECT status FROM attendance WHERE student_id = ?",
            (student_id,),
        ).fetchall()
        present = sum(1 for r in att_rows if r["status"] == "Present")
        absent = sum(1 for r in att_rows if r["status"] == "Absent")
        leave = sum(1 for r in att_rows if r["status"] == "Leave")
        total_att = len(att_rows)
        att_summary = {
            "present": present,
            "absent": absent,
            "leave": leave,
            "total": total_att,
            "pct": round(present * 100.0 / total_att, 1) if total_att else 0.0,
        }
        att_recent = [
            dict(r)
            for r in conn.execute(
                """
                SELECT att_date, status, batch, remark, marked_by_teacher
                FROM attendance
                WHERE student_id = ?
                ORDER BY att_date DESC, id DESC
                LIMIT 15
                """,
                (student_id,),
            ).fetchall()
        ]

        fees = [
            dict(r)
            for r in conn.execute(
                """
                SELECT id, month_year, amount, tuition_fee, bus_fee, status, payment_date, receipt_no, payment_mode, covered_months, verify_token, notes
                FROM fees
                WHERE student_id = ?
                ORDER BY id DESC
                LIMIT 48
                """,
                (student_id,),
            ).fetchall()
        ]
        fee_totals = {
            "total_paid": round(sum(safe_float(f.get("amount"), 0.0) for f in fees if (f.get("status") or "Paid").lower() == "paid"), 2),
            "tuition_total": round(sum(safe_float(f.get("tuition_fee"), 0.0) for f in fees if (f.get("status") or "Paid").lower() == "paid"), 2),
            "bus_total": round(sum(safe_float(f.get("bus_fee"), 0.0) for f in fees if (f.get("status") or "Paid").lower() == "paid"), 2),
            "receipt_count": len(fees),
            "expected_monthly": round(safe_float(s.get("monthly_fee"), 0.0) + safe_float(s.get("bus_monthly_fee"), 0.0), 2),
        }

        offline_marks = [
            dict(r)
            for r in conn.execute(
                """
                SELECT e.name AS exam_name, e.academic_session, e.exam_date,
                       es.subject_name, es.max_marks, es.pass_marks,
                       m.marks_obtained, m.is_absent, m.remarks
                FROM student_marks m
                JOIN exams e ON e.id = m.exam_id
                JOIN exam_subjects es ON es.id = m.subject_id
                WHERE m.student_id = ?
                ORDER BY e.exam_date DESC, e.id DESC, es.sort_order ASC, es.subject_name ASC
                LIMIT 60
                """,
                (student_id,),
            ).fetchall()
        ]

        settings_map = get_all_settings()
        principal_signature_path = __import__("app.config.settings", fromlist=["resolve_existing_media"]).resolve_existing_media(settings_map.get("principal_signature_path"))
    finally:
        conn.close()

    cbt_attempts: List[Dict[str, Any]] = []
    try:
        from exam_system.database.connection import get_exam_db_connection

        econn = get_exam_db_connection()
        try:
            cbt_attempts = [
                dict(r)
                for r in econn.execute(
                    """
                    SELECT a.attempt_uid, a.attempt_number, a.status, a.started_at_utc, a.submitted_at_utc, a.elapsed_sec,
                           t.title AS test_title, t.test_type, t.subject,
                           r.total_questions, r.attempted_count, r.correct_count, r.incorrect_count,
                           r.total_score, r.max_marks, r.percentage, r.passed, r.accuracy_pct
                    FROM mock_test_attempts a
                    LEFT JOIN mock_tests t ON t.id = a.test_id
                    LEFT JOIN mock_test_results r ON r.attempt_id = a.id
                    WHERE a.user_role = 'student' AND a.user_id = ?
                    ORDER BY a.id DESC
                    LIMIT 25
                    """,
                    (student_id,),
                ).fetchall()
            ]
        finally:
            econn.close()
    except Exception:
        cbt_attempts = []

    return render_template(
        "print/student_selective_profile_print.html",
        student=s,
        contact=contact,
        is_female=is_female,
        revealed=revealed,
        att_summary=att_summary,
        att_recent=att_recent,
        fees=fees,
        fee_totals=fee_totals,
        offline_marks=offline_marks,
        cbt_attempts=cbt_attempts,
        generated_at=now.strftime("%Y-%m-%d %H:%M"),
        generated_by=actor,
        principal_signature_path=principal_signature_path,
    )


@admin_bp.route("/students/<int:student_id>/delete", methods=["POST"])
@admin_required
@admin_permission_required("manage_academics")
def admin_student_delete(student_id: int) -> Any:
    conn = get_db_connection()
    try:
        conn.execute("DELETE FROM students WHERE id = ?", (student_id,))
        conn.commit()
    finally:
        conn.close()
    invalidate_search_cache()
    flash("Student record deleted.", "info")
    return redirect(url_for("admin.admin_students"))


# ------------------------------------------------------------------------------
# Admissions & Edit Approvals Queue (Lazy-Expand, 15/Page, Preview-Before-Approve)
# ------------------------------------------------------------------------------
def _build_student_reg_preview(r: Dict[str, Any]) -> Dict[str, Any]:
    sc = safe_student_contact(r, allow_unmasked=False)
    return {
        "kind": "student_reg",
        "id": int(r["id"]),
        "title": r.get("name") or "",
        "subtitle": f"Student Application • {r.get('school_class') or '-'} ({r.get('batch') or '-'})",
        "submitted_at": r.get("submitted_at") or "",
        "photo": r.get("photo") or "",
        "id_doc": r.get("id_doc") or "",
        "fields": [
            {"label": "Full Name", "value": r.get("name") or "-"},
            *([{"label": "नाम (हिन्दी)", "value": r.get("name_hi")}] if r.get("name_hi") else []),
            {"label": "Username", "value": f"@{r.get('username') or '-'}"},
            {"label": "Gender / DOB", "value": f"{r.get('gender') or '-'} / {r.get('dob') or '-'}"},
            {"label": "Father's Name", "value": r.get("father_name") or "-"},
            *([{"label": "पिता का नाम (हिन्दी)", "value": r.get("father_name_hi")}] if r.get("father_name_hi") else []),
            {"label": "Mother's Name", "value": r.get("mother_name") or "-"},
            *([{"label": "माता का नाम (हिन्दी)", "value": r.get("mother_name_hi")}] if r.get("mother_name_hi") else []),
            {"label": "Class / Batch / Stream", "value": f"{r.get('school_class') or '-'} / {r.get('batch') or '-'} / {r.get('stream') or '-'}"},
            {"label": "Academic Session", "value": r.get("academic_session") or "-"},
            {"label": "Mobile (10-Digit)", "value": sc["phone"] or "-"},
            {"label": "Emergency Mobile", "value": mask_phone_value(r.get("emergency_phone") or "", r.get("gender") or "") or "-"},
            {"label": "Email", "value": sc["email"] or "-"},
            *([{"label": "Optional ID (Legacy)", "value": sc["national_id"]}] if sc.get("national_id") else []),
            {"label": "Village / Locality", "value": r.get("address_line") or "-"},
            *([{"label": "पता / गाँव (हिन्दी)", "value": r.get("address_line_hi")}] if r.get("address_line_hi") else []),
            {"label": "Post Office", "value": r.get("post_office") or "-"},
            {"label": "Police Station", "value": r.get("police_station") or "-"},
            {"label": "Block / City", "value": r.get("city_block") or "-"},
            {"label": "Subdivision", "value": r.get("subdivision") or "-"},
            {"label": "District / State / Country", "value": f"{r.get('district') or '-'}, {r.get('state') or '-'}, {r.get('country') or '-'}"},
            {"label": "PIN / Postal Code", "value": r.get("postal_code") or "-"},
        ],
        "changes": [],
    }


def _build_teacher_reg_preview(t: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "kind": "teacher_reg",
        "id": int(t["id"]),
        "title": t.get("full_name") or "",
        "subtitle": f"Faculty Application • Subject: {t.get('subject') or 'General'}",
        "applied_subject": t.get("subject") or "General",
        "submitted_at": t.get("created_at") or "",
        "fields": [
            {"label": "Full Name", "value": t.get("full_name") or "-"},
            *([{"label": "नाम (हिन्दी)", "value": t.get("full_name_hi")}] if t.get("full_name_hi") else []),
            {"label": "Username", "value": f"@{t.get('username') or '-'}"},
            {"label": "Applied Subject", "value": t.get("subject") or "General"},
            {"label": "Qualification", "value": t.get("qualification") or "-"},
            {"label": "Mobile (10-Digit)", "value": format_mobile_10(t.get("phone") or "") or "-"},
            {"label": "Email", "value": t.get("email") or "-"},
            *([{"label": "Optional ID (Legacy)", "value": format_aadhaar_444(t.get("national_id") or "")}] if t.get("national_id") else []),
            {"label": "Village / Locality", "value": t.get("address_line") or "-"},
            *([{"label": "पता / गाँव (हिन्दी)", "value": t.get("address_line_hi")}] if t.get("address_line_hi") else []),
            {"label": "Post Office / PS", "value": f"{t.get('post_office') or '-'} / {t.get('police_station') or '-'}"},
            {"label": "Block / Subdivision", "value": f"{t.get('city_block') or '-'} / {t.get('subdivision') or '-'}"},
            {"label": "District / State / Country", "value": f"{t.get('district') or '-'}, {t.get('state') or '-'}, {t.get('country') or '-'}"},
            {"label": "PIN / Postal Code", "value": t.get("postal_code") or "-"},
        ],
        "changes": [],
    }


def _build_student_edit_preview(e: Dict[str, Any]) -> Dict[str, Any]:
    gender_eff = e.get("cur_gender") or e.get("gender") or ""
    changes: List[Dict[str, str]] = []
    mapping = [
        ("name", "cur_name", "Full Name"),
        ("name_hi", "cur_name_hi", "Name (Hindi)"),
        ("father_name", "cur_father_name", "Father's Name"),
        ("mother_name", "cur_mother_name", "Mother's Name"),
        ("dob", "cur_dob", "Date of Birth"),
        ("gender", "cur_gender", "Gender"),
        ("school_class", "cur_school_class", "Class"),
        ("batch", "cur_batch", "Batch"),
        ("stream", "cur_stream", "Stream"),
        ("national_id", "cur_national_id", "Aadhaar / 12-Digit ID"),
        ("photo", "cur_photo", "Passport Photo"),
        ("id_doc", "cur_id_doc", "ID Document"),
    ]
    for req_col, cur_col, lbl in mapping:
        nv = (e.get(req_col) or "").strip()
        if nv:
            ov = (e.get(cur_col) or "").strip() or "-"
            if req_col == "national_id":
                ov = mask_aadhaar_value(ov, gender_eff) or "-"
                nv = mask_aadhaar_value(nv, gender_eff) or nv
            elif req_col == "photo":
                ov = "Existing Photo" if ov != "-" else "None"
                nv = "New Photo Uploaded (preview below)"
            elif req_col == "id_doc":
                ov = "Existing Document" if ov != "-" else "None"
                nv = "New ID Document Uploaded (preview below)"
            changes.append({"label": lbl, "old": ov, "new": nv})
    return {
        "kind": "student_edit",
        "id": int(e["id"]),
        "title": e.get("cur_name") or "",
        "subtitle": f"Core Profile Edit Request • Adm #{e.get('cur_admission_number') or '-'} • Roll {e.get('cur_roll_number') or '-'}",
        "submitted_at": e.get("requested_at") or "",
        "photo": e.get("photo") or e.get("cur_photo") or "",
        "id_doc": e.get("id_doc") or e.get("cur_id_doc") or "",
        "proof_doc": e.get("proof_doc") or "",
        "changes": changes,
        "fields": [
            {"label": "Current Name", "value": e.get("cur_name") or "-"},
            {"label": "Username", "value": f"@{e.get('username') or '-'}"},
            {"label": "Admission / Roll No", "value": f"#{e.get('cur_admission_number') or '-'} / Roll {e.get('cur_roll_number') or '-'}"},
            {"label": "Gender / DOB", "value": f"{gender_eff or '-'} / {e.get('cur_dob') or '-'}"},
            {"label": "Father / Mother", "value": f"{e.get('cur_father_name') or '-'} / {e.get('cur_mother_name') or '-'}"},
            {"label": "Class / Batch / Stream", "value": f"{e.get('cur_school_class') or '-'} / {e.get('cur_batch') or '-'} / {e.get('cur_stream') or '-'}"},
            {"label": "Mobile (Masked if Female)", "value": mask_phone_value(e.get("cur_phone") or "", gender_eff) or "-"},
            {"label": "Email (Masked if Female)", "value": mask_email_value(e.get("cur_email") or "", gender_eff) or "-"},
            {"label": "Aadhaar / ID", "value": mask_aadhaar_value(e.get("cur_national_id") or "", gender_eff) or "-"},
            {"label": "Address", "value": ", ".join(x for x in (e.get("cur_address_line"), e.get("cur_post_office"), e.get("cur_police_station"), e.get("cur_city_block"), e.get("cur_subdivision"), e.get("cur_district"), e.get("cur_state"), e.get("cur_postal_code")) if x) or "-"},
        ],
    }


def _build_teacher_edit_preview(te: Dict[str, Any]) -> Dict[str, Any]:
    changes: List[Dict[str, str]] = []
    mapping = [
        ("full_name", "cur_full_name", "Full Name"),
        ("subject", "cur_subject", "Subject"),
        ("qualification", "cur_qualification", "Qualification"),
        ("phone", "cur_phone", "Mobile (10-Digit)"),
        ("email", "cur_email", "Email"),
        ("national_id", "cur_national_id", "Aadhaar / ID"),
        ("photo", "cur_photo", "Passport Photo"),
        ("id_doc", "cur_id_doc", "ID Document"),
    ]
    for req_col, cur_col, lbl in mapping:
        nv = (te.get(req_col) or "").strip()
        if nv:
            ov = (te.get(cur_col) or "").strip() or "-"
            if req_col == "phone":
                ov = format_mobile_10(ov) or "-"
                nv = format_mobile_10(nv) or nv
            elif req_col == "national_id":
                ov = format_aadhaar_444(ov) or "-"
                nv = format_aadhaar_444(nv) or nv
            elif req_col == "photo":
                ov = "Existing Photo" if ov != "-" else "None"
                nv = "New Photo Uploaded (preview below)"
            elif req_col == "id_doc":
                ov = "Existing Document" if ov != "-" else "None"
                nv = "New ID Document Uploaded (preview below)"
            changes.append({"label": lbl, "old": ov, "new": nv})
    return {
        "kind": "teacher_edit",
        "id": int(te["id"]),
        "title": te.get("cur_full_name") or "",
        "subtitle": f"Faculty Profile Edit Request • @{te.get('username') or '-'}",
        "submitted_at": te.get("requested_at") or "",
        "photo": te.get("photo") or te.get("cur_photo") or "",
        "id_doc": te.get("id_doc") or te.get("cur_id_doc") or "",
        "proof_doc": te.get("proof_doc") or "",
        "changes": changes,
        "fields": [
            {"label": "Current Name", "value": te.get("cur_full_name") or "-"},
            {"label": "Subject", "value": te.get("cur_subject") or "-"},
            {"label": "Qualification", "value": te.get("cur_qualification") or "-"},
            {"label": "Mobile", "value": format_mobile_10(te.get("cur_phone") or "") or "-"},
            {"label": "Email", "value": te.get("cur_email") or "-"},
            {"label": "Aadhaar / ID", "value": format_aadhaar_444(te.get("cur_national_id") or "") or "-"},
            {"label": "Address", "value": ", ".join(x for x in (te.get("cur_address_line"), te.get("cur_post_office"), te.get("cur_district"), te.get("cur_state"), te.get("cur_postal_code")) if x) or "-"},
        ],
    }


@admin_bp.route("/admissions", methods=["GET", "POST"])
@admin_required
@admin_permission_required("manage_admissions")
@require_module("module_admissions")
def admin_admissions() -> Any:
    actor, _ = get_actor_label("admin")
    conn = get_db_connection()
    try:
        if request.method == "POST":
            item_type = (request.form.get("item_type") or "").strip()
            item_id = request.form.get("item_id", type=int)
            decision = (request.form.get("decision") or "").strip().lower()
            ret_expand = (request.form.get("return_expand") or "").strip()
            now_str = now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")

            if item_type == "student_reg" and item_id:
                from app.services.admission_numbers import (
                    allocate_admission_number,
                    finalize_reserved_admission_number,
                    validate_admission_number,
                    void_reserved_admission_number,
                )
                reg = conn.execute("SELECT * FROM pending_registrations WHERE id = ? AND status = 'Pending'", (item_id,)).fetchone()
                if reg and decision == "approve":
                    reg_d = dict(reg)
                    raw_adm = str(reg_d.get("admission_number") or "").strip()
                    adm_no, adm_err = validate_admission_number(raw_adm, required=True)
                    if adm_err:
                        adm_no = allocate_admission_number(conn, tenant_id=1, state="reserved", pending_registration_id=item_id)
                    roll_no = reg_d.get("roll_number") or generate_next_roll_number(conn, reg_d.get("school_class") or "", reg_d.get("batch") or "")
                    cur_ins = conn.execute(
                        """
                        INSERT INTO students (
                            username, password_hash, email, name, name_hi, father_name, father_name_hi, mother_name, mother_name_hi, dob, gender,
                            phone, emergency_phone, national_id, id_type, national_id_masked, is_minor, roll_number, admission_number, academic_session,
                            batch, school_class, stream, admission_date,
                            address_line, address_line_hi, post_office, police_station, city_block, subdivision, district, state, country, postal_code,
                            photo, id_doc, status, approved_by_name, approved_by_role, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Active', ?, 'Admin', ?, ?)
                        """,
                        (
                            reg_d["username"], reg_d["password_hash"], reg_d["email"], reg_d["name"], reg_d.get("name_hi") or "",
                            reg_d["father_name"], reg_d.get("father_name_hi") or "",
                            reg_d["mother_name"], reg_d.get("mother_name_hi") or "",
                            reg_d["dob"], reg_d["gender"], reg_d["phone"], reg_d["emergency_phone"],
                            reg_d["national_id"], reg_d.get("id_type") or "none", reg_d.get("national_id_masked") or "",
                            int(reg_d.get("is_minor") or 0), roll_no, adm_no, reg_d["academic_session"], reg_d["batch"],
                            reg_d["school_class"], reg_d["stream"], reg_d.get("admission_date") or now_str[:10],
                            reg_d["address_line"], reg_d.get("address_line_hi") or "", reg_d["post_office"], reg_d["police_station"], reg_d["city_block"],
                            reg_d.get("subdivision") or "", reg_d["district"], reg_d["state"], reg_d["country"], reg_d["postal_code"],
                            reg_d["photo"], reg_d["id_doc"], actor, now_str, now_str,
                        ),
                    )
                    finalize_reserved_admission_number(conn, adm_no, tenant_id=1, student_id=int(cur_ins.lastrowid))
                    conn.execute(
                        "UPDATE pending_registrations SET status='Approved', admission_number=?, approved_by_role='Admin', approved_by_name=?, approved_at=? WHERE id=? AND status='Pending'",
                        (adm_no, actor, now_str, item_id),
                    )
                    conn.commit()
                    invalidate_search_cache()
                    flash(f"Approved admission for {reg_d['name']} (Adm #{adm_no}).", "success")
                elif reg and decision == "reject":
                    void_reserved_admission_number(conn, str(reg["admission_number"] or ""), tenant_id=1)
                    conn.execute("UPDATE pending_registrations SET status='Rejected' WHERE id=? AND status='Pending'", (item_id,))
                    conn.commit()
                    flash(f"Rejected admission application for {reg['name']}.", "info")

            elif item_type == "teacher_reg" and item_id:
                t_check = conn.execute("SELECT id, subject FROM teachers WHERE id=? AND status='Pending'", (item_id,)).fetchone()
                if not t_check:
                    flash("This faculty application is no longer pending.", "warning")
                elif decision == "approve":
                    raw_assign_sub = (request.form.get("assign_subject") or "").strip()
                    if raw_assign_sub == "__NEW__":
                        raw_assign_sub = (request.form.get("assign_subject_new") or "").strip()
                    assign_subject, _ = resolve_or_create_subject(conn, raw_assign_sub, actor=actor) if raw_assign_sub else ("", False)
                    assign_ct_class = (request.form.get("assign_class_teacher_class") or "").strip()
                    assign_ct_batch = (request.form.get("assign_class_teacher_batch") or "").strip()
                    final_sub = assign_subject
                    if not final_sub:
                        norm_existing, _ = resolve_or_create_subject(conn, (t_check["subject"] or "") or "General", actor=actor)
                        final_sub = norm_existing or "General"
                    cur_t = conn.execute(
                        "UPDATE teachers SET status='Active', subject=?, approved_by=?, approved_at=?, updated_at=? WHERE id=? AND status='Pending'",
                        (final_sub, actor, now_str, now_str, item_id),
                    )
                    if cur_t.rowcount == 1:
                        extras: List[str] = []
                        if assign_subject:
                            extras.append(f"Subject Teacher: {assign_subject}")
                        if assign_ct_class:
                            conn.execute(
                                "INSERT OR IGNORE INTO class_teacher_assignments (teacher_id, school_class, batch, assigned_by, assigned_at) VALUES (?, ?, ?, ?, ?)",
                                (item_id, assign_ct_class, assign_ct_batch, actor, now_str),
                            )
                            extras.append(f"Class Teacher: {assign_ct_class}" + (f" ({assign_ct_batch})" if assign_ct_batch else ""))
                        conn.commit()
                        invalidate_search_cache()
                        note_txt = f" — Assigned {', '.join(extras)}." if extras else "."
                        flash(f"Faculty account approved{note_txt}", "success")
                    else:
                        conn.rollback()
                        flash("Faculty application was already processed.", "warning")
                elif decision == "reject":
                    conn.execute("UPDATE teachers SET status='Rejected', updated_at=? WHERE id=? AND status='Pending'", (now_str, item_id))
                    conn.commit()
                    flash("Faculty application rejected.", "info")

            elif item_type == "student_edit" and item_id:
                req = conn.execute("SELECT * FROM profile_edit_requests WHERE id=? AND status='Pending'", (item_id,)).fetchone()
                if not req:
                    flash("This student edit request is no longer pending.", "warning")
                elif decision == "approve":
                    cur_e = conn.execute(
                        "UPDATE profile_edit_requests SET status='Approved', approved_by_role='Admin', approved_by_name=?, approved_at=? WHERE id=? AND status='Pending'",
                        (actor, now_str, item_id),
                    )
                    if cur_e.rowcount == 1:
                        updates = {
                            col: req[col]
                            for col in ("name", "name_hi", "father_name", "mother_name", "dob", "gender", "school_class", "batch", "stream", "national_id", "photo", "id_doc")
                            if col in req.keys() and req[col]
                        }
                        if updates:
                            set_clause = ", ".join(f"{k}=?" for k in updates) + ", updated_at=?"
                            conn.execute(f"UPDATE students SET {set_clause} WHERE id=?", (*updates.values(), now_str, req["student_id"]))
                        conn.commit()
                        invalidate_search_cache()
                        flash("Student profile edit approved.", "success")
                    else:
                        conn.rollback()
                        flash("Student profile edit was already processed.", "warning")
                elif decision == "reject":
                    conn.execute("UPDATE profile_edit_requests SET status='Rejected' WHERE id=? AND status='Pending'", (item_id,))
                    conn.commit()
                    flash("Student profile edit rejected.", "info")

            elif item_type == "teacher_edit" and item_id:
                req = conn.execute("SELECT * FROM teacher_edit_requests WHERE id=? AND status='Pending'", (item_id,)).fetchone()
                if not req:
                    flash("This faculty edit request is no longer pending.", "warning")
                elif decision == "approve":
                    cur_te = conn.execute(
                        "UPDATE teacher_edit_requests SET status='Approved', reviewed_by=?, reviewed_at=? WHERE id=? AND status='Pending'",
                        (actor, now_str, item_id),
                    )
                    if cur_te.rowcount == 1:
                        updates = {
                            col: req[col]
                            for col in ("full_name", "phone", "email", "subject", "qualification", "national_id", "photo", "id_doc")
                            if col in req.keys() and req[col]
                        }
                        if updates:
                            set_clause = ", ".join(f"{k}=?" for k in updates) + ", updated_at=?"
                            conn.execute(f"UPDATE teachers SET {set_clause} WHERE id=?", (*updates.values(), now_str, req["teacher_id"]))
                        conn.commit()
                        invalidate_search_cache()
                        flash("Faculty profile edit approved.", "success")
                    else:
                        conn.rollback()
                        flash("Faculty profile edit was already processed.", "warning")
                elif decision == "reject":
                    conn.execute("UPDATE teacher_edit_requests SET status='Rejected', reviewed_by=?, reviewed_at=? WHERE id=? AND status='Pending'", (actor, now_str, item_id))
                    conn.commit()
                    flash("Faculty profile edit rejected.", "info")

            return redirect(url_for("admin.admin_admissions", expand=ret_expand or None))

        counts = {
            "students": int(conn.execute("SELECT COUNT(*) FROM pending_registrations WHERE status='Pending'").fetchone()[0]),
            "faculty": int(conn.execute("SELECT COUNT(*) FROM teachers WHERE status='Pending'").fetchone()[0]),
            "student_edits": int(conn.execute("SELECT COUNT(*) FROM profile_edit_requests WHERE status='Pending'").fetchone()[0]),
            "teacher_edits": int(conn.execute("SELECT COUNT(*) FROM teacher_edit_requests WHERE status='Pending'").fetchone()[0]),
        }
        expand = (request.args.get("expand") or "").strip().lower()
        if expand not in ("students", "faculty", "student_edits", "teacher_edits"):
            expand = ""
        page = request.args.get("page", 1, type=int) or 1
        pp = resolve_per_page(request.args)

        pending_students: List[Dict[str, Any]] = []
        pending_teachers: List[Dict[str, Any]] = []
        pending_edits: List[Dict[str, Any]] = []
        pending_teacher_edits: List[Dict[str, Any]] = []
        pager = None

        if expand == "students":
            all_r = [dict(r) for r in conn.execute("SELECT * FROM pending_registrations WHERE status='Pending' ORDER BY id DESC").fetchall()]
            pager = search_rows_cached("adm_pend_stu", all_r, query=(request.args.get("q") or "").strip(), fields=("name", "name_hi", "username", "admission_number", "phone", "school_class", "batch"), page=page, per_page=pp)
            for item in pager["items"]:
                item["preview"] = _build_student_reg_preview(item)
            pending_students = pager["items"]
        elif expand == "faculty":
            all_r = [dict(r) for r in conn.execute("SELECT * FROM teachers WHERE status='Pending' ORDER BY id DESC").fetchall()]
            pager = search_rows_cached("adm_pend_tch", all_r, query=(request.args.get("q") or "").strip(), fields=("full_name", "full_name_hi", "username", "phone", "subject"), page=page, per_page=pp)
            for item in pager["items"]:
                item["preview"] = _build_teacher_reg_preview(item)
            pending_teachers = pager["items"]
        elif expand == "student_edits":
            all_r = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT e.*, s.username, s.name AS cur_name, s.name_hi AS cur_name_hi,
                           s.father_name AS cur_father_name,
                           s.mother_name AS cur_mother_name, s.dob AS cur_dob, s.gender AS cur_gender,
                           s.school_class AS cur_school_class, s.batch AS cur_batch, s.stream AS cur_stream,
                           s.national_id AS cur_national_id, s.phone AS cur_phone, s.email AS cur_email,
                           s.photo AS cur_photo, s.id_doc AS cur_id_doc,
                           s.admission_number AS cur_admission_number, s.roll_number AS cur_roll_number,
                           s.address_line AS cur_address_line, s.post_office AS cur_post_office,
                           s.police_station AS cur_police_station, s.city_block AS cur_city_block,
                           s.subdivision AS cur_subdivision, s.district AS cur_district,
                           s.state AS cur_state, s.postal_code AS cur_postal_code
                    FROM profile_edit_requests e
                    JOIN students s ON s.id = e.student_id
                    WHERE e.status = 'Pending'
                    ORDER BY e.id DESC
                    """
                ).fetchall()
            ]
            pager = paginate_items(all_r, page=page, per_page=pp)
            for item in pager["items"]:
                item["preview"] = _build_student_edit_preview(item)
            pending_edits = pager["items"]
        elif expand == "teacher_edits":
            all_r = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT e.*, t.username, t.full_name AS cur_full_name, t.phone AS cur_phone,
                           t.email AS cur_email, t.subject AS cur_subject, t.qualification AS cur_qualification,
                           t.national_id AS cur_national_id, t.photo AS cur_photo, t.id_doc AS cur_id_doc,
                           t.address_line AS cur_address_line,
                           t.post_office AS cur_post_office, t.district AS cur_district,
                           t.state AS cur_state, t.postal_code AS cur_postal_code
                    FROM teacher_edit_requests e
                    JOIN teachers t ON t.id = e.teacher_id
                    WHERE e.status = 'Pending'
                    ORDER BY e.id DESC
                    """
                ).fetchall()
            ]
            pager = paginate_items(all_r, page=page, per_page=pp)
            for item in pager["items"]:
                item["preview"] = _build_teacher_edit_preview(item)
            pending_teacher_edits = pager["items"]
    finally:
        conn.close()

    return render_template(
        "admin/admissions.html",
        counts=counts,
        expand=expand,
        pager=pager,
        pending_students=pending_students,
        pending_teachers=pending_teachers,
        pending_edits=pending_edits,
        pending_teacher_edits=pending_teacher_edits,
    )


# ------------------------------------------------------------------------------
# Faculty Management, Granular Permissions, Class Teacher Assignment & Attendance
# ------------------------------------------------------------------------------
@admin_bp.route("/faculty", methods=["GET", "POST"])
@admin_required
@admin_permission_required("manage_academics")
def admin_faculty() -> Any:
    cfg = get_institute_config()
    actor, _ = get_actor_label("admin")
    conn = get_db_connection()
    try:
        if request.method == "POST":
            action = (request.form.get("action") or "add_teacher").strip()
            now_str = now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")
            if action == "add_teacher":
                full_name = (request.form.get("full_name") or "").strip().upper()
                full_name_hi = (request.form.get("full_name_hi") or "").strip()[:120]
                username = (request.form.get("username") or "").strip()
                raw_pw = (request.form.get("password") or "").strip()
                generated_pw = False
                if not raw_pw:
                    import secrets as _sec
                    password = _sec.token_urlsafe(10)
                    generated_pw = True
                else:
                    password = raw_pw
                raw_sub = (request.form.get("subject") or "").strip()
                if raw_sub == "__NEW__":
                    raw_sub = (request.form.get("subject_new") or "").strip()
                subject, _ = resolve_or_create_subject(conn, raw_sub or "General", actor=actor)
                subject = subject or "General"
                qualification = (request.form.get("qualification") or "").strip()
                phone, _ = validate_phone(request.form.get("phone"), required=False)
                email = (request.form.get("email") or "").strip().lower()
                national_id, nid_err = validate_aadhaar_12(request.form.get("national_id"), required=False)
                from app.core.encryption_service import encrypt_sensitive as _enc_pii
                national_id_enc = _enc_pii(national_id, purpose="pii") if national_id else ""
                salary = safe_float(request.form.get("salary_amount"), 0.0)
                if salary < 0:
                    salary = 0.0
                addr = normalize_address(request.form, default_country=cfg.get("DEFAULT_COUNTRY", "India"))
                address_line_hi = (request.form.get("address_line_hi") or "").strip()[:200]
                perms = {
                    k: (1 if request.form.get(k, "1") == "1" else 0)
                    for k, _ in TEACHER_PERMISSION_FIELDS
                }
                if not full_name or not username or nid_err or (not generated_pw and len(password) < 8):
                    flash(nid_err or ("Faculty password must be at least 8 characters." if not generated_pw and len(password) < 8 else "Faculty name and username are required."), "danger")
                elif conn.execute("SELECT 1 FROM teachers WHERE LOWER(username)=LOWER(?)", (username,)).fetchone():
                    flash(f"Username '{username}' already exists.", "danger")
                else:
                    cur = conn.execute(
                        """
                        INSERT INTO teachers (
                            username, password_hash, full_name, full_name_hi, phone, email, national_id, subject, qualification, salary_amount,
                            address_line, address_line_hi, post_office, police_station, city_block, subdivision, district, state, country, postal_code,
                            can_add_student, can_edit_student, can_approve_admissions, can_update_fees, can_manage_exams, can_manage_mock_tests, can_post_notices,
                            status, approved_by, approved_at, joining_date, profile_completed, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Active', ?, ?, ?, 1, ?, ?)
                        """,
                        (
                            username, hash_password(password), full_name, full_name_hi, phone, email, national_id_enc, subject, qualification, salary,
                            addr["address_line"], address_line_hi, addr["post_office"], addr["police_station"], addr["city_block"], addr["subdivision"],
                            addr["district"], addr["state"], addr["country"], addr["postal_code"],
                            perms["can_add_student"], perms["can_edit_student"], perms["can_approve_admissions"],
                            perms["can_update_fees"], perms["can_manage_exams"], perms["can_manage_mock_tests"], perms["can_post_notices"],
                            actor, now_str, now_str[:10], now_str, now_str,
                        ),
                    )
                    new_tid = int(cur.lastrowid)
                    ct_cls = (request.form.get("class_teacher_class") or "").strip()
                    ct_bch = (request.form.get("class_teacher_batch") or "").strip()
                    if ct_cls:
                        conn.execute(
                            "INSERT OR IGNORE INTO class_teacher_assignments (teacher_id, school_class, batch, assigned_by, assigned_at) VALUES (?, ?, ?, ?, ?)",
                            (new_tid, ct_cls, ct_bch, actor, now_str),
                        )
                    conn.commit()
                    invalidate_search_cache()
                    flash(
                        f"Added faculty member {full_name} (@{username})." + (f" One-time temp password: {password}" if generated_pw else ""),
                        "success",
                    )

            elif action == "save_permissions":
                tid = request.form.get("teacher_id", type=int)
                if tid:
                    perms = {k: (1 if request.form.get(k) == "1" else 0) for k, _ in TEACHER_PERMISSION_FIELDS}
                    conn.execute(
                        """
                        UPDATE teachers SET
                            can_add_student=?, can_edit_student=?, can_approve_admissions=?,
                            can_update_fees=?, can_manage_exams=?, can_manage_mock_tests=?, can_post_notices=?, updated_at=?
                        WHERE id=?
                        """,
                        (
                            perms["can_add_student"], perms["can_edit_student"], perms["can_approve_admissions"],
                            perms["can_update_fees"], perms["can_manage_exams"], perms["can_manage_mock_tests"], perms["can_post_notices"],
                            now_str, tid,
                        ),
                    )
                    conn.commit()
                    flash("Faculty access permissions updated.", "success")

            elif action == "approve_teacher":
                tid = request.form.get("teacher_id", type=int)
                if tid:
                    from app.core.audit.service import record_audit_event
                    conn.execute(
                        "UPDATE teachers SET status='Active', approved_by=?, approved_at=?, updated_at=? WHERE id=?",
                        (actor, now_str, now_str, tid),
                    )
                    conn.commit()
                    record_audit_event("teacher_approved", actor_role="admin", actor_name=actor, target_type="teacher", target_id=tid, summary="Approved faculty account from Faculty Hub.", conn=conn)
                    invalidate_search_cache()
                    flash("Faculty member approved and activated.", "success")

            elif action == "assign_class_teacher":
                tid = request.form.get("teacher_id", type=int)
                sc = (request.form.get("school_class") or "").strip()
                bch = (request.form.get("batch") or "").strip()
                if tid and sc:
                    conn.execute(
                        "INSERT OR IGNORE INTO class_teacher_assignments (teacher_id, school_class, batch, assigned_by, assigned_at) VALUES (?, ?, ?, ?, ?)",
                        (tid, sc, bch, actor, now_str),
                    )
                    conn.commit()
                    flash(f"Assigned Class Teacher for {sc} ({bch or 'All Batches'}).", "success")

            elif action == "remove_class_teacher":
                cid = request.form.get("assignment_id", type=int)
                if cid:
                    conn.execute("DELETE FROM class_teacher_assignments WHERE id=?", (cid,))
                    conn.commit()
                    flash("Class Teacher assignment removed.", "info")

            elif action == "revoke_single_permission":
                tid = request.form.get("teacher_id", type=int)
                pkey = (request.form.get("permission_key") or "").strip()
                valid_pkeys = {k for k, _ in TEACHER_PERMISSION_FIELDS}
                if tid and pkey in valid_pkeys:
                    conn.execute(f"UPDATE teachers SET {pkey}=0, updated_at=? WHERE id=?", (now_str, tid))
                    conn.commit()
                    invalidate_search_cache()
                    flash("Permission removed from faculty member.", "info")
                return redirect(url_for("admin.admin_faculty", perm=request.form.get("return_perm") or pkey, q=request.form.get("return_q") or ""))

            elif action == "toggle_status":
                tid = request.form.get("teacher_id", type=int)
                new_status = (request.form.get("status") or "Active").strip()
                if tid and new_status in ("Active", "Inactive", "Left", "Pending"):
                    conn.execute(
                        "UPDATE teachers SET status=?, active_session_token=CASE WHEN ? IN ('Inactive','Left','Pending') THEN '' ELSE active_session_token END, updated_at=? WHERE id=?",
                        (new_status, new_status, now_str, tid),
                    )
                    conn.commit()
                    if new_status in ("Inactive", "Left", "Pending"):
                        from app.core.sessions import revoke_all_user_web_sessions
                        revoke_all_user_web_sessions("teacher", tid)
                    invalidate_search_cache()
                    flash("Faculty status updated.", "success")
            ret_params: Dict[str, Any] = {}
            if (request.form.get("return_show_all") or "").strip() == "1":
                ret_params["show_all"] = 1
            if (request.form.get("return_q") or "").strip():
                ret_params["q"] = request.form.get("return_q").strip()
            if (request.form.get("return_perm") or "").strip():
                ret_params["perm"] = request.form.get("return_perm").strip()
            if (request.form.get("return_page") or "").strip().isdigit():
                ret_params["page"] = int(request.form.get("return_page").strip())
            return redirect(url_for("admin.admin_faculty", **ret_params))

        q = (request.args.get("q") or "").strip()
        perm_filter = (request.args.get("perm") or "").strip()
        valid_pkeys = {k for k, _ in TEACHER_PERMISSION_FIELDS}
        if perm_filter not in valid_pkeys:
            perm_filter = ""
        show_all = (request.args.get("show_all") or "").strip() == "1"
        page = request.args.get("page", 1, type=int) or 1
        search_id = (request.args.get("search_id") or "").strip()

        total_teachers_count = int(conn.execute("SELECT COUNT(*) FROM teachers").fetchone()[0])
        perm_counts = {
            k: int(conn.execute(f"SELECT COUNT(*) FROM teachers WHERE COALESCE({k}, 0) = 1").fetchone()[0])
            for k, _ in TEACHER_PERMISSION_FIELDS
        }
        list_loaded = bool(q or perm_filter or show_all)
        if list_loaded:
            sql_t = "SELECT * FROM teachers"
            if perm_filter:
                sql_t += f" WHERE COALESCE({perm_filter}, 0) = 1"
            sql_t += " ORDER BY id DESC"
            base_rows = [dict(r) for r in conn.execute(sql_t).fetchall()]
            pager = search_rows_cached(
                f"admin_faculty:{perm_filter or 'all'}",
                base_rows,
                query=q,
                fields=("full_name", "full_name_hi", "username", "subject", "phone", "email", "qualification"),
                page=page,
                per_page=resolve_per_page(request.args),
                search_id=search_id,
            )
            teachers = pager["items"]
        else:
            pager = paginate_items([], page=1, per_page=resolve_per_page(request.args))
            teachers = []

        class_assignments = [
            dict(r)
            for r in conn.execute(
                "SELECT cta.*, t.full_name AS teacher_name, t.subject AS teacher_subject FROM class_teacher_assignments cta JOIN teachers t ON t.id=cta.teacher_id ORDER BY cta.school_class ASC, cta.batch ASC"
            ).fetchall()
        ]
    finally:
        conn.close()
    return render_template(
        "admin/faculty.html",
        teachers=teachers,
        pager=pager,
        search_q=q,
        perm_filter=perm_filter,
        show_all=show_all,
        list_loaded=list_loaded,
        total_teachers_count=total_teachers_count,
        perm_counts=perm_counts,
        permission_fields=TEACHER_PERMISSION_FIELDS,
        class_assignments=class_assignments,
    )


@admin_bp.route("/api/teacher-search")
@admin_required
def admin_api_teacher_search() -> Any:
    """5-minute cached typo-tolerant teacher search for Class Teacher & Subject Teacher assignment pickers."""
    q = (request.args.get("q") or "").strip()
    page = request.args.get("page", 1, type=int) or 1
    if not q:
        return jsonify({"ok": True, "items": [], "total": 0})
    conn = get_db_connection()
    try:
        rows = [
            dict(r)
            for r in conn.execute(
                "SELECT id, full_name, username, subject, phone, status FROM teachers WHERE status='Active' ORDER BY full_name ASC"
            ).fetchall()
        ]
    finally:
        conn.close()
    pager = search_rows_cached(
        "admin_active_teachers_picker",
        rows,
        query=q,
        fields=("full_name", "username", "subject", "phone"),
        page=page,
        per_page=resolve_per_page(request.args),
    )
    return jsonify({
        "ok": True,
        "items": [
            {
                "id": int(r["id"]),
                "full_name": r["full_name"],
                "username": r["username"],
                "subject": r.get("subject") or "General",
                "phone": format_mobile_10(r.get("phone") or ""),
            }
            for r in pager["items"]
        ],
        "total": pager["total"],
        "page": pager["page"],
        "total_pages": pager["total_pages"],
    })


@admin_bp.route("/api/subjects", methods=["GET", "POST"])
@admin_required
def admin_api_subjects() -> Any:
    """
    Canonical Subject Catalog API.
    - GET: returns all stored canonical subject names sorted alphabetically.
    - POST: adds a new subject (or resolves case/shorthand duplicates like 'math'/'PHYSICS'
      to the existing stored subject name so spelling differences never cause mismatches).
    """
    actor, _ = get_actor_label("admin")
    conn = get_db_connection()
    try:
        if request.method == "POST":
            payload = request.get_json(silent=True) or request.form
            scope = (request.args.get("scope") or payload.get("scope") or "").strip().lower()
            raw_name = (payload.get("name") or payload.get("subject_name") or "").strip()
            if not raw_name:
                return jsonify({"ok": False, "error": "Subject name is required."}), 400
            if len(raw_name) > 80:
                return jsonify({"ok": False, "error": "Subject name must be under 80 characters."}), 400
            canonical_name, existed = resolve_or_create_subject(conn, raw_name, actor=actor, allow_create=True)
            conn.commit()
            subjects = [s["name"] for s in list_db_available_subjects(conn)] if scope == "db" else list_catalog_subjects(conn)
            msg = (
                f"Matched existing stored subject '{canonical_name}' (prevented duplicate spelling)."
                if existed
                else f"Added '{canonical_name}' to stored subjects catalog."
            )
            return jsonify({
                "ok": True,
                "name": canonical_name,
                "existed": existed,
                "message": msg,
                "subjects": subjects,
            })
        scope = (request.args.get("scope") or "").strip().lower()
        subjects = [s["name"] for s in list_db_available_subjects(conn)] if scope == "db" else list_catalog_subjects(conn)
        return jsonify({"ok": True, "subjects": subjects})
    finally:
        conn.close()


def _validate_att_date_not_future(raw_date: str) -> Tuple[str, Optional[str]]:
    """Ensure attendance date is valid YYYY-MM-DD and NOT in the future."""
    import datetime as _dt
    today_s = now_in_timezone().strftime("%Y-%m-%d")
    d = str(raw_date or today_s).strip()[:10]
    try:
        _dt.datetime.strptime(d, "%Y-%m-%d")
    except ValueError:
        return today_s, f"Invalid date '{d}'. Use YYYY-MM-DD format."
    if d > today_s:
        return today_s, f"Cannot mark or load future attendance date ({d}). Latest allowed date is {today_s}."
    return d, None


@admin_bp.route("/faculty-attendance", methods=["GET", "POST"])
@admin_required
@admin_permission_required("manage_attendance")
@require_module("module_teacher_attendance")
def admin_faculty_attendance() -> Any:
    now = now_in_timezone()
    raw_att_date = (request.values.get("date") or now.strftime("%Y-%m-%d")).strip()[:10]
    att_date, date_err = _validate_att_date_not_future(raw_att_date)
    view_mode = (request.args.get("view") or "daily").strip().lower()
    if view_mode not in ("daily", "monthly"):
        view_mode = "daily"
    rep_year = request.args.get("year", now.year, type=int) or now.year
    rep_month = request.args.get("month", now.month, type=int) or now.month
    if rep_month < 1 or rep_month > 12:
        rep_month = now.month
    actor, _ = get_actor_label("admin")

    conn = get_db_connection()
    try:
        if request.method == "POST":
            if date_err:
                flash(date_err, "danger")
                return redirect(url_for("admin.admin_faculty_attendance", date=att_date))
            now_str = now.strftime("%Y-%m-%d %H:%M:%S")
            for tid_s in request.form.getlist("teacher_id[]"):
                if not tid_s.isdigit():
                    continue
                tid = int(tid_s)
                st = (request.form.get(f"status_{tid}") or "Present").strip()
                remarks = (request.form.get(f"remarks_{tid}") or "").strip()[:160]
                if st in ("Present", "Absent", "Leave", "Half-Day"):
                    conn.execute(
                        """
                        INSERT INTO teacher_attendance (teacher_id, att_date, status, remarks, marked_by, created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(teacher_id, att_date) DO UPDATE SET status=excluded.status, remarks=excluded.remarks, marked_by=excluded.marked_by, updated_at=excluded.updated_at
                        """,
                        (tid, att_date, st, remarks, actor, now_str, now_str),
                    )
            conn.commit()
            flash(f"Faculty attendance saved for {att_date}.", "success")
            return redirect(url_for("admin.admin_faculty_attendance", date=att_date))

        if date_err and request.method == "GET" and view_mode == "daily":
            flash(date_err, "warning")
        teachers = [dict(r) for r in conn.execute("SELECT id, full_name, username, subject FROM teachers WHERE status='Active' ORDER BY full_name ASC").fetchall()]
        att_map = {int(r["teacher_id"]): dict(r) for r in conn.execute("SELECT * FROM teacher_attendance WHERE att_date=?", (att_date,)).fetchall()}

        monthly_rows: List[Dict[str, Any]] = []
        if view_mode == "monthly":
            prefix = f"{rep_year:04d}-{rep_month:02d}-"
            recs = conn.execute("SELECT teacher_id, status FROM teacher_attendance WHERE att_date LIKE ?", (f"{prefix}%",)).fetchall()
            m_map: Dict[int, Dict[str, int]] = {}
            for r in recs:
                b = m_map.setdefault(int(r["teacher_id"]), {"Present": 0, "Absent": 0, "Leave": 0, "Half-Day": 0})
                if r["status"] in b:
                    b[r["status"]] += 1
            for t in teachers:
                c = m_map.get(int(t["id"]), {"Present": 0, "Absent": 0, "Leave": 0, "Half-Day": 0})
                tot = sum(c.values())
                eff = c["Present"] + 0.5 * c["Half-Day"]
                monthly_rows.append({**t, **c, "total": tot, "pct": round(eff * 100.0 / tot, 1) if tot else 0.0})
    finally:
        conn.close()
    return render_template(
        "admin/faculty_attendance.html",
        teachers=teachers,
        att_map=att_map,
        att_date=att_date,
        view_mode=view_mode,
        monthly_rows=monthly_rows,
        rep_year=rep_year,
        rep_month=rep_month,
        month_names=MONTH_NAMES,
        year_options=list(range(now.year - 2, now.year + 2)),
    )


@admin_bp.route("/faculty-attendance/mark-one", methods=["POST"])
@admin_required
@admin_permission_required("manage_attendance")
@require_module("module_teacher_attendance")
def admin_faculty_attendance_mark_one() -> Any:
    """Instant AJAX auto-save for Faculty Attendance (P / A / L / H)."""
    actor, _ = get_actor_label("admin")
    body = request.get_json(silent=True) or request.form
    tid = int(body.get("teacher_id") or 0)
    raw_date = str(body.get("date") or now_in_timezone().strftime("%Y-%m-%d")).strip()[:10]
    att_date, date_err = _validate_att_date_not_future(raw_date)
    if date_err:
        return jsonify({"ok": False, "error": date_err}), 400
    status = str(body.get("status") or "").strip()
    remarks = str(body.get("remarks") or "").strip()[:160]
    if not tid or status not in ("Present", "Absent", "Leave", "Half-Day"):
        return jsonify({"ok": False, "error": "Invalid teacher_id or status."}), 400
    now_str = now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")
    conn = get_db_connection()
    try:
        conn.execute(
            """
            INSERT INTO teacher_attendance (teacher_id, att_date, status, remarks, marked_by, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(teacher_id, att_date) DO UPDATE SET
                status=excluded.status,
                remarks=CASE WHEN excluded.remarks != '' THEN excluded.remarks ELSE teacher_attendance.remarks END,
                marked_by=excluded.marked_by,
                updated_at=excluded.updated_at
            """,
            (tid, att_date, status, remarks, actor, now_str, now_str),
        )
        conn.commit()
    finally:
        conn.close()
    return jsonify({"ok": True, "teacher_id": tid, "date": att_date, "status": status, "saved_at": now_str})


@admin_bp.route("/faculty-payouts", methods=["GET", "POST"])
@admin_required
@admin_permission_required("manage_attendance")
@require_module("module_teacher_attendance")
def admin_faculty_payouts() -> Any:
    now = now_in_timezone()
    default_period = f"{now.strftime('%B')} {now.year}"
    actor, _ = get_actor_label("admin")
    conn = get_db_connection()
    try:
        if request.method == "POST":
            action = (request.form.get("action") or "add_payout").strip()
            now_str = now.strftime("%Y-%m-%d %H:%M:%S")
            if action == "delete_payout":
                pid = request.form.get("payout_id", type=int)
                if pid:
                    from app.core.audit.service import record_audit_event
                    cur = conn.execute("DELETE FROM teacher_payments WHERE id = ?", (pid,))
                    if cur.rowcount:
                        conn.commit()
                        record_audit_event("faculty_payout_deleted", actor_role="admin", actor_name=actor, target_type="teacher_payment", target_id=pid, summary="Undid/deleted faculty payout record.", conn=conn)
                        flash("Faculty payout entry removed.", "info")
                return redirect(url_for("admin.admin_faculty_payouts"))
            tid = request.form.get("teacher_id", type=int)
            period = (request.form.get("payment_period") or default_period).strip()
            amt = safe_float(request.form.get("amount"), 0.0)
            mode = (request.form.get("payment_mode") or "Bank Transfer").strip()
            ref = (request.form.get("reference_no") or "").strip()
            if tid and amt > 0:
                conn.execute(
                    """
                    INSERT INTO teacher_payments (teacher_id, payment_period, amount, payment_date, payment_mode, reference_no, status, paid_by, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, 'Paid', ?, ?, ?)
                    """,
                    (tid, period, amt, now.strftime("%Y-%m-%d"), mode, ref, actor, now_str, now_str),
                )
                conn.commit()
                flash("Faculty payout recorded.", "success")
            return redirect(url_for("admin.admin_faculty_payouts"))

        teachers = [dict(r) for r in conn.execute("SELECT id, full_name, subject, salary_amount FROM teachers WHERE status='Active' ORDER BY full_name ASC").fetchall()]
        payouts = [
            dict(r)
            for r in conn.execute(
                "SELECT tp.*, t.full_name AS teacher_name FROM teacher_payments tp JOIN teachers t ON t.id=tp.teacher_id ORDER BY tp.id DESC LIMIT 60"
            ).fetchall()
        ]
    finally:
        conn.close()
    return render_template("admin/faculty_payouts.html", teachers=teachers, payouts=payouts, default_period=default_period)


@admin_bp.route("/faculty/<int:teacher_id>/print")
@admin_required
def admin_faculty_selective_print(teacher_id: int) -> Any:
    """Admin selective single-teacher print view (toggleable sections + compact A4)."""
    now = now_in_timezone()
    actor, _ = get_actor_label("admin")
    conn = get_db_connection()
    try:
        trow = conn.execute("SELECT * FROM teachers WHERE id = ?", (teacher_id,)).fetchone()
        if not trow:
            flash("Faculty member not found.", "warning")
            return redirect(url_for("admin.admin_faculty"))
        t = dict(trow)

        class_assignments = [
            dict(r)
            for r in conn.execute(
                "SELECT school_class, batch, assigned_at FROM class_teacher_assignments WHERE teacher_id = ? ORDER BY school_class ASC, batch ASC",
                (teacher_id,),
            ).fetchall()
        ]

        subject_assignments = [
            dict(r)
            for r in conn.execute(
                """
                SELECT DISTINCT e.name AS exam_name, e.academic_session,
                       es.subject_name, es.exam_date, es.max_marks
                FROM exam_subjects es
                JOIN exams e ON e.id = es.exam_id
                LEFT JOIN teacher_subject_assignments tsa ON tsa.subject_id = es.id AND tsa.exam_id = es.exam_id
                WHERE es.assigned_teacher_id = ? OR tsa.teacher_id = ?
                ORDER BY es.exam_date DESC, e.id DESC, es.subject_name ASC
                LIMIT 40
                """,
                (teacher_id, teacher_id),
            ).fetchall()
        ]

        perm_summary = [
            {"key": k, "label": lbl, "allowed": bool(t.get(k))}
            for k, lbl in TEACHER_PERMISSION_FIELDS
        ]
        if "can_manage_mock_tests" in t and not any(p["key"] == "can_manage_mock_tests" for p in perm_summary):
            perm_summary.append({"key": "can_manage_mock_tests", "label": "Manage Online CBT Mock Tests", "allowed": bool(t.get("can_manage_mock_tests"))})

        att_rows = conn.execute(
            "SELECT status FROM teacher_attendance WHERE teacher_id = ?",
            (teacher_id,),
        ).fetchall()
        present = sum(1 for r in att_rows if r["status"] == "Present")
        half_day = sum(1 for r in att_rows if r["status"] == "Half-Day")
        absent = sum(1 for r in att_rows if r["status"] == "Absent")
        leave = sum(1 for r in att_rows if r["status"] == "Leave")
        total_att = len(att_rows)
        eff = present + 0.5 * half_day
        att_summary = {
            "present": present,
            "half_day": half_day,
            "absent": absent,
            "leave": leave,
            "total": total_att,
            "pct": round(eff * 100.0 / total_att, 1) if total_att else 0.0,
        }
        att_recent = [
            dict(r)
            for r in conn.execute(
                """
                SELECT att_date, status, check_in_time, remarks, marked_by
                FROM teacher_attendance
                WHERE teacher_id = ?
                ORDER BY att_date DESC, id DESC
                LIMIT 15
                """,
                (teacher_id,),
            ).fetchall()
        ]

        payouts = [
            dict(r)
            for r in conn.execute(
                """
                SELECT payment_period, amount, payment_date, payment_mode, reference_no, status, notes
                FROM teacher_payments
                WHERE teacher_id = ?
                ORDER BY id DESC
                LIMIT 36
                """,
                (teacher_id,),
            ).fetchall()
        ]
        payout_total = round(sum(safe_float(p.get("amount"), 0.0) for p in payouts if (p.get("status") or "Paid").lower() == "paid"), 2)

        settings_map = get_all_settings()
        principal_signature_path = __import__("app.config.settings", fromlist=["resolve_existing_media"]).resolve_existing_media(settings_map.get("principal_signature_path"))
    finally:
        conn.close()

    return render_template(
        "print/teacher_selective_profile_print.html",
        teacher=t,
        class_assignments=class_assignments,
        subject_assignments=subject_assignments,
        perm_summary=perm_summary,
        att_summary=att_summary,
        att_recent=att_recent,
        payouts=payouts,
        payout_total=payout_total,
        generated_at=now.strftime("%Y-%m-%d %H:%M"),
        generated_by=actor,
        principal_signature_path=principal_signature_path,
    )


# ------------------------------------------------------------------------------
# Student Attendance — On-Demand 50/Page Pagination, Whole-Month Matrix & Print
# ------------------------------------------------------------------------------
@admin_bp.route("/attendance", methods=["GET", "POST"])
@admin_required
@admin_permission_required("manage_attendance")
@require_module("module_attendance")
def admin_attendance() -> Any:
    now = now_in_timezone()
    raw_att_date = (request.values.get("date") or now.strftime("%Y-%m-%d")).strip()[:10]
    att_date, date_err = _validate_att_date_not_future(raw_att_date)
    cls_filter = (request.values.get("school_class") or "").strip()
    batch_filter = (request.values.get("batch") or "").strip()
    q_filter = (request.args.get("q") or "").strip()
    view_mode = (request.args.get("view") or "daily").strip().lower()
    if view_mode not in ("daily", "monthly"):
        view_mode = "daily"
    rep_year = request.args.get("year", now.year, type=int) or now.year
    raw_month = (request.args.get("month") or "").strip()
    rep_month = int(raw_month) if raw_month.isdigit() else now.month
    if rep_month < 0 or rep_month > 12:
        rep_month = now.month
    page = request.args.get("page", 1, type=int) or 1
    search_id = (request.args.get("search_id") or "").strip()
    actor, _ = get_actor_label("admin")

    conn = get_db_connection()
    try:
        if request.method == "POST":
            if date_err:
                flash(date_err, "danger")
                return redirect(url_for("admin.admin_attendance", date=att_date, school_class=cls_filter, batch=batch_filter, load="1"))
            now_str = now.strftime("%Y-%m-%d %H:%M:%S")
            for sid_s in request.form.getlist("student_id[]"):
                if not sid_s.isdigit():
                    continue
                sid = int(sid_s)
                st = (request.form.get(f"status_{sid}") or "Present").strip()
                rem = (request.form.get(f"remark_{sid}") or "").strip()[:160]
                if st in ("Present", "Absent", "Leave"):
                    conn.execute(
                        """
                        INSERT INTO attendance (student_id, att_date, status, batch, remark, marked_by_teacher, created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(student_id, att_date) DO UPDATE SET status=excluded.status, remark=excluded.remark, marked_by_teacher=excluded.marked_by_teacher, updated_at=excluded.updated_at
                        """,
                        (sid, att_date, st, batch_filter, rem, actor, now_str, now_str),
                    )
            conn.commit()
            flash(f"Student attendance saved for {att_date}.", "success")
            return redirect(url_for("admin.admin_attendance", date=att_date, school_class=cls_filter, batch=batch_filter, load="1"))

        students: List[Dict[str, Any]] = []
        att_map: Dict[int, str] = {}
        remark_map: Dict[int, str] = {}
        att_per_page = resolve_per_page(request.args, default=50)
        pager = paginate_items([], page=1, per_page=att_per_page)
        list_loaded = False
        monthly_matrix: Optional[Dict[str, Any]] = None
        monthly_rows: List[Dict[str, Any]] = []
        monthly_pager = None
        monthly_loaded = False

        if view_mode == "daily":
            if date_err and request.method == "GET":
                flash(date_err, "warning")
            list_loaded = (request.args.get("load") == "1") or bool(cls_filter) or bool(batch_filter) or bool(q_filter)
            if list_loaded:
                pager = search_students_cached(
                    conn,
                    query=q_filter,
                    school_class=cls_filter,
                    batch=batch_filter,
                    status="Active",
                    page=page,
                    per_page=att_per_page,
                    search_id=search_id,
                )
                students = [
                    {
                        "id": int(s["id"]),
                        "name": s.get("name") or "",
                        "school_class": s.get("school_class") or "",
                        "batch": s.get("batch") or "",
                        "roll_number": s.get("roll_number") or "",
                        "admission_number": s.get("admission_number") or "",
                        "admission_date": s.get("admission_date") or "",
                    }
                    for s in pager["items"]
                ]
                sids = [s["id"] for s in students]
                if sids:
                    ph = ",".join("?" for _ in sids)
                    att_rows = conn.execute(
                        f"SELECT student_id, status, remark FROM attendance WHERE att_date=? AND student_id IN ({ph})",
                        (att_date, *sids),
                    ).fetchall()
                    att_map = {int(r["student_id"]): r["status"] for r in att_rows}
                    remark_map = {int(r["student_id"]): (r["remark"] or "") for r in att_rows}
        else:
            monthly_loaded = (request.args.get("apply") == "1") or bool(q_filter)
            if monthly_loaded:
                monthly_matrix = build_student_monthly_matrix(
                    conn,
                    year=rep_year,
                    month=rep_month,
                    school_class=cls_filter,
                    batch=batch_filter,
                    query=q_filter,
                )
                monthly_pager = paginate_items(monthly_matrix["rows"], page=page, per_page=resolve_per_page(request.args))
                monthly_rows = monthly_pager["items"]
    finally:
        conn.close()

    return render_template(
        "admin/attendance.html",
        students=students,
        pager=pager,
        list_loaded=list_loaded,
        att_map=att_map,
        remark_map=remark_map,
        att_date=att_date,
        cls_filter=cls_filter,
        batch_filter=batch_filter,
        search_q=q_filter,
        view_mode=view_mode,
        monthly_loaded=monthly_loaded,
        monthly_matrix=monthly_matrix,
        monthly_rows=monthly_rows,
        monthly_pager=monthly_pager,
        rep_year=rep_year,
        rep_month=rep_month,
        month_names=MONTH_NAMES,
        year_options=list(range(now.year - 2, now.year + 2)),
    )


@admin_bp.route("/attendance/monthly.pdf")
@admin_required
@admin_permission_required("manage_attendance")
@require_module("module_attendance")
def admin_attendance_monthly_pdf() -> Any:
    """Downloadable pure-Python ReportLab Landscape A4 Monthly Attendance Matrix PDF."""
    now = now_in_timezone()
    rep_year = request.args.get("year", now.year, type=int) or now.year
    raw_month = (request.args.get("month") or "").strip()
    rep_month = int(raw_month) if raw_month.isdigit() else now.month
    cls_filter = (request.args.get("school_class") or "").strip()
    batch_filter = (request.args.get("batch") or "").strip()
    q_filter = (request.args.get("q") or "").strip()
    student_id = request.args.get("student_id", type=int) or None

    conn = get_db_connection()
    try:
        matrix = build_student_monthly_matrix(
            conn,
            year=rep_year,
            month=rep_month,
            school_class=cls_filter,
            batch=batch_filter,
            query=q_filter,
            student_id=student_id,
        )
    finally:
        conn.close()

    pdf = build_monthly_attendance_matrix_pdf(
        matrix,
        cfg=get_institute_config(),
        cls_filter=cls_filter,
        batch_filter=batch_filter,
    )
    safe_lbl = f"attendance_{rep_year}_{rep_month:02d}.pdf"
    return Response(pdf, mimetype="application/pdf", headers={"Content-Disposition": f'inline; filename="{safe_lbl}"'})


@admin_bp.route("/attendance/monthly/print")
@admin_required
@require_module("module_attendance")
def admin_attendance_monthly_print() -> Any:
    """
    Printable Whole-Month (Day-by-Day 1..31) or Count-Only Monthly/Yearly Attendance Report.
    Supports: mode=full|summary, fit=single|multi, student_id (single student) or filtered class/batch/query.
    """
    now = now_in_timezone()
    rep_year = request.args.get("year", now.year, type=int) or now.year
    raw_month = (request.args.get("month") or "").strip()
    rep_month = int(raw_month) if raw_month.isdigit() else now.month
    cls_filter = (request.args.get("school_class") or "").strip()
    batch_filter = (request.args.get("batch") or "").strip()
    q_filter = (request.args.get("q") or "").strip()
    student_id = request.args.get("student_id", type=int) or None
    mode = (request.args.get("mode") or "full").strip().lower()
    if mode not in ("full", "summary"):
        mode = "full"
    fit = (request.args.get("fit") or "multi").strip().lower()
    if fit not in ("single", "multi"):
        fit = "multi"

    conn = get_db_connection()
    try:
        matrix = build_student_monthly_matrix(
            conn,
            year=rep_year,
            month=rep_month,
            school_class=cls_filter,
            batch=batch_filter,
            query=q_filter,
            student_id=student_id,
        )
    finally:
        conn.close()

    return render_template(
        "print/attendance_monthly_print.html",
        matrix=matrix,
        mode=mode,
        fit=fit,
        cls_filter=cls_filter,
        batch_filter=batch_filter,
        month_names=MONTH_NAMES,
        back_url=url_for("admin.admin_attendance", view="monthly", year=rep_year, month=rep_month, school_class=cls_filter, batch=batch_filter, q=q_filter, apply="1"),
        generated_at=now.strftime("%d %b %Y, %I:%M %p"),
    )


@admin_bp.route("/attendance/mark-one", methods=["POST"])
@admin_required
@admin_permission_required("manage_attendance")
@require_module("module_attendance")
def admin_attendance_mark_one() -> Any:
    """Instant AJAX auto-save when clicking P / A / L (no manual Save button needed)."""
    actor, _ = get_actor_label("admin")
    body = request.get_json(silent=True) or request.form
    sid = int(body.get("student_id") or 0)
    raw_date = str(body.get("date") or now_in_timezone().strftime("%Y-%m-%d")).strip()[:10]
    att_date, date_err = _validate_att_date_not_future(raw_date)
    if date_err:
        return jsonify({"ok": False, "error": date_err}), 400
    status = str(body.get("status") or "").strip()
    remark = str(body.get("remark") or "").strip()[:160]
    if not sid or status not in ("Present", "Absent", "Leave"):
        return jsonify({"ok": False, "error": "Invalid student_id or status."}), 400
    now_str = now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")
    conn = get_db_connection()
    try:
        stu = conn.execute("SELECT id, batch, admission_date FROM students WHERE id=?", (sid,)).fetchone()
        if not stu:
            return jsonify({"ok": False, "error": "Student not found."}), 404
        adm_dt = str(stu["admission_date"] or "").strip()[:10]
        if adm_dt and att_date < adm_dt:
            return jsonify({"ok": False, "error": f"Cannot mark attendance before admission date ({adm_dt})."}), 400
        conn.execute(
            """
            INSERT INTO attendance (student_id, att_date, status, batch, remark, marked_by_teacher, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(student_id, att_date) DO UPDATE SET
                status=excluded.status,
                remark=CASE WHEN excluded.remark != '' THEN excluded.remark ELSE attendance.remark END,
                marked_by_teacher=excluded.marked_by_teacher,
                updated_at=excluded.updated_at
            """,
            (sid, att_date, status, stu["batch"] or "", remark, actor, now_str, now_str),
        )
        conn.commit()
    finally:
        conn.close()
    return jsonify({"ok": True, "student_id": sid, "date": att_date, "status": status, "saved_at": now_str})


@admin_bp.route("/attendance/mark-bulk", methods=["POST"])
@admin_required
@admin_permission_required("manage_attendance")
@require_module("module_attendance")
def admin_attendance_mark_bulk() -> Any:
    """Instant AJAX auto-save for 'Mark Current Page Present' / 'Mark All Present'."""
    actor, _ = get_actor_label("admin")
    body = request.get_json(silent=True) or {}
    raw_date = str(body.get("date") or now_in_timezone().strftime("%Y-%m-%d")).strip()[:10]
    att_date, date_err = _validate_att_date_not_future(raw_date)
    if date_err:
        return jsonify({"ok": False, "error": date_err}), 400
    records = body.get("records") or []
    if not isinstance(records, list) or not records:
        return jsonify({"ok": False, "error": "No records provided."}), 400
    now_str = now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")
    saved = 0
    skipped = 0
    conn = get_db_connection()
    try:
        clean_recs: List[Tuple[int, str]] = []
        for rec in records[:1000]:
            sid = int(rec.get("student_id") or 0)
            st = str(rec.get("status") or "").strip()
            if sid and st in ("Present", "Absent", "Leave"):
                clean_recs.append((sid, st))
        stu_map: Dict[int, Tuple[str, str]] = {}
        if clean_recs:
            sids = list({sid for sid, _ in clean_recs})
            for chunk_start in range(0, len(sids), 500):
                chunk = sids[chunk_start : chunk_start + 500]
                ph = ",".join("?" for _ in chunk)
                for sr in conn.execute(
                    f"SELECT id, batch, admission_date FROM students WHERE id IN ({ph})",  # nosec B608
                    chunk,
                ).fetchall():
                    stu_map[int(sr["id"])] = (str(sr["batch"] or ""), str(sr["admission_date"] or "").strip()[:10])
        upsert_rows: List[Tuple[Any, ...]] = []
        for sid, st in clean_recs:
            info_s = stu_map.get(sid)
            if info_s is None:
                continue
            stu_batch, adm_dt = info_s
            if adm_dt and att_date < adm_dt:
                skipped += 1
                continue
            upsert_rows.append((sid, att_date, st, stu_batch, actor, now_str, now_str))
        if upsert_rows:
            conn.executemany(
                """
                INSERT INTO attendance (student_id, att_date, status, batch, remark, marked_by_teacher, created_at, updated_at)
                VALUES (?, ?, ?, ?, '', ?, ?, ?)
                ON CONFLICT(student_id, att_date) DO UPDATE SET
                    status=excluded.status, marked_by_teacher=excluded.marked_by_teacher, updated_at=excluded.updated_at
                """,
                upsert_rows,
            )
            saved = len(upsert_rows)
        conn.commit()
    finally:
        conn.close()
    return jsonify({"ok": True, "saved": saved, "skipped": skipped, "date": att_date})


@admin_bp.route("/attendance/pdf")
@admin_required
@require_module("module_attendance")
def admin_attendance_pdf() -> Any:
    att_date = (request.args.get("date") or now_in_timezone().strftime("%Y-%m-%d")).strip()[:10]
    cls_filter = (request.args.get("school_class") or "").strip()
    batch_filter = (request.args.get("batch") or "").strip()
    conn = get_db_connection()
    try:
        sql = "SELECT id, name, school_class, batch, roll_number, admission_number FROM students WHERE COALESCE(status,'Active')='Active'"
        params: List[Any] = []
        if cls_filter:
            sql += " AND LOWER(TRIM(COALESCE(school_class,''))) = LOWER(?)"
            params.append(cls_filter)
        if batch_filter:
            sql += " AND LOWER(TRIM(COALESCE(batch,''))) = LOWER(?)"
            params.append(batch_filter)
        students = [dict(r) for r in conn.execute(sql + f" ORDER BY {STUDENT_BATCH_ROLL_ORDER_SQL}", params).fetchall()]  # nosec B608
        att_map = {int(r["student_id"]): r["status"] for r in conn.execute("SELECT student_id, status FROM attendance WHERE att_date=?", (att_date,)).fetchall()}
    finally:
        conn.close()
    from werkzeug.utils import secure_filename as _sf
    safe_att_date = _sf(att_date) or "register"
    return Response(build_attendance_register_pdf(att_date, cls_filter, batch_filter, students, att_map), mimetype="application/pdf", headers={"Content-Disposition": f'inline; filename="attendance_{safe_att_date}.pdf"'})


# ------------------------------------------------------------------------------
# Fees: 12-Month Matrix, Multi-Month Collection, Break/Clear, Autocomplete & PDFs
# ------------------------------------------------------------------------------
@admin_bp.route("/fees/suggest")
@admin_required
@require_module("module_fees")
def admin_fees_suggest() -> Any:
    """5-minute cached typo-tolerant student autocomplete (15/page) for fee collection (female phone masked)."""
    q = (request.args.get("q") or "").strip()
    page = request.args.get("page", 1, type=int) or 1
    search_id = (request.args.get("search_id") or "").strip()
    if not q:
        return jsonify({"ok": True, "suggestions": [], "page": 1, "total_pages": 1, "total": 0})
    conn = get_db_connection()
    try:
        pager = search_students_cached(conn, query=q, status="Active", page=page, per_page=resolve_per_page(request.args), search_id=search_id)
    finally:
        conn.close()
    safe_items = []
    for r in pager["items"]:
        rc = dict(r)
        rc["phone"] = mask_phone_value(rc.get("phone") or "", rc.get("gender") or "")
        rc["email"] = mask_email_value(rc.get("email") or "", rc.get("gender") or "")
        safe_items.append(rc)
    return jsonify({
        "ok": True,
        "suggestions": safe_items,
        "page": pager["page"],
        "total_pages": pager["total_pages"],
        "total": pager["total"],
        "page_numbers": pager["page_numbers"],
        "search_id": pager["search_id"],
        "from_cache": pager["from_cache"],
    })


@admin_bp.route("/fees/student-status/<int:student_id>")
@admin_required
@require_module("module_fees")
def admin_fee_student_status(student_id: int) -> Any:
    """Return existing paid/break fee months & exact paid amounts for a selected student."""
    from app.services.portal_helpers import get_student_fee_period_status

    conn = get_db_connection()
    try:
        data = get_student_fee_period_status(conn, student_id)
    finally:
        conn.close()
    if not data:
        return jsonify({"ok": False, "error": "Student not found."}), 404
    return jsonify(data)


def _admin_can_revert_fees(conn: Any) -> bool:
    """Return True when the logged-in admin holds the `reverse_fees` permission."""
    from app.core.policies import admin_has_permission

    aid = int(session.get("admin_id") or 0)
    if aid <= 0:
        return False
    row = conn.execute("SELECT * FROM admins WHERE id = ?", (aid,)).fetchone()
    return admin_has_permission(dict(row) if row else None, "reverse_fees")


def _safe_fee_redirect_url() -> str:
    """Return same-origin `/admin/fees` referrer if present, otherwise default fees URL."""
    ref = (request.form.get("next") or request.referrer or "").strip()
    if ref:
        from urllib.parse import urlparse
        parsed = urlparse(ref)
        if not parsed.netloc and parsed.path.startswith("/admin/fees") and not parsed.path.startswith("//"):
            return parsed.path + (f"?{parsed.query}" if parsed.query else "")
        if parsed.netloc == request.host and parsed.path.startswith("/admin/fees"):
            return parsed.path + (f"?{parsed.query}" if parsed.query else "")
    return url_for("admin.admin_fees")


@admin_bp.route("/fees/revert", methods=["POST"])
@admin_required
@admin_permission_required("manage_fees")
@require_module("module_fees")
def admin_fees_revert_inline() -> Any:
    """Revert one or more fee months for a student (supports JSON AJAX & form POST)."""
    from app.services.portal_helpers import get_student_fee_period_status

    actor, _ = get_actor_label("admin")
    aid = int(session.get("admin_id") or 0)
    payload = request.get_json(silent=True) if request.is_json else None
    src = payload if isinstance(payload, dict) else request.form

    try:
        sid = int(src.get("student_id") or 0)
    except (TypeError, ValueError):
        sid = 0
    if isinstance(payload, dict):
        raw_months = payload.get("months") or ([] if not payload.get("month") else [payload.get("month")])
        if isinstance(raw_months, str):
            raw_months = [raw_months]
        periods = [str(m).strip() for m in raw_months if m and str(m).strip()]
    else:
        periods = [m.strip() for m in request.form.getlist("months[]") if m and m.strip()]
        if not periods:
            single_m = (request.form.get("month") or "").strip()
            if single_m:
                periods = [single_m]
    reason = str(src.get("reason") or "").strip()
    wants_json = request.is_json or ("application/json" in (request.headers.get("Accept") or ""))

    conn = get_db_connection()
    try:
        if not _admin_can_revert_fees(conn):
            msg = "Insufficient sub-admin permission (reverse_fees required)."
            if wants_json:
                return jsonify({"ok": False, "error": msg}), 403
            flash(msg, "danger")
            return redirect(_safe_fee_redirect_url())
        ok, msg, data = revert_fee_periods(
            conn,
            student_id=sid,
            month_years=periods,
            reason=reason,
            actor_name=actor,
            actor_role="Admin",
            actor_id=aid,
        )
        if ok:
            invalidate_search_cache()
        if wants_json:
            status_payload = get_student_fee_period_status(conn, sid) if (ok and sid > 0) else None
            return jsonify({"ok": ok, "message": msg, "data": data, "status": status_payload}), (200 if ok else 400)
        flash(msg, "success" if ok else "danger")
        return redirect(_safe_fee_redirect_url())
    finally:
        conn.close()


@admin_bp.route("/fees/revert/<int:fee_id>", methods=["POST"])
@admin_required
@admin_permission_required("manage_fees")
@require_module("module_fees")
def admin_fees_revert_by_id(fee_id: int) -> Any:
    """Revert a single fee month (`scope=month`) or an entire combined receipt (`scope=receipt`)."""
    actor, _ = get_actor_label("admin")
    aid = int(session.get("admin_id") or 0)
    payload = request.get_json(silent=True) if request.is_json else None
    src = payload if isinstance(payload, dict) else request.form
    scope = str(src.get("scope") or "month").strip().lower()
    if scope not in ("month", "receipt"):
        scope = "month"
    reason = str(src.get("reason") or "").strip()
    wants_json = request.is_json or ("application/json" in (request.headers.get("Accept") or ""))

    conn = get_db_connection()
    try:
        if not _admin_can_revert_fees(conn):
            msg = "Insufficient sub-admin permission (reverse_fees required)."
            if wants_json:
                return jsonify({"ok": False, "error": msg}), 403
            flash(msg, "danger")
            return redirect(_safe_fee_redirect_url())
        ok, msg, data = revert_fee_periods(
            conn,
            fee_id=fee_id,
            scope=scope,
            reason=reason,
            actor_name=actor,
            actor_role="Admin",
            actor_id=aid,
        )
        if ok:
            invalidate_search_cache()
        if wants_json:
            return jsonify({"ok": ok, "message": msg, "data": data}), (200 if ok else 400)
        flash(msg, "success" if ok else "danger")
        return redirect(_safe_fee_redirect_url())
    finally:
        conn.close()


@admin_bp.route("/fees", methods=["GET", "POST"])
@admin_required
@admin_permission_required("manage_fees")
@require_module("module_fees")
def admin_fees() -> Any:
    now = now_in_timezone()
    actor, _ = get_actor_label("admin")
    conn = get_db_connection()
    try:
        if request.method == "POST":
            action_type = (request.form.get("action_type") or "save").strip()
            sid = request.form.get("student_id", type=int) or 0
            raw_months = [m.strip() for m in request.form.getlist("months[]") if m and m.strip()]
            fee_year = (request.form.get("fee_year") or str(now.year)).strip()
            if raw_months:
                periods = [f"{m} {fee_year}" if " " not in m else m for m in raw_months]
            else:
                explicit_m = (request.form.get("month") or "").strip()
                periods = [f"{explicit_m} {fee_year}" if " " not in explicit_m else explicit_m] if explicit_m else []

            if not periods:
                flash("Please select at least one month before updating fees.", "danger")
                return redirect(url_for("admin.admin_fees"))

            if action_type == "revert_paid":
                if not _admin_can_revert_fees(conn):
                    flash("Insufficient sub-admin permission (reverse_fees required).", "danger")
                    return redirect(url_for("admin.admin_fees"))
                ok, msg, _ = revert_fee_periods(
                    conn,
                    student_id=sid,
                    month_years=periods,
                    reason=(request.form.get("notes") or "").strip(),
                    actor_name=actor,
                    actor_role="Admin",
                    actor_id=int(session.get("admin_id") or 0),
                )
            elif action_type in ("clear_unpaid", "mark_not_attending", "toggle_break"):
                if action_type == "clear_unpaid" and periods:
                    ph = ",".join("?" for _ in periods)
                    has_paid = conn.execute(
                        f"SELECT 1 FROM fees WHERE student_id = ? AND month_year IN ({ph}) AND status = 'Paid' LIMIT 1",
                        (sid, *periods),
                    ).fetchone()
                    if has_paid and not _admin_can_revert_fees(conn):
                        flash("Insufficient sub-admin permission (reverse_fees required to revert paid fees).", "danger")
                        return redirect(url_for("admin.admin_fees"))
                ok, msg = toggle_fee_period_status(
                    conn,
                    student_id=sid,
                    month_years=periods,
                    action_type=action_type,
                    notes=(request.form.get("notes") or "").strip(),
                    actor_name=actor,
                    actor_role="Admin",
                )
            else:
                is_combined = (request.form.get("amount_mode") or "per_month").strip().lower() == "combined"
                ok, msg, created_rows = collect_fee_payment(
                    conn,
                    student_id=sid,
                    month_years=periods,
                    tuition_fee=safe_float(request.form.get("tuition_fee") or request.form.get("amount"), 0.0),
                    bus_fee=safe_float(request.form.get("bus_fee"), 0.0),
                    combined_mode=is_combined,
                    payment_mode=(request.form.get("payment_mode") or "Cash").strip(),
                    payment_date=(request.form.get("payment_date") or now.strftime("%Y-%m-%d")).strip(),
                    receipt_no=(request.form.get("receipt_no") or "").strip(),
                    notes=(request.form.get("notes") or "").strip(),
                    actor_name=actor,
                    actor_role="Admin",
                    actor_id=int(session.get("admin_id") or 0),
                    base_url=request.host_url.rstrip("/"),
                )
                if ok and created_rows:
                    session["just_paid_fee_id"] = int(created_rows[0]["id"])
            if ok:
                invalidate_search_cache()
            flash(msg, "success" if ok else "danger")
            return redirect(url_for("admin.admin_fees"))

        can_revert_fees = _admin_can_revert_fees(conn)
        just_paid_id = session.pop("just_paid_fee_id", None)
        just_paid_receipt = get_fee_row_with_student(conn, int(just_paid_id)) if just_paid_id else None
        if just_paid_receipt:
            just_paid_receipt["phone"] = safe_whatsapp_phone(just_paid_receipt.get("phone"), just_paid_receipt)

        q = (request.args.get("q") or "").strip()
        period_filter = (request.args.get("period") or "").strip()
        ledger_year = request.args.get("ledger_year", now.year, type=int) or now.year
        ledger_month = (request.args.get("ledger_month") or "Whole Year").strip()
        cls_filter = (request.args.get("school_class") or "").strip()
        batch_filter = (request.args.get("batch") or "").strip()
        gender_filter = (request.args.get("gender") or "Both").strip()
        status_filter = (request.args.get("status") or "All").strip()
        page = request.args.get("page", 1, type=int) or 1
        rec_page = request.args.get("rec_page", 1, type=int) or 1
        search_id = (request.args.get("search_id") or "").strip()

        # Ledger Snapshot defaults to CURRENT MONTH with option for any Month, Session (2026-27), or Whole Year
        snap_mode = (request.args.get("snap_mode") or "month").strip().lower()
        snap_month = (request.args.get("snap_month") or now.strftime("%B")).strip()
        snap_year = request.args.get("snap_year", now.year, type=int) or now.year
        snap_session = (request.args.get("snap_session") or get_default_academic_session()).strip()
        snapshot = compute_fee_ledger_snapshot(
            conn,
            mode=snap_mode,
            month_name=snap_month,
            year=snap_year,
            academic_session=snap_session,
        )
        session_options = [
            f"{y}-{str(y + 1)[-2:]}" for y in range(now.year - 2, now.year + 2)
        ]

        # Apply-to-Load Guarantee: NEVER query or send 12-Month Matrix until clicked on Apply (`apply=1`)!
        matrix_applied = request.args.get("apply") == "1"
        if matrix_applied:
            matrix = build_fee_matrix_ledger(
                conn,
                year=ledger_year,
                month_mode=ledger_month,
                school_class=cls_filter,
                batch=batch_filter,
                gender=gender_filter,
                status_filter=status_filter,
            )
            matrix_pager = search_rows_cached(
                f"admin_fee_matrix:{ledger_year}:{ledger_month}:{cls_filter}:{batch_filter}:{gender_filter}:{status_filter}",
                matrix["rows"],
                query=q,
                fields=("name", "username", "admission_number", "roll_number", "school_class", "batch"),
                page=page,
                per_page=resolve_per_page(request.args),
                search_id=search_id,
            )
            matrix_rows = matrix_pager["items"]
            for _mr in matrix_rows:
                _mr["phone"] = safe_whatsapp_phone(_mr.get("phone"), _mr)
        else:
            matrix = {"year": ledger_year, "month_mode": ledger_month, "rows": [], "total_collected": 0.0, "paid_students": 0, "unpaid_students": 0}
            matrix_pager = paginate_items([], page=1, per_page=resolve_per_page(request.args))
            matrix_rows = []

        # Recent receipts also on-demand (`show_receipts=1` or `apply=1` or search/rec_page)
        receipts_loaded = (request.args.get("show_receipts") == "1") or matrix_applied or bool(period_filter) or ("rec_page" in request.args)
        total_receipts_count = int(conn.execute("SELECT COUNT(*) FROM fees").fetchone()[0])
        if receipts_loaded:
            sql = """
                SELECT f.*, s.name, s.username, s.school_class, s.batch, s.admission_number, s.roll_number, s.phone, s.gender
                FROM fees f JOIN students s ON s.id = f.student_id
                WHERE 1=1
            """
            params: List[Any] = []
            if period_filter:
                sql += " AND LOWER(f.month_year) LIKE LOWER(?)"
                params.append(f"%{period_filter}%")
            raw_rows = [dict(r) for r in conn.execute(sql + " ORDER BY f.id DESC LIMIT 400", params).fetchall()]
            # Deduplicate combined multi-month payments so one receipt renders as ONE consolidated row
            rows = []
            seen_rcpts = set()
            for rr in raw_rows:
                rkey = (rr.get("receipt_no") or "").strip()
                if rkey and rr.get("status") == "Paid":
                    if rkey in seen_rcpts:
                        continue
                    seen_rcpts.add(rkey)
                    if rr.get("covered_months"):
                        rr["month_year"] = rr["covered_months"]
                    if float(rr.get("combined_total") or 0) > 0:
                        rr["amount"] = float(rr["combined_total"])
                rows.append(rr)
            fees_pager = search_rows_cached(
                f"admin_fee_receipts_v2:{period_filter}",
                rows,
                query=q,
                fields=("name", "father_name", "username", "receipt_no", "month_year", "admission_number", "roll_number", "school_class", "batch", "phone"),
                page=rec_page,
                per_page=resolve_per_page(request.args),
            )
            fees_items = fees_pager["items"]
            for _fi in fees_items:
                _fi["phone"] = safe_whatsapp_phone(_fi.get("phone"), _fi)
        else:
            fees_pager = paginate_items([], page=1, per_page=resolve_per_page(request.args))
            fees_items = []
        settings = get_all_settings(conn)
        from app.config.settings import get_admin_filter_class_options
        filter_class_options = get_admin_filter_class_options(conn, settings)
    finally:
        conn.close()

    return render_template(
        "admin/fees.html",
        filter_class_options=filter_class_options,
        fees=fees_items,
        fees_pager=fees_pager,
        receipts_loaded=receipts_loaded,
        total_receipts_count=total_receipts_count,
        snapshot=snapshot,
        session_options=session_options,
        matrix=matrix,
        matrix_applied=matrix_applied,
        matrix_rows=matrix_rows,
        matrix_pager=matrix_pager,
        months=MONTH_NAMES,
        current_month=now.strftime("%B"),
        current_year=str(now.year),
        next_year=str(now.year + 1),
        year_options=list(range(now.year - 2, now.year + 3)),
        default_layout=settings.get("receipt_layout", "2up"),
        search_q=q,
        period_filter=period_filter,
        cls_filter=cls_filter,
        batch_filter=batch_filter,
        gender_filter=gender_filter,
        status_filter=status_filter,
        just_paid_receipt=just_paid_receipt,
        can_revert_fees=can_revert_fees,
    )


@admin_bp.route("/fees/export.csv")
@admin_required
@admin_permission_required("manage_fees")
@require_module("module_fees")
def admin_fees_export_csv() -> Any:
    conn = get_db_connection()
    try:
        rows = conn.execute(
            "SELECT f.*, s.name, s.admission_number, s.school_class, s.batch FROM fees f JOIN students s ON s.id=f.student_id ORDER BY f.id DESC"
        ).fetchall()
    finally:
        conn.close()
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Receipt No", "Student", "Admission No", "Class", "Batch", "Period", "Tuition", "Transport", "Total", "Status", "Mode", "Date", "Collected By"])
    for r in rows:
        w.writerow([csv_safe(r["receipt_no"]), csv_safe(r["name"]), csv_safe(r["admission_number"]), csv_safe(r["school_class"]), csv_safe(r["batch"]), csv_safe(r["month_year"]), r["tuition_fee"], r["bus_fee"], r["amount"], csv_safe(r["status"]), csv_safe(r["payment_mode"]), csv_safe(r["payment_date"]), csv_safe(r["updated_by"])])
    return Response(buf.getvalue(), mimetype="text/csv; charset=utf-8", headers={"Content-Disposition": 'attachment; filename="fee_collection_ledger.csv"'})


@admin_bp.route("/fees/receipt/<int:fee_id>")
@admin_required
@admin_permission_required("manage_fees")
@require_module("module_fees")
def admin_fee_receipt(fee_id: int) -> Any:
    copy_type = (request.args.get("copy") or "candidate").strip().lower()
    settings = get_all_settings()
    layout = (request.args.get("layout") or settings.get("receipt_layout", "2up")).strip().lower()
    conn = get_db_connection()
    try:
        row = get_fee_row_with_student(conn, fee_id)
    finally:
        conn.close()
    if not row:
        flash("Receipt not found.", "warning")
        return redirect(url_for("admin.admin_fees"))

    v_url = f"{request.host_url.rstrip('/')}/verify/receipt/{row.get('verify_token') or ''}"
    if copy_type == "office":
        pdf = build_office_copy_pdf(row, v_url)
        fname = f"{row['receipt_no'] or fee_id}_office_copy.pdf"
    elif copy_type == "both":
        pdf = build_combined_student_and_office_pdf(row, v_url)
        fname = f"{row['receipt_no'] or fee_id}_student_and_office.pdf"
    else:
        pdf = build_candidate_receipts_pdf([row], [v_url], layout=layout)
        fname = f"{row['receipt_no'] or fee_id}_student_{layout}.pdf"
    from werkzeug.utils import secure_filename as _sf
    safe_fname = _sf(fname) or f"receipt_{fee_id}.pdf"
    return Response(pdf, mimetype="application/pdf", headers={"Content-Disposition": f'inline; filename="{safe_fname}"'})


@admin_bp.route("/fees/receipts/batch")
@admin_required
@admin_permission_required("manage_fees")
@require_module("module_fees")
def admin_fee_receipts_batch() -> Any:
    settings = get_all_settings()
    layout = (request.args.get("layout") or settings.get("receipt_layout", "2up")).strip().lower()
    raw_ids = [x for x in (request.args.get("ids") or "").split(",") if x.strip().isdigit()]
    period = (request.args.get("period") or "").strip()

    conn = get_db_connection()
    try:
        if raw_ids:
            ph = ",".join("?" for _ in raw_ids)
            rows = conn.execute(
                f"SELECT id, receipt_no FROM fees WHERE id IN ({ph}) ORDER BY id ASC",
                [int(x) for x in raw_ids],
            ).fetchall()
        elif period:
            rows = conn.execute(
                "SELECT id, receipt_no FROM fees WHERE (month_year=? OR LOWER(COALESCE(covered_months,'')) LIKE LOWER(?)) AND status='Paid' ORDER BY id ASC",
                (period, f"%{period}%"),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT id, receipt_no FROM fees WHERE status='Paid' ORDER BY id DESC LIMIT 60"
            ).fetchall()
        seen_r: set = set()
        fee_list = []
        for r in rows:
            rno = str(r["receipt_no"] or "").strip()
            if rno and rno in seen_r:
                continue
            if rno:
                seen_r.add(rno)
            enriched = get_fee_row_with_student(conn, int(r["id"]))
            if enriched:
                fee_list.append(enriched)
            if not raw_ids and len(fee_list) >= 30:
                break
    finally:
        conn.close()

    if not fee_list:
        flash("No receipts matched for batch printing.", "warning")
        return redirect(url_for("admin.admin_fees"))

    base = request.host_url.rstrip("/")
    urls = [f"{base}/verify/receipt/{r.get('verify_token') or ''}" for r in fee_list]
    pdf = build_candidate_receipts_pdf(fee_list, urls, layout=layout)
    from werkzeug.utils import secure_filename as _sf
    safe_layout = _sf(layout) or "2up"
    return Response(pdf, mimetype="application/pdf", headers={"Content-Disposition": f'inline; filename="candidate_batch_{safe_layout}.pdf"'})


@admin_bp.route("/fees/office-archive")
@admin_required
@admin_permission_required("manage_fees")
@require_module("module_fees")
def admin_office_archive_zip() -> Any:
    date_from = (request.args.get("from") or "").strip()[:10]
    date_to = (request.args.get("to") or "").strip()[:10]
    period = (request.args.get("period") or "").strip()

    conn = get_db_connection()
    try:
        sql = """
            SELECT f.id, f.receipt_no
            FROM fees f
            WHERE f.status = 'Paid'
        """
        params: List[Any] = []
        if date_from:
            sql += " AND f.payment_date >= ?"
            params.append(date_from)
        if date_to:
            sql += " AND f.payment_date <= ?"
            params.append(date_to)
        if period:
            sql += " AND (LOWER(f.month_year) LIKE LOWER(?) OR LOWER(COALESCE(f.covered_months,'')) LIKE LOWER(?))"
            params.extend([f"%{period}%", f"%{period}%"])
        raw_rows = conn.execute(sql + " ORDER BY f.payment_date ASC, f.id ASC", params).fetchall()
        seen_r: set = set()
        rows = []
        for r in raw_rows:
            rno = str(r["receipt_no"] or "").strip()
            if rno and rno in seen_r:
                continue
            if rno:
                seen_r.add(rno)
            enriched = get_fee_row_with_student(conn, int(r["id"]))
            if enriched:
                rows.append(enriched)
    finally:
        conn.close()

    if not rows:
        flash("No paid fee transactions found for the selected archive filter.", "warning")
        return redirect(url_for("admin.admin_fees"))

    zip_bytes, fname = build_office_archive_zip(rows, request.host_url.rstrip("/"))
    return Response(zip_bytes, mimetype="application/zip", headers={"Content-Disposition": f'attachment; filename="{fname}"'})


# ------------------------------------------------------------------------------
# Exams, Scheduling, Admit Release, Attendance-Locked Marks, Report Cards, Exports & Handover
# ------------------------------------------------------------------------------
@admin_bp.route("/exams", methods=["GET", "POST"])
@admin_required
@admin_permission_required("manage_exams")
@require_module("module_exams")
def admin_exams() -> Any:
    actor, _ = get_actor_label("admin")
    conn = get_db_connection()
    try:
        ensure_exam_subject_scoping_schema(conn)
        if request.method == "POST":
            action = (request.form.get("action") or "").strip()
            now_str = now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")

            if action == "create_exam":
                name = (request.form.get("name") or "").strip()
                exam_type = (request.form.get("exam_type") or "Term").strip()
                acad_sess = (request.form.get("academic_session") or get_default_academic_session()).strip()
                exam_date = (request.form.get("exam_date") or "").strip()[:10]
                exam_end_date = (request.form.get("exam_end_date") or "").strip()[:10]
                multi_classes = [c.strip() for c in request.form.getlist("target_classes[]") if c.strip()]
                target_class = (request.form.get("target_class") or "").strip()
                if multi_classes:
                    target_classes_str = ",".join(dict.fromkeys(multi_classes))
                    if not target_class and len(multi_classes) == 1:
                        target_class = multi_classes[0]
                else:
                    target_classes_str = target_class
                target_batch = (request.form.get("target_batch") or "").strip()
                pass_pct = safe_float(request.form.get("pass_percentage"), 33.0)
                change_days = max(0, min(60, request.form.get("change_window_days", 4, type=int) if request.form.get("change_window_days") not in (None, "") else 4))
                init_rooms = request.form.get("initial_rooms_count", type=int) or 0
                init_cap = max(1, request.form.get("initial_room_capacity", type=int) or 30)
                init_spb = max(1, min(3, request.form.get("initial_seats_per_bench", type=int) or 2))
                if not name:
                    flash("Exam name is required.", "danger")
                else:
                    cur = conn.execute(
                        """
                        INSERT INTO exams (
                            name, exam_type, academic_session, exam_date, exam_end_date,
                            target_class, target_classes, target_batch, pass_percentage, change_window_days,
                            status, created_by, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Active', ?, ?)
                        """,
                        (name, exam_type, acad_sess, exam_date, exam_end_date, target_class, target_classes_str, target_batch, pass_pct, change_days, actor, now_str),
                    )
                    new_eid = int(cur.lastrowid)
                    if init_rooms > 0:
                        for r_idx in range(1, min(50, init_rooms) + 1):
                            b_cols = 5
                            benches_needed = max(1, (init_cap + init_spb - 1) // init_spb)
                            b_rows = max(1, (benches_needed + b_cols - 1) // b_cols)
                            conn.execute(
                                """
                                INSERT OR IGNORE INTO exam_rooms (exam_id, room_no, room_name, capacity, bench_rows, bench_cols, seats_per_bench, include_in_shuffle, gender_rule, sort_order, created_at)
                                VALUES (?, ?, ?, ?, ?, ?, ?, 1, 'mixed', ?, ?)
                                """,
                                (new_eid, f"R{r_idx}", f"Room {r_idx}", init_cap, b_rows, b_cols, init_spb, r_idx, now_str),
                            )
                    # Optional quick-pick canonical subjects selected during exam creation
                    raw_init_subs = [s.strip() for s in request.form.getlist("initial_subjects[]") if s.strip()]
                    extra_init_sub = (request.form.get("initial_subject_new") or "").strip()
                    if extra_init_sub:
                        raw_init_subs.append(extra_init_sub)
                    if raw_init_subs:
                        added_sub_keys = set()
                        for r_sub in raw_init_subs:
                            canon_sub, _ = resolve_or_create_subject(conn, r_sub, actor=actor)
                            if not canon_sub or canon_sub.lower() in added_sub_keys:
                                continue
                            added_sub_keys.add(canon_sub.lower())
                            conn.execute(
                                """
                                INSERT OR IGNORE INTO exam_subjects (exam_id, subject_name, exam_date, start_time, end_time, max_marks, pass_marks)
                                VALUES (?, ?, ?, '10:00', '13:00', 100, ?)
                                """,
                                (new_eid, canon_sub, exam_date, pass_pct),
                            )
                        auto_assign_exam_teachers_from_db(conn, new_eid)
                    conn.commit()
                    flash(f"Created active exam '{name}'. Add subjects, configure rooms & seating plan below.", "success")
                    return redirect(url_for("admin.admin_exams", exam_id=new_eid))

            if action == "update_change_window":
                exam_id = request.form.get("exam_id", type=int) or 0
                days = max(0, min(60, request.form.get("change_window_days", 4, type=int) or 0))
                if exam_id:
                    conn.execute("UPDATE exams SET change_window_days=? WHERE id=?", (days, exam_id))
                    conn.commit()
                    flash(f"Marks correction window updated to {days} day(s) post-publish." if days else "Marks correction window set to unlimited.", "success")
                return redirect(url_for("admin.admin_exams", exam_id=exam_id, tab="overview"))

            if action == "add_room":
                exam_id = request.form.get("exam_id", type=int) or 0
                r_no = (request.form.get("room_no") or "").strip()
                r_name = (request.form.get("room_name") or "").strip() or f"Room {r_no}"
                b_rows = max(1, request.form.get("bench_rows", type=int) or 6)
                b_cols = max(1, request.form.get("bench_cols", type=int) or 5)
                spb = max(1, min(3, request.form.get("seats_per_bench", type=int) or 2))
                raw_cap = request.form.get("capacity", type=int) or 0
                geom_cap = b_rows * b_cols * spb
                cap = max(1, min(raw_cap, geom_cap) if raw_cap > 0 else geom_cap)
                inc_shuf = 1 if request.form.get("include_in_shuffle", "1") == "1" else 0
                g_rule = (request.form.get("gender_rule") or "mixed").strip().lower()
                if g_rule not in ("mixed", "female_only", "male_only"):
                    g_rule = "mixed"
                if exam_id and r_no:
                    sort_ord = int(conn.execute("SELECT COUNT(*) FROM exam_rooms WHERE exam_id=?", (exam_id,)).fetchone()[0]) + 1
                    conn.execute(
                        """
                        INSERT INTO exam_rooms (exam_id, room_no, room_name, capacity, bench_rows, bench_cols, seats_per_bench, include_in_shuffle, gender_rule, sort_order, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(exam_id, room_no) DO UPDATE SET
                            room_name=excluded.room_name, capacity=excluded.capacity,
                            bench_rows=excluded.bench_rows, bench_cols=excluded.bench_cols,
                            seats_per_bench=excluded.seats_per_bench, include_in_shuffle=excluded.include_in_shuffle,
                            gender_rule=excluded.gender_rule
                        """,
                        (exam_id, r_no, r_name, cap, b_rows, b_cols, spb, inc_shuf, g_rule, sort_ord, now_str),
                    )
                    conn.commit()
                    flash(f"Saved exam room '{r_no}' ({b_rows}x{b_cols} benches, {spb}/bench, cap {cap}).", "success")
                return redirect(url_for("admin.admin_exams", exam_id=exam_id, tab="seating"))

            if action == "toggle_room_shuffle":
                exam_id = request.form.get("exam_id", type=int) or 0
                room_id = request.form.get("room_id", type=int) or 0
                if room_id:
                    rm_r = conn.execute("SELECT include_in_shuffle FROM exam_rooms WHERE id=? AND exam_id=?", (room_id, exam_id)).fetchone()
                    if rm_r:
                        nv = 0 if int(rm_r["include_in_shuffle"] or 0) == 1 else 1
                        conn.execute("UPDATE exam_rooms SET include_in_shuffle=? WHERE id=?", (nv, room_id))
                        conn.commit()
                        flash("Updated room shuffle inclusion.", "info")
                return redirect(url_for("admin.admin_exams", exam_id=exam_id, tab="seating"))

            if action == "delete_room":
                exam_id = request.form.get("exam_id", type=int) or 0
                room_id = request.form.get("room_id", type=int) or 0
                if room_id:
                    conn.execute("DELETE FROM exam_rooms WHERE id=? AND exam_id=?", (room_id, exam_id))
                    conn.commit()
                    flash("Exam room removed.", "info")
                return redirect(url_for("admin.admin_exams", exam_id=exam_id, tab="seating"))

            if action == "generate_seating":
                exam_id = request.form.get("exam_id", type=int) or 0
                g_pol = (request.form.get("gender_policy") or "mixed_gender").strip()
                c_mix = (request.form.get("class_mixing") or "mix_classes_interleaved").strip()
                r_ord = (request.form.get("roll_order") or "col_line_serial").strip()
                seed_in = (request.form.get("shuffle_seed") or "").strip()
                raw_sel_rooms = [int(x) for x in request.form.getlist("room_ids[]") if x.isdigit()]
                sel_rooms = raw_sel_rooms if "room_ids_submitted" in request.form else None
                line_order = [c.strip() for c in request.form.getlist("class_line_order[]") if c.strip()]
                csv_order = (request.form.get("class_line_order_csv") or "").strip()
                if csv_order:
                    line_order = [c.strip() for c in csv_order.split(",") if c.strip()] + [c for c in line_order if c not in {x.strip() for x in csv_order.split(",")}]
                ok, msg, _ = generate_exam_seating_plan(
                    conn,
                    exam_id,
                    gender_policy=g_pol,
                    class_mixing=c_mix,
                    roll_order=r_ord,
                    shuffle_seed=seed_in,
                    selected_room_ids=sel_rooms,
                    class_line_order=line_order or None,
                    actor_name=actor,
                )
                flash(msg, "success" if ok else "danger")
                return redirect(url_for("admin.admin_exams", exam_id=exam_id, tab="seating"))

            if action == "reassign_seat":
                exam_id = request.form.get("exam_id", type=int) or 0
                student_id = request.form.get("student_id", type=int) or 0
                target_room_id = request.form.get("target_room_id", type=int) or 0
                bench_row = request.form.get("bench_row", type=int) or 1
                bench_col = request.form.get("bench_col", type=int) or 1
                seat_slot = request.form.get("seat_slot", type=int) or 1
                custom_roll = (request.form.get("custom_roll_number") or "").strip()
                if not (exam_id and student_id and target_room_id):
                    flash("Please select a candidate and target room.", "danger")
                else:
                    ok, msg = reassign_student_exam_seat(
                        conn,
                        exam_id,
                        student_id,
                        target_room_id=target_room_id,
                        bench_row=bench_row,
                        bench_col=bench_col,
                        seat_slot=seat_slot,
                        custom_roll_number=custom_roll,
                        actor_name=actor,
                    )
                    flash(msg, "success" if ok else "danger")
                return redirect(url_for("admin.admin_exams", exam_id=exam_id, tab="seating"))

            if action == "auto_assign_teachers":
                exam_id = request.form.get("exam_id", type=int) or 0
                res_a = auto_assign_exam_teachers_from_db(conn, exam_id)
                flash(
                    f"Synced DB assignments: {len(res_a['class_teachers'])} Class Teacher(s) linked, {res_a['subjects_auto_matched']} subject(s) auto-assigned to matching faculty.",
                    "success",
                )
                return redirect(url_for("admin.admin_exams", exam_id=exam_id, tab="overview"))

            if action == "resolve_change_request":
                exam_id = request.form.get("exam_id", type=int) or 0
                req_id = request.form.get("request_id", type=int) or 0
                decision = (request.form.get("decision") or "approve").strip().lower()
                note = (request.form.get("admin_note") or "").strip()
                new_marks = request.form.get("approved_marks")
                ok, msg = review_marks_change_request(
                    conn,
                    request_id=req_id,
                    actor_role="admin",
                    actor_id=int(session.get("admin_id") or 0),
                    actor_name=actor,
                    decision=decision,
                    note=note,
                    new_marks=new_marks,
                )
                flash(msg, "success" if ok else "danger")
                return redirect(url_for("admin.admin_exams", exam_id=exam_id, tab="marks"))

            if action == "add_subject":
                exam_id = request.form.get("exam_id", type=int) or 0
                raw_sub = (request.form.get("subject_name") or request.form.get("subject_name_sel") or "").strip()
                if raw_sub == "__NEW__":
                    raw_sub = (request.form.get("subject_name_new") or "").strip()
                sub_name, existed_sub = resolve_or_create_subject(conn, raw_sub, actor=actor) if raw_sub else ("", False)
                s_date = (request.form.get("exam_date") or "").strip()[:10]
                s_start = (request.form.get("start_time") or "").strip()
                s_end = (request.form.get("end_time") or "").strip()
                s_room = (request.form.get("room_no") or "").strip()
                s_max = safe_float(request.form.get("max_marks"), 100.0)
                s_pass = safe_float(request.form.get("pass_marks"), 33.0)
                t_id = request.form.get("assigned_teacher_id", type=int) or None
                target_cls_multi = [c.strip() for c in request.form.getlist("target_classes[]") if c.strip()]
                target_cls = ",".join(dict.fromkeys(target_cls_multi)) if target_cls_multi else (request.form.get("target_class") or "").strip()
                target_stream = (request.form.get("target_stream") or "").strip()
                is_optional = 1 if (request.form.get("is_optional") or "0").strip() in ("1", "true", "yes", "on") else 0
                if not sub_name:
                    flash("Please select or enter a subject name before adding.", "danger")
                    return redirect(url_for("admin.admin_exams", exam_id=exam_id, tab="overview"))
                if exam_id and sub_name:
                    if not t_id:
                        sub_key = canonical_subject_match_key(sub_name)
                        t_rows = conn.execute(
                            "SELECT id, subject FROM teachers WHERE COALESCE(status,'Active')='Active' ORDER BY id ASC"
                        ).fetchall()
                        for tr in t_rows:
                            subj_tokens = [canonical_subject_match_key(tok) for tok in str(tr["subject"] or "").replace("/", ",").split(",") if tok.strip()]
                            if sub_key in subj_tokens or canonical_subject_match_key(tr["subject"] or "") == sub_key:
                                t_id = int(tr["id"])
                                break
                    conn.execute(
                        """
                        INSERT INTO exam_subjects (
                            exam_id, subject_name, target_class, target_stream, is_optional,
                            exam_date, start_time, end_time, room_no, max_marks, pass_marks, assigned_teacher_id
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(exam_id, subject_name, target_class, target_stream) DO UPDATE SET
                            is_optional=excluded.is_optional,
                            exam_date=excluded.exam_date, start_time=excluded.start_time, end_time=excluded.end_time,
                            room_no=excluded.room_no, max_marks=excluded.max_marks, pass_marks=excluded.pass_marks,
                            assigned_teacher_id=COALESCE(excluded.assigned_teacher_id, exam_subjects.assigned_teacher_id)
                        """,
                        (exam_id, sub_name, target_cls, target_stream, is_optional, s_date, s_start, s_end, s_room, s_max, s_pass, t_id),
                    )
                    conn.commit()
                    scope_lbl = format_subject_scope_label(
                        {"target_class": target_cls, "target_stream": target_stream, "is_optional": is_optional}
                    )
                    extra_note = f" (matched canonical '{sub_name}')" if (existed_sub and raw_sub.lower() != sub_name.lower()) else ""
                    flash(f"Scheduled '{sub_name}' [{scope_lbl}] on {s_date or 'date TBA'}{extra_note}.", "success")
                return redirect(url_for("admin.admin_exams", exam_id=exam_id, tab="overview"))

            if action == "add_subject_bundle":
                from datetime import date as _dt_date, timedelta as _dt_timedelta

                exam_id = request.form.get("exam_id", type=int) or 0
                bundle_key = (request.form.get("bundle_key") or "").strip().lower()
                bundle = EXAM_STREAM_SUBJECT_BUNDLES.get(bundle_key)
                if not exam_id or not bundle:
                    flash("Please select a valid exam and class/stream subject bundle.", "danger")
                    return redirect(url_for("admin.admin_exams", exam_id=exam_id, tab="overview"))
                target_cls = (request.form.get("target_class") or "").strip()
                stream_ov = (request.form.get("target_stream_override") or "").strip()
                target_stream = stream_ov if stream_ov != "__AUTO__" else ""
                if not stream_ov or stream_ov == "__AUTO__":
                    target_stream = str(bundle.get("stream") or "").strip()
                raw_start = (request.form.get("start_date") or "").strip()[:10]
                try:
                    cur_day = _dt_date.fromisoformat(raw_start) if raw_start else now_in_timezone().date()
                except ValueError:
                    cur_day = now_in_timezone().date()
                s_start = (request.form.get("start_time") or "10:00").strip()
                s_end = (request.form.get("end_time") or "13:00").strip()
                s_max = safe_float(request.form.get("max_marks"), 100.0)
                s_pass = safe_float(request.form.get("pass_marks"), 33.0)
                t_rows = conn.execute(
                    "SELECT id, subject FROM teachers WHERE COALESCE(status,'Active')='Active' ORDER BY id ASC"
                ).fetchall()
                scheduled_cnt = 0
                for raw_sub_name, is_opt_flag in bundle["subjects"]:
                    while cur_day.weekday() == 6:  # Auto-skip Sundays
                        cur_day += _dt_timedelta(days=1)
                    sub_name, _ = resolve_or_create_subject(conn, raw_sub_name, actor=actor)
                    if not sub_name:
                        continue
                    sub_key = canonical_subject_match_key(sub_name)
                    matched_tid = None
                    for tr in t_rows:
                        subj_tokens = [canonical_subject_match_key(tok) for tok in str(tr["subject"] or "").replace("/", ",").split(",") if tok.strip()]
                        if sub_key in subj_tokens or canonical_subject_match_key(tr["subject"] or "") == sub_key:
                            matched_tid = int(tr["id"])
                            break
                    conn.execute(
                        """
                        INSERT INTO exam_subjects (
                            exam_id, subject_name, target_class, target_stream, is_optional,
                            exam_date, start_time, end_time, max_marks, pass_marks, assigned_teacher_id
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(exam_id, subject_name, target_class, target_stream) DO UPDATE SET
                            is_optional=excluded.is_optional,
                            exam_date=excluded.exam_date, start_time=excluded.start_time, end_time=excluded.end_time,
                            max_marks=excluded.max_marks, pass_marks=excluded.pass_marks,
                            assigned_teacher_id=COALESCE(excluded.assigned_teacher_id, exam_subjects.assigned_teacher_id)
                        """,
                        (
                            exam_id, sub_name, target_cls, target_stream, int(is_opt_flag),
                            cur_day.isoformat(), s_start, s_end, s_max, s_pass, matched_tid,
                        ),
                    )
                    scheduled_cnt += 1
                    cur_day += _dt_timedelta(days=1)
                conn.commit()
                scope_lbl = format_subject_scope_label({"target_class": target_cls, "target_stream": target_stream, "is_optional": 0})
                flash(f"Scheduled {scheduled_cnt} subject(s) from '{bundle['label']}' for [{scope_lbl}].", "success")
                return redirect(url_for("admin.admin_exams", exam_id=exam_id, tab="overview"))

            if action == "edit_subject":
                exam_id = request.form.get("exam_id", type=int) or 0
                sub_id = request.form.get("subject_id", type=int) or 0
                raw_sub = (request.form.get("subject_name") or request.form.get("subject_name_sel") or "").strip()
                if raw_sub == "__NEW__":
                    raw_sub = (request.form.get("subject_name_new") or "").strip()
                sub_name, _ = resolve_or_create_subject(conn, raw_sub, actor=actor) if raw_sub else ("", False)
                s_date = (request.form.get("exam_date") or "").strip()[:10]
                s_start = (request.form.get("start_time") or "").strip()
                s_end = (request.form.get("end_time") or "").strip()
                s_max = safe_float(request.form.get("max_marks"), 100.0)
                s_pass = safe_float(request.form.get("pass_marks"), 33.0)
                t_id = request.form.get("assigned_teacher_id", type=int) or None
                target_cls = (request.form.get("target_class") or "").strip()
                target_stream = (request.form.get("target_stream") or "").strip()
                is_optional = 1 if (request.form.get("is_optional") or "0").strip() in ("1", "true", "yes", "on") else 0
                if exam_id and sub_id and sub_name:
                    try:
                        conn.execute(
                            """
                            UPDATE exam_subjects
                            SET subject_name=?, target_class=?, target_stream=?, is_optional=?,
                                exam_date=?, start_time=?, end_time=?, max_marks=?, pass_marks=?, assigned_teacher_id=?
                            WHERE id=? AND exam_id=?
                            """,
                            (sub_name, target_cls, target_stream, is_optional, s_date, s_start, s_end, s_max, s_pass, t_id, sub_id, exam_id),
                        )
                        conn.commit()
                        flash(f"Updated subject '{sub_name}' ({format_subject_scope_label({'target_class': target_cls, 'target_stream': target_stream, 'is_optional': is_optional})}).", "success")
                    except Exception as exc:
                        flash(f"Could not update subject (duplicate subject for same class & stream?): {exc}", "danger")
                return redirect(url_for("admin.admin_exams", exam_id=exam_id, tab="overview"))

            if action == "bulk_assign_stream":
                exam_id = request.form.get("exam_id", type=int) or 0
                sids = [int(x) for x in request.form.getlist("student_ids[]") if x.isdigit()]
                new_stream = (request.form.get("stream") or "").strip()
                new_enrolled = (request.form.get("enrolled_subjects") or "").strip()
                apply_enrolled = request.form.get("apply_enrolled_subjects") == "1" or bool(new_enrolled)
                if not sids:
                    flash("Select at least one student to update stream / electives.", "warning")
                else:
                    ph = ",".join("?" for _ in sids)
                    if apply_enrolled:
                        conn.execute(
                            f"UPDATE students SET stream=?, enrolled_subjects=? WHERE id IN ({ph})",  # nosec B608
                            (new_stream, new_enrolled, *sids),
                        )
                    else:
                        conn.execute(
                            f"UPDATE students SET stream=? WHERE id IN ({ph})",  # nosec B608
                            (new_stream, *sids),
                        )
                    conn.commit()
                    invalidate_search_cache()
                    flash(
                        f"Updated stream to '{new_stream or 'General / Unset'}' for {len(sids)} student(s).",
                        "success",
                    )
                return redirect(url_for("admin.admin_exams", exam_id=exam_id, tab="overview"))

            if action == "save_student_exam_subjects":
                exam_id = request.form.get("exam_id", type=int) or 0
                stu_id = request.form.get("student_id", type=int) or 0
                selected_sub_ids = {int(x) for x in request.form.getlist("subject_ids[]") if x.isdigit()}
                if not exam_id or not stu_id:
                    flash("Select a student to customize exam subjects.", "warning")
                    return redirect(url_for("admin.admin_exams", exam_id=exam_id, tab="overview"))
                stu_row = conn.execute("SELECT * FROM students WHERE id=?", (stu_id,)).fetchone()
                if not stu_row:
                    flash("Student not found.", "danger")
                    return redirect(url_for("admin.admin_exams", exam_id=exam_id, tab="overview"))
                stu_d = dict(stu_row)
                opt_stream = request.form.get("student_stream")
                opt_enrolled = request.form.get("student_enrolled_subjects")
                if opt_stream is not None or opt_enrolled is not None:
                    upd_stream = stu_d.get("stream") or "" if opt_stream is None else opt_stream.strip()
                    upd_enr = stu_d.get("enrolled_subjects") or "" if opt_enrolled is None else opt_enrolled.strip()
                    conn.execute(
                        "UPDATE students SET stream=?, enrolled_subjects=? WHERE id=?",
                        (upd_stream, upd_enr, stu_id),
                    )
                    stu_d["stream"] = upd_stream
                    stu_d["enrolled_subjects"] = upd_enr
                all_subs = [
                    dict(r)
                    for r in conn.execute("SELECT * FROM exam_subjects WHERE exam_id=?", (exam_id,)).fetchall()
                ]
                for sub in all_subs:
                    sub_id_i = int(sub["id"])
                    default_applies = subject_applies_to_student(sub, stu_d, override_mode=None)
                    want = sub_id_i in selected_sub_ids
                    if want == default_applies:
                        conn.execute(
                            "DELETE FROM student_exam_subjects WHERE exam_id=? AND student_id=? AND subject_id=?",
                            (exam_id, stu_id, sub_id_i),
                        )
                    else:
                        mode = "include" if want else "exclude"
                        conn.execute(
                            """
                            INSERT INTO student_exam_subjects (exam_id, student_id, subject_id, mode, updated_by, updated_at)
                            VALUES (?, ?, ?, ?, ?, ?)
                            ON CONFLICT(exam_id, student_id, subject_id) DO UPDATE SET
                                mode=excluded.mode, updated_by=excluded.updated_by, updated_at=excluded.updated_at
                            """,
                            (exam_id, stu_id, sub_id_i, mode, actor, now_str),
                        )
                conn.commit()
                invalidate_search_cache()
                flash(
                    f"Saved {len(selected_sub_ids)} exam subject(s) for {stu_d['name']} ({stu_d.get('school_class') or '-'}{' · ' + stu_d['stream'] if stu_d.get('stream') else ''}).",
                    "success",
                )
                return redirect(url_for("admin.admin_exams", exam_id=exam_id, tab="overview"))

            if action == "delete_subject":
                exam_id = request.form.get("exam_id", type=int) or 0
                sub_id = request.form.get("subject_id", type=int) or 0
                if sub_id:
                    conn.execute("DELETE FROM exam_subjects WHERE id=? AND exam_id=?", (sub_id, exam_id))
                    conn.commit()
                    flash("Subject removed from exam.", "info")
                return redirect(url_for("admin.admin_exams", exam_id=exam_id, tab="overview"))

            if action == "toggle_exam_status":
                exam_id = request.form.get("exam_id", type=int) or 0
                ex = conn.execute("SELECT status FROM exams WHERE id=?", (exam_id,)).fetchone()
                if ex:
                    new_st = "Closed" if ex["status"] == "Active" else "Active"
                    conn.execute("UPDATE exams SET status=?, closed_at=? WHERE id=?", (new_st, now_str if new_st == "Closed" else "", exam_id))
                    conn.commit()
                    flash(f"Exam status changed to {new_st}.", "info")
                return redirect(url_for("admin.admin_exams", exam_id=exam_id))

            if action == "toggle_admit_release":
                exam_id = request.form.get("exam_id", type=int) or 0
                release = request.form.get("release") == "1"
                ok, msg, _ = release_exam_admit_cards(conn, exam_id, release=release, actor_name=actor)
                flash(msg, "success" if ok else "danger")
                return redirect(url_for("admin.admin_exams", exam_id=exam_id))

            if action == "toggle_publish_results":
                exam_id = request.form.get("exam_id", type=int) or 0
                pub = 1 if request.form.get("publish") == "1" else 0
                conn.execute("UPDATE exams SET results_published=?, published_at=? WHERE id=?", (pub, now_str if pub else "", exam_id))
                conn.commit()
                flash("Exam results published to students." if pub else "Exam results unpublished.", "success")
                return redirect(url_for("admin.admin_exams", exam_id=exam_id))

            if action == "handover_duties":
                from_tid = request.form.get("from_teacher_id", type=int) or 0
                to_tid = request.form.get("to_teacher_id", type=int) or 0
                exam_id = request.form.get("exam_id", type=int) or 0
                if not from_tid or not to_tid or from_tid == to_tid:
                    flash("Select two different teachers for duty handover.", "danger")
                else:
                    res = reassign_teacher_duties(
                        conn,
                        from_teacher_id=from_tid,
                        to_teacher_id=to_tid,
                        move_subjects=request.form.get("move_subjects") == "1",
                        move_classes=request.form.get("move_classes") == "1",
                        move_marks=request.form.get("move_marks") == "1",
                        mark_departed=request.form.get("mark_departed") == "1",
                        actor_name=actor,
                    )
                    flash(f"Handover complete: {res['moved_subjects']} subject(s), {res['moved_classes']} class(es), {res['moved_marks']} marks record(s) transferred.", "success")
                return redirect(url_for("admin.admin_exams", exam_id=exam_id))

            if action == "save_marks":
                exam_id = request.form.get("exam_id", type=int) or 0
                subject_id = request.form.get("subject_id", type=int) or 0
                entries = []
                for sid_s in request.form.getlist("student_id[]"):
                    if not sid_s.isdigit():
                        continue
                    sid = int(sid_s)
                    entries.append({
                        "student_id": sid,
                        "marks_obtained": request.form.get(f"marks_{sid}"),
                        "is_absent": request.form.get(f"absent_{sid}") == "1",
                        "absent_override": request.form.get(f"override_{sid}") == "1",
                        "override_reason": request.form.get(f"override_reason_{sid}") or "",
                        "remarks": request.form.get(f"remarks_{sid}") or "",
                    })
                ok, msg, _, _ = save_marks_entries(
                    conn, exam_id=exam_id, subject_id=subject_id, entries=entries, actor_role="Admin", actor_name=actor
                )
                flash(msg, "success" if ok else "danger")
                return redirect(url_for("admin.admin_exams", exam_id=exam_id, tab="marks", load_marks=1, subject_id=subject_id))

        exams = [dict(r) for r in conn.execute("SELECT * FROM exams ORDER BY CASE WHEN status='Active' THEN 0 ELSE 1 END, id DESC").fetchall()]
        active_exams = [e for e in exams if str(e.get("status") or "Active") == "Active"]
        old_exams = [e for e in exams if str(e.get("status") or "Active") != "Active"]
        view_mode = (request.args.get("view") or "").strip().lower()
        active_tab = (request.args.get("tab") or "overview").strip().lower()
        req_exam_id = request.args.get("exam_id", type=int)
        if req_exam_id:
            selected_exam_id = req_exam_id
        elif active_exams and view_mode != "create":
            selected_exam_id = int(active_exams[0]["id"])
        else:
            selected_exam_id = 0

        selected_exam = next((e for e in exams if int(e["id"]) == selected_exam_id), None) if selected_exam_id else None
        selected_subject_id = request.args.get("subject_id", type=int)
        # Lazy Admin Marks & Change Requests: primary entry belongs to Teachers; Admin loads on demand
        load_marks = (request.args.get("load_marks") == "1") or bool(selected_subject_id)
        load_requests = (request.args.get("load_requests") == "1")
        marks_sheet = build_marks_sheet(conn, selected_exam_id, subject_id=selected_subject_id) if (selected_exam_id and active_tab == "marks" and load_marks) else None
        progress_rows = build_marks_entry_progress(conn, selected_exam_id) if selected_exam_id else []
        teachers = [dict(r) for r in conn.execute("SELECT id, full_name, subject, status FROM teachers ORDER BY full_name ASC").fetchall()]
        # Read-only lookup on GET (auto_assign_exam_teachers_from_db only runs on POST)
        class_teachers_db = (
            [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT cta.school_class, cta.batch, t.id AS teacher_id, t.full_name, t.subject
                    FROM class_teacher_assignments cta
                    JOIN teachers t ON t.id = cta.teacher_id
                    ORDER BY cta.school_class ASC, cta.batch ASC
                    """
                ).fetchall()
            ]
            if selected_exam_id
            else []
        )
        db_teacher_links = {"class_teachers": class_teachers_db, "subjects_auto_matched": 0}
        exam_rooms = (
            [dict(r) for r in conn.execute("SELECT * FROM exam_rooms WHERE exam_id=? ORDER BY sort_order ASC, id ASC", (selected_exam_id,)).fetchall()]
            if selected_exam_id
            else []
        )
        seating_views = build_seating_plan_views(conn, selected_exam_id) if selected_exam_id else None
        eligible_students_all = get_exam_eligible_students(conn, selected_exam) if selected_exam else []
        eligible_count = len(eligible_students_all)
        unmarked_attendance_count = 0
        if selected_exam_id and eligible_count > 0:
            try:
                marked_cnt = int(
                    conn.execute(
                        "SELECT COUNT(DISTINCT student_id) FROM exam_attendance WHERE exam_id=?",
                        (selected_exam_id,),
                    ).fetchone()[0]
                )
                unmarked_attendance_count = max(0, eligible_count - marked_cnt)
            except Exception:
                unmarked_attendance_count = 0
        exam_students_scope_list: List[Dict[str, Any]] = []
        if selected_exam_id and active_tab == "overview" and eligible_students_all:
            all_ex_subs = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM exam_subjects WHERE exam_id=? ORDER BY sort_order ASC, exam_date ASC, id ASC",
                    (selected_exam_id,),
                ).fetchall()
            ]
            ov_map = load_student_exam_subject_overrides(conn, selected_exam_id)
            for st_row in eligible_students_all:
                st_id_i = int(st_row["id"])
                assigned_subs = get_student_exam_subjects(
                    conn, selected_exam_id, st_row, all_subjects=all_ex_subs, overrides_map=ov_map
                )
                ov_cnt = sum(1 for (s_k, _sub_k) in ov_map.keys() if s_k == st_id_i)
                exam_students_scope_list.append({
                    "id": st_id_i,
                    "name": st_row.get("name") or "-",
                    "admission_number": st_row.get("admission_number") or "-",
                    "roll_number": st_row.get("roll_number") or "-",
                    "school_class": st_row.get("school_class") or "",
                    "batch": st_row.get("batch") or "",
                    "stream": st_row.get("stream") or "",
                    "enrolled_subjects": st_row.get("enrolled_subjects") or "",
                    "assigned_subject_ids": [int(x["id"]) for x in assigned_subs],
                    "assigned_count": len(assigned_subs),
                    "override_count": ov_cnt,
                })
        pending_requests_count = int(
            conn.execute(
                "SELECT COUNT(*) FROM marks_change_requests WHERE (? = 0 OR exam_id = ?) AND status IN ('Pending','Reviewed')",
                (selected_exam_id, selected_exam_id),
            ).fetchone()[0]
        )
        total_requests_count = int(
            conn.execute(
                "SELECT COUNT(*) FROM marks_change_requests WHERE (? = 0 OR exam_id = ?)",
                (selected_exam_id, selected_exam_id),
            ).fetchone()[0]
        )
        change_requests = (
            [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT r.*, s.name AS student_name, s.school_class, s.batch, e.name AS exam_name, es.subject_name,
                           ct.full_name AS class_teacher_name, st.full_name AS subject_teacher_name
                    FROM marks_change_requests r
                    JOIN students s ON s.id = r.student_id
                    JOIN exams e ON e.id = r.exam_id
                    JOIN exam_subjects es ON es.id = r.subject_id
                    LEFT JOIN teachers ct ON ct.id = r.class_teacher_id
                    LEFT JOIN teachers st ON st.id = r.subject_teacher_id
                    WHERE (? = 0 OR r.exam_id = ?)
                    ORDER BY CASE WHEN r.status IN ('Pending','Reviewed') THEN 0 ELSE 1 END, r.id DESC
                    LIMIT 50
                    """,
                    (selected_exam_id, selected_exam_id),
                ).fetchall()
            ]
            if (active_tab == "marks" and load_requests)
            else []
        )
        audit_logs = (
            [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT mal.*, s.name AS student_name, es.subject_name
                    FROM marks_audit_log mal
                    JOIN students s ON s.id = mal.student_id
                    JOIN exam_subjects es ON es.id = mal.subject_id
                    WHERE mal.exam_id = ?
                    ORDER BY mal.id DESC LIMIT 30
                    """,
                    (selected_exam_id,),
                ).fetchall()
            ]
            if (selected_exam_id and active_tab == "marks" and load_marks)
            else []
        )
        change_window_info = get_marks_change_window_status(selected_exam) if selected_exam else None
        db_classes = list_db_available_classes(conn)
        db_class_names = [c["name"] for c in db_classes]
        db_subjects = list_db_available_subjects(conn)
        db_subject_names = [s["name"] for s in db_subjects]
    finally:
        conn.close()

    return render_template(
        "admin/exams.html",
        exams=exams,
        active_exams=active_exams,
        old_exams=old_exams,
        view_mode=view_mode,
        active_tab=active_tab,
        selected_exam=selected_exam,
        selected_exam_id=selected_exam_id,
        load_marks=load_marks,
        load_requests=load_requests,
        marks_sheet=marks_sheet,
        progress_rows=progress_rows,
        teachers=teachers,
        class_teachers_db=db_teacher_links["class_teachers"],
        exam_rooms=exam_rooms,
        seating_views=seating_views,
        eligible_count=eligible_count,
        unmarked_attendance_count=unmarked_attendance_count,
        exam_stream_bundles=EXAM_STREAM_SUBJECT_BUNDLES,
        exam_students_scope_list=exam_students_scope_list,
        pending_requests_count=pending_requests_count,
        total_requests_count=total_requests_count,
        change_requests=change_requests,
        change_window_info=change_window_info,
        audit_logs=audit_logs,
        target_classes_list=parse_exam_target_classes(selected_exam) if selected_exam else [],
        db_classes=db_classes,
        db_class_names=db_class_names,
        db_subjects=db_subjects,
        db_subject_names=db_subject_names,
    )


@admin_bp.route("/exams/<int:exam_id>/seating-plan/print")
@admin_required
@require_module("module_exams")
def admin_exam_seating_plan_print(exam_id: int) -> Any:
    """Printable Master Room Directory + Room-Wise Notice-Board Chart (1 Room per A4 page)."""
    conn = get_db_connection()
    try:
        plan = build_seating_plan_views(conn, exam_id)
    finally:
        conn.close()
    if not plan:
        flash("Exam not found.", "warning")
        return redirect(url_for("admin.admin_exams"))
    return render_template(
        "print/seating_plan_print.html",
        plan=plan,
        offline_roster_url=url_for("admin.admin_exam_offline_roster_print", exam_id=exam_id),
        bench_slips_url=url_for("admin.admin_exam_bench_slips_print", exam_id=exam_id),
    )


@admin_bp.route("/exams/<int:exam_id>/bench-slips/print")
@admin_required
@require_module("module_exams")
def admin_exam_bench_slips_print(exam_id: int) -> Any:
    """Printable Cut-Out Desk/Bench Roll Number Slips (grouped by room & bench)."""
    room_filter = (request.args.get("room") or "").strip()
    conn = get_db_connection()
    try:
        plan = build_seating_plan_views(conn, exam_id)
    finally:
        conn.close()
    if not plan:
        flash("Exam not found.", "warning")
        return redirect(url_for("admin.admin_exams"))
    if room_filter:
        plan["rooms"] = [rv for rv in plan["rooms"] if str(rv["room_no"]).lower() == room_filter.lower()]
    return render_template("print/bench_slips_print.html", plan=plan, room_filter=room_filter)


@admin_bp.route("/exams/<int:exam_id>/attendance-roster/print")
@admin_required
@require_module("module_exams")
def admin_exam_offline_roster_print(exam_id: int) -> Any:
    """Separate Printable Offline Candidate Attendance Sign-In Roster (1 Room per A4 page for paper signing)."""
    room_filter = (request.args.get("room") or "").strip()
    conn = get_db_connection()
    try:
        plan = build_seating_plan_views(conn, exam_id)
    finally:
        conn.close()
    if not plan:
        flash("Exam not found.", "warning")
        return redirect(url_for("admin.admin_exams"))
    rooms_list = plan["rooms"]
    if room_filter:
        rooms_list = [rv for rv in rooms_list if str(rv["room_no"]).strip().lower() == room_filter.lower()]
    return render_template(
        "print/exam_offline_roster_print.html",
        plan=plan,
        rooms_list=rooms_list,
        room_filter=room_filter,
        generated_at=now_in_timezone().strftime("%d %b %Y, %I:%M %p"),
    )


@admin_bp.route("/exams/<int:exam_id>/marksheet/<int:student_id>.pdf")
@admin_required
@require_module("module_exams")
def admin_exam_student_marksheet_pdf(exam_id: int, student_id: int) -> Any:
    conn = get_db_connection()
    try:
        ex = conn.execute("SELECT * FROM exams WHERE id=?", (exam_id,)).fetchone()
        ds = build_report_card_dataset(conn, exam_id, student_id=student_id)
        ac = conn.execute("SELECT * FROM exam_admit_cards WHERE exam_id=? AND student_id=?", (exam_id, student_id)).fetchone()
    finally:
        conn.close()
    if not ex or not ds or not ds["entries"]:
        flash("Marksheet not found.", "warning")
        return redirect(url_for("admin.admin_exams", exam_id=exam_id))
    verify_url = url_for("student.student_exam_marksheet_pdf", exam_id=exam_id, _external=True)
    pdf = build_student_marksheet_pdf(dict(ex), ds["entries"][0], admit_card=dict(ac) if ac else None, verify_url=verify_url)
    return Response(pdf, mimetype="application/pdf", headers={"Content-Disposition": f'inline; filename="marksheet_{exam_id}_{student_id}.pdf"'})


@admin_bp.route("/exams/<int:exam_id>/report-cards")
@admin_required
@admin_permission_required("manage_exams")
@require_module("module_exams")
def admin_exam_report_cards(exam_id: int) -> Any:
    student_id = request.args.get("student_id", type=int)
    school_class = (request.args.get("school_class") or "").strip()
    batch = (request.args.get("batch") or "").strip()
    per_page = request.args.get("per_page", 1, type=int) or 1
    if per_page not in (1, 2, 3):
        per_page = 1
    conn = get_db_connection()
    try:
        ds = build_report_card_dataset(conn, exam_id, student_id=student_id, school_class=school_class, batch=batch)
    finally:
        conn.close()
    if not ds:
        flash("Exam not found.", "warning")
        return redirect(url_for("admin.admin_exams"))
    return render_template("print/report_cards_print.html", dataset=ds, per_page=per_page, cls_filter=school_class)


@admin_bp.route("/exams/<int:exam_id>/export.csv")
@admin_required
@admin_permission_required("manage_exams")
@require_module("module_exams")
def admin_exam_export_csv(exam_id: int) -> Any:
    conn = get_db_connection()
    try:
        ds = build_report_card_dataset(conn, exam_id)
    finally:
        conn.close()
    if not ds:
        return "Exam not found", 404
    buf = io.StringIO()
    w = csv.writer(buf)
    sub_hdrs_list = []
    for s in ds["subjects"]:
        sc = format_subject_scope_label(s)
        lbl = f"{s['subject_name']} ({sc})" if sc != "All Classes" else str(s["subject_name"])
        sub_hdrs_list.append(csv_safe(lbl))
    w.writerow(["Rank", "Admission No", "Roll No", "Student Name", "Class", "Stream", "Batch", *sub_hdrs_list, "Total", "Max", "Percentage", "Grade", "Status"])
    for e in ds["entries"]:
        st = e["student"]
        sm = e["summary"]
        by_sub = {int(b["subject_id"]): b for b in e["subjects"] if b.get("subject_id") is not None}
        vals = []
        for s in ds["subjects"]:
            b = by_sub.get(int(s["id"]))
            if not b:
                vals.append("N/A")
            elif b["is_absent"]:
                vals.append("ABS")
            elif b["marks_obtained"] is not None:
                vals.append(b["marks_obtained"])
            else:
                vals.append("-")
        w.writerow([e["rank"], csv_safe(st["admission_number"]), csv_safe(st["roll_number"]), csv_safe(st["name"]), csv_safe(st["school_class"]), csv_safe(st.get("stream") or ""), csv_safe(st["batch"]), *vals, sm["total_obtained"], sm["total_max"], sm["percentage"], csv_safe(sm["grade"]), csv_safe(sm["status"])])
    return Response(buf.getvalue(), mimetype="text/csv; charset=utf-8", headers={"Content-Disposition": f'attachment; filename="exam_{exam_id}_marks.csv"'})


@admin_bp.route("/exams/<int:exam_id>/export.xls")
@admin_required
@admin_permission_required("manage_exams")
@require_module("module_exams")
def admin_exam_export_excel(exam_id: int) -> Any:
    conn = get_db_connection()
    try:
        ds = build_report_card_dataset(conn, exam_id)
    finally:
        conn.close()
    if not ds:
        return "Exam not found", 404
    sub_hdrs_parts = []
    for s in ds["subjects"]:
        sc = format_subject_scope_label(s)
        lbl = f"{s['subject_name']} ({sc})" if sc != "All Classes" else str(s["subject_name"])
        sub_hdrs_parts.append(f"<th>{html.escape(csv_safe(lbl))}</th>")
    sub_hdrs = "".join(sub_hdrs_parts)
    rows_html = []
    for e in ds["entries"]:
        st, sm = e["student"], e["summary"]
        by_sub = {int(b["subject_id"]): b for b in e["subjects"] if b.get("subject_id") is not None}
        cell_parts = []
        for s in ds["subjects"]:
            b = by_sub.get(int(s["id"]))
            if not b:
                val = "N/A"
            elif b["is_absent"]:
                val = "ABS"
            elif b["marks_obtained"] is not None:
                val = b["marks_obtained"]
            else:
                val = "-"
            cell_parts.append(f"<td>{val}</td>")
        cells = "".join(cell_parts)
        rows_html.append(
            f"<tr><td>{e['rank']}</td><td>{html.escape(csv_safe(st['admission_number'] or ''))}</td><td>{html.escape(csv_safe(st['name']))}</td>"
            f"<td>{html.escape(csv_safe(st['school_class'] or ''))}</td><td>{html.escape(csv_safe(st.get('stream') or ''))}</td>{cells}<td>{sm['total_obtained']}</td><td>{sm['total_max']}</td>"
            f"<td>{sm['percentage']}%</td><td>{html.escape(csv_safe(sm['grade']))}</td><td>{html.escape(csv_safe(sm['status']))}</td></tr>"
        )
    doc = f"<html><head><meta charset='utf-8'></head><body><h3>{html.escape(csv_safe(ds['exam']['name']))}</h3><table border='1'><tr><th>Rank</th><th>Adm No</th><th>Name</th><th>Class</th><th>Stream</th>{sub_hdrs}<th>Total</th><th>Max</th><th>%</th><th>Grade</th><th>Status</th></tr>{''.join(rows_html)}</table></body></html>"
    return Response(doc, mimetype="application/vnd.ms-excel; charset=utf-8", headers={"Content-Disposition": f'attachment; filename="exam_{exam_id}_marks.xls"'})


@admin_bp.route("/admit-cards")
@admin_required
@admin_permission_required("manage_exams")
@require_module("module_exams")
def admin_admit_cards() -> Any:
    q = (request.args.get("q") or "").strip()
    show_all = request.args.get("show_all") == "1"
    page = request.args.get("page", 1, type=int) or 1
    search_id = (request.args.get("search_id") or "").strip()
    list_loaded = bool(q or show_all or ("page" in request.args) or search_id or request.args.get("load") == "1")
    conn = get_db_connection()
    try:
        exams = [dict(r) for r in conn.execute("SELECT * FROM exams ORDER BY CASE WHEN status='Active' THEN 0 ELSE 1 END, id DESC").fetchall()]
        selected_exam_id = request.args.get("exam_id", type=int) or (exams[0]["id"] if exams else 0)
        selected_exam = next((e for e in exams if e["id"] == selected_exam_id), None)
        total_candidates = int(
            conn.execute("SELECT COUNT(*) FROM students WHERE COALESCE(status,'Active')='Active'").fetchone()[0]
        )
        if list_loaded and selected_exam_id:
            all_rows = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT s.id AS student_id, s.name, s.school_class, s.batch, s.admission_number, s.roll_number, s.gender, s.phone,
                           ac.exam_roll_number, ac.verify_token, ac.seat_no, ac.room_no, ac.issued_at
                    FROM students s
                    LEFT JOIN exam_admit_cards ac ON ac.student_id = s.id AND ac.exam_id = ?
                    WHERE COALESCE(s.status,'Active')='Active'
                    ORDER BY COALESCE(ac.room_no,'') ASC, COALESCE(ac.seat_index, 9999) ASC, s.school_class ASC, CAST(NULLIF(s.roll_number,'') AS INTEGER) ASC, s.name ASC
                    """,
                    (selected_exam_id,),
                ).fetchall()
            ]
            pager = search_rows_cached(
                f"admin_admit_{selected_exam_id}",
                all_rows,
                query=q,
                fields=("name", "school_class", "batch", "admission_number", "exam_roll_number", "room_no"),
                page=page,
                per_page=resolve_per_page(request.args),
                search_id=search_id,
                id_key="student_id",
            )
            for _ar in pager["items"]:
                _ar["phone"] = safe_whatsapp_phone(_ar.get("phone"), _ar)
        else:
            pager = paginate_items([], page=1, per_page=resolve_per_page(request.args))
    finally:
        conn.close()
    return render_template(
        "admin/admit_cards.html",
        exams=exams,
        selected_exam=selected_exam,
        selected_exam_id=selected_exam_id,
        admit_rows=pager["items"],
        pager=pager,
        list_loaded=list_loaded,
        total_candidates=total_candidates,
        search_q=q,
    )


@admin_bp.route("/admit-cards/print")
@admin_required
@admin_permission_required("manage_exams")
@require_module("module_exams")
def admin_admit_cards_print() -> Any:
    exam_id = request.args.get("exam_id", type=int) or 0
    student_id = request.args.get("student_id", type=int)
    school_class = (request.args.get("school_class") or "").strip()
    batch = (request.args.get("batch") or "").strip()
    room_filter = (request.args.get("room") or "").strip()
    per_page = request.args.get("per_page", 1, type=int) or 1
    if per_page not in (1, 2, 3):
        per_page = 1
    actor, _ = get_actor_label("admin")
    conn = get_db_connection()
    try:
        exam = conn.execute("SELECT * FROM exams WHERE id = ?", (exam_id,)).fetchone()
        if not exam:
            flash("Exam not found.", "warning")
            return redirect(url_for("admin.admin_admit_cards"))
        ensure_exam_subject_scoping_schema(conn)
        exam_d = dict(exam)
        subjects = [dict(r) for r in conn.execute("SELECT * FROM exam_subjects WHERE exam_id=? ORDER BY exam_date ASC, start_time ASC, id ASC", (exam_id,)).fetchall()]
        overrides_map = load_student_exam_subject_overrides(conn, exam_id)
        if student_id:
            students = [dict(r) for r in conn.execute("SELECT * FROM students WHERE id=?", (student_id,)).fetchall()]
        else:
            students = get_exam_eligible_students(conn, exam_d, school_class=school_class, batch=batch)
        base = request.host_url.rstrip("/")
        cards = []
        qr_sz = 92 if per_page == 1 else (74 if per_page == 2 else 62)
        for st in students:
            ac = ensure_student_admit_card(conn, exam_d, st, issued_by=actor)
            if room_filter and str(ac.get("room_no") or "").strip().lower() != room_filter.lower():
                continue
            stu_subjects = get_student_exam_subjects(
                conn, exam_id, st, all_subjects=subjects, overrides_map=overrides_map
            )
            v_url = f"{base}/verify/admit/{ac['verify_token']}"
            cards.append({"student": st, "admit": ac, "subjects": stu_subjects, "qr_svg": generate_qr_svg(v_url, size_px=qr_sz), "verify_url": v_url})
        conn.commit()
    finally:
        conn.close()
    return render_template("print/admit_card_print.html", exam=exam_d, cards=cards, per_page=per_page, is_self=False)


# ------------------------------------------------------------------------------
# Transport, Notices, Promotion Wizard, Backup, Audit Log, Profile & Mobile Devices
# ------------------------------------------------------------------------------
@admin_bp.route("/transport", methods=["GET", "POST"])
@admin_required
@admin_permission_required("manage_academics")
@require_module("module_transport")
def admin_transport() -> Any:
    actor, _ = get_actor_label("admin")
    conn = get_db_connection()
    try:
        if request.method == "POST":
            from app.core.audit.service import record_audit_event
            action = (request.form.get("action") or "add_route").strip()
            now_str = now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")
            if action == "add_route":
                name = (request.form.get("route_name") or "").strip()
                if name:
                    conn.execute(
                        """
                        INSERT INTO bus_routes (route_name, bus_number, driver_name, driver_phone, stops, morning_time, afternoon_time, monthly_fee, status, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'Active', ?)
                        """,
                        (
                            name, (request.form.get("bus_number") or "").strip(), (request.form.get("driver_name") or "").strip(),
                            (request.form.get("driver_phone") or "").strip(), (request.form.get("stops") or "").strip(),
                            (request.form.get("morning_time") or "").strip(), (request.form.get("afternoon_time") or "").strip(),
                            safe_float(request.form.get("monthly_fee"), 0.0), now_str,
                        ),
                    )
                    conn.commit()
                    flash(f"Transport route '{name}' added.", "success")
            elif action == "edit_route":
                rid = request.form.get("route_id", type=int)
                name = (request.form.get("route_name") or "").strip()
                if rid and name:
                    conn.execute(
                        """
                        UPDATE bus_routes
                        SET route_name=?, bus_number=?, driver_name=?, driver_phone=?, stops=?, morning_time=?, afternoon_time=?, monthly_fee=?
                        WHERE id=?
                        """,
                        (
                            name, (request.form.get("bus_number") or "").strip(), (request.form.get("driver_name") or "").strip(),
                            (request.form.get("driver_phone") or "").strip(), (request.form.get("stops") or "").strip(),
                            (request.form.get("morning_time") or "").strip(), (request.form.get("afternoon_time") or "").strip(),
                            safe_float(request.form.get("monthly_fee"), 0.0), rid,
                        ),
                    )
                    conn.commit()
                    record_audit_event("transport_route_updated", actor_role="admin", actor_name=actor, target_type="bus_route", target_id=rid, summary=f"Updated route '{name}'.", conn=conn)
                    flash(f"Transport route '{name}' updated.", "success")
            elif action == "delete_route":
                rid = request.form.get("route_id", type=int)
                if rid:
                    conn.execute("UPDATE students SET bus_route_id=NULL, bus_stop='', bus_monthly_fee=0 WHERE bus_route_id=?", (rid,))
                    conn.execute("DELETE FROM bus_routes WHERE id=?", (rid,))
                    conn.commit()
                    record_audit_event("transport_route_deleted", actor_role="admin", actor_name=actor, target_type="bus_route", target_id=rid, summary="Deleted bus route and cleared student assignments.", conn=conn)
                    flash("Transport route deleted.", "info")
            elif action == "assign_student":
                sid = request.form.get("student_id", type=int)
                rid = request.form.get("route_id", type=int)
                stop = (request.form.get("bus_stop") or "").strip()[:120]
                fee_raw = (request.form.get("bus_monthly_fee") or "").strip()
                if sid:
                    if rid:
                        rrow = conn.execute("SELECT monthly_fee FROM bus_routes WHERE id=?", (rid,)).fetchone()
                        fee_val = safe_float(fee_raw, float(rrow["monthly_fee"] or 0.0) if rrow else 0.0) if fee_raw != "" else (float(rrow["monthly_fee"] or 0.0) if rrow else 0.0)
                        conn.execute("UPDATE students SET bus_route_id=?, bus_stop=?, bus_monthly_fee=? WHERE id=?", (rid, stop, fee_val, sid))
                        record_audit_event("transport_student_assigned", actor_role="admin", actor_name=actor, target_type="student", target_id=sid, summary=f"Assigned student to route #{rid}.", conn=conn)
                        flash("Student assigned to bus route.", "success")
                    else:
                        conn.execute("UPDATE students SET bus_route_id=NULL, bus_stop='', bus_monthly_fee=0 WHERE id=?", (sid,))
                        flash("Removed student from bus transport.", "info")
                    conn.commit()
            return redirect(url_for("admin.admin_transport"))
        routes = [
            dict(r)
            for r in conn.execute(
                """
                SELECT br.*,
                       (SELECT COUNT(*) FROM students s WHERE s.bus_route_id = br.id AND s.status = 'Active') AS rider_count
                FROM bus_routes br
                ORDER BY br.id DESC
                """
            ).fetchall()
        ]
        students = [
            dict(r)
            for r in conn.execute(
                "SELECT id, name, admission_number, school_class, batch, bus_route_id, bus_stop FROM students WHERE status='Active' ORDER BY name ASC LIMIT 500"
            ).fetchall()
        ]
    finally:
        conn.close()
    return render_template("admin/transport.html", routes=routes, students=students)


@admin_bp.route("/notices", methods=["GET", "POST"])
@admin_required
@admin_permission_required("manage_academics")
@require_module("module_announcements")
def admin_notices() -> Any:
    actor, _ = get_actor_label("admin")
    conn = get_db_connection()
    try:
        if request.method == "POST":
            action = (request.form.get("action") or "create").strip()
            if action == "delete":
                nid = request.form.get("notice_id", type=int)
                if nid:
                    conn.execute("UPDATE announcements SET is_active=0 WHERE id=?", (nid,))
                    conn.commit()
                    flash("Notice archived.", "info")
                return redirect(url_for("admin.admin_notices"))

            title = (request.form.get("title") or "").strip()
            message = (request.form.get("message") or "").strip()
            audience = (request.form.get("target_audience") or "all").strip().lower()
            publish_web = request.form.get("publish_web", "1") == "1"
            if title and message:
                now_str = now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")
                conn.execute(
                    """
                    INSERT INTO announcements (title, message, target_audience, publish_web, created_by_role, created_by_name, is_active, created_at)
                    VALUES (?, ?, ?, ?, 'admin', ?, 1, ?)
                    """,
                    (title, message, audience, 1 if publish_web else 0, actor, now_str),
                )
                conn.commit()
                flash("Announcement published on the Web Portal.", "success")
            return redirect(url_for("admin.admin_notices"))

        notices = [dict(r) for r in conn.execute("SELECT * FROM announcements WHERE is_active=1 ORDER BY id DESC LIMIT 50").fetchall()]
        settings = get_all_settings(conn)
    finally:
        conn.close()
    return render_template("admin/notices.html", notices=notices, settings=settings)


@admin_bp.route("/promotion", methods=["GET", "POST"])
@admin_required
@admin_permission_required("manage_academics")
def admin_promotion() -> Any:
    actor, _ = get_actor_label("admin")
    from_class = (request.values.get("from_class") or "").strip()
    q = (request.args.get("q") or "").strip()
    show_all = request.args.get("show_all") == "1"
    search_id = (request.args.get("search_id") or "").strip()
    page = request.args.get("page", 1, type=int) or 1
    list_loaded = bool(from_class or q or show_all or ("page" in request.args) or search_id)
    is_april = now_in_timezone().month == 4
    conn = get_db_connection()
    try:
        if request.method == "POST":
            sids = [int(x) for x in request.form.getlist("student_id[]") if x.isdigit()]
            to_class = (request.form.get("to_class") or "").strip()
            to_batch = (request.form.get("to_batch") or "").strip()
            new_sess = (request.form.get("academic_session") or get_default_academic_session()).strip()
            if not sids or not to_class:
                flash("Select at least one student and a target class.", "danger")
            else:
                cnt = promote_students_batch(
                    conn, sids, to_class, to_batch=to_batch, new_session=new_sess,
                    actor_role="Admin", actor_name=actor, alphabetical_roll=is_april,
                )
                invalidate_search_cache()
                roll_note = " Roll numbers re-indexed alphabetically (April session rule)." if is_april else " Assigned next available roll numbers (alphabetical re-numbering runs only in April)."
                flash(f"Promoted {cnt} student(s) to {to_class} ({new_sess}) with all historical records preserved.{roll_note}", "success")
            return redirect(url_for("admin.admin_promotion", from_class=to_class))

        total_active_count = int(
            conn.execute("SELECT COUNT(*) FROM students WHERE COALESCE(status,'Active')='Active'").fetchone()[0]
        )
        db_class_names = [c["name"] for c in list_db_available_classes(conn)]
        if list_loaded:
            pager = search_students_cached(
                conn,
                query=q,
                school_class=from_class,
                status="Active",
                page=page,
                per_page=resolve_per_page(request.args),
                search_id=search_id,
            )
        else:
            pager = paginate_items([], page=1, per_page=resolve_per_page(request.args))
        history = [
            dict(r)
            for r in conn.execute(
                "SELECT m.*, s.name AS student_name FROM class_migration_log m JOIN students s ON s.id=m.student_id ORDER BY m.id DESC LIMIT 30"
            ).fetchall()
        ]
    finally:
        conn.close()
    return render_template(
        "admin/promotion.html",
        students=pager["items"],
        pager=pager,
        list_loaded=list_loaded,
        search_q=q,
        total_active_count=total_active_count,
        db_class_names=db_class_names,
        from_class=from_class,
        history=history,
        is_april=is_april,
    )


@admin_bp.route("/backup")
@admin_required
@admin_permission_required("manage_settings")
def admin_backup() -> Any:
    from app.core.audit.service import record_audit_event
    zip_bytes, fname = create_online_backup_zip()
    record_audit_event(
        "admin_backup_downloaded",
        actor_role="admin",
        actor_id=session.get("admin_id"),
        actor_name=str(session.get("admin_username") or "Admin"),
        summary=f"Downloaded online SQLite backup ZIP ({len(zip_bytes)} bytes).",
    )
    log_app(f"Admin {session.get('admin_username')} downloaded online SQLite backup ZIP.")
    return Response(zip_bytes, mimetype="application/zip", headers={"Content-Disposition": f'attachment; filename="{fname}"'})


@admin_bp.route("/activity-log")
@admin_required
@admin_permission_required("view_audit")
def admin_activity_log() -> Any:
    conn = get_db_connection()
    try:
        teacher_logs = [
            dict(r)
            for r in conn.execute(
                "SELECT l.*, t.full_name AS teacher_name FROM teacher_activity_log l LEFT JOIN teachers t ON t.id=l.teacher_id ORDER BY l.id DESC LIMIT 60"
            ).fetchall()
        ]
        marks_logs = [
            dict(r)
            for r in conn.execute(
                "SELECT m.*, s.name AS student_name, es.subject_name FROM marks_audit_log m LEFT JOIN students s ON s.id=m.student_id LEFT JOIN exam_subjects es ON es.id=m.subject_id ORDER BY m.id DESC LIMIT 60"
            ).fetchall()
        ]
    finally:
        conn.close()
    return render_template("admin/activity_log.html", teacher_logs=teacher_logs, marks_logs=marks_logs)


@admin_bp.route("/profile", methods=["GET", "POST"])
@admin_required
def admin_profile() -> Any:
    aid = int(session["admin_id"])
    actor, _ = get_actor_label("admin")
    cfg = get_institute_config()
    conn = get_db_connection()
    try:
        adm = dict(conn.execute("SELECT * FROM admins WHERE id = ?", (aid,)).fetchone())
        if request.method == "POST":
            action = (request.form.get("action") or "save_profile").strip()
            if action == "upload_signature":
                sig_file = request.files.get("principal_signature")
                if not sig_file or not sig_file.filename:
                    flash("Please choose a PNG, JPG, or WEBP signature image.", "warning")
                    return redirect(url_for("admin.admin_profile"))
                fname, ferr = save_validated_upload(
                    sig_file, "principal_signature", ALLOWED_PHOTO_EXTS, MAX_PHOTO_BYTES, "Principal Signature", PHOTOS_DIR
                )
                if ferr or not fname:
                    flash(ferr or "Could not save signature image.", "danger")
                else:
                    set_setting("principal_signature_path", fname, updated_by=actor, conn=conn)
                    conn.commit()
                    flash("Principal Signature uploaded! It will now appear on Admit Cards, Marksheets/Results, and Student ID Cards.", "success")
                return redirect(url_for("admin.admin_profile"))

            if action == "remove_signature":
                set_setting("principal_signature_path", "", updated_by=actor, conn=conn)
                conn.commit()
                flash("Principal Signature removed.", "info")
                return redirect(url_for("admin.admin_profile"))

            if action == "upload_collector_signature":
                sig_file = request.files.get("collector_signature")
                if not sig_file or not sig_file.filename:
                    flash("Please choose a PNG, JPG, or WEBP collector signature image.", "warning")
                    return redirect(url_for("admin.admin_profile"))
                fname, ferr = save_validated_upload(
                    sig_file, f"admin_sig_{aid}", ALLOWED_PHOTO_EXTS, MAX_PHOTO_BYTES, "Collector Signature", PHOTOS_DIR
                )
                if ferr or not fname:
                    flash(ferr or "Could not save collector signature image.", "danger")
                else:
                    conn.execute("UPDATE admins SET signature_path=?, updated_at=? WHERE id=?", (fname, now_in_timezone().strftime("%Y-%m-%d %H:%M:%S"), aid))
                    conn.commit()
                    flash("Admin Collector Signature saved! It will appear ONLY on Fee Receipts submitted by you.", "success")
                return redirect(url_for("admin.admin_profile"))

            if action == "remove_collector_signature":
                conn.execute("UPDATE admins SET signature_path='', updated_at=? WHERE id=?", (now_in_timezone().strftime("%Y-%m-%d %H:%M:%S"), aid))
                conn.commit()
                flash("Admin Collector Signature removed (fee receipts you collect will leave a blank signature space).", "info")
                return redirect(url_for("admin.admin_profile"))

            if action == "upload_admin_photo":
                photo_file = request.files.get("admin_photo")
                if not photo_file or not photo_file.filename:
                    flash("Please choose a JPG, PNG, or WEBP profile photo.", "warning")
                    return redirect(url_for("admin.admin_profile"))
                fname, ferr = save_validated_upload(
                    photo_file, f"admin_{aid}", ALLOWED_PHOTO_EXTS, MAX_PHOTO_BYTES, "Admin Profile Photo", PHOTOS_DIR
                )
                if ferr or not fname:
                    flash(ferr or "Could not save admin profile photo.", "danger")
                else:
                    conn.execute("UPDATE admins SET photo=?, updated_at=? WHERE id=?", (fname, now_in_timezone().strftime("%Y-%m-%d %H:%M:%S"), aid))
                    conn.commit()
                    flash("Admin profile photo updated!", "success")
                return redirect(url_for("admin.admin_profile"))

            if action == "remove_admin_photo":
                conn.execute("UPDATE admins SET photo='', updated_at=? WHERE id=?", (now_in_timezone().strftime("%Y-%m-%d %H:%M:%S"), aid))
                conn.commit()
                flash("Admin profile photo removed.", "info")
                return redirect(url_for("admin.admin_profile"))

            if action == "upload_institute_logo":
                logo_file = request.files.get("institute_logo")
                if not logo_file or not logo_file.filename:
                    flash("Please choose a PNG, JPG, or WEBP institute logo image.", "warning")
                    return redirect(url_for("admin.admin_profile"))
                from app.config.settings import UPLOAD_DIR
                fname, ferr = save_validated_upload(
                    logo_file, "institute_logo", ALLOWED_PHOTO_EXTS, MAX_PHOTO_BYTES, "Institute Logo", UPLOAD_DIR
                )
                if ferr or not fname:
                    flash(ferr or "Could not save institute logo image.", "danger")
                else:
                    rel_logo = f"uploads/{fname}"
                    set_setting("institute_logo_file", fname, updated_by=actor, conn=conn)
                    set_setting("institute_logo_path", rel_logo, updated_by=actor, conn=conn)
                    conn.commit()
                    flash("Institute Logo updated across the portal, landing page, ID cards, and PDFs!", "success")
                return redirect(url_for("admin.admin_profile"))

            username = (request.form.get("username") or adm["username"]).strip()
            full_name = (request.form.get("full_name") or adm["full_name"]).strip()
            email = (request.form.get("email") or "").strip().lower()
            phone, _ = validate_phone(request.form.get("phone"), required=False)
            new_pw = (request.form.get("new_password") or "").strip()
            cur_pw = (request.form.get("current_password") or "").strip()
            addr = normalize_address(request.form, fallback=adm, default_country=cfg.get("DEFAULT_COUNTRY", "India"))

            if username.lower() != adm["username"].lower():
                if conn.execute("SELECT 1 FROM admins WHERE LOWER(username)=LOWER(?) AND id != ?", (username, aid)).fetchone():
                    flash(f"Admin username '{username}' already exists.", "danger")
                    return redirect(url_for("admin.admin_profile"))

            changing_username = username.lower() != adm["username"].lower()
            pw_hash = adm["password_hash"]
            pw_changed = False
            if new_pw or changing_username:
                from app.core.security import verify_password
                if not cur_pw or not verify_password(str(adm["password_hash"]), cur_pw):
                    flash("Please enter your valid current password to change your username or password.", "danger")
                    return redirect(url_for("admin.admin_profile"))
            if new_pw:
                if len(new_pw) < 8:
                    flash("New password must be at least 8 characters.", "danger")
                    return redirect(url_for("admin.admin_profile"))
                pw_hash = hash_password(new_pw)
                pw_changed = True
                from app.core.sessions import create_server_session
                new_sid = create_server_session(
                    "admin",
                    aid,
                    ip_addr=(request.remote_addr or ""),
                    user_agent=(request.headers.get("User-Agent") or ""),
                    revoke_others=True,
                    conn=conn,
                )
                if new_sid:
                    session["admin_sid"] = new_sid

            now_str = now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")
            conn.execute(
                """
                UPDATE admins SET
                    username=?, password_hash=?, full_name=?, email=?, phone=?,
                    address_line=?, post_office=?, police_station=?, city_block=?, subdivision=?,
                    district=?, state=?, country=?, postal_code=?, profile_completed=1,
                    must_change_password=CASE WHEN ? THEN 0 ELSE COALESCE(must_change_password, 0) END,
                    updated_at=?
                WHERE id=?
                """,
                (
                    username, pw_hash, full_name, email, phone,
                    addr["address_line"], addr["post_office"], addr["police_station"], addr["city_block"], addr["subdivision"],
                    addr["district"], addr["state"], addr["country"], addr["postal_code"],
                    1 if pw_changed else 0, now_str, aid,
                ),
            )
            conn.commit()
            if pw_changed:
                from app.core.security import issue_web_session_token, rotate_csrf_token
                from app.core.audit.service import record_audit_event
                session["admin_session_token"] = issue_web_session_token("admins", aid)
                rotate_csrf_token()
                record_audit_event(
                    "admin_password_changed",
                    actor_role="admin",
                    actor_id=aid,
                    actor_name=username,
                    summary="Administrator changed account password.",
                )
            session["admin_username"] = username
            session["admin_name"] = full_name
            flash("Administrator profile & credentials updated.", "success")
            return redirect(url_for("admin.admin_profile"))
    finally:
        conn.close()
    adm_dict = dict(adm) if adm else {}
    if adm_dict.get("signature_path"):
        from app.config.settings import resolve_existing_media
        adm_dict["signature_path"] = resolve_existing_media(adm_dict.get("signature_path"))
    return render_template("admin/profile.html", admin=adm_dict)


@admin_bp.route("/documents")
@admin_required
def admin_documents() -> Any:
    """Class/Batch-scoped viewer for uploaded student photos and optional supporting documents."""
    cls_filter = (request.args.get("school_class") or "").strip()
    batch_filter = (request.args.get("batch") or "").strip()
    q = (request.args.get("q") or "").strip()
    show_all = request.args.get("show_all") == "1"
    page = request.args.get("page", 1, type=int) or 1
    pp = resolve_per_page(request.args)
    list_loaded = bool(cls_filter or batch_filter or q or show_all or ("page" in request.args))

    conn = get_db_connection()
    try:
        class_options = sorted(
            {c["name"] for c in list_db_available_classes(conn) if c.get("name")}
            | {
                str(r["school_class"]).strip()
                for r in conn.execute("SELECT DISTINCT school_class FROM students WHERE TRIM(COALESCE(school_class,'')) != ''").fetchall()
            }
        )
        batch_options = sorted(
            {
                str(r["batch"]).strip()
                for r in conn.execute("SELECT DISTINCT batch FROM students WHERE TRIM(COALESCE(batch,'')) != ''").fetchall()
            }
        )
        if list_loaded:
            where = ["(TRIM(COALESCE(photo,'')) != '' OR TRIM(COALESCE(id_doc,'')) != '')"]
            params: List[Any] = []
            if cls_filter:
                where.append("LOWER(TRIM(COALESCE(school_class,''))) = LOWER(?)")
                params.append(cls_filter)
            if batch_filter:
                where.append("LOWER(TRIM(COALESCE(batch,''))) = LOWER(?)")
                params.append(batch_filter)
            all_rows = [
                dict(r)
                for r in conn.execute(
                    f"""
                    SELECT id, name, name_hi, admission_number, roll_number, school_class, batch, gender, photo, id_doc, status
                    FROM students
                    WHERE {' AND '.join(where)}
                    ORDER BY {STUDENT_BATCH_ROLL_ORDER_SQL}
                    """,  # nosec B608
                    tuple(params),
                ).fetchall()
            ]
            pager = search_rows_cached(
                f"adm_docs_{cls_filter}_{batch_filter}",
                all_rows,
                query=q,
                fields=("name", "name_hi", "admission_number", "roll_number", "school_class", "batch"),
                page=page,
                per_page=pp,
            )
            docs = pager["items"]
        else:
            pager = paginate_items([], page=1, per_page=pp)
            docs = []

        pending_docs = [
            dict(r)
            for r in conn.execute(
                """
                SELECT id, name, name_hi, admission_number, school_class, batch, photo, id_doc, submitted_at
                FROM pending_registrations
                WHERE status='Pending' AND (TRIM(COALESCE(photo,'')) != '' OR TRIM(COALESCE(id_doc,'')) != '')
                ORDER BY id DESC LIMIT 100
                """
            ).fetchall()
        ]
    finally:
        conn.close()

    return render_template(
        "admin/documents.html",
        portal_role="admin",
        doc_action_url=url_for("admin.admin_documents"),
        docs=docs,
        pending_docs=pending_docs,
        pager=pager,
        list_loaded=list_loaded,
        class_options=class_options,
        batch_options=batch_options,
        cls_filter=cls_filter,
        batch_filter=batch_filter,
        search_q=q,
        can_view_pending=True,
        has_assigned_classes=True,
    )
