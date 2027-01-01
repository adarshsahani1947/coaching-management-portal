"""
Coaching Management Portal — Faculty / Teacher Portal Blueprint (`core/routes/teacher_portal.py`)
Key upgrades:
  - 5-minute cached typo-search & 15-record pagination across Student Lookup, Fees, Admit Cards.
  - Student Attendance Exception: sends ALL filtered students (for 50/page client UI) with
    instant P/A/L AJAX auto-save (`/teacher/attendance/mark-one` & `/mark-bulk`) — no manual Save needed!
  - Reusable cached Student Picker on Fees (no giant dropdown) + Teacher Batch A4 Receipt PDF
    printing (1-up, 2-up, 3-up) + strict `can_update_fees` permission guard.
  - 3-Way Marks Change Requests inbox (Class Teacher & Subject Teacher review workflow).
  - Admin-controlled Web Notice & Push Notification permission enforcement.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from flask import Blueprint, Response, flash, jsonify, redirect, render_template, request, session, url_for

from app.config.settings import PHOTOS_DIR, PRIVATE_DOCS_DIR, get_default_academic_session, get_institute_config, now_in_timezone
from app.database.schema import get_all_settings, get_db_connection
from app.core.india_geography_data import normalize_address, validate_address_fields
from app.services.pdf.pdf_receipt_and_marksheet_generator import (
    build_attendance_register_pdf,
    build_candidate_receipts_pdf,
    build_combined_student_and_office_pdf,
    build_office_copy_pdf,
)
from app.services.qr_generator import generate_qr_svg
from app.core.security import (
    get_actor_label,
    hash_password,
    require_module,
    teacher_required,
    verify_password,
)
from app.services.portal_helpers import (
    ALLOWED_DOC_EXTS,
    ALLOWED_PHOTO_EXTS,
    resolve_per_page,
    MAX_DOC_BYTES,
    MAX_PHOTO_BYTES,
    MONTH_NAMES,
    STUDENT_BATCH_ROLL_ORDER_SQL,
    build_fee_matrix_ledger,
    build_marks_sheet,
    build_report_card_dataset,
    build_seating_plan_views,
    build_student_monthly_matrix,
    check_roll_number_available,
    collect_fee_payment,
    compute_fee_ledger_snapshot,
    ensure_exam_subject_scoping_schema,
    ensure_student_admit_card,
    generate_next_roll_number,
    get_exam_eligible_students,
    get_fee_row_with_student,
    get_student_exam_subjects,
    get_teacher_class_assignments,
    get_teacher_permissions,
    invalidate_search_cache,
    load_student_exam_subject_overrides,
    mask_email_value,
    mask_phone_value,
    safe_whatsapp_phone,
    paginate_items,
    review_marks_change_request,
    safe_float,
    safe_student_contact,
    save_marks_entries,
    save_validated_upload,
    search_rows_cached,
    search_students_cached,
    toggle_fee_period_status,
    validate_aadhaar_12,
    validate_phone,
)

teacher_bp = Blueprint("teacher", __name__, url_prefix="/teacher")


def _teacher_allowed_classes(conn: Any, teacher_id: int) -> List[tuple]:
    """Return list of (school_class, batch) tuples where this teacher is assigned as Class Teacher."""
    rows = get_teacher_class_assignments(conn, teacher_id)
    out = []
    for r in rows:
        sc = str(r.get("school_class") or "").strip()
        sb = str(r.get("batch") or "").strip()
        if sc:
            out.append((sc, sb))
    return out


def _student_in_allowed_classes(stu: Dict[str, Any], allowed: List[tuple]) -> bool:
    if not allowed:
        return False
    sc = str(stu.get("school_class") or "").strip().lower()
    sb = str(stu.get("batch") or "").strip().lower()
    for ac, ab in allowed:
        if sc == ac.lower() and (not ab or sb == ab.lower()):
            return True
    return False


def _deny_if_no_perm(conn: Any, teacher_id: int, perm_key: str, label: str, *, as_json: bool = False) -> Optional[Any]:
    perms = get_teacher_permissions(conn, teacher_id)
    if perms.get(perm_key, False):
        return None
    msg = f"Access restricted: Your Administrator has not enabled '{label}' for your faculty account."
    if as_json:
        return jsonify({"ok": False, "error": msg}), 403
    flash(msg, "warning")
    return redirect(url_for("teacher.teacher_dashboard"))


@teacher_bp.route("/dashboard")
@teacher_required
def teacher_dashboard() -> Any:
    tid = int(session["teacher_id"])
    now = now_in_timezone()
    today = now.strftime("%Y-%m-%d")
    period = f"{now.strftime('%B')} {now.year}"
    q = (request.args.get("q") or "").strip()
    page = request.args.get("page", 1, type=int) or 1
    search_id = (request.args.get("search_id") or "").strip()

    conn = get_db_connection()
    try:
        tchr = conn.execute("SELECT * FROM teachers WHERE id=?", (tid,)).fetchone()
        if not tchr:
            return redirect(url_for("public.logout"))

        active_st = int(conn.execute("SELECT COUNT(*) FROM students WHERE COALESCE(status,'Active')='Active'").fetchone()[0])
        present_t = int(conn.execute("SELECT COUNT(DISTINCT student_id) FROM attendance WHERE att_date=? AND status='Present'", (today,)).fetchone()[0])
        absent_t = int(conn.execute("SELECT COUNT(DISTINCT student_id) FROM attendance WHERE att_date=? AND status='Absent'", (today,)).fetchone()[0])
        marked_t = int(conn.execute("SELECT COUNT(DISTINCT student_id) FROM attendance WHERE att_date=?", (today,)).fetchone()[0])
        pend_regs = int(conn.execute("SELECT COUNT(*) FROM pending_registrations WHERE status='Pending'").fetchone()[0])
        pend_edits = int(conn.execute("SELECT COUNT(*) FROM profile_edit_requests WHERE status='Pending'").fetchone()[0])
        fees_paid_m = int(conn.execute("SELECT COUNT(DISTINCT student_id) FROM fees WHERE month_year=? AND status='Paid'", (period,)).fetchone()[0])
        pay_row = conn.execute(
            "SELECT COUNT(*) AS c, COALESCE(SUM(CASE WHEN status='Paid' THEN amount ELSE 0 END), 0) AS tot FROM teacher_payments WHERE teacher_id=?",
            (tid,),
        ).fetchone()
        my_att_cnt = int(conn.execute("SELECT COUNT(*) FROM teacher_attendance WHERE teacher_id=? AND status='Present'", (tid,)).fetchone()[0])
        pend_mcr = int(
            conn.execute(
                "SELECT COUNT(*) FROM marks_change_requests WHERE status IN ('Pending','Reviewed') AND (class_teacher_id=? OR subject_teacher_id=?)",
                (tid, tid),
            ).fetchone()[0]
        )
        my_scanned_today = int(
            conn.execute(
                "SELECT COUNT(*) FROM exam_attendance WHERE scanned_by_teacher_id=? AND exam_date=?",
                (tid, today),
            ).fetchone()[0]
        )

        stats = {
            "active_students": active_st,
            "present_today": present_t,
            "absent_today": absent_t,
            "not_marked_today": max(0, active_st - marked_t),
            "pending_regs": pend_regs,
            "pending_edits": pend_edits,
            "pending_admissions": pend_regs + pend_edits,
            "exams_count": int(conn.execute("SELECT COUNT(*) FROM exams").fetchone()[0]),
            "pending_marks_requests": pend_mcr,
            "my_scanned_today": my_scanned_today,
            "fees_paid_month": fees_paid_m,
            "fees_unpaid_month": max(0, active_st - fees_paid_m),
            "payouts_count": int(pay_row["c"]) if pay_row else 0,
            "payouts_total": float(pay_row["tot"]) if pay_row else 0.0,
            "my_present_days": my_att_cnt,
            "notices_count": int(conn.execute("SELECT COUNT(*) FROM announcements WHERE is_active=1").fetchone()[0]),
        }
        teacher_perms = get_teacher_permissions(conn, tid)
        class_assignments = get_teacher_class_assignments(conn, tid)

        students: List[Dict[str, Any]] = []
        search_pager = None
        if q:
            search_pager = search_students_cached(
                conn, query=q, status="Active", page=page, per_page=resolve_per_page(request.args), search_id=search_id
            )
            for r in search_pager["items"]:
                r["phone_masked"] = mask_phone_value(r.get("phone") or "", r.get("gender") or "")
                students.append(r)
    finally:
        conn.close()

    from app.modules.examinations.engine.analytics import get_dashboard_error_summary
    error_summary = get_dashboard_error_summary(
        "teacher",
        tid,
        limit=8,
        teacher_can_manage_mock_tests=bool(teacher_perms.get("can_manage_mock_tests")),
    )

    return render_template(
        "teacher/dashboard.html",
        teacher=dict(tchr),
        stats=stats,
        teacher_perms=teacher_perms,
        class_assignments=class_assignments,
        current_period=period,
        today_str=today,
        search_q=q,
        students=students,
        search_pager=search_pager,
        error_summary=error_summary,
    )


# ------------------------------------------------------------------------------
# Student Attendance — Strict Class Teacher Scoping, 50/Page & Whole-Month Print
# ------------------------------------------------------------------------------
def _validate_att_date_not_future(raw_date: str) -> Tuple[str, Optional[str]]:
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


@teacher_bp.route("/attendance", methods=["GET", "POST"])
@teacher_required
@require_module("module_attendance")
def teacher_attendance() -> Any:
    tid = int(session["teacher_id"])
    actor, _ = get_actor_label("teacher")
    now = now_in_timezone()
    raw_att_date = (request.values.get("date") or now.strftime("%Y-%m-%d")).strip()[:10]
    att_date, date_err = _validate_att_date_not_future(raw_att_date)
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
    assign_idx = request.values.get("assign_idx", 0, type=int) or 0

    conn = get_db_connection()
    try:
        allowed = _teacher_allowed_classes(conn, tid)
        is_class_teacher = bool(allowed)
        if not is_class_teacher:
            if request.method == "POST":
                flash("Attendance marking is restricted to assigned Class Teachers.", "danger")
                return redirect(url_for("teacher.teacher_attendance"))
            return render_template(
                "teacher/attendance.html",
                is_class_teacher=False,
                allowed_classes=[],
                active_pair=("", ""),
                assign_idx=0,
                students=[],
                pager=paginate_items([], page=1, per_page=resolve_per_page(request.args, default=50)),
                list_loaded=False,
                att_map={},
                remark_map={},
                att_date=att_date,
                cls_filter="",
                batch_filter="",
                search_q="",
                view_mode=view_mode,
                monthly_loaded=False,
                monthly_matrix=None,
                monthly_rows=[],
                monthly_pager=None,
                rep_year=rep_year,
                rep_month=rep_month,
                month_names=MONTH_NAMES,
                year_options=list(range(now.year - 2, now.year + 2)),
            )

        if assign_idx < 0 or assign_idx >= len(allowed):
            assign_idx = 0
        cls_filter, batch_filter = allowed[assign_idx]

        if request.method == "POST":
            if date_err:
                flash(date_err, "danger")
                return redirect(url_for("teacher.teacher_attendance", date=att_date, assign_idx=assign_idx, load="1"))
            now_str = now.strftime("%Y-%m-%d %H:%M:%S")
            saved = 0
            for sid_s in request.form.getlist("student_id[]"):
                if not sid_s.isdigit():
                    continue
                sid = int(sid_s)
                stu = conn.execute("SELECT id, school_class, batch FROM students WHERE id=?", (sid,)).fetchone()
                if not stu or not _student_in_allowed_classes(dict(stu), allowed):
                    continue
                st = (request.form.get(f"status_{sid}") or "Present").strip()
                rem = (request.form.get(f"remark_{sid}") or "").strip()[:160]
                if st in ("Present", "Absent", "Leave"):
                    conn.execute(
                        """
                        INSERT INTO attendance (student_id, att_date, status, batch, remark, marked_by_teacher, marked_by_teacher_id, created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(student_id, att_date) DO UPDATE SET status=excluded.status, remark=excluded.remark, marked_by_teacher=excluded.marked_by_teacher, updated_at=excluded.updated_at
                        """,
                        (sid, att_date, st, stu["batch"] or batch_filter, rem, actor, tid, now_str, now_str),
                    )
                    saved += 1
            conn.execute(
                "INSERT INTO teacher_activity_log (teacher_id, action_type, detail, created_at) VALUES (?, 'MARK_ATTENDANCE', ?, ?)",
                (tid, f"Marked attendance for {saved} student(s) on {att_date} ({cls_filter})", now_str),
            )
            conn.commit()
            flash(f"Saved attendance for {saved} student(s) on {att_date}.", "success")
            return redirect(url_for("teacher.teacher_attendance", date=att_date, assign_idx=assign_idx, load="1"))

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
            list_loaded = (request.args.get("load") == "1") or ("date" in request.args) or ("page" in request.args) or bool(q_filter)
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
                    allowed_classes=[allowed[assign_idx]],
                )
                monthly_pager = paginate_items(monthly_matrix["rows"], page=page, per_page=resolve_per_page(request.args))
                monthly_rows = monthly_pager["items"]
    finally:
        conn.close()

    return render_template(
        "teacher/attendance.html",
        is_class_teacher=True,
        allowed_classes=allowed,
        active_pair=(cls_filter, batch_filter),
        assign_idx=assign_idx,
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


@teacher_bp.route("/attendance/mark-one", methods=["POST"])
@teacher_required
@require_module("module_attendance")
def teacher_attendance_mark_one() -> Any:
    """Instant AJAX auto-save when clicking P / A / L (Class Teachers ONLY for their assigned classes)."""
    tid = int(session["teacher_id"])
    actor, _ = get_actor_label("teacher")
    body = request.get_json(silent=True) or request.form
    sid = int(body.get("student_id") or 0)
    raw_date = str(body.get("date") or now_in_timezone().strftime("%Y-%m-%d")).strip()[:10]
    att_date, date_err = _validate_att_date_not_future(raw_date)
    if date_err:
        return jsonify({"ok": False, "error": date_err}), 400
    status = str(body.get("status") or "").strip()
    remark = str(body.get("remark") or "").strip()[:160]
    if not sid or status not in ("Present", "Absent", "Leave"):
        return jsonify({"ok": False, "error": "Invalid student_id or status (must be Present, Absent, or Leave)."}), 400

    now_str = now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")
    conn = get_db_connection()
    try:
        allowed = _teacher_allowed_classes(conn, tid)
        if not allowed:
            return jsonify({"ok": False, "error": "Attendance is restricted to assigned Class Teachers."}), 403
        stu = conn.execute("SELECT id, school_class, batch, admission_date FROM students WHERE id=?", (sid,)).fetchone()
        if not stu:
            return jsonify({"ok": False, "error": "Student not found."}), 404
        if not _student_in_allowed_classes(dict(stu), allowed):
            return jsonify({"ok": False, "error": "You can only mark attendance for your assigned Class Teacher class."}), 403
        adm_dt = str(stu["admission_date"] or "").strip()[:10]
        if adm_dt and att_date < adm_dt:
            return jsonify({"ok": False, "error": f"Cannot mark attendance before student's admission date ({adm_dt})."}), 400
        conn.execute(
            """
            INSERT INTO attendance (student_id, att_date, status, batch, remark, marked_by_teacher, marked_by_teacher_id, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(student_id, att_date) DO UPDATE SET
                status=excluded.status,
                remark=CASE WHEN excluded.remark != '' THEN excluded.remark ELSE attendance.remark END,
                marked_by_teacher=excluded.marked_by_teacher,
                marked_by_teacher_id=excluded.marked_by_teacher_id,
                updated_at=excluded.updated_at
            """,
            (sid, att_date, status, stu["batch"] or "", remark, actor, tid, now_str, now_str),
        )
        conn.commit()
    finally:
        conn.close()
    return jsonify({"ok": True, "student_id": sid, "date": att_date, "status": status, "saved_at": now_str})


@teacher_bp.route("/attendance/mark-bulk", methods=["POST"])
@teacher_required
@require_module("module_attendance")
def teacher_attendance_mark_bulk() -> Any:
    """Instant AJAX auto-save for 'Mark Current Page Present' (Class Teachers ONLY)."""
    tid = int(session["teacher_id"])
    actor, _ = get_actor_label("teacher")
    body = request.get_json(silent=True) or {}
    raw_date = str(body.get("date") or now_in_timezone().strftime("%Y-%m-%d")).strip()[:10]
    att_date, date_err = _validate_att_date_not_future(raw_date)
    if date_err:
        return jsonify({"ok": False, "error": date_err}), 400
    records = body.get("records") or []
    if not isinstance(records, list) or not records:
        return jsonify({"ok": False, "error": "No attendance records provided."}), 400

    now_str = now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")
    saved = 0
    skipped = 0
    conn = get_db_connection()
    try:
        allowed = _teacher_allowed_classes(conn, tid)
        if not allowed:
            return jsonify({"ok": False, "error": "Attendance is restricted to assigned Class Teachers."}), 403
        for rec in records[:1000]:
            sid = int(rec.get("student_id") or 0)
            st = str(rec.get("status") or "").strip()
            if not sid or st not in ("Present", "Absent", "Leave"):
                continue
            stu = conn.execute("SELECT school_class, batch, admission_date FROM students WHERE id=?", (sid,)).fetchone()
            if not stu or not _student_in_allowed_classes(dict(stu), allowed):
                skipped += 1
                continue
            adm_dt = str(stu["admission_date"] or "").strip()[:10]
            if adm_dt and att_date < adm_dt:
                skipped += 1
                continue
            conn.execute(
                """
                INSERT INTO attendance (student_id, att_date, status, batch, remark, marked_by_teacher, marked_by_teacher_id, created_at, updated_at)
                VALUES (?, ?, ?, ?, '', ?, ?, ?, ?)
                ON CONFLICT(student_id, att_date) DO UPDATE SET
                    status=excluded.status, marked_by_teacher=excluded.marked_by_teacher,
                    marked_by_teacher_id=excluded.marked_by_teacher_id, updated_at=excluded.updated_at
                """,
                (sid, att_date, st, stu["batch"] or "", actor, tid, now_str, now_str),
            )
            saved += 1
        conn.execute(
            "INSERT INTO teacher_activity_log (teacher_id, action_type, detail, created_at) VALUES (?, 'MARK_ATTENDANCE', ?, ?)",
            (tid, f"Bulk auto-saved attendance for {saved} student(s) on {att_date}", now_str),
        )
        conn.commit()
    finally:
        conn.close()
    return jsonify({"ok": True, "saved": saved, "skipped": skipped, "date": att_date})


@teacher_bp.route("/attendance/pdf")
@teacher_required
@require_module("module_attendance")
def teacher_attendance_pdf() -> Any:
    tid = int(session["teacher_id"])
    att_date = (request.args.get("date") or now_in_timezone().strftime("%Y-%m-%d")).strip()[:10]
    assign_idx = request.args.get("assign_idx", 0, type=int) or 0
    conn = get_db_connection()
    try:
        allowed = _teacher_allowed_classes(conn, tid)
        if not allowed:
            return "Attendance PDF is restricted to assigned Class Teachers.", 403
        if assign_idx < 0 or assign_idx >= len(allowed):
            assign_idx = 0
        cls_filter, batch_filter = allowed[assign_idx]
        sql = "SELECT id, name, school_class, batch, roll_number, admission_number FROM students WHERE COALESCE(status,'Active')='Active' AND LOWER(TRIM(COALESCE(school_class,''))) = LOWER(?)"
        params: List[Any] = [cls_filter]
        if batch_filter:
            sql += " AND LOWER(TRIM(COALESCE(batch,''))) = LOWER(?)"
            params.append(batch_filter)
        students = [dict(r) for r in conn.execute(sql + f" ORDER BY {STUDENT_BATCH_ROLL_ORDER_SQL}", params).fetchall()]  # nosec B608
        att_map = {int(r["student_id"]): r["status"] for r in conn.execute("SELECT student_id, status FROM attendance WHERE att_date=?", (att_date,)).fetchall()}
    finally:
        conn.close()
    return Response(build_attendance_register_pdf(att_date, cls_filter, batch_filter, students, att_map), mimetype="application/pdf")


@teacher_bp.route("/attendance/monthly/print")
@teacher_required
@require_module("module_attendance")
def teacher_attendance_monthly_print() -> Any:
    """Printable Whole-Month Day-by-Day or Count-Only Attendance Report scoped to the Teacher's assigned class."""
    tid = int(session["teacher_id"])
    now = now_in_timezone()
    rep_year = request.args.get("year", now.year, type=int) or now.year
    raw_month = (request.args.get("month") or "").strip()
    rep_month = int(raw_month) if raw_month.isdigit() else now.month
    assign_idx = request.args.get("assign_idx", 0, type=int) or 0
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
        allowed = _teacher_allowed_classes(conn, tid)
        if not allowed:
            return "Attendance report printing is restricted to assigned Class Teachers.", 403
        if assign_idx < 0 or assign_idx >= len(allowed):
            assign_idx = 0
        cls_filter, batch_filter = allowed[assign_idx]
        matrix = build_student_monthly_matrix(
            conn,
            year=rep_year,
            month=rep_month,
            school_class=cls_filter,
            batch=batch_filter,
            query=q_filter,
            student_id=student_id,
            allowed_classes=[allowed[assign_idx]],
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
        back_url=url_for("teacher.teacher_attendance", view="monthly", year=rep_year, month=rep_month, assign_idx=assign_idx, q=q_filter, apply="1"),
        generated_at=now.strftime("%d %b %Y, %I:%M %p"),
    )


@teacher_bp.route("/my-attendance")
@teacher_required
@require_module("module_teacher_attendance")
def teacher_my_attendance() -> Any:
    tid = int(session["teacher_id"])
    conn = get_db_connection()
    try:
        records = [dict(r) for r in conn.execute("SELECT * FROM teacher_attendance WHERE teacher_id=? ORDER BY att_date DESC LIMIT 60", (tid,)).fetchall()]
    finally:
        conn.close()
    return render_template("teacher/my_attendance.html", records=records)


@teacher_bp.route("/payouts")
@teacher_required
@require_module("module_teacher_attendance")
def teacher_payouts() -> Any:
    tid = int(session["teacher_id"])
    conn = get_db_connection()
    try:
        payouts = [dict(r) for r in conn.execute("SELECT * FROM teacher_payments WHERE teacher_id=? ORDER BY id DESC", (tid,)).fetchall()]
    finally:
        conn.close()
    total_paid = sum(safe_float(p["amount"]) for p in payouts if p["status"] == "Paid")
    return render_template("teacher/payouts.html", payouts=payouts, total_paid=total_paid)


@teacher_bp.route("/admissions", methods=["GET", "POST"])
@teacher_required
@require_module("module_admissions")
def teacher_admissions() -> Any:
    tid = int(session["teacher_id"])
    actor, _ = get_actor_label("teacher")
    conn = get_db_connection()
    try:
        denied = _deny_if_no_perm(conn, tid, "can_approve_admissions", "Approve Admissions")
        if denied:
            return denied

        if request.method == "POST":
            item_type = (request.form.get("item_type") or "student_reg").strip()
            reg_id = request.form.get("item_id", type=int)
            decision = (request.form.get("decision") or "").strip().lower()
            now_str = now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")

            if item_type == "student_edit" and reg_id:
                req = conn.execute("SELECT * FROM profile_edit_requests WHERE id=? AND status='Pending'", (reg_id,)).fetchone()
                if not req:
                    flash("This student profile edit request is no longer pending.", "warning")
                elif decision == "approve":
                    cur_e = conn.execute(
                        "UPDATE profile_edit_requests SET status='Approved', approved_by_role='Teacher', approved_by_name=?, approved_at=? WHERE id=? AND status='Pending'",
                        (actor, now_str, reg_id),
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
                        flash("This edit request was already processed.", "warning")
                elif decision == "reject":
                    conn.execute("UPDATE profile_edit_requests SET status='Rejected' WHERE id=? AND status='Pending'", (reg_id,))
                    conn.commit()
                    flash("Student profile edit rejected.", "info")
                return redirect(url_for("teacher.teacher_admissions"))

            from app.services.admission_numbers import (
                allocate_admission_number,
                finalize_reserved_admission_number,
                validate_admission_number,
                void_reserved_admission_number,
            )
            reg = conn.execute("SELECT * FROM pending_registrations WHERE id=? AND status='Pending'", (reg_id,)).fetchone() if reg_id else None
            if reg and decision == "approve":
                reg_d = dict(reg)
                raw_adm = str(reg_d.get("admission_number") or "").strip()
                adm_no, adm_err = validate_admission_number(raw_adm, required=True)
                if adm_err:
                    adm_no = allocate_admission_number(conn, tenant_id=1, state="reserved", pending_registration_id=reg_id)
                roll_no = reg_d.get("roll_number") or generate_next_roll_number(conn, reg_d.get("school_class") or "", reg_d.get("batch") or "")
                cur_ins = conn.execute(
                    """
                    INSERT INTO students (
                        username, password_hash, email, name, name_hi, father_name, father_name_hi, mother_name, mother_name_hi, dob, gender,
                        phone, emergency_phone, national_id, roll_number, admission_number, academic_session,
                        batch, school_class, stream, admission_date,
                        address_line, address_line_hi, post_office, police_station, city_block, subdivision, district, state, country, postal_code,
                        photo, id_doc, status, approved_by_name, approved_by_role, registered_by_teacher_id, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Active', ?, 'Teacher', ?, ?, ?)
                    """,
                    (
                        reg_d["username"], reg_d["password_hash"], reg_d["email"], reg_d["name"], reg_d.get("name_hi") or "",
                        reg_d["father_name"], reg_d.get("father_name_hi") or "", reg_d["mother_name"], reg_d.get("mother_name_hi") or "",
                        reg_d["dob"], reg_d["gender"], reg_d["phone"], reg_d["emergency_phone"],
                        reg_d["national_id"], roll_no, adm_no, reg_d["academic_session"], reg_d["batch"],
                        reg_d["school_class"], reg_d["stream"], reg_d.get("admission_date") or now_str[:10],
                        reg_d["address_line"], reg_d.get("address_line_hi") or "", reg_d["post_office"], reg_d["police_station"], reg_d["city_block"],
                        reg_d.get("subdivision") or "", reg_d["district"], reg_d["state"], reg_d["country"], reg_d["postal_code"],
                        reg_d["photo"], reg_d["id_doc"], actor, tid, now_str, now_str,
                    ),
                )
                finalize_reserved_admission_number(conn, adm_no, tenant_id=1, student_id=int(cur_ins.lastrowid))
                conn.execute(
                    "UPDATE pending_registrations SET status='Approved', admission_number=?, approved_by_role='Teacher', approved_by_name=?, approved_at=? WHERE id=? AND status='Pending'",
                    (adm_no, actor, now_str, reg_id),
                )
                conn.execute(
                    "INSERT INTO teacher_activity_log (teacher_id, action_type, detail, created_at) VALUES (?, 'APPROVE_ADMISSION', ?, ?)",
                    (tid, f"Approved admission for {reg_d['name']} (Adm #{adm_no})", now_str),
                )
                conn.commit()
                invalidate_search_cache()
                flash(f"Approved admission for {reg_d['name']} (Adm #{adm_no}).", "success")
            elif reg and decision == "reject":
                void_reserved_admission_number(conn, str(reg["admission_number"] or ""), tenant_id=1)
                conn.execute("UPDATE pending_registrations SET status='Rejected' WHERE id=? AND status='Pending'", (reg_id,))
                conn.commit()
                flash(f"Rejected application for {reg['name']}.", "info")
            ret_exp = (request.form.get("return_expand") or "").strip()
            return redirect(url_for("teacher.teacher_admissions", expand=ret_exp or None))

        from app.modules.administration.admin_routes import _build_student_edit_preview, _build_student_reg_preview

        counts = {
            "students": int(conn.execute("SELECT COUNT(*) FROM pending_registrations WHERE status='Pending'").fetchone()[0]),
            "student_edits": int(conn.execute("SELECT COUNT(*) FROM profile_edit_requests WHERE status='Pending'").fetchone()[0]),
        }
        expand = (request.args.get("expand") or "").strip().lower()
        if expand not in ("students", "student_edits"):
            expand = ""
        page = request.args.get("page", 1, type=int) or 1
        pp = resolve_per_page(request.args)
        pending_students: List[Dict[str, Any]] = []
        pending_edits: List[Dict[str, Any]] = []
        pager = None
        if expand == "students":
            all_r = [dict(r) for r in conn.execute("SELECT * FROM pending_registrations WHERE status='Pending' ORDER BY id DESC").fetchall()]
            pager = search_rows_cached("tch_pend_stu", all_r, query=(request.args.get("q") or "").strip(), fields=("name", "name_hi", "username", "admission_number", "phone", "school_class", "batch"), page=page, per_page=pp)
            for item in pager["items"]:
                item["preview"] = _build_student_reg_preview(item)
            pending_students = pager["items"]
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
                    FROM profile_edit_requests e JOIN students s ON s.id=e.student_id
                    WHERE e.status='Pending' ORDER BY e.id DESC
                    """
                ).fetchall()
            ]
            pager = paginate_items(all_r, page=page, per_page=pp)
            for item in pager["items"]:
                item["preview"] = _build_student_edit_preview(item)
            pending_edits = pager["items"]
    finally:
        conn.close()
    return render_template(
        "teacher/admissions.html",
        counts=counts,
        expand=expand,
        pager=pager,
        pending_students=pending_students,
        pending_edits=pending_edits,
    )


@teacher_bp.route("/students/new", methods=["GET", "POST"])
@teacher_required
def teacher_student_enroll() -> Any:
    tid = int(session["teacher_id"])
    actor, _ = get_actor_label("teacher")
    cfg = get_institute_config()

    conn = get_db_connection()
    try:
        denied = _deny_if_no_perm(conn, tid, "can_add_student", "Enroll Students")
        if denied:
            return denied

        if request.method == "POST":
            name = (request.form.get("name") or "").strip().upper()
            name_hi = (request.form.get("name_hi") or "").strip()[:120]
            username = (request.form.get("username") or "").strip()
            import secrets as _sec
            password = (request.form.get("password") or "").strip()
            pw_generated = False
            if not password:
                password = _sec.token_urlsafe(9)
                pw_generated = True
            father_name = (request.form.get("father_name") or "").strip().upper()
            father_name_hi = (request.form.get("father_name_hi") or "").strip()[:120]
            school_class = (request.form.get("school_class") or "").strip()
            batch = (request.form.get("batch") or "").strip()
            from app.config.settings import validate_configured_class_batch
            school_class, batch, cb_err = validate_configured_class_batch(
                school_class,
                batch,
                settings=get_all_settings(conn),
                cfg=cfg,
                require_class=True,
                require_batch=True,
            )
            if cb_err:
                flash(cb_err, "danger")
                return render_template("teacher/student_form.html", form_data=request.form), 400
            gender = (request.form.get("gender") or "").strip()
            phone, p_err = validate_phone(request.form.get("phone"), required=False)
            national_id, nid_err = validate_aadhaar_12(request.form.get("national_id"), required=False)
            addr = normalize_address(request.form, default_country=cfg.get("DEFAULT_COUNTRY", "India"))
            address_line_hi = (request.form.get("address_line_hi") or "").strip()[:200]
            addr_err = validate_address_fields(
                addr,
                require_village=("address_line" in request.form),
                require_pin=("postal_code" in request.form and bool((request.form.get("postal_code") or "").strip())),
            )
            doc_name, doc_err = save_validated_upload(
                request.files.get("id_doc"), f"{username}_doc", ALLOWED_DOC_EXTS, MAX_DOC_BYTES, "Supporting Document", PRIVATE_DOCS_DIR
            )
            if not name or not username or p_err or nid_err or addr_err or doc_err:
                flash(p_err or nid_err or addr_err or doc_err or "Name and username are required.", "danger")
                return render_template("teacher/student_form.html", form_data=request.form)
            if conn.execute("SELECT 1 FROM students WHERE LOWER(username)=LOWER(?)", (username,)).fetchone():
                flash(f"Username '{username}' already exists.", "danger")
                return render_template("teacher/student_form.html", form_data=request.form)
            acad_sess = get_default_academic_session()
            # Admission number is strictly auto-generated atomically as 5 digits (00001-99999)
            from app.services.admission_numbers import AdmissionNumberExhaustedError, allocate_admission_number, finalize_reserved_admission_number
            try:
                adm_no = allocate_admission_number(conn, tenant_id=1, state="reserved")
            except AdmissionNumberExhaustedError as exc:
                flash(str(exc), "danger")
                return render_template("teacher/student_form.html", form_data=request.form)
            raw_roll = (request.form.get("roll_number") or "").strip()
            roll_no = raw_roll or generate_next_roll_number(conn, school_class, batch)
            roll_ok, roll_msg = check_roll_number_available(conn, school_class, batch, roll_no)
            if not roll_ok:
                if raw_roll:
                    flash(roll_msg, "danger")
                    return render_template("teacher/student_form.html", form_data=request.form)
                roll_no = generate_next_roll_number(conn, school_class, batch)
            from app.core.encryption_service import encrypt_sensitive
            nid_enc = encrypt_sensitive(national_id, purpose="pii") if national_id else ""
            nid_masked = (f"**** **** {national_id[-4:]}" if len(national_id) >= 4 else "") if national_id else ""
            id_type_val = "aadhaar" if national_id else "none"
            now_str = now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")
            cur_stu = conn.execute(
                """
                INSERT INTO students (
                    username, password_hash, name, name_hi, father_name, father_name_hi, gender, phone, email, national_id, id_type, national_id_masked, school_class, batch,
                    academic_session, admission_number, roll_number, admission_date,
                    address_line, address_line_hi, post_office, police_station, city_block, subdivision, district, state, country, postal_code,
                    id_doc, status, registered_by_teacher, registered_by_teacher_id, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Active', ?, ?, ?, ?)
                """,
                (
                    username, hash_password(password), name, name_hi, father_name, father_name_hi, gender, phone,
                    (request.form.get("email") or "").strip().lower(), nid_enc, id_type_val, nid_masked, school_class, batch,
                    acad_sess, adm_no, roll_no, now_str[:10],
                    addr["address_line"], address_line_hi, addr["post_office"], addr["police_station"], addr["city_block"], addr["subdivision"],
                    addr["district"], addr["state"], addr["country"], addr["postal_code"],
                    doc_name, actor, tid, now_str, now_str,
                ),
            )
            finalize_reserved_admission_number(conn, adm_no, tenant_id=1, student_id=int(cur_stu.lastrowid))
            conn.execute(
                "INSERT INTO teacher_activity_log (teacher_id, action_type, detail, created_at) VALUES (?, 'ENROLL_STUDENT', ?, ?)",
                (tid, f"Enrolled student {name} (Adm #{adm_no})", now_str),
            )
            conn.execute("DELETE FROM user_drafts WHERE role='teacher' AND user_id=? AND page_key='teacher_enroll_student'", (tid,))
            conn.commit()
            invalidate_search_cache()
            if pw_generated:
                flash(f"Enrolled {name} (Adm #{adm_no}). Temporary password: {password}", "info")
            else:
                flash(f"Enrolled student {name} (Adm #{adm_no}).", "success")
            return redirect(url_for("teacher.teacher_dashboard"))
    finally:
        conn.close()
    return render_template("teacher/student_form.html", form_data={})


@teacher_bp.route("/students/<int:student_id>", methods=["GET", "POST"])
@teacher_required
def teacher_student_detail(student_id: int) -> Any:
    tid = int(session["teacher_id"])
    actor, _ = get_actor_label("teacher")
    conn = get_db_connection()
    try:
        perms = get_teacher_permissions(conn, tid)
        stu = conn.execute("SELECT * FROM students WHERE id=?", (student_id,)).fetchone()
        if not stu:
            flash("Student not found.", "warning")
            return redirect(url_for("teacher.teacher_dashboard"))
        if not (perms.get("can_edit_student") or perms.get("can_update_fees") or perms.get("can_approve_admissions")):
            from app.modules.upgrades.portal_upgrades_routes import _pair_allowed, _teacher_assigned_pairs
            allowed_pairs = _teacher_assigned_pairs(conn, tid)
            if not _pair_allowed(allowed_pairs, stu["school_class"], stu["batch"]):
                flash("You can only view students in your assigned classes/batches.", "danger")
                return redirect(url_for("teacher.teacher_dashboard"))

        if request.method == "POST":
            action = (request.form.get("action") or "").strip()
            if action == "update_roll":
                if not perms.get("can_edit_student"):
                    flash("You do not have permission to edit student roll numbers.", "danger")
                    return redirect(url_for("teacher.teacher_student_detail", student_id=student_id))
                new_roll = (request.form.get("roll_number") or "").strip()
                roll_ok, roll_msg = check_roll_number_available(
                    conn, stu["school_class"] or "", stu["batch"] or "", new_roll, exclude_student_id=student_id
                )
                if not roll_ok:
                    flash(roll_msg, "danger")
                else:
                    now_str = now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")
                    conn.execute("UPDATE students SET roll_number=?, updated_at=? WHERE id=?", (new_roll, now_str, student_id))
                    conn.execute(
                        "INSERT INTO teacher_activity_log (teacher_id, action_type, detail, created_at) VALUES (?, 'ROLL_UPDATE', ?, ?)",
                        (tid, f"Updated Roll No of {stu['name']} ({stu['school_class']}/{stu['batch']}) to {new_roll}", now_str),
                    )
                    conn.commit()
                    invalidate_search_cache()
                    flash(f"Updated Roll Number for {stu['name']} to {new_roll} (Admission # remains immutable).", "success")
                return redirect(url_for("teacher.teacher_student_detail", student_id=student_id))

        s = dict(stu)
        sc = safe_student_contact(s, allow_unmasked=False)
        s["phone_masked"] = sc["phone"]
        s["email_masked"] = sc["email"]
        s["national_id_masked"] = sc["national_id"]
    finally:
        conn.close()
    return render_template("teacher/student_detail.html", student=s, perms=perms)


# ------------------------------------------------------------------------------
# Fees: Cached 15/Page Picker, 12-Month Matrix & Batch Receipt PDF Printing
# ------------------------------------------------------------------------------
@teacher_bp.route("/fees/suggest")
@teacher_required
@require_module("module_fees")
def teacher_fees_suggest() -> Any:
    """Live 5-min cached typo-tolerant student autocomplete for faculty fee collection (female phone masked)."""
    tid = int(session["teacher_id"])
    q = (request.args.get("q") or "").strip()
    page = request.args.get("page", 1, type=int) or 1
    per_page = resolve_per_page(request.args)
    search_id = (request.args.get("search_id") or "").strip()
    conn = get_db_connection()
    try:
        denied = _deny_if_no_perm(conn, tid, "can_update_fees", "Collect Fees", as_json=True)
        if denied:
            return denied
        if not q and not search_id:
            return jsonify({
                "ok": True,
                "items": [],
                "suggestions": [],
                "page": 1,
                "per_page": per_page,
                "total": 0,
                "total_pages": 1,
                "has_prev": False,
                "has_next": False,
                "page_numbers": [],
                "start_index": 0,
                "end_index": 0,
                "search_id": "",
                "from_cache": False,
                "requires_query": True,
                "message": "Enter a student name, admission number, roll number, or mobile and click Search.",
            })
        pager = search_students_cached(
            conn,
            query=q,
            status="Active",
            page=page,
            per_page=per_page,
            search_id=search_id,
        )
    finally:
        conn.close()
    safe_items = []
    for r in pager["items"]:
        safe_items.append({
            "id": int(r["id"]),
            "name": r.get("name") or "",
            "username": r.get("username") or "",
            "father_name": r.get("father_name") or "",
            "school_class": r.get("school_class") or "",
            "batch": r.get("batch") or "",
            "roll_number": r.get("roll_number") or "",
            "admission_number": r.get("admission_number") or "",
            "phone": mask_phone_value(r.get("phone") or "", r.get("gender") or ""),
            "email": mask_email_value(r.get("email") or "", r.get("gender") or ""),
            "gender": r.get("gender") or "",
            "status": r.get("status") or "Active",
            "monthly_fee": float(r.get("monthly_fee") or 0.0),
            "bus_monthly_fee": float(r.get("bus_monthly_fee") or 0.0),
        })
    return jsonify({
        "ok": True,
        "items": safe_items,
        "suggestions": safe_items,
        "page": pager["page"],
        "per_page": pager["per_page"],
        "total": pager["total"],
        "total_pages": pager["total_pages"],
        "has_prev": pager["has_prev"],
        "has_next": pager["has_next"],
        "page_numbers": pager["page_numbers"],
        "start_index": pager["start_index"],
        "end_index": pager["end_index"],
        "search_id": pager["search_id"],
        "from_cache": pager["from_cache"],
        "cache_ttl_sec": pager.get("cache_ttl_sec", 300),
    })


@teacher_bp.route("/fees/student-status/<int:student_id>")
@teacher_required
@require_module("module_fees")
def teacher_fee_student_status(student_id: int) -> Any:
    """Return existing paid/break fee months & exact paid amounts for a selected student (requires can_update_fees)."""
    from app.services.portal_helpers import get_student_fee_period_status

    tid = int(session["teacher_id"])
    conn = get_db_connection()
    try:
        denied = _deny_if_no_perm(conn, tid, "can_update_fees", "Collect Fees", as_json=True)
        if denied:
            return denied
        data = get_student_fee_period_status(conn, student_id)
    finally:
        conn.close()
    if not data:
        return jsonify({"ok": False, "error": "Student not found."}), 404
    return jsonify(data)


@teacher_bp.route("/fees", methods=["GET", "POST"])
@teacher_required
@require_module("module_fees")
def teacher_fees() -> Any:
    tid = int(session["teacher_id"])
    actor, _ = get_actor_label("teacher")
    now = now_in_timezone()
    conn = get_db_connection()
    try:
        denied = _deny_if_no_perm(conn, tid, "can_update_fees", "Collect Fees")
        if denied:
            return denied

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
                return redirect(url_for("teacher.teacher_fees"))

            if action_type in ("clear_unpaid", "mark_not_attending", "toggle_break"):
                ok, msg = toggle_fee_period_status(
                    conn,
                    student_id=sid,
                    month_years=periods,
                    action_type=action_type,
                    notes=(request.form.get("notes") or "").strip(),
                    actor_name=actor,
                    actor_role="Teacher",
                    teacher_id=tid,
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
                    notes=(request.form.get("notes") or "").strip(),
                    actor_name=actor,
                    actor_role="Teacher",
                    actor_id=tid,
                    base_url=request.host_url.rstrip("/"),
                    teacher_id=tid,
                )
                if ok and created_rows:
                    session["just_paid_fee_id"] = int(created_rows[0]["id"])
            flash(msg, "success" if ok else "danger")
            return redirect(url_for("teacher.teacher_fees"))

        just_paid_id = session.pop("just_paid_fee_id", None)
        just_paid_receipt = get_fee_row_with_student(conn, int(just_paid_id)) if just_paid_id else None
        if just_paid_receipt:
            just_paid_receipt["phone"] = safe_whatsapp_phone(just_paid_receipt.get("phone"), just_paid_receipt)

        q = (request.args.get("q") or "").strip()
        ledger_year = request.args.get("ledger_year", now.year, type=int) or now.year
        ledger_month = (request.args.get("ledger_month") or "Whole Year").strip()
        cls_filter = (request.args.get("school_class") or "").strip()
        batch_filter = (request.args.get("batch") or "").strip()
        gender_filter = (request.args.get("gender") or "Both").strip()
        status_filter = (request.args.get("status") or "All").strip()
        page = request.args.get("page", 1, type=int) or 1
        rec_page = request.args.get("rec_page", 1, type=int) or 1
        search_id = (request.args.get("search_id") or "").strip()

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
        session_options = [f"{y}-{str(y + 1)[-2:]}" for y in range(now.year - 2, now.year + 2)]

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
                f"teacher_fee_matrix:{ledger_year}:{ledger_month}:{cls_filter}:{batch_filter}",
                matrix["rows"],
                query=q,
                fields=("name", "username", "admission_number", "roll_number", "school_class", "batch"),
                page=page,
                per_page=resolve_per_page(request.args),
                search_id=search_id,
            )
            matrix_rows = matrix_pager["items"]
        else:
            matrix = {"year": ledger_year, "month_mode": ledger_month, "rows": [], "total_collected": 0.0, "paid_students": 0, "unpaid_students": 0}
            matrix_pager = paginate_items([], page=1, per_page=resolve_per_page(request.args))
            matrix_rows = []

        receipts_loaded = (request.args.get("show_receipts") == "1") or matrix_applied or ("rec_page" in request.args)
        total_receipts_count = int(conn.execute("SELECT COUNT(*) FROM fees").fetchone()[0])
        if receipts_loaded:
            raw_fees = [
                dict(r)
                for r in conn.execute(
                    "SELECT f.*, s.name, s.username, s.school_class, s.batch, s.admission_number, s.phone, s.gender FROM fees f JOIN students s ON s.id=f.student_id ORDER BY f.id DESC LIMIT 300"
                ).fetchall()
            ]
            all_fees = []
            seen_rcpts = set()
            for rr in raw_fees:
                rkey = (rr.get("receipt_no") or "").strip()
                if rkey and rr.get("status") == "Paid":
                    if rkey in seen_rcpts:
                        continue
                    seen_rcpts.add(rkey)
                    if rr.get("covered_months"):
                        rr["month_year"] = rr["covered_months"]
                    if float(rr.get("combined_total") or 0) > 0:
                        rr["amount"] = float(rr["combined_total"])
                all_fees.append(rr)
            fees_pager = search_rows_cached(
                "teacher_fee_receipts_v2",
                all_fees,
                query=q,
                fields=("name", "username", "receipt_no", "month_year", "admission_number", "roll_number", "school_class", "batch", "phone"),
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
    finally:
        conn.close()
    return render_template(
        "teacher/fees.html",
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
        cls_filter=cls_filter,
        batch_filter=batch_filter,
        gender_filter=gender_filter,
        status_filter=status_filter,
        just_paid_receipt=just_paid_receipt,
    )


@teacher_bp.route("/fees/receipt/<int:fee_id>")
@teacher_required
@require_module("module_fees")
def teacher_fee_receipt(fee_id: int) -> Any:
    tid = int(session["teacher_id"])
    copy_type = (request.args.get("copy") or "student").strip().lower()
    settings = get_all_settings()
    layout = (request.args.get("layout") or settings.get("receipt_layout", "2up")).strip().lower()
    conn = get_db_connection()
    try:
        denied = _deny_if_no_perm(conn, tid, "can_update_fees", "Collect Fees")
        if denied:
            return denied
        row = get_fee_row_with_student(conn, fee_id)
    finally:
        conn.close()
    if not row:
        flash("Receipt not found.", "warning")
        return redirect(url_for("teacher.teacher_fees"))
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


@teacher_bp.route("/fees/receipts/batch")
@teacher_required
@require_module("module_fees")
def teacher_fee_receipts_batch() -> Any:
    """Allow teachers to print multiple selected receipts (1-up, 2-up, or 3-up) onto A4 sheets."""
    tid = int(session["teacher_id"])
    settings = get_all_settings()
    layout = (request.args.get("layout") or settings.get("receipt_layout", "2up")).strip().lower()
    raw_ids = [x for x in (request.args.get("ids") or "").split(",") if x.strip().isdigit()]
    period = (request.args.get("period") or "").strip()

    conn = get_db_connection()
    try:
        denied = _deny_if_no_perm(conn, tid, "can_update_fees", "Collect Fees")
        if denied:
            return denied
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
        return redirect(url_for("teacher.teacher_fees"))

    base = request.host_url.rstrip("/")
    urls = [f"{base}/verify/receipt/{r.get('verify_token') or ''}" for r in fee_list]
    pdf = build_candidate_receipts_pdf(fee_list, urls, layout=layout)
    from werkzeug.utils import secure_filename as _sf
    safe_layout = _sf(layout) or "2up"
    return Response(pdf, mimetype="application/pdf", headers={"Content-Disposition": f'inline; filename="teacher_receipts_batch_{safe_layout}.pdf"'})


# ------------------------------------------------------------------------------
# Exams, Marks Entry, 3-Way Marks Change Requests & Seating Chart Print
# ------------------------------------------------------------------------------
@teacher_bp.route("/exams", methods=["GET", "POST"])
@teacher_required
@require_module("module_exams")
def teacher_exams() -> Any:
    tid = int(session["teacher_id"])
    actor, _ = get_actor_label("teacher")
    conn = get_db_connection()
    try:
        denied = _deny_if_no_perm(conn, tid, "can_manage_exams", "Manage Exam Marks")
        if denied:
            return denied

        if request.method == "POST":
            action = (request.form.get("action") or "save_marks").strip()
            if action == "review_change_request":
                req_id = request.form.get("request_id", type=int) or 0
                decision = (request.form.get("decision") or "recommend").strip().lower()
                note = (request.form.get("note") or "").strip()
                ok, msg = review_marks_change_request(
                    conn,
                    request_id=req_id,
                    actor_role="teacher",
                    actor_id=tid,
                    actor_name=actor,
                    decision=decision,
                    note=note,
                )
                flash(msg, "success" if ok else "danger")
                return redirect(url_for("teacher.teacher_exams", exam_id=request.form.get("exam_id", type=int) or 0))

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
                    "remarks": request.form.get(f"remarks_{sid}") or "",
                })
            ok, msg, _, _ = save_marks_entries(
                conn,
                exam_id=exam_id,
                subject_id=subject_id,
                entries=entries,
                actor_role="Teacher",
                actor_name=actor,
                teacher_id=tid,
            )
            flash(msg, "success" if ok else "danger")
            return redirect(url_for("teacher.teacher_exams", exam_id=exam_id, subject_id=subject_id))

        exams = [dict(r) for r in conn.execute("SELECT * FROM exams ORDER BY CASE WHEN status='Active' THEN 0 ELSE 1 END, id DESC").fetchall()]
        selected_exam_id = request.args.get("exam_id", type=int) or (exams[0]["id"] if exams else 0)
        selected_subject_id = request.args.get("subject_id", type=int)
        marks_sheet = build_marks_sheet(conn, selected_exam_id, subject_id=selected_subject_id, teacher_id=tid) if selected_exam_id else None
        change_requests = [
            dict(r)
            for r in conn.execute(
                """
                SELECT r.*, s.name AS student_name, s.school_class, s.batch, e.name AS exam_name, es.subject_name
                FROM marks_change_requests r
                JOIN students s ON s.id = r.student_id
                JOIN exams e ON e.id = r.exam_id
                JOIN exam_subjects es ON es.id = r.subject_id
                WHERE r.class_teacher_id = ? OR r.subject_teacher_id = ?
                ORDER BY CASE WHEN r.status='Pending' THEN 0 ELSE 1 END, r.id DESC
                LIMIT 40
                """,
                (tid, tid),
            ).fetchall()
        ]
        for cr in change_requests:
            is_ct = bool(cr.get("class_teacher_id") and int(cr["class_teacher_id"]) == tid)
            is_st = bool(cr.get("subject_teacher_id") and int(cr["subject_teacher_id"]) == tid)
            cr["my_role_badge"] = "Class & Subject Teacher" if (is_ct and is_st) else ("Class Teacher" if is_ct else "Subject Teacher")
    finally:
        conn.close()
    return render_template(
        "teacher/exams.html",
        exams=exams,
        selected_exam_id=selected_exam_id,
        marks_sheet=marks_sheet,
        change_requests=change_requests,
    )


@teacher_bp.route("/exams/<int:exam_id>/report-cards")
@teacher_required
@require_module("module_exams")
def teacher_exam_report_cards(exam_id: int) -> Any:
    student_id = request.args.get("student_id", type=int)
    school_class = (request.args.get("school_class") or "").strip()
    batch = (request.args.get("batch") or "").strip()
    per_page = request.args.get("per_page", 1, type=int) or 1
    if per_page not in (1, 2, 3):
        per_page = 1
    conn = get_db_connection()
    try:
        perms = get_teacher_permissions(conn, int(session["teacher_id"]))
        if not perms.get("can_manage_exams"):
            flash("You do not have permission to print exam report cards.", "danger")
            return redirect(url_for("teacher.teacher_dashboard"))
        ds = build_report_card_dataset(conn, exam_id, student_id=student_id, school_class=school_class, batch=batch)
    finally:
        conn.close()
    if not ds:
        flash("Exam not found.", "warning")
        return redirect(url_for("teacher.teacher_exams"))
    return render_template("print/report_cards_print.html", dataset=ds, per_page=per_page, cls_filter=school_class)


@teacher_bp.route("/exams/<int:exam_id>/seating-plan/print")
@teacher_required
@require_module("module_exams")
def teacher_seating_plan_print(exam_id: int) -> Any:
    conn = get_db_connection()
    try:
        if not get_teacher_permissions(conn, int(session["teacher_id"])).get("can_manage_exams"):
            flash("You do not have permission to print seating plans.", "danger")
            return redirect(url_for("teacher.teacher_dashboard"))
        plan = build_seating_plan_views(conn, exam_id)
    finally:
        conn.close()
    if not plan:
        flash("Exam not found.", "warning")
        return redirect(url_for("teacher.teacher_exams"))
    return render_template(
        "print/seating_plan_print.html",
        plan=plan,
        offline_roster_url=url_for("teacher.teacher_exam_offline_roster_print", exam_id=exam_id),
    )


@teacher_bp.route("/exams/<int:exam_id>/attendance-roster/print")
@teacher_required
@require_module("module_exams")
def teacher_exam_offline_roster_print(exam_id: int) -> Any:
    """Separate Printable Offline Candidate Attendance Sign-In Roster (1 Room per A4 page)."""
    room_filter = (request.args.get("room") or "").strip()
    conn = get_db_connection()
    try:
        if not get_teacher_permissions(conn, int(session["teacher_id"])).get("can_manage_exams"):
            flash("You do not have permission to print exam rosters.", "danger")
            return redirect(url_for("teacher.teacher_dashboard"))
        plan = build_seating_plan_views(conn, exam_id)
    finally:
        conn.close()
    if not plan:
        flash("Exam not found.", "warning")
        return redirect(url_for("teacher.teacher_exams"))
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


@teacher_bp.route("/admit-cards")
@teacher_required
@require_module("module_exams")
def teacher_admit_cards() -> Any:
    q = (request.args.get("q") or "").strip()
    show_all = request.args.get("show_all") == "1"
    page = request.args.get("page", 1, type=int) or 1
    search_id = (request.args.get("search_id") or "").strip()
    list_loaded = bool(q or show_all or ("page" in request.args) or search_id or request.args.get("load") == "1")
    conn = get_db_connection()
    try:
        if not get_teacher_permissions(conn, int(session["teacher_id"])).get("can_manage_exams"):
            flash("You do not have permission to manage admit cards.", "danger")
            return redirect(url_for("teacher.teacher_dashboard"))
        exams = [dict(r) for r in conn.execute("SELECT * FROM exams ORDER BY CASE WHEN status='Active' THEN 0 ELSE 1 END, id DESC").fetchall()]
        selected_exam_id = request.args.get("exam_id", type=int) or (exams[0]["id"] if exams else 0)
        total_candidates = int(
            conn.execute("SELECT COUNT(*) FROM students WHERE COALESCE(status,'Active')='Active'").fetchone()[0]
        )
        if list_loaded and selected_exam_id:
            all_rows = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT s.id AS student_id, s.name, s.school_class, s.batch, s.admission_number, s.gender,
                           ac.exam_roll_number, ac.seat_no, ac.room_no
                    FROM students s
                    LEFT JOIN exam_admit_cards ac ON ac.student_id=s.id AND ac.exam_id=?
                    WHERE COALESCE(s.status,'Active')='Active'
                    ORDER BY COALESCE(ac.room_no,'') ASC, COALESCE(ac.seat_index, 9999) ASC, s.school_class ASC, s.name ASC
                    """,
                    (selected_exam_id,),
                ).fetchall()
            ]
            pager = search_rows_cached(
                f"teacher_admit_{selected_exam_id}",
                all_rows,
                query=q,
                fields=("name", "school_class", "batch", "admission_number", "exam_roll_number", "room_no"),
                page=page,
                per_page=resolve_per_page(request.args),
                search_id=search_id,
                id_key="student_id",
            )
        else:
            pager = paginate_items([], page=1, per_page=resolve_per_page(request.args))
    finally:
        conn.close()
    return render_template(
        "teacher/admit_cards.html",
        exams=exams,
        selected_exam_id=selected_exam_id,
        admit_rows=pager["items"],
        pager=pager,
        list_loaded=list_loaded,
        total_candidates=total_candidates,
        search_q=q,
    )


@teacher_bp.route("/admit-cards/print")
@teacher_required
@require_module("module_exams")
def teacher_admit_cards_print() -> Any:
    exam_id = request.args.get("exam_id", type=int) or 0
    student_id = request.args.get("student_id", type=int)
    school_class = (request.args.get("school_class") or "").strip()
    room_filter = (request.args.get("room") or "").strip()
    per_page = request.args.get("per_page", 1, type=int) or 1
    if per_page not in (1, 2, 3):
        per_page = 1
    actor, _ = get_actor_label("teacher")
    conn = get_db_connection()
    try:
        if not get_teacher_permissions(conn, int(session["teacher_id"])).get("can_manage_exams"):
            flash("You do not have permission to print admit cards.", "danger")
            return redirect(url_for("teacher.teacher_dashboard"))
        exam = conn.execute("SELECT * FROM exams WHERE id=?", (exam_id,)).fetchone()
        if not exam:
            flash("Exam not found.", "warning")
            return redirect(url_for("teacher.teacher_admit_cards"))
        ensure_exam_subject_scoping_schema(conn)
        exam_d = dict(exam)
        subjects = [dict(r) for r in conn.execute("SELECT * FROM exam_subjects WHERE exam_id=? ORDER BY exam_date ASC, start_time ASC, id ASC", (exam_id,)).fetchall()]
        overrides_map = load_student_exam_subject_overrides(conn, exam_id)
        if student_id:
            students = [dict(r) for r in conn.execute("SELECT * FROM students WHERE id=?", (student_id,)).fetchall()]
        else:
            students = get_exam_eligible_students(conn, exam_d, school_class=school_class)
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


@teacher_bp.route("/notices", methods=["GET", "POST"])
@teacher_required
@require_module("module_announcements")
def teacher_notices() -> Any:
    tid = int(session["teacher_id"])
    actor, _ = get_actor_label("teacher")
    conn = get_db_connection()
    try:
        perms = get_teacher_permissions(conn, tid)

        if request.method == "POST":
            denied = _deny_if_no_perm(conn, tid, "can_post_notices", "Post Web Notices")
            if denied:
                return denied
            title = (request.form.get("title") or "").strip()
            message = (request.form.get("message") or "").strip()
            audience = (request.form.get("target_audience") or "student").strip().lower()
            publish_web = request.form.get("publish_web", "1") == "1"
            if title and message:
                now_str = now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")
                conn.execute(
                    """
                    INSERT INTO announcements (title, message, target_audience, publish_web, created_by_role, created_by_name, is_active, created_at)
                    VALUES (?, ?, ?, ?, 'teacher', ?, 1, ?)
                    """,
                    (title, message, audience, 1 if publish_web else 0, actor, now_str),
                )
                conn.commit()
                flash("Announcement published.", "success")
            return redirect(url_for("teacher.teacher_notices"))
        notices = [dict(r) for r in conn.execute("SELECT * FROM announcements WHERE is_active=1 ORDER BY id DESC LIMIT 40").fetchall()]
    finally:
        conn.close()
    return render_template(
        "teacher/notices.html",
        notices=notices,
        can_post_notices=perms.get("can_post_notices", True),
    )


@teacher_bp.route("/profile", methods=["GET", "POST"])
@teacher_required
def teacher_profile() -> Any:
    tid = int(session["teacher_id"])
    cfg = get_institute_config()
    conn = get_db_connection()
    try:
        trow = conn.execute("SELECT * FROM teachers WHERE id=?", (tid,)).fetchone()
        if not trow:
            return redirect(url_for("public.logout"))
        tchr = dict(trow)
        if request.method == "POST":
            action = (request.form.get("action") or "update_profile").strip()
            now_str = now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")

            if action == "upload_signature":
                sig_file = request.files.get("teacher_signature")
                if not sig_file or not sig_file.filename:
                    flash("Please choose a PNG, JPG, or WEBP signature image.", "warning")
                    return redirect(url_for("teacher.teacher_profile"))
                fname, ferr = save_validated_upload(
                    sig_file, f"teacher_sig_{tid}", ALLOWED_PHOTO_EXTS, MAX_PHOTO_BYTES, "Faculty Signature", PHOTOS_DIR
                )
                if ferr or not fname:
                    flash(ferr or "Could not save signature image.", "danger")
                else:
                    conn.execute("UPDATE teachers SET signature_path=?, updated_at=? WHERE id=?", (fname, now_str, tid))
                    conn.commit()
                    flash("Your Faculty Signature has been uploaded and will appear ONLY on Fee Receipts you collect.", "success")
                return redirect(url_for("teacher.teacher_profile"))

            if action == "remove_signature":
                old_sig = str(tchr.get("signature_path") or "")
                conn.execute("UPDATE teachers SET signature_path='', updated_at=? WHERE id=?", (now_str, tid))
                conn.commit()
                if old_sig:
                    import os as _os
                    from werkzeug.utils import secure_filename as _sf
                    old_fp = _os.path.join(PHOTOS_DIR, _sf(_os.path.basename(old_sig)))
                    if _os.path.isfile(old_fp):
                        try:
                            _os.remove(old_fp)
                        except OSError:
                            pass
                flash("Faculty Signature removed (receipts you collect will show a clean blank signature space).", "info")
                return redirect(url_for("teacher.teacher_profile"))

            if action == "request_core_edit":
                req_name = (request.form.get("full_name") or "").strip().upper()
                req_phone, p_err = validate_phone(request.form.get("phone"), required=False)
                req_email = (request.form.get("email") or "").strip().lower()
                req_subject = (request.form.get("subject") or "").strip()
                req_qual = (request.form.get("qualification") or "").strip()
                req_nid, nid_err = validate_aadhaar_12(request.form.get("national_id"), required=False)
                from app.core.encryption_service import encrypt_sensitive as _enc_pii
                req_nid_enc = _enc_pii(req_nid) if req_nid else ""
                photo_name, photo_err = save_validated_upload(
                    request.files.get("new_photo"), f"tchr_{tid}_req_photo", ALLOWED_PHOTO_EXTS, MAX_PHOTO_BYTES, "Profile Photo", PHOTOS_DIR
                )
                doc_name, doc_err = save_validated_upload(
                    request.files.get("new_id_doc"), f"tchr_{tid}_req_doc", ALLOWED_DOC_EXTS, MAX_DOC_BYTES, "Document / Certificate", PRIVATE_DOCS_DIR
                )
                proof_name, proof_err = save_validated_upload(
                    request.files.get("proof_doc"), f"tchr_{tid}_proof", ALLOWED_DOC_EXTS, MAX_DOC_BYTES, "Supporting Proof", PRIVATE_DOCS_DIR
                )
                if p_err or nid_err or photo_err or doc_err or proof_err:
                    flash(p_err or nid_err or photo_err or doc_err or proof_err, "danger")
                elif not any((req_name, req_phone, req_email, req_subject, req_qual, req_nid, photo_name, doc_name)):
                    flash("Enter at least one field or upload a new photo/document to request an update.", "warning")
                else:
                    conn.execute(
                        """
                        INSERT INTO teacher_edit_requests (
                            teacher_id, full_name, phone, email, national_id, subject, qualification,
                            photo, id_doc, proof_doc, status, requested_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Pending', ?)
                        """,
                        (tid, req_name, req_phone, req_email, req_nid_enc, req_subject, req_qual, photo_name or "", doc_name or "", proof_name or "", now_str),
                    )
                    conn.commit()
                    flash("Profile update request submitted for Admin approval.", "success")
                return redirect(url_for("teacher.teacher_profile"))

            addr = normalize_address(request.form, fallback=tchr, default_country=cfg.get("DEFAULT_COUNTRY", "India"))
            addr_err = validate_address_fields(
                addr,
                require_village=("address_line" in request.form and bool((request.form.get("address_line") or "").strip())),
                require_pin=("postal_code" in request.form and bool((request.form.get("postal_code") or "").strip())),
            )
            if addr_err:
                flash(addr_err, "danger")
                return redirect(url_for("teacher.teacher_profile"))
            new_pw = (request.form.get("new_password") or "").strip()
            cur_pw = (request.form.get("current_password") or "").strip()
            pw_hash = tchr["password_hash"]
            pw_changed = False
            if new_pw:
                if not cur_pw or not verify_password(tchr["password_hash"], cur_pw):
                    flash("Current password is required to change your password.", "danger")
                    return redirect(url_for("teacher.teacher_profile"))
                if len(new_pw) < 8:
                    flash("Password must be at least 8 characters.", "danger")
                    return redirect(url_for("teacher.teacher_profile"))
                pw_hash = hash_password(new_pw)
                pw_changed = True
                from app.core.sessions import create_server_session
                new_sid = create_server_session(
                    "teacher",
                    tid,
                    ip_addr=(request.remote_addr or ""),
                    user_agent=(request.headers.get("User-Agent") or ""),
                    revoke_others=True,
                    conn=conn,
                )
                if new_sid:
                    session["teacher_sid"] = new_sid

            conn.execute(
                """
                UPDATE teachers SET
                    password_hash=?, address_line=?, post_office=?, police_station=?, city_block=?, subdivision=?,
                    district=?, state=?, country=?, postal_code=?, profile_completed=1,
                    must_change_password=CASE WHEN ? THEN 0 ELSE COALESCE(must_change_password, 0) END,
                    updated_at=?
                WHERE id=?
                """,
                (
                    pw_hash, addr["address_line"], addr["post_office"], addr["police_station"], addr["city_block"], addr["subdivision"],
                    addr["district"], addr["state"], addr["country"], addr["postal_code"],
                    1 if pw_changed else 0, now_str, tid,
                ),
            )
            ch_name = (request.form.get("req_full_name") or "").strip().upper()
            ch_sub = (request.form.get("req_subject") or "").strip()
            if (ch_name and ch_name != (tchr.get("full_name") or "").upper()) or (ch_sub and ch_sub != (tchr.get("subject") or "")):
                conn.execute(
                    "INSERT INTO teacher_edit_requests (teacher_id, full_name, subject, status, requested_at) VALUES (?, ?, ?, 'Pending', ?)",
                    (tid, ch_name, ch_sub, now_str),
                )
            conn.commit()
            if pw_changed:
                from app.core.security import issue_web_session_token, rotate_csrf_token
                session["teacher_session_token"] = issue_web_session_token("teachers", tid)
                rotate_csrf_token()
            flash("Faculty profile updated.", "success")
            return redirect(url_for("teacher.teacher_profile"))

        logs = [dict(r) for r in conn.execute("SELECT * FROM teacher_activity_log WHERE teacher_id=? ORDER BY id DESC LIMIT 20", (tid,)).fetchall()]
        edit_requests = [dict(r) for r in conn.execute("SELECT * FROM teacher_edit_requests WHERE teacher_id=? ORDER BY id DESC LIMIT 10", (tid,)).fetchall()]
        class_assignments = get_teacher_class_assignments(conn, tid)
    finally:
        conn.close()
    return render_template("teacher/profile.html", teacher=tchr, logs=logs, edit_requests=edit_requests, class_assignments=class_assignments)


@teacher_bp.route("/documents")
@teacher_required
def teacher_documents() -> Any:
    """Class/Batch-scoped optional document viewer restricted to authorized Class Teachers or Admission Approvers."""
    tid = int(session["teacher_id"])
    cls_filter = (request.args.get("school_class") or "").strip()
    batch_filter = (request.args.get("batch") or "").strip()
    q = (request.args.get("q") or "").strip()
    show_all = request.args.get("show_all") == "1"
    page = request.args.get("page", 1, type=int) or 1
    pp = resolve_per_page(request.args)
    list_loaded = bool(cls_filter or batch_filter or q or show_all or ("page" in request.args))

    conn = get_db_connection()
    try:
        trow = conn.execute("SELECT status, can_approve_admissions FROM teachers WHERE id=?", (tid,)).fetchone()
        if not trow or str(trow["status"] or "") != "Active":
            return render_template(
                "admin/documents.html",
                portal_role="teacher",
                doc_action_url=url_for("teacher.teacher_documents"),
                docs=[],
                pending_docs=[],
                pager=paginate_items([], page=1, per_page=pp),
                list_loaded=False,
                class_options=[],
                batch_options=[],
                cls_filter="",
                batch_filter="",
                search_q="",
                can_view_pending=False,
                has_assigned_classes=False,
                access_denied_msg="Your faculty account is not active.",
            ), 403
        can_approve = int(trow["can_approve_admissions"] or 0) == 1
        allowed = _teacher_allowed_classes(conn, tid)
        if not allowed and not can_approve:
            return render_template(
                "admin/documents.html",
                portal_role="teacher",
                doc_action_url=url_for("teacher.teacher_documents"),
                docs=[],
                pending_docs=[],
                pager=paginate_items([], page=1, per_page=pp),
                list_loaded=False,
                class_options=[],
                batch_options=[],
                cls_filter="",
                batch_filter="",
                search_q="",
                can_view_pending=False,
                has_assigned_classes=False,
                access_denied_msg="Only assigned Class Teachers or faculty with admission-approval permission can view student documents.",
            ), 403

        if allowed:
            class_options = sorted({sc for sc, _ in allowed})
            batch_options = sorted({sb for sc, sb in allowed if sb and (not cls_filter or sc == cls_filter)})
        else:
            class_options = []
            batch_options = []

        rows: List[Dict[str, Any]] = []
        if list_loaded and allowed:
            all_cands = [
                dict(r)
                for r in conn.execute(
                    f"""
                    SELECT id, name, name_hi, admission_number, roll_number, school_class, batch, gender, photo, id_doc, status
                    FROM students
                    WHERE TRIM(COALESCE(photo,'')) != '' OR TRIM(COALESCE(id_doc,'')) != ''
                    ORDER BY {STUDENT_BATCH_ROLL_ORDER_SQL}
                    """  # nosec B608
                ).fetchall()
            ]
            scoped = []
            for r in all_cands:
                if not _student_in_allowed_classes(r, allowed):
                    continue
                if cls_filter and str(r.get("school_class") or "").strip().lower() != cls_filter.lower():
                    continue
                if batch_filter and str(r.get("batch") or "").strip().lower() != batch_filter.lower():
                    continue
                scoped.append(r)
            pager = search_rows_cached(
                f"tch_docs_{tid}_{cls_filter}_{batch_filter}",
                scoped,
                query=q,
                fields=("name", "name_hi", "admission_number", "roll_number", "school_class", "batch"),
                page=page,
                per_page=pp,
            )
            rows = pager["items"]
        else:
            pager = paginate_items([], page=1, per_page=pp)

        pending_docs: List[Dict[str, Any]] = []
        if can_approve:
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
        portal_role="teacher",
        doc_action_url=url_for("teacher.teacher_documents"),
        docs=rows,
        pending_docs=pending_docs,
        pager=pager,
        list_loaded=list_loaded,
        class_options=class_options,
        batch_options=batch_options,
        cls_filter=cls_filter,
        batch_filter=batch_filter,
        search_q=q,
        can_view_pending=can_approve,
        has_assigned_classes=bool(allowed),
    )
