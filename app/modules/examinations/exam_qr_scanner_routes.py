"""
Coaching Management Portal — Exam-Day Invigilator QR Attendance Scanner Routes (`core/routes/scanner_ops.py`)
Accessible to Administrators and Active Faculty when `module_qr_scan` & `module_exams` are enabled.
Supports:
  - Live Browser Camera QR scanning + USB/Manual Admit Roll check-in
  - Mixed-class room awareness (detects wrong room & resolves each student's class-specific subject)
  - TRUE OFFLINE MODE:
      * `GET /exam/scan/offline-pack` downloads the exam's shuffled admit card roster for offline storage
      * `POST /exam/scan/sync-batch` idempotently syncs queued offline scans when connectivity returns
"""

from __future__ import annotations

import re
import sqlite3
from typing import Any, Dict, List, Optional

from flask import Blueprint, flash, jsonify, redirect, render_template, request, session, url_for

from app.config.settings import now_in_timezone
from app.core.audit.service import record_audit_event
from app.database.schema import get_db_connection
from app.core.security import get_actor_label, require_module

scanner_bp = Blueprint("scanner", __name__)
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _check_scanner_auth(exam_id: Optional[int] = None) -> tuple[bool, bool, bool]:
    """Return (is_admin, is_authorized_teacher, ok). Teachers need `can_manage_exams` or assignment on the exam."""
    is_admin = bool(session.get("admin_logged_in") and session.get("admin_id"))
    if is_admin:
        return True, False, True
    tid = session.get("teacher_id")
    if not tid or session.get("teacher_pending"):
        return False, False, False
    conn = get_db_connection()
    try:
        tr = conn.execute(
            "SELECT status, COALESCE(can_manage_exams, 0) AS can_manage_exams FROM teachers WHERE id = ?",
            (int(tid),),
        ).fetchone()
        if not tr or str(tr["status"] or "") != "Active":
            return False, False, False
        if int(tr["can_manage_exams"] or 0) == 1:
            return False, True, True
        if exam_id:
            assigned = conn.execute(
                "SELECT 1 FROM exam_subjects WHERE exam_id = ? AND assigned_teacher_id = ? LIMIT 1",
                (int(exam_id), int(tid)),
            ).fetchone()
            if assigned:
                return False, True, True
            return False, False, False
        any_assigned = conn.execute(
            "SELECT 1 FROM exam_subjects WHERE assigned_teacher_id = ? LIMIT 1",
            (int(tid),),
        ).fetchone()
        return False, bool(any_assigned), bool(any_assigned)
    finally:
        conn.close()


def _resolve_student_subject_for_date(
    conn: Any,
    exam_id: int,
    student_row: Any,
    scan_date: str,
    fallback_name: str,
) -> str:
    """Resolve class/stream/elective-specific subject from `exam_timetable` or `exam_subjects`."""
    from app.services.portal_helpers import get_student_exam_subjects

    stu_d = dict(student_row) if student_row is not None else {}
    school_class = str(stu_d.get("school_class") or "").strip()
    if school_class:
        tt = conn.execute(
            """
            SELECT subject_name FROM exam_timetable
            WHERE exam_id = ? AND LOWER(TRIM(COALESCE(school_class,''))) = LOWER(?) AND exam_date = ?
            ORDER BY sort_order ASC, id ASC LIMIT 1
            """,
            (int(exam_id), school_class, scan_date),
        ).fetchone()
        if tt and tt["subject_name"]:
            return str(tt["subject_name"])
    if stu_d.get("id"):
        stu_subs = get_student_exam_subjects(conn, int(exam_id), stu_d)
        for s in stu_subs:
            if str(s.get("exam_date") or "").strip()[:10] == scan_date and s.get("subject_name"):
                return str(s["subject_name"])
    sub = conn.execute(
        "SELECT subject_name FROM exam_subjects WHERE exam_id = ? AND exam_date = ? ORDER BY sort_order ASC, id ASC LIMIT 1",
        (int(exam_id), scan_date),
    ).fetchone()
    if sub and sub["subject_name"]:
        return str(sub["subject_name"])
    return fallback_name


