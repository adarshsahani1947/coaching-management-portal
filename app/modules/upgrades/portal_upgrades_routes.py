"""
Phase 3 Role-Based Feature & UX Upgrades Blueprint
(`app/modules/upgrades/portal_upgrades_routes.py`)

Adds modular, RBAC-hardened routes for:
  - Admin: Immutable fee reversals, daily cash-register shift lock, idempotent
    HMAC-verified UPI payment webhooks, mandatory MFA compliance dashboard + alerts,
    granular sub-admin RBAC roles/centre scoping, substitute teachers, timetable.
  - Teacher: One-tap mobile batch attendance ("All Present, tap absentees"),
    structured homework/submissions workflow, moderated subject doubt queue,
    question-bank blueprint generator & duplicate detector, item-difficulty analysis,
    printable PTM Student Progress Summary sheet, student leave review.
  - Student: Homework view & PDF/image submission, moderated subject doubts,
    self-service leave applications, upcoming class timetable, anonymous peer
    percentile & pacing insights (strictly approved students only).
"""

from __future__ import annotations

from typing import Any, Dict

from flask import Blueprint, flash, jsonify, redirect, render_template, request, session, url_for

from app.config.settings import PRIVATE_DOCS_DIR, now_in_timezone
from app.core.policies import (
    ADMIN_ROLE_PRESETS,
    admin_has_permission,
    can_view_student_record,
)
from app.core.decorators import admin_permission_required
from app.core.security import (
    admin_required,
    get_active_web_session,
    require_module,
    student_required,
    teacher_required,
)
from app.database.schema import get_db_connection
from app.services.domains.attendance_service import mark_batch_all_present_except_absentees
from app.services.domains.exams_service import (
    analyze_test_items,
    compute_student_peer_percentile,
    find_duplicate_questions,
    generate_blueprint_questions,
)
from app.services.domains.fees_service import (
    lock_cash_register_shift,
    record_fee_reversal,
    verify_and_record_payment_webhook,
)
from app.services.portal_helpers import (
    ALLOWED_DOC_EXTS,
    MAX_DOC_BYTES,
    save_validated_upload,
)

upgrades_bp = Blueprint("upgrades", __name__)


def _load_admin_row(conn: Any, admin_id: int) -> Dict[str, Any]:
    row = conn.execute("SELECT * FROM admins WHERE id = ?", (int(admin_id),)).fetchone()
    return dict(row) if row else {}


def _teacher_assigned_pairs(conn: Any, teacher_id: int) -> set[tuple[str, str]]:
    rows = conn.execute(
        "SELECT school_class, batch FROM class_teacher_assignments WHERE teacher_id = ?",
        (int(teacher_id),),
    ).fetchall()
    return {(str(r["school_class"]), str(r["batch"] or "").strip().lower()) for r in rows}


def _pair_allowed(allowed_pairs: set[tuple[str, str]], school_class: Any, batch: Any) -> bool:
    if not allowed_pairs:
        return False
    norm = {(str(c or "").strip().lower(), str(b or "").strip().lower()) for c, b in allowed_pairs}
    sc = str(school_class or "").strip().lower()
    sb = str(batch or "").strip().lower()
    return (sc, "") in norm or (sc, sb) in norm


# ==============================================================================
# 1. ADMIN UPGRADES
# ==============================================================================
@upgrades_bp.route("/admin/fees/<int:fee_id>/reverse", methods=["POST"])
@admin_required
@admin_permission_required("reverse_fees")
@require_module("module_fees")
def admin_reverse_fee(fee_id: int) -> Any:
    aid = int(session["admin_id"])
    aname = str(session.get("admin_name") or session.get("admin_username") or "Admin")
    conn = get_db_connection()
    try:
        adm = _load_admin_row(conn, aid)
        if not admin_has_permission(adm, "reverse_fees"):
            return jsonify({"ok": False, "error": "Insufficient sub-admin permission (reverse_fees required)."}), 403
        reason = (request.form.get("reason") or (request.get_json(silent=True) or {}).get("reason") or "").strip()
        ok, msg, data = record_fee_reversal(fee_id, reason=reason, actor_name=aname, actor_id=aid, conn=conn)
        if ok:
            conn.commit()
        if request.is_json or request.path.startswith("/api/"):
            return jsonify({"ok": ok, "message": msg, "data": data}), (200 if ok else 400)
        flash(msg, "success" if ok else "danger")
        return redirect(url_for("admin.admin_fees"))
    finally:
        conn.close()


