"""
Coaching Management Portal — Student Portal Blueprint (`core/routes/student_portal.py`)
Key guarantees:
  - Student Dashboard NEVER exposes exam marks directly; displays clean KPIs & links.
  - Lazy Session-Wise Exam Results:
      * `/student/exams` returns ONLY available Academic Sessions (years) & published exam metadata
        (ZERO `student_marks` query on load).
      * `/student/exams/<exam_id>/marks` fetches marks on demand ONLY after the student picks an exam.
      * `/student/exams/<exam_id>/pdf` downloads the official Sky-Blue A4 Marksheet PDF.
      * `/student/exams/<exam_id>/request-change` routes a re-evaluation request simultaneously to
        Class Teacher, Subject Teacher, and Admin.
  - Strict 12-digit Aadhaar (`XXXX XXXX XXXX`) and 10-digit global mobile normalization.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from flask import Blueprint, Response, flash, jsonify, redirect, render_template, request, session, url_for

from app.config.settings import PHOTOS_DIR, PRIVATE_DOCS_DIR, get_institute_config, now_in_timezone
from app.database.schema import get_all_settings, get_db_connection
from app.core.india_geography_data import normalize_address, validate_address_fields
from app.services.pdf.pdf_receipt_and_marksheet_generator import (
    build_candidate_receipts_pdf,
    build_student_marksheet_pdf,
)
from app.services.qr_generator import generate_qr_svg
from app.core.security import (
    hash_password,
    is_api_request,
    pending_student_or_student_required,
    require_module,
    student_required,
    verify_password,
)
from app.services.portal_helpers import (
    ALLOWED_DOC_EXTS,
    ALLOWED_PHOTO_EXTS,
    MAX_DOC_BYTES,
    MAX_PHOTO_BYTES,
    build_report_card_dataset,
    create_marks_change_request,
    ensure_exam_subject_scoping_schema,
    ensure_student_admit_card,
    get_fee_row_with_student,
    get_marks_change_window_status,
    get_student_exam_subjects,
    invalidate_search_cache,
    parse_exam_target_classes,
    save_validated_upload,
    validate_aadhaar_12,
    validate_phone,
)

student_bp = Blueprint("student", __name__, url_prefix="/student")


def _load_current_student(conn: Any) -> tuple:
    if session.get("pending_reg_id") and not session.get("student_id"):
        row = conn.execute("SELECT * FROM pending_registrations WHERE id=?", (int(session["pending_reg_id"]),)).fetchone()
        return (dict(row) if row else None), True
    if session.get("student_id"):
        row = conn.execute("SELECT * FROM students WHERE id=?", (int(session["student_id"]),)).fetchone()
        return (dict(row) if row else None), False
    return None, False


def _compute_profile_completion(stu: Dict[str, Any]) -> int:
    fields = (
        "name",
        "father_name",
        "mother_name",
        "dob",
        "gender",
        "phone",
        "email",
        "address_line",
        "post_office",
        "district",
        "state",
        "postal_code",
        "photo",
        "id_doc",
    )
    filled = sum(1 for k in fields if str(stu.get(k) or "").strip() != "")
    return int(round((filled * 100.0) / len(fields)))


def _student_matches_exam(stu: Dict[str, Any], exam_row: Dict[str, Any]) -> bool:
    targets = parse_exam_target_classes(exam_row)
    if not targets:
        return True
    s_cls = (stu.get("school_class") or "").strip().lower()
    return s_cls in {t.lower() for t in targets}


@student_bp.route("/application-status")
@pending_student_or_student_required
def application_status() -> Any:
    """Dedicated 'Application Under Review' page for pending registrants (zero access to approved routes)."""
    if session.get("student_id"):
        return redirect(url_for("student.student_dashboard"))
    conn = get_db_connection()
    try:
        stu, is_pending = _load_current_student(conn)
        if not stu or not is_pending:
            return redirect(url_for("public.logout"))
    finally:
        conn.close()
    return render_template("student/pending_status.html", student=stu, is_pending=True)


@student_bp.route("/dashboard")
@student_required
def student_dashboard() -> Any:
    """Student Hub — NEVER queries or exposes exam marks directly."""
    conn = get_db_connection()
    try:
        stu, is_pending = _load_current_student(conn)
        if not stu:
            return redirect(url_for("public.logout"))
        sid = int(stu["id"])
        completion_pct = _compute_profile_completion(stu)
        bus_info: Optional[Dict[str, Any]] = None
        pending_edits_count = 0
        published_exams_count = 0
        available_sessions: List[str] = []
        fees_paid_count = 0
        fees_receipt_count = 0
        fees_months_covered = 0

        if is_pending:
            fees, att_summary, released_admits = [], {"present": 0, "absent": 0, "leave": 0, "total": 0, "pct": 0.0}, 0
        else:
            fees = [dict(r) for r in conn.execute("SELECT * FROM fees WHERE student_id=? ORDER BY id DESC LIMIT 10", (sid,)).fetchall()]
            paid_rows_dash = conn.execute("SELECT id, receipt_no, month_year, covered_months FROM fees WHERE student_id=? AND status='Paid'", (sid,)).fetchall()
            fees_paid_count = len(paid_rows_dash)
            seen_r: set = set()
            months_set: set = set()
            for pr in paid_rows_dash:
                rno = str(pr["receipt_no"] or "").strip() or f"__row_{pr['id']}"
                seen_r.add(rno)
                if pr["covered_months"]:
                    for tok in str(pr["covered_months"]).split(","):
                        t_clean = tok.strip()
                        if t_clean:
                            months_set.add(t_clean)
                elif pr["month_year"]:
                    months_set.add(str(pr["month_year"]).strip())
            fees_receipt_count = len(seen_r)
            fees_months_covered = max(len(months_set), fees_paid_count)
            att = conn.execute("SELECT status FROM attendance WHERE student_id=?", (sid,)).fetchall()
            p = sum(1 for r in att if r["status"] == "Present")
            a = sum(1 for r in att if r["status"] == "Absent")
            lv = sum(1 for r in att if r["status"] == "Leave")
            tot = len(att)
            att_summary = {"present": p, "absent": a, "leave": lv, "total": tot, "pct": round(p * 100.0 / tot, 1) if tot else 0.0}
            released_admits = int(conn.execute("SELECT COUNT(*) FROM exams WHERE admit_cards_released=1").fetchone()[0])
            pub_rows = conn.execute("SELECT id, academic_session, target_class, target_classes FROM exams WHERE results_published=1 ORDER BY academic_session DESC, id DESC").fetchall()
            matched_pub = [dict(r) for r in pub_rows if _student_matches_exam(stu, dict(r))]
            published_exams_count = len(matched_pub)
            available_sessions = list(dict.fromkeys(str(r.get("academic_session") or "") for r in matched_pub if r.get("academic_session")))
            pending_edits_count = int(conn.execute("SELECT COUNT(*) FROM profile_edit_requests WHERE student_id=? AND status='Pending'", (sid,)).fetchone()[0])
            if stu.get("bus_route_id"):
                br = conn.execute("SELECT * FROM bus_routes WHERE id=?", (int(stu["bus_route_id"]),)).fetchone()
                if br:
                    bus_info = dict(br)
    finally:
        conn.close()
    return render_template(
        "student/dashboard.html",
        student=stu,
        is_pending=is_pending,
        fees=fees,
        fees_paid_count=fees_paid_count,
        fees_receipt_count=fees_receipt_count,
        fees_months_covered=fees_months_covered,
        att_summary=att_summary,
        released_admits=released_admits,
        published_exams_count=published_exams_count,
        available_sessions=available_sessions,
        pending_edits_count=pending_edits_count,
        completion_pct=completion_pct,
        bus_info=bus_info,
    )


@student_bp.route("/id-card")
@student_required
def student_id_card() -> Any:
    if not session.get("student_id"):
        flash("Digital ID Card is available after admission approval.", "info")
        return redirect(url_for("student.student_dashboard"))
    sid = int(session["student_id"])
    conn = get_db_connection()
    try:
        row = conn.execute("SELECT * FROM students WHERE id=?", (sid,)).fetchone()
    finally:
        conn.close()
    if not row:
        return redirect(url_for("public.logout"))
    s = dict(row)
    qr_svg = generate_qr_svg(f"AS-ID:{s.get('admission_number') or s['id']}", size_px=92)
    return render_template("print/student_id_card_print.html", student=s, qr_svg=qr_svg, is_self=True)


@student_bp.route("/upload-docs", methods=["POST"])
@pending_student_or_student_required
def student_upload_docs() -> Any:
    conn = get_db_connection()
    is_pending = False
    try:
        stu, is_pending = _load_current_student(conn)
        if not stu:
            return redirect(url_for("public.logout"))
        sid = int(stu["id"])
        uname = stu["username"]
        photo_name, photo_err = save_validated_upload(
            request.files.get("photo"), uname, ALLOWED_PHOTO_EXTS, MAX_PHOTO_BYTES, "Passport Photo", PHOTOS_DIR
        )
        doc_name, doc_err = save_validated_upload(
            request.files.get("id_doc"), f"{uname}_id", ALLOWED_DOC_EXTS, MAX_DOC_BYTES, "ID Document", PRIVATE_DOCS_DIR
        )
        if photo_err or doc_err:
            flash(" ".join(e for e in (photo_err, doc_err) if e), "danger")
            return redirect(url_for("student.application_status" if is_pending else "student.student_profile"))
        if not photo_name and not doc_name:
            flash("Select a photo or ID document file to upload.", "warning")
            return redirect(url_for("student.application_status" if is_pending else "student.student_profile"))

        if is_pending:
            new_photo = photo_name or stu.get("photo") or ""
            new_doc = doc_name or stu.get("id_doc") or ""
            conn.execute("UPDATE pending_registrations SET photo=?, id_doc=? WHERE id=?", (new_photo, new_doc, sid))
            conn.commit()
            flash("Documents saved to your pending admission application.", "success")
        else:
            now_str = now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")
            conn.execute(
                """
                INSERT INTO profile_edit_requests (
                    student_id, photo, id_doc, status, requested_at
                ) VALUES (?, ?, ?, 'Pending', ?)
                """,
                (sid, photo_name or "", doc_name or "", now_str),
            )
            conn.commit()
            flash("Photo / ID document update request submitted for Admin/Faculty approval.", "success")
    finally:
        conn.close()
    return redirect(url_for("student.application_status" if is_pending else "student.student_profile"))


@student_bp.route("/request-edit", methods=["POST"])
@student_required
def student_request_edit() -> Any:
    if not session.get("student_id"):
        flash("Profile edit requests are available after admission approval.", "info")
        return redirect(url_for("student.student_profile"))
    sid = int(session["student_id"])
    conn = get_db_connection()
    try:
        stu = conn.execute("SELECT * FROM students WHERE id=?", (sid,)).fetchone()
        if not stu:
            return redirect(url_for("public.logout"))
        name = (request.form.get("name") or "").strip().upper()
        name_hi = (request.form.get("name_hi") or "").strip()[:120]
        father_name = (request.form.get("father_name") or "").strip().upper()
        mother_name = (request.form.get("mother_name") or "").strip().upper()
        dob = (request.form.get("dob") or "").strip()
        gender = (request.form.get("gender") or "").strip()
        school_class = (request.form.get("school_class") or "").strip()
        batch = (request.form.get("batch") or "").strip()
        stream = (request.form.get("stream") or "").strip()
        if school_class or batch:
            from app.config.settings import validate_configured_class_batch
            from app.database.schema import get_all_settings
            school_class, batch, cb_err = validate_configured_class_batch(
                school_class,
                batch,
                settings=get_all_settings(conn),
                require_class=False,
                require_batch=False,
                existing_class=str(stu["school_class"] or ""),
                existing_batch=str(stu["batch"] or ""),
            )
            if cb_err:
                flash(cb_err, "danger")
                return redirect(url_for("student.student_profile"))
        national_id, nid_err = validate_aadhaar_12(request.form.get("national_id"), required=False)
        if nid_err:
            flash(nid_err, "danger")
            return redirect(url_for("student.student_profile"))

        new_photo_name, photo_err = save_validated_upload(
            request.files.get("new_photo"), f"{stu['username']}_req", ALLOWED_PHOTO_EXTS, MAX_PHOTO_BYTES, "Passport Photo", PHOTOS_DIR
        )
        new_doc_name, doc_err = save_validated_upload(
            request.files.get("new_id_doc"), f"{stu['username']}_idreq", ALLOWED_DOC_EXTS, MAX_DOC_BYTES, "ID Document", PRIVATE_DOCS_DIR
        )
        proof_name, proof_err = save_validated_upload(
            request.files.get("proof_doc"), f"{stu['username']}_proof", ALLOWED_DOC_EXTS, MAX_DOC_BYTES, "Supporting Proof", PRIVATE_DOCS_DIR
        )
        if photo_err or doc_err or proof_err:
            flash(" ".join(e for e in (photo_err, doc_err, proof_err) if e), "danger")
            return redirect(url_for("student.student_profile"))
        if not any((name, name_hi, father_name, mother_name, dob, gender, school_class, batch, stream, national_id, new_photo_name, new_doc_name)):
            flash("Enter at least one field or upload a new photo/document you want updated.", "warning")
            return redirect(url_for("student.student_profile"))

        from app.core.encryption_service import encrypt_sensitive as _enc_pii
        national_id_enc = _enc_pii(national_id, purpose="pii") if national_id else ""
        now_str = now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")
        conn.execute(
            """
            INSERT INTO profile_edit_requests (
                student_id, name, name_hi, father_name, mother_name, dob, gender,
                school_class, batch, stream, national_id, photo, id_doc, proof_doc, status, requested_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Pending', ?)
            """,
            (
                sid, name, name_hi, father_name, mother_name, dob, gender,
                school_class, batch, stream, national_id_enc,
                new_photo_name or "", new_doc_name or "", proof_name or "", now_str,
            ),
        )
        conn.commit()
        flash("Core profile / photo / document update request submitted for Admin/Faculty approval.", "success")
    finally:
        conn.close()
    return redirect(url_for("student.student_profile"))


def _compact_period_label(raw_covered: str) -> str:
    """Compact long comma-separated month lists (4+ months) to 'Start – End (N Months)'."""
    parts = [p.strip() for p in str(raw_covered or "").split(",") if p.strip()]
    if len(parts) >= 4:
        return f"{parts[0]} – {parts[-1]} ({len(parts)} Months)"
    return ", ".join(parts)


@student_bp.route("/fees")
@student_required
@require_module("module_fees")
def student_fees() -> Any:
    if not session.get("student_id"):
        flash("Fee ledger is available after admission approval.", "info")
        return redirect(url_for("student.student_dashboard"))
    sid = int(session["student_id"])
    conn = get_db_connection()
    try:
        srow = conn.execute("SELECT * FROM students WHERE id=?", (sid,)).fetchone()
        if not srow:
            return redirect(url_for("public.logout"))
        stu = dict(srow)
        raw_fees = [dict(r) for r in conn.execute("SELECT * FROM fees WHERE student_id=? ORDER BY id DESC", (sid,)).fetchall()]
        seen_rcpt: set = set()
        fees: List[Dict[str, Any]] = []
        for f in raw_fees:
            rno = str(f.get("receipt_no") or "").strip()
            if rno and f.get("status") == "Paid":
                if rno in seen_rcpt:
                    continue
                seen_rcpt.add(rno)
                if f.get("covered_months"):
                    f["display_period"] = _compact_period_label(f["covered_months"])
                    f["full_period"] = f["covered_months"]
                else:
                    f["display_period"] = f.get("month_year") or ""
                    f["full_period"] = f["display_period"]
                ctot = float(f.get("combined_total") or 0)
                f["display_amount"] = ctot if ctot > 0 else float(f.get("amount") or 0)
            else:
                f["display_period"] = f.get("month_year") or ""
                f["display_amount"] = float(f.get("amount") or 0)
            fees.append(f)
        settings = get_all_settings(conn)
    finally:
        conn.close()
    return render_template("student/fees.html", student=stu, fees=fees, default_layout=settings.get("receipt_layout", "2up"))


@student_bp.route("/fees/receipt/<int:fee_id>")
@student_required
@require_module("module_fees")
def student_fee_receipt(fee_id: int) -> Any:
    sid = int(session.get("student_id") or 0)
    settings = get_all_settings()
    layout = (request.args.get("layout") or settings.get("receipt_layout", "2up")).strip().lower()
    conn = get_db_connection()
    try:
        row = get_fee_row_with_student(conn, fee_id)
    finally:
        conn.close()
    if not row or int(row["student_id"]) != sid:
        flash("Receipt not found.", "danger")
        return redirect(url_for("student.student_fees"))
    # Security: Students may ONLY download the Candidate/Student copy — never internal Office copies.
    v_url = f"{request.host_url.rstrip('/')}/verify/receipt/{row.get('verify_token') or ''}"
    pdf = build_candidate_receipts_pdf([row], [v_url], layout=layout)
    fname = f"{row['receipt_no'] or fee_id}_student_{layout}.pdf"
    from werkzeug.utils import secure_filename as _sf
    safe_fname = _sf(fname) or f"receipt_{fee_id}.pdf"
    return Response(pdf, mimetype="application/pdf", headers={"Content-Disposition": f'inline; filename="{safe_fname}"'})


# ------------------------------------------------------------------------------
# Lazy Session-Wise Exam Results, Marksheet PDF & 3-Way Marks Change Request
# ------------------------------------------------------------------------------
@student_bp.route("/exams")
@student_required
@require_module("module_exams")
def student_exams() -> Any:
    """
    Show ONLY available Academic Sessions (Years) and Published Exam Cards.
    SECURITY/UX GUARANTEE: Backend does NOT query or transmit `student_marks` until
    the student explicitly opens a specific exam (`/student/exams/<exam_id>/marks`).
    """
    sid = int(session.get("student_id") or 0)
    if not sid:
        return redirect(url_for("student.student_dashboard"))
    selected_session = (request.args.get("session") or "").strip()

    conn = get_db_connection()
    try:
        srow = conn.execute("SELECT * FROM students WHERE id=?", (sid,)).fetchone()
        if not srow:
            return redirect(url_for("public.logout"))
        stu = dict(srow)
        all_pub = [
            dict(r)
            for r in conn.execute(
                """
                SELECT id, name, exam_type, academic_session, exam_date, exam_end_date,
                       target_class, target_classes, pass_percentage, published_at
                FROM exams
                WHERE results_published = 1
                ORDER BY academic_session DESC, exam_date DESC, id DESC
                """
            ).fetchall()
        ]
        # Keep exams matching student's class OR where student has a recorded mark row (historical sessions)
        hist_exam_ids = {
            int(r["exam_id"])
            for r in conn.execute("SELECT DISTINCT exam_id FROM student_marks WHERE student_id = ?", (sid,)).fetchall()
        }
        eligible_exams = [
            ex for ex in all_pub
            if int(ex["id"]) in hist_exam_ids or _student_matches_exam(stu, ex)
        ]
        sessions_list = list(dict.fromkeys(str(ex.get("academic_session") or "Other") for ex in eligible_exams))
        if selected_session and selected_session not in sessions_list:
            selected_session = ""
        if not selected_session and sessions_list:
            selected_session = sessions_list[0]

        visible_exams = [
            ex for ex in eligible_exams
            if not selected_session or str(ex.get("academic_session") or "Other") == selected_session
        ]
        change_requests = [
            dict(r)
            for r in conn.execute(
                """
                SELECT r.*, e.name AS exam_name, es.subject_name,
                       ct.full_name AS class_teacher_name, st.full_name AS subject_teacher_name
                FROM marks_change_requests r
                JOIN exams e ON e.id = r.exam_id
                JOIN exam_subjects es ON es.id = r.subject_id
                LEFT JOIN teachers ct ON ct.id = r.class_teacher_id
                LEFT JOIN teachers st ON st.id = r.subject_teacher_id
                WHERE r.student_id = ?
                ORDER BY r.id DESC LIMIT 20
                """,
                (sid,),
            ).fetchall()
        ]
    finally:
        conn.close()

    return render_template(
        "student/exams.html",
        student=stu,
        sessions_list=sessions_list,
        selected_session=selected_session,
        available_exams=visible_exams,
        change_requests=change_requests,
    )


@student_bp.route("/exams/<int:exam_id>/marks")
@student_required
@require_module("module_exams")
def student_exam_marks_detail(exam_id: int) -> Any:
    """Lazy-load a student's marks ONLY after they explicitly pick this published exam."""
    sid = int(session.get("student_id") or 0)
    if not sid:
        return jsonify({"ok": False, "error": "Student login required."}), 401
    conn = get_db_connection()
    try:
        ex = conn.execute("SELECT * FROM exams WHERE id=? AND results_published=1", (exam_id,)).fetchone()
        if not ex:
            if is_api_request() or request.args.get("format") == "json":
                return jsonify({"ok": False, "error": "Published exam not found."}), 404
            flash("Published exam not found.", "warning")
            return redirect(url_for("student.student_exams"))

        ds = build_report_card_dataset(conn, exam_id, student_id=sid)
        if not ds or not ds["entries"]:
            if is_api_request() or request.args.get("format") == "json":
                return jsonify({"ok": False, "error": "Marks record not available."}), 404
            flash("Marks record not available.", "warning")
            return redirect(url_for("student.student_exams"))

        entry = ds["entries"][0]
        # Enrich breakdown with subject_id so student can submit Change Request per subject
        sub_id_by_name = {s["subject_name"]: int(s["id"]) for s in ds["subjects"]}
        for b in entry["subjects"]:
            b["subject_id"] = sub_id_by_name.get(b["subject_name"], 0)

        ac_row = conn.execute(
            "SELECT exam_roll_number, room_no, seat_no FROM exam_admit_cards WHERE exam_id=? AND student_id=?",
            (exam_id, sid),
        ).fetchone()
        reqs = [
            dict(r)
            for r in conn.execute(
                """
                SELECT r.*, es.subject_name, ct.full_name AS class_teacher_name, st.full_name AS subject_teacher_name
                FROM marks_change_requests r
                JOIN exam_subjects es ON es.id = r.subject_id
                LEFT JOIN teachers ct ON ct.id = r.class_teacher_id
                LEFT JOIN teachers st ON st.id = r.subject_teacher_id
                WHERE r.exam_id=? AND r.student_id=?
                ORDER BY r.id DESC
                """,
                (exam_id, sid),
            ).fetchall()
        ]
    finally:
        conn.close()

    payload = {
        "ok": True,
        "exam": dict(ex),
        "student": {
            "id": entry["student"]["id"],
            "name": entry["student"]["name"],
            "school_class": entry["student"].get("school_class") or "",
            "batch": entry["student"].get("batch") or "",
            "admission_number": entry["student"].get("admission_number") or "",
            "exam_roll_number": (ac_row["exam_roll_number"] if ac_row else entry["student"].get("roll_number")) or "",
        },
        "subjects": entry["subjects"],
        "summary": entry["summary"],
        "rank": entry["rank"],
        "pdf_url": url_for("student.student_exam_marksheet_pdf", exam_id=exam_id),
        "change_requests": reqs,
        "change_window": get_marks_change_window_status(dict(ex)),
    }
    if is_api_request() or request.args.get("format") == "json":
        return jsonify(payload)
    return redirect(url_for("student.student_exams", session=ex["academic_session"], open_exam=exam_id))


@student_bp.route("/exams/<int:exam_id>/pdf")
@student_required
@require_module("module_exams")
def student_exam_marksheet_pdf(exam_id: int) -> Any:
    """Download official Sky-Blue A4 Marksheet PDF for a published exam."""
    sid = int(session.get("student_id") or 0)
    if not sid:
        return redirect(url_for("student.student_dashboard"))
    conn = get_db_connection()
    try:
        ex = conn.execute("SELECT * FROM exams WHERE id=? AND results_published=1", (exam_id,)).fetchone()
        if not ex:
            flash("Published exam not found.", "warning")
            return redirect(url_for("student.student_exams"))
        ds = build_report_card_dataset(conn, exam_id, student_id=sid)
        ac = conn.execute("SELECT * FROM exam_admit_cards WHERE exam_id=? AND student_id=?", (exam_id, sid)).fetchone()
    finally:
        conn.close()
    if not ds or not ds["entries"]:
        flash("No marks available to generate PDF.", "warning")
        return redirect(url_for("student.student_exams"))
    verify_url = url_for("student.student_exam_marksheet_pdf", exam_id=exam_id, _external=True)
    pdf = build_student_marksheet_pdf(dict(ex), ds["entries"][0], admit_card=dict(ac) if ac else None, verify_url=verify_url)
    safe_name = f"marksheet_exam_{exam_id}_student_{sid}.pdf"
    return Response(pdf, mimetype="application/pdf", headers={"Content-Disposition": f'inline; filename="{safe_name}"'})


@student_bp.route("/exams/<int:exam_id>/request-change", methods=["POST"])
@student_required
@require_module("module_exams")
def student_request_marks_change(exam_id: int) -> Any:
    """Submit a marks change/re-evaluation request forwarded to Class Teacher, Subject Teacher, and Admin."""
    sid = int(session.get("student_id") or 0)
    if not sid:
        return jsonify({"ok": False, "error": "Student login required."}), 401
    body = request.get_json(silent=True) or request.form
    subject_id = int(body.get("subject_id") or 0)
    requested_marks = str(body.get("requested_marks") or "").strip()
    reason = str(body.get("reason") or "").strip()

    conn = get_db_connection()
    try:
        ok, msg, row = create_marks_change_request(
            conn,
            exam_id=exam_id,
            student_id=sid,
            subject_id=subject_id,
            requested_marks=requested_marks,
            reason=reason,
        )
    finally:
        conn.close()

    if is_api_request():
        return jsonify({"ok": ok, "message": msg, "request": row}), (201 if ok else 400)
    flash(msg, "success" if ok else "danger")
    return redirect(url_for("student.student_exams", open_exam=exam_id))


@student_bp.route("/admit-cards")
@student_required
@require_module("module_exams")
def student_admit_cards() -> Any:
    sid = int(session.get("student_id") or 0)
    if not sid:
        return redirect(url_for("student.student_dashboard"))
    conn = get_db_connection()
    try:
        ensure_exam_subject_scoping_schema(conn)
        stu = dict(conn.execute("SELECT * FROM students WHERE id=?", (sid,)).fetchone())
        released_exams = [dict(r) for r in conn.execute("SELECT * FROM exams WHERE admit_cards_released=1 ORDER BY id DESC").fetchall()]
        admit_list = []
        base = request.host_url.rstrip("/")
        for ex in released_exams:
            if not _student_matches_exam(stu, ex):
                continue
            ac = ensure_student_admit_card(conn, ex, stu, issued_by="Released")
            subs = get_student_exam_subjects(conn, int(ex["id"]), stu)
            v_url = f"{base}/verify/admit/{ac['verify_token']}"
            admit_list.append({"exam": ex, "admit": ac, "subjects": subs, "verify_url": v_url, "qr_svg": generate_qr_svg(v_url, size_px=96)})
        conn.commit()
    finally:
        conn.close()
    return render_template("student/admit_cards.html", student=stu, admit_list=admit_list)


@student_bp.route("/admit-cards/<int:exam_id>/print")
@student_required
@require_module("module_exams")
def student_admit_card_print(exam_id: int) -> Any:
    sid = int(session.get("student_id") or 0)
    conn = get_db_connection()
    try:
        ensure_exam_subject_scoping_schema(conn)
        ex = conn.execute("SELECT * FROM exams WHERE id=? AND admit_cards_released=1", (exam_id,)).fetchone()
        stu = conn.execute("SELECT * FROM students WHERE id=?", (sid,)).fetchone()
        if not ex or not stu:
            flash("Admit Card is not released yet.", "warning")
            return redirect(url_for("student.student_admit_cards"))
        ex_d, stu_d = dict(ex), dict(stu)
        if not _student_matches_exam(stu_d, ex_d):
            flash("You are not eligible for this examination's admit card.", "danger")
            return redirect(url_for("student.student_admit_cards"))
        ac = ensure_student_admit_card(conn, ex_d, stu_d, issued_by="Self-Download")
        subs = get_student_exam_subjects(conn, exam_id, stu_d)
        v_url = f"{request.host_url.rstrip('/')}/verify/admit/{ac['verify_token']}"
        conn.commit()
    finally:
        conn.close()
    return render_template("print/admit_card_print.html", exam=ex_d, cards=[{"student": stu_d, "admit": ac, "subjects": subs, "qr_svg": generate_qr_svg(v_url, size_px=96), "verify_url": v_url}], is_self=True, per_page=1)


@student_bp.route("/profile", methods=["GET", "POST"])
@student_required
def student_profile() -> Any:
    cfg = get_institute_config()
    conn = get_db_connection()
    try:
        stu, is_pending = _load_current_student(conn)
        if not stu:
            return redirect(url_for("public.logout"))
        sid = int(stu["id"])

        if request.method == "POST":
            action = (request.form.get("action") or "update_contact").strip()
            if action == "change_password":
                cur_pw = (request.form.get("current_password") or "").strip()
                new_pw = (request.form.get("new_password") or "").strip()
                if len(new_pw) < 8:
                    flash("New password must be at least 8 characters.", "danger")
                elif not verify_password(stu["password_hash"], cur_pw):
                    flash("Current password is incorrect.", "danger")
                else:
                    tbl = "pending_registrations" if is_pending else "students"
                    if is_pending:
                        conn.execute(f"UPDATE {tbl} SET password_hash=? WHERE id=?", (hash_password(new_pw), sid))  # nosec B608
                    else:
                        conn.execute("UPDATE students SET password_hash=?, must_change_password=0 WHERE id=?", (hash_password(new_pw), sid))
                    if not is_pending:
                        from app.core.sessions import create_server_session
                        new_sid = create_server_session(
                            "student",
                            sid,
                            ip_addr=(request.remote_addr or ""),
                            user_agent=(request.headers.get("User-Agent") or ""),
                            revoke_others=True,
                            conn=conn,
                        )
                        if new_sid:
                            session["student_sid"] = new_sid
                    conn.commit()
                    flash("Password updated successfully and all other sessions signed out.", "success")
                return redirect(url_for("student.student_profile"))

            phone, p_err = validate_phone(request.form.get("phone"), required=False)
            email = (request.form.get("email") or stu.get("email") or "").strip().lower()
            addr = normalize_address(request.form, fallback=stu, default_country=cfg.get("DEFAULT_COUNTRY", "India"))
            addr_err = validate_address_fields(
                addr,
                require_village=("address_line" in request.form and bool((request.form.get("address_line") or "").strip() or (stu.get("address_line") or "").strip())),
                require_pin=("postal_code" in request.form and bool((request.form.get("postal_code") or "").strip())),
            )
            if p_err or addr_err:
                flash(p_err or addr_err, "danger")
                return redirect(url_for("student.student_profile"))
            tbl = "pending_registrations" if is_pending else "students"
            address_line_hi = (request.form.get("address_line_hi") if "address_line_hi" in request.form else (stu.get("address_line_hi") or "")).strip()[:200]
            conn.execute(
                f"""
                UPDATE {tbl} SET
                    phone=?, email=?, address_line=?, address_line_hi=?, post_office=?, police_station=?,
                    city_block=?, subdivision=?, district=?, state=?, country=?, postal_code=?
                WHERE id=?
                """,
                (
                    phone or stu.get("phone", ""), email,
                    addr["address_line"], address_line_hi, addr["post_office"], addr["police_station"], addr["city_block"], addr["subdivision"],
                    addr["district"], addr["state"], addr["country"], addr["postal_code"], sid,
                ),
            )
            conn.commit()
            if not is_pending:
                invalidate_search_cache()
            flash("Contact and address details updated.", "success")
            return redirect(url_for("student.student_profile"))

        edit_requests = (
            []
            if is_pending
            else [
                dict(r)
                for r in conn.execute("SELECT * FROM profile_edit_requests WHERE student_id=? ORDER BY id DESC LIMIT 12", (sid,)).fetchall()
            ]
        )
    finally:
        conn.close()
    return render_template("student/profile.html", student=stu, is_pending=is_pending, edit_requests=edit_requests)