def _record_single_scan(
    conn: Any,
    *,
    raw_code: str,
    scan_date: str,
    actor_role: str,
    actor_name: str,
    teacher_id: Optional[int] = None,
    expected_room: str = "",
    expected_exam_id: Optional[int] = None,
    scanned_at_override: Optional[str] = None,
) -> Dict[str, Any]:
    code = (raw_code or "").strip()
    if "/verify/admit/" in code:
        code = code.rsplit("/verify/admit/", 1)[-1].strip()
    if not code:
        return {"ok": False, "status": 400, "error": "Scan a QR code or enter an Exam Roll Number."}
    if not _ISO_DATE_RE.match(scan_date or ""):
        return {"ok": False, "status": 400, "error": "Invalid exam date format (expected YYYY-MM-DD)."}

    if expected_exam_id:
        ac = conn.execute(
            "SELECT * FROM exam_admit_cards WHERE exam_id = ? AND (verify_token = ? OR exam_roll_number = ?)",
            (int(expected_exam_id), code, code),
        ).fetchone()
    else:
        ac = conn.execute(
            "SELECT * FROM exam_admit_cards WHERE verify_token = ? OR exam_roll_number = ?",
            (code, code),
        ).fetchone()
    if not ac:
        return {"ok": False, "status": 404, "error": f"Unknown Admit Card / Exam Roll Number: {code}"}

    stu = conn.execute("SELECT * FROM students WHERE id = ?", (ac["student_id"],)).fetchone()
    ex = conn.execute("SELECT * FROM exams WHERE id = ?", (ac["exam_id"],)).fetchone()
    if not stu or not ex:
        return {"ok": False, "status": 404, "error": "Student or exam not found."}
    if str(ex["status"] or "") != "Active":
        return {"ok": False, "status": 409, "error": f"Exam '{ex['name']}' is not Active."}
    if str(stu["status"] or "Active") != "Active":
        return {"ok": False, "status": 409, "error": "Student account is not Active."}

    subject_name = _resolve_student_subject_for_date(conn, int(ac["exam_id"]), stu, scan_date, str(ex["name"]))
    assigned_room = str(ac["room_no"] or "").strip()
    if not assigned_room:
        sub_rm = conn.execute(
            "SELECT room_no FROM exam_subjects WHERE exam_id = ? AND exam_date = ? AND TRIM(COALESCE(room_no,'')) != '' LIMIT 1",
            (ac["exam_id"], scan_date),
        ).fetchone()
        assigned_room = str(sub_rm["room_no"]) if sub_rm else ""

    exp_rm = (expected_room or "").strip()
    room_mismatch = bool(exp_rm and assigned_room and exp_rm.lower() != assigned_room.lower())
    eff_room = assigned_room or exp_rm

    now_str = (scanned_at_override or now_in_timezone().strftime("%Y-%m-%d %H:%M:%S"))[:19]
    already = False
    try:
        cur = conn.execute(
            """
            INSERT OR IGNORE INTO exam_attendance
                (exam_id, student_id, exam_date, subject_name, admit_code, status, room_no, scanned_by_role, scanned_by_name, scanned_by_teacher_id, scanned_at)
            VALUES (?, ?, ?, ?, ?, 'Present', ?, ?, ?, ?, ?)
            """,
            (ac["exam_id"], stu["id"], scan_date, subject_name, ac["exam_roll_number"], eff_room, actor_role, actor_name, teacher_id, now_str),
        )
        already = (cur.rowcount == 0)
    except sqlite3.IntegrityError:
        already = True

    msg = (
        f"Already checked in ({stu['name']} — Roll {ac['exam_roll_number']})."
        if already
        else f"Marked PRESENT: {stu['name']} (Exam Roll {ac['exam_roll_number']})"
    )
    if room_mismatch:
        msg += f" ⚠ Room mismatch: assigned to {assigned_room}, scanned in {exp_rm}."

    return {
        "ok": True,
        "status": 200,
        "already_marked": already,
        "room_mismatch": room_mismatch,
        "expected_room": exp_rm,
        "message": msg,
        "student": {
            "id": int(stu["id"]),
            "name": stu["name"],
            "school_class": stu["school_class"] or "",
            "batch": stu["batch"] or "",
            "gender": stu["gender"] or "",
            "exam_roll_number": ac["exam_roll_number"],
            "room_no": assigned_room,
            "seat_no": ac["seat_no"] or "",
            "subject": subject_name,
            "scanned_at": now_str,
        },
    }