@upgrades_bp.route("/admin/finance/cash-register/lock", methods=["POST"])
@admin_required
@admin_permission_required("lock_cash_register")
@require_module("module_fees")
def admin_lock_cash_register() -> Any:
    aid = int(session["admin_id"])
    aname = str(session.get("admin_name") or session.get("admin_username") or "Admin")
    payload = request.get_json(silent=True) if request.is_json else request.form
    reg_date = str((payload or {}).get("register_date") or now_in_timezone().strftime("%Y-%m-%d")).strip()
    try:
        declared = float((payload or {}).get("declared_cash") or 0.0)
    except (TypeError, ValueError):
        declared = 0.0
    notes = str((payload or {}).get("notes") or "")

    conn = get_db_connection()
    try:
        adm = _load_admin_row(conn, aid)
        if not admin_has_permission(adm, "lock_cash_register"):
            return jsonify({"ok": False, "error": "Insufficient sub-admin permission."}), 403
        ok, msg, data = lock_cash_register_shift(
            reg_date, declared_cash=declared, notes=notes, actor_id=aid, actor_name=aname, conn=conn
        )
        if ok:
            conn.commit()
        if request.is_json:
            return jsonify({"ok": ok, "message": msg, "data": data}), (200 if ok else 400)
        flash(msg, "success" if ok else "danger")
        return redirect(url_for("productivity.cash_register"))
    finally:
        conn.close()


@upgrades_bp.route("/api/webhooks/payment", methods=["POST"])
def payment_gateway_webhook() -> Any:
    """Idempotent UPI/payment-gateway webhook authenticated via HMAC-SHA256 header `X-Webhook-Signature`."""
    raw_body = request.get_data() or b""
    sig = (request.headers.get("X-Webhook-Signature") or "").strip()
    payload = request.get_json(silent=True) or {}
    event_id = str(payload.get("event_id") or request.headers.get("X-Event-Id") or "").strip()
    ok, msg, code = verify_and_record_payment_webhook(raw_body, sig, event_id, payload)
    return jsonify({"ok": ok, "message": msg}), code


@upgrades_bp.route("/admin/security/mfa-compliance")
@admin_required
@admin_permission_required("manage_admins")
def admin_mfa_compliance() -> Any:
    """Mandatory MFA compliance dashboard + privileged Developer event alerts."""
    conn = get_db_connection()
    try:
        admins = [dict(r) for r in conn.execute("SELECT id, username, full_name, admin_role, centre_id, status FROM admins ORDER BY id ASC").fetchall()]
        devs = [dict(r) for r in conn.execute("SELECT id, username, full_name, status FROM developers ORDER BY id ASC").fetchall()]
        mfa_rows = conn.execute("SELECT user_role, user_id, enabled, enrolled_at_utc FROM user_mfa").fetchall()
        mfa_map = {(str(r["user_role"]), int(r["user_id"])): dict(r) for r in mfa_rows}
        for a in admins:
            m = mfa_map.get(("admin", int(a["id"])), {})
            a["mfa_enabled"] = bool(int(m.get("enabled") or 0) == 1)
            a["mfa_enrolled_at"] = str(m.get("enrolled_at_utc") or "")
        for d in devs:
            m = mfa_map.get(("developer", int(d["id"])), {})
            d["mfa_enabled"] = bool(int(m.get("enabled") or 0) == 1)
            d["mfa_enrolled_at"] = str(m.get("enrolled_at_utc") or "")
        alerts = [
            dict(r)
            for r in conn.execute(
                """
                SELECT event_type, actor_name, summary, created_at_utc
                FROM audit_events
                WHERE event_type IN ('developer_principal_bridge', 'developer_emergency_password_reset', 'developer_mfa_blocked_action', 'developer_log_rotated')
                ORDER BY id DESC LIMIT 25
                """
            ).fetchall()
        ]
    finally:
        conn.close()
    return render_template(
        "upgrades/mfa_compliance.html",
        admins=admins,
        devs=devs,
        alerts=alerts,
        role_presets=sorted(ADMIN_ROLE_PRESETS.keys()),
    )