@scanner_bp.route("/exam/scan")
@require_module("module_qr_scan")
@require_module("module_exams")
def exam_scanner() -> Any:
    is_admin, is_teacher, _auth_ok = _check_scanner_auth()
    if not _auth_ok:
        flash("Please sign in as Admin or Active Faculty to open the Exam QR Scanner.", "warning")
        return redirect(url_for("public.portal_home"))

    scan_date = (request.args.get("date") or now_in_timezone().strftime("%Y-%m-%d")).strip()[:10]
    selected_room = (request.args.get("room") or "").strip()
    conn = get_db_connection()
    try:
        exams = [dict(r) for r in conn.execute("SELECT * FROM exams ORDER BY CASE WHEN status='Active' THEN 0 ELSE 1 END, id DESC").fetchall()]
        selected_exam_id = request.args.get("exam_id", type=int) or (exams[0]["id"] if exams else 0)
        scanned: List[dict] = []
        unmarked: List[dict] = []
        rooms: List[dict] = []
        total_expected = 0
        teacher_tid = int(session["teacher_id"]) if (is_teacher and not is_admin) else None
        if selected_exam_id:
            rooms = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM exam_rooms WHERE exam_id = ? ORDER BY sort_order ASC, id ASC",
                    (selected_exam_id,),
                ).fetchall()
            ]
            if not rooms:
                distinct_rms = conn.execute(
                    "SELECT DISTINCT room_no FROM exam_admit_cards WHERE exam_id = ? AND TRIM(COALESCE(room_no,'')) != '' ORDER BY room_no ASC",
                    (selected_exam_id,),
                ).fetchall()
                rooms = [{"room_no": r["room_no"], "room_name": r["room_no"], "capacity": 0} for r in distinct_rms]

            if selected_room:
                total_expected = int(
                    conn.execute(
                        "SELECT COUNT(*) FROM exam_admit_cards WHERE exam_id = ? AND LOWER(TRIM(COALESCE(room_no,''))) = LOWER(?)",
                        (selected_exam_id, selected_room),
                    ).fetchone()[0]
                )
            else:
                total_expected = int(
                    conn.execute("SELECT COUNT(*) FROM exam_admit_cards WHERE exam_id = ?", (selected_exam_id,)).fetchone()[0]
                )

            sql = """
                SELECT ea.*, s.name AS student_name, s.school_class, s.batch, s.admission_number, ac.seat_no
                FROM exam_attendance ea
                JOIN students s ON s.id = ea.student_id
                LEFT JOIN exam_admit_cards ac ON ac.exam_id = ea.exam_id AND ac.student_id = ea.student_id
                WHERE ea.exam_id = ? AND ea.exam_date = ?
            """
            params: List[Any] = [selected_exam_id, scan_date]
            if selected_room:
                sql += " AND LOWER(TRIM(COALESCE(ea.room_no,''))) = LOWER(?)"
                params.append(selected_room)
            # Role Scoping: Teachers see ONLY their OWN scanned check-ins; Admin sees ALL Present + Not-Marked
            if teacher_tid is not None:
                sql += " AND ea.scanned_by_teacher_id = ?"
                params.append(teacher_tid)
            sql += " ORDER BY ea.scanned_at DESC"
            scanned = [dict(r) for r in conn.execute(sql, params).fetchall()]

            if is_admin:
                um_sql = """
                    SELECT ac.student_id, ac.exam_roll_number, ac.room_no, ac.seat_no,
                           s.name AS student_name, s.school_class, s.batch, s.admission_number
                    FROM exam_admit_cards ac
                    JOIN students s ON s.id = ac.student_id
                    LEFT JOIN exam_attendance ea
                           ON ea.exam_id = ac.exam_id AND ea.student_id = ac.student_id AND ea.exam_date = ?
                    WHERE ac.exam_id = ? AND ea.id IS NULL
                """
                um_params: List[Any] = [scan_date, selected_exam_id]
                if selected_room:
                    um_sql += " AND LOWER(TRIM(COALESCE(ac.room_no,''))) = LOWER(?)"
                    um_params.append(selected_room)
                um_sql += " ORDER BY COALESCE(ac.room_no,'') ASC, COALESCE(ac.seat_index, 9999) ASC, s.name ASC"
                unmarked = [dict(r) for r in conn.execute(um_sql, um_params).fetchall()]
    finally:
        conn.close()

    return render_template(
        "examinations/exam_qr_scanner.html",
        exams=exams,
        selected_exam_id=selected_exam_id,
        selected_room=selected_room,
        rooms=rooms,
        total_expected=total_expected,
        scan_date=scan_date,
        scanned_rows=scanned,
        unmarked_rows=unmarked,
        is_admin=is_admin,
    )


@scanner_bp.route("/exam/scan/admin-mark", methods=["POST"])
@require_module("module_qr_scan")
@require_module("module_exams")
def exam_scan_admin_mark() -> Any:
    """Admin/Principal direct Present / Undo-Unmark action from the Exam-Day Scanner dashboard."""
    if not (session.get("admin_logged_in") and session.get("admin_id")):
        return jsonify({"ok": False, "error": "Administrator login required."}), 403
    body = request.get_json(silent=True) or request.form
    try:
        exam_id = int(body.get("exam_id") or 0)
        student_id = int(body.get("student_id") or 0)
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "Invalid exam_id or student_id."}), 400
    scan_date = str(body.get("date") or body.get("exam_date") or now_in_timezone().strftime("%Y-%m-%d")).strip()[:10]
    mode = str(body.get("mode") or "present").strip().lower()
    actor_name, actor_role = get_actor_label("admin")
    if not exam_id or not student_id:
        return jsonify({"ok": False, "error": "Missing exam_id or student_id."}), 400
    if not _ISO_DATE_RE.match(scan_date):
        return jsonify({"ok": False, "error": "Invalid exam date format."}), 400

    conn = get_db_connection()
    try:
        if mode == "unmark":
            conn.execute(
                "DELETE FROM exam_attendance WHERE exam_id=? AND student_id=? AND exam_date=?",
                (exam_id, student_id, scan_date),
            )
            conn.commit()
            record_audit_event(
                "exam_attendance_unmark",
                actor_role="admin",
                actor_id=int(session.get("admin_id") or 0),
                actor_name=actor_name,
                summary=f"Unmarked exam attendance exam_id={exam_id} student_id={student_id} date={scan_date}",
            )
            return jsonify({"ok": True, "mode": "unmark", "message": "Candidate moved back to Not Marked."})

        ac = conn.execute(
            "SELECT * FROM exam_admit_cards WHERE exam_id=? AND student_id=?",
            (exam_id, student_id),
        ).fetchone()
        if not ac:
            return jsonify({"ok": False, "error": "Admit card not found for this candidate."}), 404
        res = _record_single_scan(
            conn,
            raw_code=ac["exam_roll_number"],
            scan_date=scan_date,
            actor_role=actor_role,
            actor_name=actor_name,
            teacher_id=None,
            expected_room=ac["room_no"] or "",
            expected_exam_id=exam_id,
        )
        if res.get("ok"):
            conn.commit()
            record_audit_event(
                "exam_attendance_admin_mark",
                actor_role="admin",
                actor_id=int(session.get("admin_id") or 0),
                actor_name=actor_name,
                summary=f"Marked exam attendance exam_id={exam_id} student_id={student_id} date={scan_date}",
            )
        status = int(res.pop("status", 200))
        return jsonify(res), status
    finally:
        conn.close()