@upgrades_bp.route("/admin/sub-admins/role", methods=["POST"])
@admin_required
@admin_permission_required("manage_admins")
def admin_update_sub_admin_role() -> Any:
    aid = int(session["admin_id"])
    conn = get_db_connection()
    try:
        actor = _load_admin_row(conn, aid)
        if not admin_has_permission(actor, "manage_admins"):
            return jsonify({"ok": False, "error": "Only Super Admin can modify sub-admin roles."}), 403
        target_id = request.form.get("target_admin_id", type=int) or 0
        role_key = (request.form.get("admin_role") or "super_admin").strip().lower()
        centre_id = request.form.get("centre_id", type=int) or 0
        if role_key not in ADMIN_ROLE_PRESETS:
            flash("Invalid sub-admin role preset.", "danger")
            return redirect(url_for("upgrades.admin_mfa_compliance"))
        conn.execute(
            "UPDATE admins SET admin_role = ?, centre_id = ?, updated_at = ? WHERE id = ?",
            (role_key, max(0, centre_id), now_in_timezone().strftime("%Y-%m-%d %H:%M:%S"), target_id),
        )
        conn.commit()
        flash(f"Updated sub-admin role to '{role_key}'.", "success")
        return redirect(url_for("upgrades.admin_mfa_compliance"))
    finally:
        conn.close()