@scanner_bp.route("/exam/scan/checkin", methods=["POST"])
@require_module("module_qr_scan")
@require_module("module_exams")
def exam_scan_checkin() -> Any:
    from app.core.security import is_rate_limited
    if is_rate_limited("exam_scan_checkin", max_attempts=120, window_sec=60):
        return jsonify({"ok": False, "error": "Too many check-in attempts. Please slow down."}), 429

    body = request.get_json(silent=True) or request.form
    try:
        expected_exam_id = int(body.get("exam_id") or 0) or None
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "Invalid exam_id."}), 400
    is_admin, is_teacher, _auth_ok = _check_scanner_auth(exam_id=expected_exam_id)
    if not _auth_ok:
        return jsonify({"ok": False, "error": "Authorized invigilator or administrator login required."}), 403

    raw_code = (body.get("code") or body.get("token") or "").strip()
    scan_date = (body.get("exam_date") or body.get("date") or now_in_timezone().strftime("%Y-%m-%d")).strip()[:10]
    expected_room = (body.get("room_no") or body.get("selected_room") or "").strip()
    actor_name, actor_role = get_actor_label("admin" if is_admin else "teacher")
    t_tid = int(session["teacher_id"]) if (is_teacher and not is_admin) else None

    conn = get_db_connection()
    try:
        res = _record_single_scan(
            conn,
            raw_code=raw_code,
            scan_date=scan_date,
            actor_role=actor_role,
            actor_name=actor_name,
            teacher_id=t_tid,
            expected_room=expected_room,
            expected_exam_id=expected_exam_id,
        )
        if res.get("ok"):
            conn.commit()
    finally:
        conn.close()

    status = int(res.pop("status", 200))
    return jsonify(res), status


@scanner_bp.route("/exam/scan/offline-pack")
@require_module("module_qr_scan")
@require_module("module_exams")
def exam_scan_offline_pack() -> Any:
    """Download shuffled admit-card roster for true offline exam-day QR attendance scanning."""
    exam_id = request.args.get("exam_id", type=int)
    is_admin, is_teacher, _auth_ok = _check_scanner_auth(exam_id=exam_id)
    if not _auth_ok:
        return jsonify({"ok": False, "error": "Authorized invigilator or administrator login required."}), 403
    from app.core.security import is_rate_limited
    if is_rate_limited("exam_scan_offline_pack", max_attempts=20, window_sec=60):
        return jsonify({"ok": False, "error": "Too many offline pack downloads. Please wait."}), 429

    scan_date = (request.args.get("date") or now_in_timezone().strftime("%Y-%m-%d")).strip()[:10]
    room_filter = (request.args.get("room") or "").strip()
    if not _ISO_DATE_RE.match(scan_date):
        return jsonify({"ok": False, "error": "Invalid exam date format."}), 400

    conn = get_db_connection()
    try:
        if not exam_id:
            ex_row = conn.execute("SELECT * FROM exams ORDER BY CASE WHEN status='Active' THEN 0 ELSE 1 END, id DESC LIMIT 1").fetchone()
        else:
            ex_row = conn.execute("SELECT * FROM exams WHERE id = ?", (exam_id,)).fetchone()
        if not ex_row:
            return jsonify({"ok": False, "error": "Exam not found."}), 404
        ex = dict(ex_row)
        eid = int(ex["id"])

        sql = """
            SELECT ac.exam_id, ac.student_id, ac.exam_roll_number, ac.verify_token,
                   ac.room_no, ac.seat_no, ac.bench_row, ac.bench_col,
                   s.name, s.school_class, s.batch, s.gender, s.admission_number
            FROM exam_admit_cards ac
            JOIN students s ON s.id = ac.student_id
            WHERE ac.exam_id = ?
        """
        params: List[Any] = [eid]
        if room_filter:
            sql += " AND LOWER(TRIM(COALESCE(ac.room_no,''))) = LOWER(?)"
            params.append(room_filter)
        sql += " ORDER BY ac.room_no ASC, COALESCE(ac.seat_index, 0) ASC, ac.exam_roll_number ASC"
        cards = [dict(r) for r in conn.execute(sql, params).fetchall()]

        marked_ids = {
            int(r["student_id"])
            for r in conn.execute(
                "SELECT student_id FROM exam_attendance WHERE exam_id = ? AND exam_date = ?",
                (eid, scan_date),
            ).fetchall()
        }
        for c in cards:
            c["already_marked"] = int(c["student_id"]) in marked_ids
            c["subject"] = _resolve_student_subject_for_date(
                conn,
                eid,
                {**c, "id": c["student_id"]},
                scan_date,
                str(ex["name"]),
            )

        rooms = [
            dict(r)
            for r in conn.execute("SELECT room_no, room_name, capacity FROM exam_rooms WHERE exam_id = ? ORDER BY sort_order ASC, id ASC", (eid,)).fetchall()
        ]
    finally:
        conn.close()

    return jsonify({
        "ok": True,
        "exam": {"id": ex["id"], "name": ex["name"], "academic_session": ex["academic_session"]},
        "scan_date": scan_date,
        "room_filter": room_filter,
        "rooms": rooms,
        "candidates": cards,
        "downloaded_at": now_in_timezone().strftime("%Y-%m-%d %H:%M:%S"),
    })


@scanner_bp.route("/exam/scan/sync-batch", methods=["POST"])
@require_module("module_qr_scan")
@require_module("module_exams")
def exam_scan_sync_batch() -> Any:
    """Idempotently sync a batch of offline-captured exam QR scans back to SQLite."""
    is_admin, is_teacher, _auth_ok = _check_scanner_auth()
    if not _auth_ok:
        return jsonify({"ok": False, "error": "Authentication required."}), 401
    from app.core.security import is_rate_limited
    if is_rate_limited("exam_scan_sync_batch", max_attempts=30, window_sec=60):
        return jsonify({"ok": False, "error": "Too many sync requests. Please wait."}), 429

    payload = request.get_json(silent=True) or {}
    scans = payload.get("scans") or []
    if not isinstance(scans, list):
        return jsonify({"ok": False, "error": "Expected a 'scans' array."}), 400

    actor_name, actor_role = get_actor_label("admin" if is_admin else "teacher")
    t_tid = int(session["teacher_id"]) if (is_teacher and not is_admin) else None
    default_date = now_in_timezone().strftime("%Y-%m-%d")
    synced = 0
    duplicates = 0
    failed = 0
    results: List[Dict[str, Any]] = []

    conn = get_db_connection()
    try:
        for item in scans[:500]:
            if not isinstance(item, dict):
                continue
            code = str(item.get("code") or item.get("verify_token") or item.get("exam_roll_number") or "").strip()
            sdate = str(item.get("exam_date") or item.get("date") or default_date).strip()[:10]
            sroom = str(item.get("room_no") or "").strip()
            sat = str(item.get("scanned_at") or "").strip() or None
            res = _record_single_scan(
                conn,
                raw_code=code,
                scan_date=sdate,
                actor_role=actor_role,
                actor_name=actor_name,
                teacher_id=t_tid,
                expected_room=sroom,
                scanned_at_override=sat,
            )
            if res.get("ok"):
                if res.get("already_marked"):
                    duplicates += 1
                else:
                    synced += 1
            else:
                failed += 1
            results.append({"code": code, "ok": bool(res.get("ok")), "already_marked": bool(res.get("already_marked")), "message": res.get("message") or res.get("error")})
        conn.commit()
    finally:
        conn.close()

    return jsonify({
        "ok": True,
        "synced": synced,
        "duplicates": duplicates,
        "failed": failed,
        "results": results,
        "message": f"Synced {synced} offline scan(s) ({duplicates} already marked, {failed} failed).",
    })