@upgrades_bp.route("/admin/substitutes", methods=["POST"])
@admin_required
@admin_permission_required("manage_academics")
def admin_assign_substitute() -> Any:
    sc = (request.form.get("school_class") or "").strip()
    sb = (request.form.get("batch") or "").strip()
    sub_tid = request.form.get("substitute_teacher_id", type=int) or 0
    orig_tid = request.form.get("original_teacher_id", type=int) or 0
    sub_date = (request.form.get("sub_date") or now_in_timezone().strftime("%Y-%m-%d")).strip()[:10]
    reason = (request.form.get("reason") or "").strip()[:200]
    if not sc or not sub_tid:
        return jsonify({"ok": False, "error": "Class and substitute teacher are required."}), 400
    conn = get_db_connection()
    try:
        conn.execute(
            """
            INSERT INTO substitute_teacher_assignments
                (school_class, batch, original_teacher_id, substitute_teacher_id, sub_date, reason, created_by, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (sc, sb, orig_tid, sub_tid, sub_date, reason, str(session.get("admin_username") or "admin"), now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")),
        )
        conn.commit()
    finally:
        conn.close()
    if request.is_json:
        return jsonify({"ok": True, "message": "Substitute teacher assigned."}), 200
    flash("Temporary substitute teacher assigned.", "success")
    return redirect(url_for("admin.admin_faculty"))


@upgrades_bp.route("/admin/timetable", methods=["POST"])
@admin_required
@admin_permission_required("manage_academics")
def admin_add_timetable_slot() -> Any:
    sc = (request.form.get("school_class") or "").strip()
    sb = (request.form.get("batch") or "").strip()
    day = (request.form.get("day_of_week") or "").strip()
    start_t = (request.form.get("start_time") or "").strip()
    end_t = (request.form.get("end_time") or "").strip()
    subject = (request.form.get("subject") or "").strip()
    tname = (request.form.get("teacher_name") or "").strip()
    room = (request.form.get("room_name") or "").strip()
    if not all((sc, day, start_t, end_t, subject)):
        return jsonify({"ok": False, "error": "Class, day, start_time, end_time, and subject are required."}), 400
    conn = get_db_connection()
    try:
        conn.execute(
            """
            INSERT INTO class_timetable (school_class, batch, day_of_week, start_time, end_time, subject, teacher_name, room_name, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (sc, sb, day, start_t, end_t, subject, tname, room, now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")),
        )
        conn.commit()
    finally:
        conn.close()
    if request.is_json:
        return jsonify({"ok": True}), 201
    flash("Timetable slot saved.", "success")
    return redirect(url_for("admin.admin_dashboard"))


# ==============================================================================
# 2. TEACHER UPGRADES
# ==============================================================================
@upgrades_bp.route("/teacher/attendance/one-tap", methods=["POST"])
@teacher_required
@require_module("module_attendance")
def teacher_one_tap_attendance() -> Any:
    """One-tap mobile batch attendance: marks everyone Present except tapped Absent/Leave IDs."""
    tid = int(session["teacher_id"])
    tname = str(session.get("teacher_name") or session.get("teacher_username") or "Teacher")
    data = request.get_json(silent=True) if request.is_json else request.form
    att_date = str((data or {}).get("att_date") or now_in_timezone().strftime("%Y-%m-%d")).strip()[:10]
    sc = str((data or {}).get("school_class") or "").strip()
    sb = str((data or {}).get("batch") or "").strip()

    if request.is_json:
        abs_raw = (data or {}).get("absent_ids") or []
        lv_raw = (data or {}).get("leave_ids") or []
    else:
        abs_raw = request.form.getlist("absent_ids")
        lv_raw = request.form.getlist("leave_ids")
    absent_ids = {int(x) for x in abs_raw if str(x).isdigit()}
    leave_ids = {int(x) for x in lv_raw if str(x).isdigit()}

    conn = get_db_connection()
    try:
        allowed = _teacher_assigned_pairs(conn, tid)
        if not ((sc, "") in allowed or (sc, sb.lower()) in allowed):
            return jsonify({"ok": False, "error": "You are not assigned as Class Teacher for this class/batch."}), 403
        summary = mark_batch_all_present_except_absentees(
            att_date=att_date,
            school_class=sc,
            batch=sb,
            absent_student_ids=absent_ids,
            leave_student_ids=leave_ids,
            marked_by_name=tname,
            marked_by_teacher_id=tid,
            conn=conn,
        )
        conn.commit()
    finally:
        conn.close()
    if request.is_json:
        return jsonify({"ok": True, "summary": summary}), 200
    flash(f"One-tap attendance saved: {summary['present']} Present, {summary['absent']} Absent, {summary['leave']} Leave.", "success")
    return redirect(url_for("teacher.teacher_attendance"))


@upgrades_bp.route("/teacher/homework", methods=["GET", "POST"])
@teacher_required
def teacher_homework() -> Any:
    tid = int(session["teacher_id"])
    tname = str(session.get("teacher_name") or session.get("teacher_username") or "Teacher")
    conn = get_db_connection()
    try:
        if request.method == "POST":
            action = (request.form.get("action") or "create").strip()
            if action == "grade":
                sub_id = request.form.get("submission_id", type=int) or 0
                grade_note = (request.form.get("grade_note") or "").strip()[:200]
                status = (request.form.get("status") or "Checked").strip()[:32]
                cur_g = conn.execute(
                    """
                    UPDATE homework_submissions
                    SET status = ?, grade_note = ?, reviewed_at = ?
                    WHERE id = ?
                      AND assignment_id IN (SELECT id FROM homework_assignments WHERE teacher_id = ?)
                    """,
                    (status, grade_note, now_in_timezone().strftime("%Y-%m-%d %H:%M:%S"), sub_id, tid),
                )
                conn.commit()
                if cur_g.rowcount == 0:
                    flash("Submission not found or not owned by you.", "danger")
                else:
                    flash("Homework submission reviewed.", "success")
                return redirect(url_for("upgrades.teacher_homework"))

            title = (request.form.get("title") or "").strip()[:160]
            desc = (request.form.get("description") or "").strip()[:1000]
            subject = (request.form.get("subject") or "General").strip()[:80]
            sc = (request.form.get("school_class") or "").strip()
            sb = (request.form.get("batch") or "").strip()
            due_date = (request.form.get("due_date") or "").strip()[:10]
            allowed_pairs = _teacher_assigned_pairs(conn, tid)
            if not _pair_allowed(allowed_pairs, sc, sb):
                flash("You can only publish homework for your assigned classes/batches.", "danger")
                return redirect(url_for("upgrades.teacher_homework"))
            att_file, att_err = save_validated_upload(
                request.files.get("attachment"), f"hw_{tid}", ALLOWED_DOC_EXTS, MAX_DOC_BYTES, "Homework Attachment", PRIVATE_DOCS_DIR
            )
            if att_err:
                flash(att_err, "danger")
                return redirect(url_for("upgrades.teacher_homework"))
            if not title or not sc:
                flash("Title and Class are required.", "danger")
                return redirect(url_for("upgrades.teacher_homework"))
            conn.execute(
                """
                INSERT INTO homework_assignments
                    (title, description, subject, school_class, batch, due_date, attachment_file, teacher_id, teacher_name, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (title, desc, subject, sc, sb, due_date, att_file or "", tid, tname, now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")),
            )
            conn.commit()
            flash("Homework assignment published.", "success")
            return redirect(url_for("upgrades.teacher_homework"))

        assignments = [
            dict(r)
            for r in conn.execute("SELECT * FROM homework_assignments WHERE teacher_id = ? ORDER BY id DESC LIMIT 30", (tid,)).fetchall()
        ]
        submissions = [
            dict(r)
            for r in conn.execute(
                """
                SELECT hs.*, s.name AS student_name, s.admission_number, ha.title AS hw_title
                FROM homework_submissions hs
                JOIN homework_assignments ha ON ha.id = hs.assignment_id
                JOIN students s ON s.id = hs.student_id
                WHERE ha.teacher_id = ?
                ORDER BY hs.id DESC LIMIT 50
                """,
                (tid,),
            ).fetchall()
        ]
    finally:
        conn.close()
    return render_template("upgrades/homework.html", portal_role="teacher", assignments=assignments, submissions=submissions)


@upgrades_bp.route("/teacher/doubts", methods=["GET", "POST"])
@teacher_required
def teacher_doubts() -> Any:
    tid = int(session["teacher_id"])
    tname = str(session.get("teacher_name") or session.get("teacher_username") or "Teacher")
    conn = get_db_connection()
    try:
        allowed_pairs = _teacher_assigned_pairs(conn, tid)
        if request.method == "POST":
            did = request.form.get("doubt_id", type=int) or 0
            reply = (request.form.get("reply_text") or "").strip()[:1000]
            if did and reply:
                d_row = conn.execute(
                    "SELECT s.school_class, s.batch FROM student_doubts d JOIN students s ON s.id = d.student_id WHERE d.id = ?",
                    (did,),
                ).fetchone()
                if not d_row or not _pair_allowed(allowed_pairs, d_row["school_class"], d_row["batch"]):
                    flash("You can only answer doubts from your assigned classes/batches.", "danger")
                    return redirect(url_for("upgrades.teacher_doubts"))
                conn.execute(
                    """
                    UPDATE student_doubts
                    SET reply_text = ?, replied_by_role = 'Teacher', replied_by_name = ?, status = 'Resolved', replied_at = ?
                    WHERE id = ?
                    """,
                    (reply, tname, now_in_timezone().strftime("%Y-%m-%d %H:%M:%S"), did),
                )
                conn.commit()
                flash("Doubt reply posted.", "success")
            return redirect(url_for("upgrades.teacher_doubts"))

        all_doubts = [
            dict(r)
            for r in conn.execute(
                """
                SELECT d.*, s.name AS student_name, s.admission_number, s.school_class, s.batch
                FROM student_doubts d
                JOIN students s ON s.id = d.student_id
                ORDER BY CASE WHEN d.status = 'Open' THEN 0 ELSE 1 END, d.id DESC
                LIMIT 100
                """
            ).fetchall()
        ]
        doubts = [
            d for d in all_doubts
            if _pair_allowed(allowed_pairs, d.get("school_class"), d.get("batch"))
        ][:60]
    finally:
        conn.close()
    return render_template("upgrades/doubts.html", portal_role="teacher", doubts=doubts)


@upgrades_bp.route("/teacher/student/<int:student_id>/ptm-summary")
def ptm_student_summary(student_id: int) -> Any:
    """One-click printable/shareable A4 PTM Student Progress Summary sheet (Admin or assigned Class Teacher)."""
    role, uid, _, _, _ = get_active_web_session()
    if role not in ("admin", "teacher"):
        return "Forbidden", 403
    conn = get_db_connection()
    try:
        stu = conn.execute("SELECT * FROM students WHERE id = ?", (int(student_id),)).fetchone()
        if not stu:
            return "Student not found", 404
        stu_d = dict(stu)
        if role == "teacher":
            allowed = _teacher_assigned_pairs(conn, int(uid or 0))
            if not can_view_student_record(actor_role="teacher", actor_id=int(uid or 0), student_row=stu_d, teacher_allowed_pairs=allowed):
                return "Forbidden", 403
        att_rows = conn.execute("SELECT status FROM attendance WHERE student_id = ?", (int(student_id),)).fetchall()
        p = sum(1 for r in att_rows if r["status"] == "Present")
        tot = len(att_rows)
        att_pct = round((p * 100.0) / tot, 1) if tot else 0.0
        paid_total = float(conn.execute("SELECT COALESCE(SUM(amount), 0) FROM fees WHERE student_id = ? AND status = 'Paid'", (int(student_id),)).fetchone()[0])
        hw_done = int(conn.execute("SELECT COUNT(*) FROM homework_submissions WHERE student_id = ?", (int(student_id),)).fetchone()[0])
    finally:
        conn.close()
    return render_template(
        "upgrades/ptm_summary.html",
        student=stu_d,
        att_present=p,
        att_total=tot,
        att_pct=att_pct,
        paid_total=paid_total,
        hw_done=hw_done,
    )


@upgrades_bp.route("/teacher/exams/blueprint-preview", methods=["POST"])
@require_module("module_exams")
def exam_blueprint_preview() -> Any:
    role, uid, _, _, _ = get_active_web_session()
    if role not in ("admin", "teacher"):
        return jsonify({"ok": False, "error": "Forbidden"}), 403
    if role == "teacher":
        conn = get_db_connection()
        try:
            tr = conn.execute("SELECT COALESCE(can_manage_mock_tests, 0) AS cm FROM teachers WHERE id = ?", (int(uid or 0),)).fetchone()
        finally:
            conn.close()
        if not tr or int(tr["cm"] or 0) != 1:
            return jsonify({"ok": False, "error": "Forbidden"}), 403
    payload = request.get_json(silent=True) or {}
    blueprint = payload.get("blueprint") or []
    qids = generate_blueprint_questions(blueprint)
    candidates = [(str(c.get("en") or ""), str(c.get("hi") or "")) for c in (payload.get("check_duplicates") or [])]
    dups = find_duplicate_questions(candidates) if candidates else []
    return jsonify({"ok": True, "selected_question_ids": qids, "duplicates": dups}), 200


@upgrades_bp.route("/teacher/exams/<int:test_id>/item-analysis")
@require_module("module_exams")
def exam_item_analysis(test_id: int) -> Any:
    role, uid, _, _, _ = get_active_web_session()
    if role not in ("admin", "teacher"):
        return jsonify({"ok": False, "error": "Forbidden"}), 403
    if role == "teacher":
        conn = get_db_connection()
        try:
            tr = conn.execute("SELECT COALESCE(can_manage_mock_tests, 0) AS cm FROM teachers WHERE id = ?", (int(uid or 0),)).fetchone()
        finally:
            conn.close()
        if not tr or int(tr["cm"] or 0) != 1:
            return jsonify({"ok": False, "error": "Forbidden"}), 403
        from exam_system.database.connection import get_exam_db_connection
        from app.modules.examinations.engine import can_manage_resource
        ec = get_exam_db_connection()
        try:
            trow = ec.execute("SELECT created_by_role, created_by_id FROM mock_tests WHERE id = ?", (int(test_id),)).fetchone()
        finally:
            ec.close()
        if not trow or not can_manage_resource("teacher", int(uid or 0), trow["created_by_role"], trow["created_by_id"]):
            return jsonify({"ok": False, "error": "Forbidden"}), 403
    items = analyze_test_items(test_id)
    return jsonify({"ok": True, "test_id": test_id, "items": items}), 200


@upgrades_bp.route("/teacher/leave-requests/<int:req_id>/review", methods=["POST"])
def review_student_leave(req_id: int) -> Any:
    role, uid, _, _, _ = get_active_web_session()
    if role not in ("admin", "teacher"):
        return jsonify({"ok": False, "error": "Forbidden"}), 403
    decision = (request.form.get("decision") or "Approved").strip()
    if decision not in ("Approved", "Rejected"):
        decision = "Approved"
    actor = str(session.get(f"{role}_name") or session.get(f"{role}_username") or role)
    conn = get_db_connection()
    try:
        if role == "teacher":
            lr = conn.execute(
                "SELECT s.school_class, s.batch FROM student_leave_requests l JOIN students s ON s.id = l.student_id WHERE l.id = ?",
                (int(req_id),),
            ).fetchone()
            allowed_pairs = _teacher_assigned_pairs(conn, int(uid or 0))
            if not lr or not _pair_allowed(allowed_pairs, lr["school_class"], lr["batch"]):
                return jsonify({"ok": False, "error": "Forbidden: student is outside your assigned classes/batches."}), 403
        conn.execute(
            "UPDATE student_leave_requests SET status = ?, reviewed_by = ?, reviewed_at = ? WHERE id = ?",
            (decision, actor, now_in_timezone().strftime("%Y-%m-%d %H:%M:%S"), int(req_id)),
        )
        conn.commit()
    finally:
        conn.close()
    return jsonify({"ok": True, "status": decision}), 200


# ==============================================================================
# 3. STUDENT UPGRADES (Strictly approved students only!)
# ==============================================================================
@upgrades_bp.route("/student/homework", methods=["GET", "POST"])
@student_required
def student_homework() -> Any:
    sid = int(session["student_id"])
    conn = get_db_connection()
    try:
        srow = conn.execute("SELECT * FROM students WHERE id = ?", (sid,)).fetchone()
        if not srow:
            return redirect(url_for("public.logout"))
        stu = dict(srow)
        if request.method == "POST":
            aid = request.form.get("assignment_id", type=int) or 0
            remarks = (request.form.get("remarks") or "").strip()[:400]
            sc_chk = str(stu.get("school_class") or "")
            sb_chk = str(stu.get("batch") or "")
            if not aid or not conn.execute(
                "SELECT 1 FROM homework_assignments WHERE id = ? AND LOWER(school_class) = LOWER(?) AND (TRIM(COALESCE(batch,'')) = '' OR LOWER(batch) = LOWER(?))",
                (aid, sc_chk, sb_chk),
            ).fetchone():
                flash("Assignment not found for your class/batch.", "danger")
                return redirect(url_for("upgrades.student_homework"))
            sub_file, sub_err = save_validated_upload(
                request.files.get("submission_file"), f"hwsub_{sid}", ALLOWED_DOC_EXTS, MAX_DOC_BYTES, "Homework Submission", PRIVATE_DOCS_DIR
            )
            if sub_err:
                flash(sub_err, "danger")
                return redirect(url_for("upgrades.student_homework"))
            if aid:
                now_str = now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")
                conn.execute(
                    """
                    INSERT INTO homework_submissions (assignment_id, student_id, submission_file, remarks, status, submitted_at)
                    VALUES (?, ?, ?, ?, 'Submitted', ?)
                    ON CONFLICT(assignment_id, student_id) DO UPDATE SET
                        submission_file = CASE WHEN excluded.submission_file != '' THEN excluded.submission_file ELSE homework_submissions.submission_file END,
                        remarks = excluded.remarks,
                        status = 'Submitted',
                        submitted_at = excluded.submitted_at
                    """,
                    (aid, sid, sub_file or "", remarks, now_str),
                )
                conn.commit()
                flash("Homework submitted successfully!", "success")
            return redirect(url_for("upgrades.student_homework"))

        sc = str(stu.get("school_class") or "")
        sb = str(stu.get("batch") or "")
        assignments = [
            dict(r)
            for r in conn.execute(
                """
                SELECT ha.*, hs.status AS sub_status, hs.grade_note, hs.submitted_at
                FROM homework_assignments ha
                LEFT JOIN homework_submissions hs ON hs.assignment_id = ha.id AND hs.student_id = ?
                WHERE LOWER(ha.school_class) = LOWER(?) AND (TRIM(COALESCE(ha.batch,'')) = '' OR LOWER(ha.batch) = LOWER(?))
                ORDER BY ha.id DESC LIMIT 30
                """,
                (sid, sc, sb),
            ).fetchall()
        ]
    finally:
        conn.close()
    return render_template("upgrades/homework.html", portal_role="student", assignments=assignments, submissions=[])


@upgrades_bp.route("/student/doubts", methods=["GET", "POST"])
@student_required
def student_doubts() -> Any:
    sid = int(session["student_id"])
    conn = get_db_connection()
    try:
        stu = dict(conn.execute("SELECT * FROM students WHERE id = ?", (sid,)).fetchone())
        if request.method == "POST":
            subject = (request.form.get("subject") or "General").strip()[:80]
            qtext = (request.form.get("question_text") or "").strip()[:1000]
            if len(qtext) < 5:
                flash("Please enter your doubt clearly (min 5 characters).", "warning")
            else:
                conn.execute(
                    """
                    INSERT INTO student_doubts (student_id, school_class, batch, subject, question_text, status, created_at)
                    VALUES (?, ?, ?, ?, ?, 'Open', ?)
                    """,
                    (sid, stu.get("school_class") or "", stu.get("batch") or "", subject, qtext, now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")),
                )
                conn.commit()
                flash("Doubt submitted to faculty queue.", "success")
            return redirect(url_for("upgrades.student_doubts"))
        doubts = [
            dict(r)
            for r in conn.execute("SELECT * FROM student_doubts WHERE student_id = ? ORDER BY id DESC LIMIT 40", (sid,)).fetchall()
        ]
    finally:
        conn.close()
    return render_template("upgrades/doubts.html", portal_role="student", doubts=doubts)


@upgrades_bp.route("/student/leave-requests", methods=["GET", "POST"])
@student_required
def student_leave_requests() -> Any:
    sid = int(session["student_id"])
    conn = get_db_connection()
    try:
        if request.method == "POST":
            fdate = (request.form.get("from_date") or "").strip()[:10]
            tdate = (request.form.get("to_date") or fdate).strip()[:10]
            reason = (request.form.get("reason") or "").strip()[:400]
            if not fdate or len(reason) < 4:
                flash("Provide a valid date and reason for leave.", "danger")
            else:
                conn.execute(
                    """
                    INSERT INTO student_leave_requests (student_id, from_date, to_date, reason, status, created_at)
                    VALUES (?, ?, ?, ?, 'Pending', ?)
                    """,
                    (sid, fdate, tdate, reason, now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")),
                )
                conn.commit()
                flash("Leave application submitted.", "success")
            return redirect(url_for("upgrades.student_leave_requests"))
        leaves = [
            dict(r)
            for r in conn.execute("SELECT * FROM student_leave_requests WHERE student_id = ? ORDER BY id DESC LIMIT 20", (sid,)).fetchall()
        ]
    finally:
        conn.close()
    return render_template("upgrades/student_leaves.html", leaves=leaves)


@upgrades_bp.route("/student/timetable")
@student_required
def student_timetable() -> Any:
    sid = int(session["student_id"])
    conn = get_db_connection()
    try:
        stu = dict(conn.execute("SELECT school_class, batch FROM students WHERE id = ?", (sid,)).fetchone())
        slots = [
            dict(r)
            for r in conn.execute(
                """
                SELECT * FROM class_timetable
                WHERE LOWER(school_class) = LOWER(?) AND (TRIM(COALESCE(batch,'')) = '' OR LOWER(batch) = LOWER(?))
                ORDER BY day_of_week ASC, start_time ASC
                """,
                (stu.get("school_class") or "", stu.get("batch") or ""),
            ).fetchall()
        ]
    finally:
        conn.close()
    return render_template("upgrades/student_timetable.html", student=stu, slots=slots)


@upgrades_bp.route("/api/student/cbt-insights/<int:test_id>")
@student_required
@require_module("module_exams")
def student_cbt_peer_insights(test_id: int) -> Any:
    """Anonymous peer percentile & pacing insight for an approved student's latest attempt."""
    sid = int(session["student_id"])
    from exam_system.database.connection import get_exam_db_connection

    econn = get_exam_db_connection()
    try:
        trow = econn.execute(
            "SELECT result_visibility, ends_at_utc, results_released_at_utc FROM mock_tests WHERE id = ?",
            (int(test_id),),
        ).fetchone()
        if not trow:
            return jsonify({"ok": False, "error": "Test not found."}), 404
        from app.modules.examinations.engine.analytics import _visibility_allows
        if not _visibility_allows(
            str(trow["result_visibility"] or "immediate"),
            str(trow["ends_at_utc"] or ""),
            False,
            str(trow["results_released_at_utc"] or ""),
        ):
            return jsonify({"ok": False, "error": "Results for this test are not released yet."}), 403
        res = econn.execute(
            """
            SELECT total_score, max_marks, percentage, avg_time_per_question_sec
            FROM mock_test_results
            WHERE test_id = ? AND user_role = 'student' AND user_id = ?
            ORDER BY id DESC LIMIT 1
            """,
            (int(test_id), sid),
        ).fetchone()
        if not res:
            return jsonify({"ok": False, "error": "No submitted attempt found for this test."}), 404
        peer = compute_student_peer_percentile(test_id, float(res["total_score"] or 0.0), conn=econn)
        return jsonify({
            "ok": True,
            "data": {
                "score": float(res["total_score"] or 0.0),
                "max_marks": float(res["max_marks"] or 0.0),
                "percentage": float(res["percentage"] or 0.0),
                "avg_time_per_question_sec": float(res["avg_time_per_question_sec"] or 0.0),
                **peer,
            },
        }), 200
    finally:
        econn.close()
