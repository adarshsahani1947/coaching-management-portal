"""
Coaching Management Portal — Independent Mock Test Engine Primary Module (`core/mocktest.py`)
Zero-budget, SQLite-backed competitive examination platform completely independent of
attendance, fees, and academic administration logic while reusing existing authentication
and role-based access control.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Tuple

from flask import (
    Blueprint,
    Response,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

from jinja2 import TemplateNotFound

from app.core.audit.service import record_audit_event
from app.database.schema import get_db_connection
from exam_system.database.connection import exam_db_transaction, get_exam_db_connection
from app.modules.examinations.engine import analytics, can_manage_resource, exam_engine, importers, question_bank, test_manager
from app.core.security import (
    check_bruteforce_lock,
    clear_bruteforce_failures,
    get_active_web_session,
    is_api_request,
    is_rate_limited,
    is_rate_limited_with_remaining,
    record_bruteforce_failure,
    rotate_csrf_token,
)
from app.services.portal_helpers import log_structured_event

mocktest_bp = Blueprint("mocktest", __name__, url_prefix="/mocktest")


@mocktest_bp.before_request
def _enforce_mocktest_module_flags() -> Any:
    """Block mocktest routes when both practice_tests and live_examinations are disabled (or module_exams is off)."""
    from app.core.features import is_feature_enabled
    from app.database.schema import get_module_flags

    role, uid, _, _, _ = get_active_web_session()
    eff_role = role if (role and uid) else None
    mods = get_module_flags()
    practice_on = is_feature_enabled("practice_tests", role=eff_role)
    live_on = is_feature_enabled("live_examinations", role=eff_role)
    exams_mod_on = bool(mods.get("module_exams", True))
    if (not practice_on and not live_on) or (not exams_mod_on and eff_role not in ("admin", "developer")):
        msg = "Online CBT Mock Tests are currently disabled by Institute Administration."
        if is_api_request() or request.path.startswith("/mocktest/api/"):
            return jsonify({"ok": False, "error": msg, "feature_disabled": "mock_tests"}), 403
        flash(msg, "warning")
        if eff_role == "admin":
            return redirect(url_for("admin.admin_dashboard"))
        if eff_role == "teacher":
            return redirect(url_for("teacher.teacher_dashboard"))
        if eff_role == "student":
            return redirect(url_for("student.student_dashboard"))
        return redirect(url_for("public.portal_home"))
    return None


def _get_guest_exam_session() -> Optional[Dict[str, Any]]:
    """Resolve an isolated, time-limited Guest Exam Session (NEVER grants student portal access)."""
    import time
    sid = str(session.get("guest_exam_sid") or "").strip()
    if not sid:
        return None
    now = time.time()
    try:
        econn = get_exam_db_connection()
        try:
            row = econn.execute(
                "SELECT rowid AS guest_row_id, * FROM guest_exam_sessions WHERE session_uid = ? AND revoked = 0",
                (sid,),
            ).fetchone()
            if not row:
                session.pop("guest_exam_sid", None)
                return None
            if now >= float(row["expires_at_ts"] or 0.0):
                econn.execute("UPDATE guest_exam_sessions SET revoked = 1 WHERE session_uid = ?", (sid,))
                econn.commit()
                session.pop("guest_exam_sid", None)
                return None
            # Verify User-Agent hash binding when recorded
            stored_ua = str(row["user_agent_hash"] or "").strip() if "user_agent_hash" in row.keys() else ""
            if stored_ua:
                import hashlib
                cur_ua = hashlib.sha256((request.headers.get("User-Agent") or "").encode("utf-8", errors="ignore")).hexdigest()[:32]
                if not (stored_ua == cur_ua or stored_ua.startswith(cur_ua) or cur_ua.startswith(stored_ua)):
                    session.pop("guest_exam_sid", None)
                    return None
            # Enforce absolute session TTL (4 hours from creation)
            created_ts = float(row["created_at_ts"] or 0.0) if "created_at_ts" in row.keys() else 0.0
            if created_ts > 0.0 and (now - created_ts) > 14400.0:
                econn.execute("UPDATE guest_exam_sessions SET revoked = 1 WHERE session_uid = ?", (sid,))
                econn.commit()
                session.pop("guest_exam_sid", None)
                return None
            # Slide activity quietly (every 30s) bounded by absolute TTL
            if (now - float(row["last_activity_ts"] or 0.0)) >= 30.0:
                new_exp = min(now + 3600.0, created_ts + 14400.0) if created_ts > 0.0 else (now + 3600.0)
                econn.execute(
                    "UPDATE guest_exam_sessions SET last_activity_ts = ?, expires_at_ts = ? WHERE session_uid = ?",
                    (now, new_exp, sid),
                )
                econn.commit()
            return dict(row)
        finally:
            econn.close()
    except Exception:
        return None


def _get_current_actor() -> Optional[Dict[str, Any]]:
    """Resolve authenticated Admin, Teacher, Student, OR isolated Guest Exam Candidate."""
    role, uid, _, _, _ = get_active_web_session()
    if role and uid:
        if role == "admin":
            return {"role": "admin", "id": int(uid), "name": str(session.get("admin_name") or session.get("admin_username") or "Admin"), "is_guest": False}
        if role == "teacher":
            if not session.get("teacher_pending"):
                return {"role": "teacher", "id": int(uid), "name": str(session.get("teacher_name") or session.get("teacher_username") or "Teacher"), "is_guest": False}
        if role == "student":
            if session.get("student_id"):
                return {"role": "student", "id": int(uid), "name": str(session.get("student_name") or session.get("student_username") or "Student"), "is_guest": False}
    guest = _get_guest_exam_session()
    if guest:
        stu_id = int(guest.get("student_id") or 0)
        is_walkin = stu_id == 0
        return {
            "role": "guest" if is_walkin else "student",
            "id": int(guest.get("guest_row_id") or 0) if is_walkin else stu_id,
            "name": str(guest["candidate_name"]),
            "admission_number": "" if is_walkin else str(guest["admission_number"]),
            "school_class": str(guest.get("school_class") or ""),
            "batch": str(guest.get("batch") or ""),
            "guest_session_uid": str(guest["session_uid"]),
            "is_guest": True,
            "is_walkin": is_walkin,
        }
    return None


def _require_mock_manager() -> Tuple[Optional[Dict[str, Any]], Optional[Any]]:
    """
    Authorize Admin or permitted Teacher (`can_manage_mock_tests = 1`).
    Teachers NEVER receive automatic Administrator privileges — ownership checks apply downstream.
    """
    actor = _get_current_actor()
    if not actor or actor["role"] not in ("admin", "teacher"):
        if is_api_request() or request.path.startswith("/mocktest/api/"):
            return None, (jsonify({"ok": False, "error": "Administrator or Faculty authentication required."}), 401)
        flash("Please sign in as Administrator or Faculty to access Mock Test Management.", "warning")
        return None, redirect(url_for("public.portal_home", role="teacher"))

    if actor["role"] == "teacher":
        conn = get_db_connection()
        try:
            row = conn.execute("SELECT can_manage_mock_tests, status FROM teachers WHERE id = ?", (actor["id"],)).fetchone()
        finally:
            conn.close()
        if not row or str(row["status"] or "") != "Active" or int(row["can_manage_mock_tests"] or 0) != 1:
            msg = "Mock Test Management permission is disabled for your faculty account."
            if is_api_request() or request.path.startswith("/mocktest/api/"):
                return None, (jsonify({"ok": False, "error": msg}), 403)
            flash(msg, "danger")
            return None, redirect(url_for("teacher.teacher_dashboard"))
    return actor, None


def _require_authenticated_user() -> Tuple[Optional[Dict[str, Any]], Optional[Any]]:
    actor = _get_current_actor()
    if not actor:
        if is_api_request() or request.path.startswith("/mocktest/api/"):
            return None, (jsonify({"ok": False, "error": "Authentication required."}), 401)
        flash("Please sign in to access Mock Tests.", "warning")
        return None, redirect(url_for("public.portal_home", role="student"))
    return actor, None


def _require_admin_only() -> Tuple[Optional[Dict[str, Any]], Optional[Any]]:
    """Strictly require an authenticated Administrator (401 if anon, 403 for teachers/students/guests)."""
    actor = _get_current_actor()
    if not actor:
        if is_api_request() or request.path.startswith("/mocktest/api/"):
            return None, (jsonify({"ok": False, "error": "Administrator authentication required."}), 401)
        flash("Please sign in as Administrator.", "warning")
        return None, redirect(url_for("public.portal_home", role="admin"))
    if actor["role"] != "admin":
        msg = "Only Administrators can perform this action."
        if is_api_request() or request.path.startswith("/mocktest/api/"):
            return None, (jsonify({"ok": False, "error": msg}), 403)
        flash(msg, "danger")
        return None, redirect(url_for("mocktest.manage_console"))
    return actor, None


def _require_report_viewer() -> Tuple[Optional[Dict[str, Any]], Optional[Any]]:
    """Authorize Admin OR any Active Teacher (scoped downstream by `can_manage_mock_tests`)."""
    actor = _get_current_actor()
    if not actor:
        if is_api_request() or request.path.startswith("/mocktest/api/"):
            return None, (jsonify({"ok": False, "error": "Administrator or Faculty authentication required."}), 401)
        flash("Please sign in as Administrator or Faculty to view error reports.", "warning")
        return None, redirect(url_for("public.portal_home", role="teacher"))

    if actor["role"] == "admin":
        return {**actor, "can_manage_mock_tests": True}, None

    if actor["role"] == "teacher":
        conn = get_db_connection()
        try:
            row = conn.execute(
                "SELECT can_manage_mock_tests, status FROM teachers WHERE id = ?",
                (actor["id"],),
            ).fetchone()
        finally:
            conn.close()
        if not row or str(row["status"] or "") != "Active":
            msg = "Active Faculty account required to view error reports."
            if is_api_request() or request.path.startswith("/mocktest/api/"):
                return None, (jsonify({"ok": False, "error": msg}), 403)
            flash(msg, "danger")
            return None, redirect(url_for("public.portal_home", role="teacher"))
        return {**actor, "can_manage_mock_tests": int(row["can_manage_mock_tests"] or 0) == 1}, None

    msg = "Administrator or Faculty access required."
    if is_api_request() or request.path.startswith("/mocktest/api/"):
        return None, (jsonify({"ok": False, "error": msg}), 403)
    flash(msg, "warning")
    return None, redirect(url_for("mocktest.guest_exam_tests" if actor.get("is_guest") else "mocktest.student_dashboard"))


# ------------------------------------------------------------------------------
# Web Views: Management Console, Question Bank, Student Hub, CBT Runner, Results
# ------------------------------------------------------------------------------
# Public catalog view (accessible to guests and signed-in users)
@mocktest_bp.route("/public")
def public_catalog() -> Any:
    actor = _get_current_actor()
    conn = get_exam_db_connection()
    try:
        rows = conn.execute(
            """
            SELECT mt.*,
                   COALESCE(ec.code, 'CUSTOM') AS category_code,
                   COALESCE(ec.name_en, 'General / Custom') AS category_name,
                   COALESCE(ec.name_hi, '') AS category_name_hi
            FROM mock_tests mt
            LEFT JOIN exam_categories ec ON ec.id = mt.category_id
            WHERE mt.status = 'published'
            ORDER BY mt.id DESC
            """
        ).fetchall()
    finally:
        conn.close()
    tests_list = [dict(r) for r in rows]
    cat_map: Dict[str, Dict[str, Any]] = {}
    for t in tests_list:
        cc = str(t.get("category_code") or "CUSTOM")
        if cc not in cat_map:
            cat_map[cc] = {"code": cc, "name_en": t.get("category_name") or "General", "name_hi": t.get("category_name_hi") or "", "count": 0}
        cat_map[cc]["count"] += 1
    cat_order = {"BSSC": 1, "BPSC": 2, "CSBC": 3, "BPSSC": 4, "SSC": 5, "RAILWAY": 6, "BANKING": 7, "SCHOOL": 8, "STATE_EXAMS": 9, "CUSTOM": 99}
    categories = sorted(cat_map.values(), key=lambda x: (cat_order.get(x["code"], 50), x["name_en"].lower()))
    return render_template(
        "mocktest/public_catalog.html",
        actor=actor,
        tests=tests_list,
        categories=categories,
        active_category=(request.args.get("category") or "").strip().upper(),
    )


# ------------------------------------------------------------------------------
# 7-Step Secure Guest Examination Access (Admission No + DOB -> Confirm -> Tests)
# ------------------------------------------------------------------------------
@mocktest_bp.route("/guest", methods=["GET", "POST"])
def guest_exam_entry() -> Any:
    """Step 1 & 2: Candidate identification — supports Registered (5-digit YYNNN + DOB) AND Walk-In (Name + Village)."""
    from app.core.validators.identity import normalize_and_validate_dob
    from app.services.admission_numbers import validate_admission_number

    if _get_guest_exam_session():
        return redirect(url_for("mocktest.guest_exam_tests"))

    if request.method == "POST":
        entry_mode = (request.form.get("entry_mode") or "registered").strip().lower()
        if entry_mode not in ("registered", "walkin"):
            entry_mode = "registered"

        limited, rl_rem = is_rate_limited_with_remaining("guest_exam_verify", max_attempts=20, window_sec=120)
        if limited:
            flash("Too many attempts. Please wait for the countdown timer to finish.", "warning")
            return render_template(
                "mocktest/guest_entry.html",
                form_data=request.form,
                entry_mode=entry_mode,
                lockout_remaining_sec=rl_rem,
            ), 429

        # Mode B: Unregistered Walk-In Guest Candidate (NO admission number required!)
        if entry_mode == "walkin":
            guest_name = " ".join((request.form.get("guest_name") or "").strip().split())[:80]
            guest_village = " ".join((request.form.get("guest_village") or "").strip().split())[:100]
            if len(guest_name) < 2 or len(guest_village) < 2:
                flash("Please enter your full name and village/city (at least 2 characters each).", "danger")
                return render_template(
                    "mocktest/guest_entry.html",
                    form_data=request.form,
                    entry_mode="walkin",
                    lockout_remaining_sec=0,
                ), 400
            rotate_csrf_token()
            session["guest_exam_pending"] = {
                "student_id": 0,
                "tenant_id": 1,
                "admission_number": "",
                "name": guest_name.upper(),
                "village": guest_village,
                "school_class": "",
                "batch": "",
                "is_walkin": True,
            }
            log_structured_event("guest_walkin_start", "guest", 0, {"village": guest_village[:40]})
            return redirect(url_for("mocktest.guest_exam_confirm"))

        # Mode A: Registered Student (5-digit YYNNN admission number + DOB)
        adm_raw = (request.form.get("admission_number") or "").strip()
        dob_raw = (request.form.get("dob") or "").strip()
        adm_no, adm_err = validate_admission_number(adm_raw, required=True)
        dob_iso, _is_minor, dob_err = normalize_and_validate_dob(dob_raw, required=True)

        lock_key = adm_no or "invalid"
        locked, rem = check_bruteforce_lock("guest_exam", lock_key)
        if locked:
            flash("Too many failed attempts. Please wait for the countdown timer before trying again.", "warning")
            return render_template(
                "mocktest/guest_entry.html",
                form_data=request.form,
                entry_mode="registered",
                lockout_remaining_sec=rem,
            ), 429

        generic_err = "Could not verify candidate details. Please check your 5-digit admission number and date of birth (DD-MM-YYYY or YYYY-MM-DD)."
        if adm_err or dob_err:
            is_locked, _left, lsec = record_bruteforce_failure("guest_exam", lock_key)
            log_structured_event("guest_verify_fail", "guest", 0, {"reason": "format"})
            flash(generic_err, "danger")
            return render_template(
                "mocktest/guest_entry.html",
                form_data=request.form,
                entry_mode="registered",
                lockout_remaining_sec=lsec if is_locked else 0,
            ), (429 if is_locked else 400)

        conn = get_db_connection()
        try:
            row = conn.execute(
                """
                SELECT id, name, address_line, school_class, batch, admission_number, dob, status, tenant_id
                FROM students
                WHERE TRIM(admission_number) = ? AND status = 'Active'
                LIMIT 1
                """,
                (adm_no,),
            ).fetchone()
        finally:
            conn.close()

        stored_dob_norm = ""
        if row and row["dob"]:
            s_norm, _, _ = normalize_and_validate_dob(str(row["dob"]), required=False)
            stored_dob_norm = s_norm or str(row["dob"]).strip()[:10]

        if not row or stored_dob_norm != dob_iso:
            is_locked, _left, lsec = record_bruteforce_failure("guest_exam", lock_key)
            log_structured_event("guest_verify_fail", "guest", 0, {"adm": adm_no[:2] + "***"})
            flash(
                "Too many failed attempts. Please wait for the countdown timer before trying again." if is_locked else generic_err,
                "warning" if is_locked else "danger",
            )
            return render_template(
                "mocktest/guest_entry.html",
                form_data=request.form,
                entry_mode="registered",
                lockout_remaining_sec=lsec if is_locked else 0,
            ), (429 if is_locked else 401)

        clear_bruteforce_failures("guest_exam", lock_key)
        rotate_csrf_token()
        session["guest_exam_pending"] = {
            "student_id": int(row["id"]),
            "tenant_id": int(row["tenant_id"] or 1) if "tenant_id" in row.keys() else 1,
            "admission_number": str(row["admission_number"]),
            "name": str(row["name"]),
            "village": str(row["address_line"] or "Not specified"),
            "school_class": str(row["school_class"] or ""),
            "batch": str(row["batch"] or ""),
            "is_walkin": False,
        }
        log_structured_event("guest_verify_ok", "guest", int(row["id"]), {"adm": adm_no})
        return redirect(url_for("mocktest.guest_exam_confirm"))

    mode_q = (request.args.get("mode") or "registered").strip().lower()
    if mode_q not in ("registered", "walkin"):
        mode_q = "registered"
    return render_template("mocktest/guest_entry.html", form_data={}, entry_mode=mode_q, lockout_remaining_sec=0)


@mocktest_bp.route("/guest/confirm", methods=["GET", "POST"])
def guest_exam_confirm() -> Any:
    """Step 3: Minimal candidate confirmation (Name + Village ONLY) before creating isolated guest session."""
    import hashlib, secrets as _sec, time
    pending = session.get("guest_exam_pending")
    if not pending:
        return redirect(url_for("mocktest.guest_exam_entry"))

    if request.method == "POST":
        if request.form.get("confirm") != "yes":
            session.pop("guest_exam_pending", None)
            flash("Verification cancelled. Please re-enter your details if needed.", "info")
            return redirect(url_for("mocktest.guest_exam_entry"))

        gs_uid = f"gx_{_sec.token_urlsafe(32)}"
        now = time.time()
        ua = hashlib.sha256((request.headers.get("User-Agent") or "").encode("utf-8", errors="ignore")).hexdigest()[:24]
        with exam_db_transaction() as econn:
            econn.execute(
                """
                INSERT INTO guest_exam_sessions
                    (session_uid, tenant_id, student_id, admission_number, candidate_name, candidate_village,
                     school_class, batch, ip_addr, user_agent_hash, created_at_ts, expires_at_ts, last_activity_ts, revoked)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
                """,
                (
                    gs_uid,
                    int(pending.get("tenant_id") or 1),
                    int(pending["student_id"]),
                    str(pending["admission_number"]),
                    str(pending["name"]),
                    str(pending["village"]),
                    str(pending.get("school_class") or ""),
                    str(pending.get("batch") or ""),
                    (request.remote_addr or "")[:64],
                    ua,
                    now,
                    now + 3600.0,
                    now,
                ),
            )
        session.pop("guest_exam_pending", None)
        rotate_csrf_token()
        # CRITICAL: Set ONLY guest_exam_sid — NEVER set session["student_id"]!
        session["guest_exam_sid"] = gs_uid
        log_structured_event("guest_confirm", "guest", int(pending["student_id"]), {"adm": pending["admission_number"]})
        return redirect(url_for("mocktest.guest_exam_tests"))

    return render_template("mocktest/guest_confirm.html", candidate={"name": pending["name"], "village": pending["village"]})


@mocktest_bp.route("/guest/tests")
def guest_exam_tests() -> Any:
    """Step 4: List ONLY guest-eligible published tests matching this student's class/batch."""
    guest = _get_guest_exam_session()
    if not guest:
        flash("Please verify your admission number and date of birth to continue.", "info")
        return redirect(url_for("mocktest.guest_exam_entry"))
    exam_engine.purge_expired_guest_paused_attempts()
    actor = _get_current_actor()
    catalog = test_manager.list_tests_for_student(actor["role"], actor["id"])

    def _eligible(t: Dict[str, Any]) -> bool:
        if int(t.get("allow_guest") if t.get("allow_guest") is not None else 1) != 1:
            return False
        import json as _j
        try:
            cls_list = _j.loads(t.get("eligible_classes_json") or "[]")
            bch_list = _j.loads(t.get("eligible_batches_json") or "[]")
        except Exception:
            cls_list, bch_list = [], []
        if cls_list and str(guest.get("school_class") or "").lower() not in [str(c).lower() for c in cls_list]:
            return False
        if bch_list and str(guest.get("batch") or "").lower() not in [str(b).lower() for b in bch_list]:
            return False
        return True

    eligible_tests = [t for t in (catalog.get("available") or []) if _eligible(t)]
    resumable = [t for t in (catalog.get("resumable") or []) if _eligible(t)]
    completed = [t for t in (catalog.get("completed") or []) if _eligible(t)]
    gcat_map: Dict[str, Dict[str, Any]] = {}
    for t in eligible_tests:
        cc = str(t.get("category_code") or "CUSTOM")
        if cc not in gcat_map:
            gcat_map[cc] = {
                "code": cc,
                "name_en": str(t.get("category_name") or "General / Custom"),
                "name_hi": str(t.get("category_name_hi") or ""),
                "count": 0,
            }
        gcat_map[cc]["count"] += 1
    cat_order = {"BSSC": 1, "BPSC": 2, "CSBC": 3, "BPSSC": 4, "SSC": 5, "RAILWAY": 6, "BANKING": 7, "SCHOOL": 8, "STATE_EXAMS": 9, "CUSTOM": 99}
    guest_categories = sorted(gcat_map.values(), key=lambda x: (cat_order.get(x["code"], 50), x["name_en"].lower()))
    return render_template(
        "mocktest/guest_tests.html",
        guest=guest,
        actor=actor,
        available_tests=eligible_tests,
        categories=guest_categories,
        active_category=(request.args.get("category") or "").strip().upper(),
        resumable_tests=resumable,
        completed_tests=completed,
    )


@mocktest_bp.route("/guest/exit", methods=["POST"])
def guest_exam_exit() -> Any:
    sid = str(session.pop("guest_exam_sid", "") or "")
    session.pop("guest_exam_pending", None)
    if sid:
        try:
            with exam_db_transaction() as econn:
                econn.execute("UPDATE guest_exam_sessions SET revoked = 1 WHERE session_uid = ?", (sid,))
        except Exception:
            pass
    flash("Guest examination session ended securely.", "info")
    return redirect(url_for("mocktest.guest_exam_entry"))


# ------------------------------------------------------------------------------
# 2-Page Pre-Exam Gate (General Instructions -> Test Instructions + Language + Declaration)
# ------------------------------------------------------------------------------
@mocktest_bp.route("/pre-exam/<int:test_id>")
def pre_exam_instructions(test_id: int) -> Any:
    """Step 5: General Instructions & 5-state question palette legend."""
    actor, deny = _require_authenticated_user()
    if deny:
        return deny
    test = test_manager.get_test(test_id, include_questions=False, include_answers=False)
    back_url = url_for("mocktest.guest_exam_tests") if actor.get("is_guest") else url_for("mocktest.student_dashboard")
    if not test or (test["status"] != "published" and actor["role"] not in ("admin", "teacher")):
        flash("Examination not found or unavailable.", "warning")
        return redirect(back_url)
    # Fail fast if max_attempts is already exhausted and there is no open attempt
    max_att = int(test.get("max_attempts") or 0)
    if max_att > 0 and actor["role"] not in ("admin", "teacher"):
        econn = get_exam_db_connection()
        try:
            open_cnt = int(
                econn.execute(
                    "SELECT COUNT(*) FROM mock_test_attempts WHERE test_id = ? AND user_role = ? AND user_id = ? AND status IN ('in_progress','paused') AND is_practice_incorrect = 0",
                    (int(test_id), actor["role"], int(actor["id"])),
                ).fetchone()[0]
            )
            done_cnt = int(
                econn.execute(
                    "SELECT COUNT(*) FROM mock_test_attempts WHERE test_id = ? AND user_role = ? AND user_id = ? AND is_practice_incorrect = 0",
                    (int(test_id), actor["role"], int(actor["id"])),
                ).fetchone()[0]
            )
        finally:
            econn.close()
        if open_cnt == 0 and done_cnt >= max_att:
            flash(f"Maximum attempt limit ({max_att}) reached for this test. You can review your Analysis and Solutions.", "info")
            return redirect(back_url)
    return render_template("mocktest/pre_exam_instructions.html", actor=actor, test=test, back_url=back_url)


@mocktest_bp.route("/pre-exam/<int:test_id>/ready", methods=["GET", "POST"])
def pre_exam_ready(test_id: int) -> Any:
    """Step 6 & 7: Test-Specific Instructions, Default Language selection & Declaration acknowledgment."""
    actor, deny = _require_authenticated_user()
    if deny:
        return deny
    test = test_manager.get_test(test_id, include_questions=False, include_answers=False)
    if not test or (test["status"] != "published" and actor["role"] not in ("admin", "teacher")):
        flash("Examination not found or unavailable.", "warning")
        return redirect(url_for("mocktest.guest_exam_tests" if actor.get("is_guest") else "mocktest.student_dashboard"))

    if request.method == "POST":
        chosen_lang = str(request.form.get("default_lang") or "").strip().lower()
        accepted = request.form.get("declaration") == "1"
        if chosen_lang not in ("en", "hi"):
            flash("Please choose your default language before starting.", "warning")
            return render_template("mocktest/pre_exam_ready.html", actor=actor, test=test)
        if not accepted:
            flash("Please confirm that you have read and agreed to all instructions.", "warning")
            return render_template("mocktest/pre_exam_ready.html", actor=actor, test=test)
        session[f"exam_ack_{test_id}"] = chosen_lang
        return redirect(url_for("mocktest.take_test_view", test_id=test_id, lang=chosen_lang))

    return render_template("mocktest/pre_exam_ready.html", actor=actor, test=test)


@mocktest_bp.route("/manage")
def manage_console() -> Any:
    actor, deny = _require_mock_manager()
    if deny:
        return deny
    tests = test_manager.list_tests_for_manager(actor["role"], actor["id"])
    raw_categories = test_manager.list_categories(include_counts=True)
    # Count categories directly from the tests visible to the current manager so
    # "All (N)" always equals the sum of visible category chips.
    vis_counts: Dict[str, int] = {}
    for _t in tests:
        _cc = str(_t.get("category_code") or "CUSTOM")
        vis_counts[_cc] = vis_counts.get(_cc, 0) + 1
    categories = []
    for _cat in raw_categories:
        _c_copy = dict(_cat)
        _c_copy["total_count"] = vis_counts.get(str(_cat.get("code") or ""), 0)
        categories.append(_c_copy)
    q_summary = question_bank.list_questions(
        owner_role="" if actor["role"] == "admin" else "teacher",
        owner_id=None if actor["role"] == "admin" else actor["id"],
        page=1,
        per_page=10,
        include_answers=True,
    )
    return render_template(
        "mocktest/manage.html",
        actor=actor,
        tests=tests,
        categories=categories,
        question_total=q_summary["total"],
        recent_questions=q_summary["items"],
    )


@mocktest_bp.route("/question-bank")
def question_bank_view() -> Any:
    actor, deny = _require_mock_manager()
    if deny:
        return deny
    from app.services.portal_helpers import resolve_per_page
    page = max(1, request.args.get("page", 1, type=int) or 1)
    per_page = resolve_per_page(request.args, default=20)
    res = question_bank.list_questions(
        subject=(request.args.get("subject") or "").strip(),
        difficulty=(request.args.get("difficulty") or "").strip(),
        search=(request.args.get("q") or "").strip(),
        owner_role="" if actor["role"] == "admin" else "teacher",
        owner_id=None if actor["role"] == "admin" else actor["id"],
        page=page,
        per_page=per_page,
        include_answers=True,
    )
    manager_tests = test_manager.list_tests_for_manager(actor["role"], actor["id"])
    return render_template("mocktest/question_bank.html", actor=actor, qb=res, tests=manager_tests)


@mocktest_bp.route("/student")
def student_dashboard() -> Any:
    actor, deny = _require_authenticated_user()
    if deny:
        return deny
    if actor.get("is_guest"):
        return redirect(url_for("mocktest.guest_exam_tests"))
    catalog = test_manager.list_tests_for_student(actor["role"], actor["id"])
    perf = analytics.get_student_performance_dashboard(actor["role"], actor["id"])
    return render_template(
        "mocktest/student_dashboard.html",
        actor=actor,
        catalog=catalog,
        active_category=(request.args.get("category") or "").strip().upper(),
        perf=perf,
    )


@mocktest_bp.route("/take/<int:test_id>")
def take_test_view(test_id: int) -> Any:
    actor, deny = _require_authenticated_user()
    if deny:
        return deny
    exam_engine.purge_expired_guest_paused_attempts()
    practice_from = (request.args.get("practice_incorrect_from") or "").strip() or None
    chosen_lang = (request.args.get("lang") or session.pop(f"exam_ack_{test_id}", None) or "").strip().lower() or None
    state, err, _code = exam_engine.start_attempt(
        test_id,
        actor["role"],
        actor["id"],
        actor["name"],
        practice_incorrect_from_attempt_uid=practice_from,
        selected_lang=chosen_lang,
        is_guest_access=bool(actor.get("is_guest")),
        guest_session_uid=str(actor.get("guest_session_uid") or ""),
        candidate_admission_no=str(actor.get("admission_number") or ""),
    )
    if err or not state:
        flash(err or "Unable to start mock test.", "danger")
        return redirect(url_for("mocktest.guest_exam_tests" if actor.get("is_guest") else "mocktest.student_dashboard"))
    if state["status"] == "paused" and request.args.get("resume") == "1":
        resumed, r_err, r_code = exam_engine.resume_attempt(state["attempt_uid"], actor["role"], actor["id"])
        if r_code == 410:
            flash("Your paused guest test expired after 7 days and was removed. You can start a fresh attempt.", "info")
            return redirect(url_for("mocktest.guest_exam_tests"))
        if resumed and not r_err:
            if resumed.get("auto_submitted"):
                flash("Your exam time expired and your attempt was submitted automatically.", "info")
                return redirect(url_for("mocktest.result_view", attempt_uid=state["attempt_uid"]))
            # Strip ?resume=1 from URL so refreshing after pause won't auto-resume!
            return redirect(url_for("mocktest.take_test_view", test_id=test_id))
    dash_url = url_for("mocktest.guest_exam_tests") if actor.get("is_guest") else url_for("mocktest.student_dashboard")
    from app.core.security import safe_json_for_script
    return render_template(
        "mocktest/exam_runner.html",
        actor=actor,
        attempt_state=state,
        attempt_state_json=safe_json_for_script(state),
        result_url_base=url_for("mocktest.result_view", attempt_uid="__UID__"),
        dashboard_url=dash_url,
    )


@mocktest_bp.route("/result/<attempt_uid>")
def result_view(attempt_uid: str) -> Any:
    actor, deny = _require_authenticated_user()
    if deny:
        return deny
    back_tests_url = url_for("mocktest.guest_exam_tests") if actor.get("is_guest") else url_for("mocktest.student_dashboard")
    data, err, _code = analytics.get_attempt_result_and_review(attempt_uid, actor["role"], actor["id"])
    if err or not data:
        flash(err or "Result not available.", "danger")
        return redirect(back_tests_url)
    view_mode = (request.args.get("view") or "analysis").strip().lower()
    if view_mode == "solutions" and not data.get("result_hidden"):
        sol_payload = {
            "attempt_uid": data["attempt_uid"],
            "test_id": data["test_id"],
            "test_title": data["test_title"],
            "attempt_number": data["attempt_number"],
            "attempt_count": data.get("attempt_count", 1),
            "selected_lang": data.get("selected_lang", "en"),
            "candidate_name": data.get("candidate_name", "Candidate"),
            "explanations_visible": bool(data.get("explanations_visible")),
            "ui_mode": data.get("ui_mode", "standard"),
            "strict_section_order": bool(data.get("strict_section_order", False)),
            "bookmarked_question_ids": data.get("bookmarked_question_ids") or [],
            "sections": data.get("sections") or [],
            "sectional_rows": data.get("sectional_rows") or [],
            "summary": data.get("summary") or {},
            "questions": data.get("questions_review") or [],
            "analytics_url": url_for("mocktest.result_view", attempt_uid=attempt_uid),
            "back_tests_url": back_tests_url,
        }
        from app.core.security import safe_json_for_script
        return render_template(
            "mocktest/result_solutions.html",
            actor=actor,
            result=data,
            back_tests_url=back_tests_url,
            result_json=safe_json_for_script(sol_payload),
        )
    return render_template(
        "mocktest/result_review.html",
        actor=actor,
        result=data,
        back_tests_url=back_tests_url,
    )


def _chunk_answer_key_bands(
    answer_key: List[Dict[str, Any]],
    per_col: int = 10,
    cols_per_band: int = 5,
) -> List[List[Dict[str, Any]]]:
    """Group answer key entries column-wise (1-10, 11-20, 21-30, ...) into horizontal print bands."""
    size = max(5, min(25, int(per_col or 10)))
    per_band = max(1, min(6, int(cols_per_band or 5)))
    cols: List[Dict[str, Any]] = []
    for i in range(0, len(answer_key), size):
        chunk = answer_key[i : i + size]
        if not chunk:
            continue
        start_no = chunk[0]["q_no"]
        end_no = chunk[-1]["q_no"]
        cols.append({
            "start_no": start_no,
            "end_no": end_no,
            "label": f"{start_no}–{end_no}",
            "items": chunk,
        })
    return [cols[j : j + per_band] for j in range(0, len(cols), per_band)]


def _parse_print_layout_args() -> Dict[str, Any]:
    raw_cols = (request.args.get("cols") or "2").strip().lower()
    print_cols = "1" if raw_cols == "1" else "2"
    raw_density = (request.args.get("density") or "compact").strip().lower()
    print_density = "standard" if raw_density == "standard" else "compact"
    raw_split = (request.args.get("split") or "1").strip().lower()
    print_split = raw_split not in ("0", "false", "no", "off")
    raw_balance = (request.args.get("balance") or "0").strip().lower()
    print_balance = raw_balance in ("1", "true", "yes", "on")
    ak_rows_raw = request.args.get("ak_rows", type=int)
    ak_rows = max(5, min(25, int(ak_rows_raw))) if ak_rows_raw else 10
    return {
        "print_cols": print_cols,
        "print_density": print_density,
        "print_split": print_split,
        "print_balance": print_balance,
        "ak_rows": ak_rows,
    }


def _prepare_print_question(
    q: Dict[str, Any],
    q_no: int,
    print_lang: str,
    selected_keys: Optional[List[str]] = None,
    mode: str = "blank_paper",
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Build print-friendly question + answer-key dicts respecting language, headerless tables, A-D options & option images."""
    raw_opts = list(q.get("options") or [])
    raw_to_letter: Dict[str, str] = {}
    for o_idx, o in enumerate(raw_opts, start=1):
        rk = str(o.get("option_key") or "").strip().upper()
        lk = question_bank.normalize_option_key(rk, o_idx)
        if rk:
            raw_to_letter[rk] = lk

    sel_set = {
        raw_to_letter.get(str(x).strip().upper(), question_bank.normalize_option_key(x))
        for x in (selected_keys or [])
        if str(x).strip()
    }
    corr_set = {
        question_bank.normalize_option_key(o.get("option_key"), o_idx)
        for o_idx, o in enumerate(raw_opts, start=1)
        if int(o.get("is_correct") or 0) == 1
    }
    if not corr_set and q.get("correct_options"):
        corr_set = {
            raw_to_letter.get(str(x).strip().upper(), question_bank.normalize_option_key(x))
            for x in (q.get("correct_options") or [])
            if str(x).strip()
        }

    import re as _re
    def _clean_ai_tag(s: str) -> str:
        return _re.sub(r"\s*[\[\(]\s*AI[\s\-]?Generated\s*[\]\)]\s*", " ", str(s or ""), flags=_re.I).strip()

    stem_en = _clean_ai_tag(str(q.get("question_text_en") or ""))
    stem_hi = _clean_ai_tag(str(q.get("question_text_hi") or ""))
    if print_lang == "bilingual":
        p_stem = stem_en or stem_hi
        p_stem_alt = stem_hi if (stem_en and stem_hi and stem_hi != stem_en) else ""
    elif print_lang == "hi":
        p_stem = stem_hi or stem_en
        p_stem_alt = ""
    else:
        p_stem = stem_en or stem_hi
        p_stem_alt = ""

    raw_passage = str(q.get("passage_text") or "").strip()
    p_passage = ""
    if raw_passage:
        parts = raw_passage.split("|||")
        if print_lang == "hi" and len(parts) > 1 and parts[1].strip():
            p_passage = parts[1].strip()
        else:
            p_passage = parts[0].strip()

    # Tables (strictly preserve custom headers & hide_headers for headerless grids)
    p_tables: List[Dict[str, Any]] = []
    rel_tables = list(q.get("tables") or [])
    if rel_tables:
        lang_key = "hi" if print_lang == "hi" else "en"
        chosen = [t for t in rel_tables if str(t.get("lang") or "en") == lang_key]
        if not chosen:
            chosen = [t for t in rel_tables if str(t.get("lang") or "en") == "en"] or rel_tables[:1]
        for t in chosen:
            hdrs = list(t.get("headers") or [])
            has_h = any(str(h or "").strip() for h in hdrs)
            if t.get("rows"):
                p_tables.append({"headers": hdrs if has_h else [], "hide_headers": not has_h, "rows": t["rows"]})
    else:
        raw_tbl = (q.get("table_hi_json") if print_lang == "hi" else q.get("table_en_json")) or q.get("table_en_json") or q.get("table_hi_json") or ""
        if raw_tbl:
            try:
                parsed = json.loads(raw_tbl) if isinstance(raw_tbl, str) else raw_tbl
                if isinstance(parsed, list) and parsed:
                    p_tables.append({"headers": [], "hide_headers": True, "rows": parsed})
                elif isinstance(parsed, dict) and parsed.get("rows"):
                    hdrs = list(parsed.get("headers") or [])
                    hide_h = bool(parsed.get("hide_headers")) or not any(str(h or "").strip() for h in hdrs)
                    p_tables.append({"headers": [] if hide_h else hdrs, "hide_headers": hide_h, "rows": parsed["rows"]})
            except Exception:
                pass

    # Stem figures (deduplicated, never emit empty src)
    print_figures: List[str] = []
    _raw_primary_img = str(q.get("image_url") or "").strip()
    if _raw_primary_img and not _raw_primary_img.lower().startswith("javascript:"):
        print_figures.append(_raw_primary_img)
    for f in (q.get("figures") or []):
        if str(f.get("figure_role") or "question").lower() in ("question", "stem", "diagram", "passage"):
            fu = str(f.get("image_url") or "").strip()
            if fu and not fu.lower().startswith("javascript:") and fu not in print_figures:
                print_figures.append(fu)
    stem_img = print_figures[0] if print_figures else ""

    # Evaluate question state for student attempt PDF
    if mode == "student_attempt":
        if not sel_set:
            eval_state = "unattempted"
        elif sel_set == corr_set:
            eval_state = "correct"
        else:
            eval_state = "incorrect"
    else:
        eval_state = ""

    opt_figs_map: Dict[str, str] = {}
    for f in (q.get("figures") or []):
        if str(f.get("figure_role") or "").lower() == "option" and f.get("option_key") and f.get("image_url"):
            fk_raw = str(f["option_key"]).strip().upper()
            fk_let = question_bank.normalize_option_key(fk_raw)
            opt_figs_map.setdefault(fk_raw, str(f["image_url"]).strip())
            opt_figs_map.setdefault(fk_let, str(f["image_url"]).strip())

    p_opts: List[Dict[str, Any]] = []
    max_opt_len = 0
    has_opt_img = False
    for o_idx, o in enumerate(raw_opts, start=1):
        ok_raw = str(o.get("option_key") or "").strip().upper()
        ok = question_bank.normalize_option_key(ok_raw, o_idx)
        oen = str(o.get("option_text_en") or "").strip()
        ohi = str(o.get("option_text_hi") or "").strip()
        if print_lang == "bilingual":
            pt = oen or ohi
            pa = ohi if (oen and ohi and ohi != oen) else ""
        elif print_lang == "hi":
            pt = ohi or oen
            pa = ""
        else:
            pt = oen or ohi
            pa = ""
        o_img = str(o.get("image_url") or opt_figs_map.get(ok_raw) or opt_figs_map.get(ok) or "").strip()
        if o_img:
            has_opt_img = True
        max_opt_len = max(max_opt_len, len(pt) + (len(pa) if pa else 0))

        state_cls = ""
        badge = ""
        if mode == "student_attempt":
            is_c = ok in corr_set
            is_m = ok in sel_set
            if is_c and is_m:
                state_cls = "opt-both-correct"
                badge = "✓"
            elif is_m and not is_c:
                state_cls = "opt-marked-wrong"
                badge = "✗"
            elif is_c and eval_state == "incorrect":
                state_cls = "opt-actual-correct"
                badge = "★"
            elif is_c and eval_state == "unattempted":
                state_cls = "opt-unattempted-correct"
                badge = "★"

        p_opts.append({
            "option_key": ok,
            "print_text": pt,
            "print_text_alt": pa,
            "image_url": o_img,
            "state_cls": state_cls,
            "badge": badge,
        })

    if has_opt_img:
        opt_layout = 2
    elif max_opt_len <= 18 and len(p_opts) == 4 and print_lang != "bilingual":
        opt_layout = 4
    elif max_opt_len <= 44:
        opt_layout = 2
    else:
        opt_layout = 1

    pq = {
        "print_no": q_no,
        "print_stem": p_stem,
        "print_stem_alt": p_stem_alt,
        "print_passage": p_passage,
        "print_tables": p_tables,
        "print_stem_img": stem_img,
        "print_figures": print_figures,
        "print_options": p_opts,
        "opt_layout": opt_layout,
        "eval_state": eval_state,
    }
    ak = {
        "q_no": q_no,
        "key": ",".join(sorted(corr_set)) or "—",
        "you": ",".join(sorted(sel_set)) if sel_set else "",
        "eval_state": eval_state,
    }
    return pq, ak


@mocktest_bp.route("/print/<int:test_id>")
def print_test_paper(test_id: int) -> Any:
    """Admin/Teacher printable A4 question paper PDF (1/2 col, split-to-fill, column-wise Answer Key & watermark)."""
    actor, deny = _require_mock_manager()
    if deny:
        return deny

    ec = get_exam_db_connection()
    try:
        trow = ec.execute("SELECT * FROM mock_tests WHERE id = ?", (int(test_id),)).fetchone()
        if not trow:
            flash("Mock test not found.", "danger")
            return redirect(url_for("mocktest.manage_console"))
        tdict = dict(trow)
        if not can_manage_resource(actor["role"], actor["id"], tdict.get("created_by_role"), tdict.get("created_by_id")):
            flash("You do not have permission to print another instructor's mock test paper.", "danger")
            return redirect(url_for("mocktest.manage_console"))
        q_rows = ec.execute(
            """
            SELECT mq.*, mtq.question_order
            FROM mock_test_questions mtq
            JOIN mock_questions mq ON mq.id = mtq.question_id
            WHERE mtq.test_id = ?
            ORDER BY mtq.question_order ASC, mtq.id ASC
            """,
            (int(test_id),),
        ).fetchall()
        q_by_id: Dict[int, Dict[str, Any]] = {}
        ordered_qs: List[Dict[str, Any]] = []
        for qr in q_rows:
            qd = dict(qr)
            qd["options"] = []
            qid = int(qd["id"])
            q_by_id[qid] = qd
            ordered_qs.append(qd)
        if q_by_id:
            qids = list(q_by_id.keys())
            ph = ",".join("?" for _ in qids)
            for o in ec.execute(
                f"SELECT * FROM mock_question_options WHERE question_id IN ({ph}) ORDER BY display_order ASC, id ASC",  # nosec B608
                qids,
            ).fetchall():
                od = dict(o)
                parent_q = q_by_id.get(int(od["question_id"]))
                if parent_q is not None:
                    parent_q["options"].append(od)
        question_bank.hydrate_questions_media(ec, q_by_id, include_solution_figures=False)
    finally:
        ec.close()

    req_lang = (request.args.get("lang") or "").strip().lower()
    if req_lang not in ("hi", "en", "bilingual"):
        has_hi = any(str(q.get("question_text_hi") or "").strip() for q in ordered_qs[:10])
        req_lang = "hi" if has_hi else "en"

    layout = _parse_print_layout_args()
    p_questions: List[Dict[str, Any]] = []
    answer_key: List[Dict[str, Any]] = []
    for idx, qd in enumerate(ordered_qs, start=1):
        pq, ak = _prepare_print_question(qd, idx, req_lang, mode="blank_paper")
        p_questions.append(pq)
        answer_key.append(ak)

    test_meta = {
        "id": int(tdict["id"]),
        "title": tdict.get("title") or "Mock Test",
        "subject": tdict.get("subject") or "Exam",
        "duration_mins": max(1, int(round(float(tdict.get("duration_sec") or 3600) / 60.0))),
        "total_marks": float(tdict.get("total_marks") or 0.0),
        "default_pos_marks": tdict.get("default_pos_marks", 4),
        "default_neg_marks": tdict.get("default_neg_marks", 1),
    }
    return render_template(
        "print/cbt_paper_print.html",
        mode="blank_paper",
        print_lang=req_lang,
        test_meta=test_meta,
        attempt_meta={},
        summary={},
        questions=p_questions,
        answer_key=answer_key,
        answer_key_bands=_chunk_answer_key_bands(answer_key, per_col=layout["ak_rows"], cols_per_band=5),
        **layout,
    )


@mocktest_bp.route("/result/<attempt_uid>/print")
def print_attempt_paper(attempt_uid: str) -> Any:
    """Student/Guest/Admin color-coded self-evaluation attempted paper PDF + column-wise Answer Key page."""
    actor, deny = _require_authenticated_user()
    if deny:
        return deny
    back_tests_url = url_for("mocktest.guest_exam_tests") if actor.get("is_guest") else url_for("mocktest.student_dashboard")
    data, err, _code = analytics.get_attempt_result_and_review(attempt_uid, actor["role"], actor["id"])
    if err or not data:
        flash(err or "Result not available for printing.", "danger")
        return redirect(back_tests_url)
    if data.get("result_hidden") and actor.get("role") not in ("admin", "teacher"):
        flash("Results for this test are not yet released for printing.", "warning")
        return redirect(back_tests_url)
    hide_key_for_user = (not data.get("explanations_visible", True)) and actor.get("role") not in ("admin", "teacher")

    req_lang = (request.args.get("lang") or "").strip().lower()
    if req_lang not in ("hi", "en", "bilingual"):
        req_lang = "hi" if str(data.get("selected_lang") or "").lower() == "hi" else "en"

    review_qs = list(data.get("questions_review") or [])
    fallback_title = str(data.get("test_title") or "").strip()
    fallback_subject = str(data.get("test_subject") or data.get("subject") or "").strip()
    fallback_dur_sec = float(data.get("duration_sec") or 0)
    fallback_pos = data.get("default_pos_marks")
    fallback_neg = data.get("default_neg_marks")
    fallback_adm = str(data.get("candidate_admission_no") or "").strip()

    if not review_qs or not fallback_title:
        ec = get_exam_db_connection()
        try:
            att_row = ec.execute(
                "SELECT id, test_id, candidate_admission_no FROM mock_test_attempts WHERE attempt_uid = ?",
                (attempt_uid,),
            ).fetchone()
            if att_row:
                if not fallback_adm:
                    fallback_adm = str(att_row["candidate_admission_no"] or "").strip()
                trow = ec.execute("SELECT * FROM mock_tests WHERE id = ?", (int(att_row["test_id"]),)).fetchone()
                if trow:
                    td = dict(trow)
                    if not fallback_title:
                        fallback_title = str(td.get("title") or "Mock Test")
                    if not fallback_subject:
                        fallback_subject = str(td.get("subject") or "Exam")
                    if not fallback_dur_sec:
                        fallback_dur_sec = float(td.get("duration_sec") or 3600)
                    if fallback_pos is None:
                        fallback_pos = td.get("default_pos_marks", 4)
                    if fallback_neg is None:
                        fallback_neg = td.get("default_neg_marks", 1)
                if not review_qs:
                    ans_map: Dict[int, List[str]] = {}
                    for ar in ec.execute(
                        "SELECT question_id, selected_options_json FROM mock_test_answers WHERE attempt_id = ?",
                        (int(att_row["id"]),),
                    ).fetchall():
                        try:
                            sel = json.loads(ar["selected_options_json"] or "[]")
                        except Exception:
                            sel = []
                        ans_map[int(ar["question_id"])] = [str(x) for x in sel] if isinstance(sel, list) else []
                    q_rows = ec.execute(
                        """
                        SELECT mq.*, mtq.question_order
                        FROM mock_test_questions mtq
                        JOIN mock_questions mq ON mq.id = mtq.question_id
                        WHERE mtq.test_id = ?
                        ORDER BY mtq.question_order ASC, mtq.id ASC
                        """,
                        (int(att_row["test_id"]),),
                    ).fetchall()
                    q_by_id: Dict[int, Dict[str, Any]] = {}
                    for idx, qr in enumerate(q_rows, start=1):
                        qd = dict(qr)
                        qid = int(qd["id"])
                        qd["number"] = idx
                        qd["options"] = [
                            dict(o)
                            for o in ec.execute(
                                "SELECT * FROM mock_question_options WHERE question_id = ? ORDER BY display_order ASC, id ASC",
                                (qid,),
                            ).fetchall()
                        ]
                        qd["selected_options"] = ans_map.get(qid, [])
                        q_by_id[qid] = qd
                        review_qs.append(qd)
                    question_bank.hydrate_questions_media(ec, q_by_id, include_solution_figures=False)
        finally:
            ec.close()

    layout = _parse_print_layout_args()
    p_questions: List[Dict[str, Any]] = []
    answer_key: List[Dict[str, Any]] = []
    for idx, qr in enumerate(review_qs, start=1):
        pq, ak = _prepare_print_question(
            qr,
            int(qr.get("number") or idx),
            req_lang,
            selected_keys=qr.get("selected_options") or [],
            mode=("blank_paper" if hide_key_for_user else "student_attempt"),
        )
        if hide_key_for_user:
            ak = {"q_no": int(qr.get("number") or idx), "key": "—", "you": ",".join(sorted(qr.get("selected_options") or [])), "eval_state": "hidden"}
        p_questions.append(pq)
        answer_key.append(ak)

    summary = data.get("summary") or {}
    test_meta = {
        "id": int(data.get("test_id") or 0),
        "title": fallback_title or "Mock Test",
        "subject": fallback_subject or "Exam",
        "duration_mins": max(1, int(round((fallback_dur_sec or 3600) / 60.0))),
        "total_marks": float(summary.get("max_marks") or 0.0),
        "default_pos_marks": fallback_pos if fallback_pos is not None else 4,
        "default_neg_marks": fallback_neg if fallback_neg is not None else 1,
    }
    attempt_meta = {
        "attempt_uid": data.get("attempt_uid"),
        "attempt_number": data.get("attempt_number", 1),
        "candidate_name": data.get("candidate_name") or "Candidate",
        "candidate_admission_no": fallback_adm,
    }
    return render_template(
        "print/cbt_paper_print.html",
        mode="student_attempt",
        print_lang=req_lang,
        test_meta=test_meta,
        attempt_meta=attempt_meta,
        summary=summary,
        questions=p_questions,
        answer_key=answer_key,
        answer_key_bands=_chunk_answer_key_bands(answer_key, per_col=layout["ak_rows"], cols_per_band=5),
        **layout,
    )


# ------------------------------------------------------------------------------
# JSON APIs: Question Bank Management
# ------------------------------------------------------------------------------
@mocktest_bp.route("/api/questions", methods=["GET", "POST"])
def api_questions() -> Any:
    actor, deny = _require_mock_manager()
    if deny:
        return deny
    if request.method == "GET":
        res = question_bank.list_questions(
            subject=(request.args.get("subject") or "").strip(),
            topic=(request.args.get("topic") or "").strip(),
            chapter=(request.args.get("chapter") or "").strip(),
            difficulty=(request.args.get("difficulty") or "").strip(),
            status=(request.args.get("status") or "").strip(),
            tag=(request.args.get("tag") or "").strip(),
            search=(request.args.get("q") or "").strip(),
            owner_role="" if actor["role"] == "admin" else "teacher",
            owner_id=None if actor["role"] == "admin" else actor["id"],
            page=request.args.get("page", 1, type=int) or 1,
            per_page=request.args.get("per_page", 20, type=int) or 20,
            include_answers=True,
        )
        return jsonify({"ok": True, "data": res, "error": None})

    body = request.get_json(silent=True) or {}
    q, err = question_bank.create_question(body, actor["role"], actor["id"])
    if err or not q:
        return jsonify({"ok": False, "data": None, "error": err or "Invalid question payload."}), 400
    log_structured_event("mock_question_created", actor["role"], actor["id"], {"question_id": q["id"]})
    return jsonify({"ok": True, "data": q, "error": None}), 201


@mocktest_bp.route("/api/questions/<int:question_id>", methods=["GET", "PUT", "DELETE"])
def api_question_detail(question_id: int) -> Any:
    actor, deny = _require_mock_manager()
    if deny:
        return deny
    if request.method == "GET":
        q = question_bank.get_question(question_id, include_answers=True)
        if not q:
            return jsonify({"ok": False, "error": "Question not found."}), 404
        if actor["role"] == "teacher" and (q.get("created_by_role") != "teacher" or int(q.get("created_by_id") or 0) != actor["id"]):
            return jsonify({"ok": False, "error": "Permission denied."}), 403
        return jsonify({"ok": True, "data": q, "error": None})
    if request.method == "PUT":
        body = request.get_json(silent=True) or {}
        q, err = question_bank.update_question(question_id, body, actor["role"], actor["id"])
        if err or not q:
            return jsonify({"ok": False, "error": err or "Update failed."}), 403 if "permission" in (err or "").lower() else 400
        return jsonify({"ok": True, "data": q, "error": None})
    ok, msg = question_bank.delete_question(question_id, actor["role"], actor["id"])
    if not ok:
        return jsonify({"ok": False, "error": msg}), 403 if "permission" in msg.lower() else 400
    return jsonify({"ok": True, "data": {"message": msg}, "error": None})


@mocktest_bp.route("/api/questions/<int:question_id>/duplicate", methods=["POST"])
def api_question_duplicate(question_id: int) -> Any:
    actor, deny = _require_mock_manager()
    if deny:
        return deny
    q, err = question_bank.duplicate_question(question_id, actor["role"], actor["id"])
    if err or not q:
        return jsonify({"ok": False, "error": err or "Duplicate failed."}), 403 if "permission" in (err or "").lower() else 400
    return jsonify({"ok": True, "data": q, "error": None}), 201


@mocktest_bp.route("/api/questions/import", methods=["POST"])
def api_questions_import() -> Any:
    actor, deny = _require_mock_manager()
    if deny:
        return deny
    if is_rate_limited("mock_q_import", max_attempts=30, window_sec=300):
        return jsonify({"ok": False, "error": "Too many import requests. Please wait."}), 429

    fmt = (request.form.get("format") or request.args.get("format") or "").strip().lower()
    body: Dict[str, Any] = {}
    if "file" in request.files and request.files["file"].filename:
        f = request.files["file"]
        fname = (f.filename or "").lower()
        raw = f.read(5 * 1024 * 1024 + 1)
        if len(raw) > 5 * 1024 * 1024:
            return jsonify({"ok": False, "error": "Import file exceeds 5 MB limit."}), 400
        if fname.endswith(".xlsx") or fmt == "xlsx":
            if not raw.startswith(b"PK\x03\x04"):
                return jsonify({"ok": False, "error": "Invalid Excel (.xlsx) file signature."}), 400
            res = importers.import_questions_excel(raw, actor["role"], actor["id"])
        elif fname.endswith((".html", ".htm")) or fmt == "html":
            res = importers.import_questions_html(raw.decode("utf-8", errors="replace"), actor["role"], actor["id"])
        elif fname.endswith(".json") or fmt == "json":
            res = importers.import_questions_json(raw.decode("utf-8", errors="replace"), actor["role"], actor["id"])
        else:
            res = importers.import_questions_csv(raw.decode("utf-8", errors="replace"), actor["role"], actor["id"])
        attach_mode = (request.form.get("attach_mode") or "none").strip().lower()
        attach_test_id = (request.form.get("attach_test_id") or "").strip()
        new_test_title = (request.form.get("new_test_title") or "").strip()
        new_test_duration_mins = request.form.get("new_test_duration_mins", type=int)
        new_test_status = (request.form.get("new_test_status") or "draft").strip().lower()
    else:
        body = request.get_json(silent=True) or {}
        raw_text = str(request.form.get("raw_text") or body.get("content") or body.get("raw_text") or "")
        fmt = fmt or str(body.get("format") or "auto").lower()
        if fmt == "csv":
            res = importers.import_questions_csv(raw_text, actor["role"], actor["id"])
        elif fmt == "html":
            res = importers.import_questions_html(raw_text, actor["role"], actor["id"])
        else:
            content = raw_text if raw_text.strip() else json.dumps(body.get("questions") or [])
            res = importers.import_questions_json(content, actor["role"], actor["id"])
        attach_mode = str(request.form.get("attach_mode") or body.get("attach_mode") or "none").strip().lower()
        attach_test_id = str(request.form.get("attach_test_id") or body.get("attach_test_id") or "").strip()
        new_test_title = str(request.form.get("new_test_title") or body.get("new_test_title") or "").strip()
        new_test_duration_mins = request.form.get("new_test_duration_mins", type=int) or body.get("new_test_duration_mins")
        new_test_status = str(request.form.get("new_test_status") or body.get("new_test_status") or "draft").strip().lower()

    # Optional direct attachment to an existing or newly created mock test
    created_ids = res.get("created_ids") or []
    paper_meta = res.get("paper_meta") or {}
    if created_ids and attach_mode == "existing" and attach_test_id.isdigit():
        t_obj, t_err = test_manager.attach_questions_to_test(int(attach_test_id), created_ids, actor["role"], actor["id"])
        if t_obj and not t_err:
            res["attached_test_id"] = int(t_obj["id"])
            res["attached_test_title"] = str(t_obj["title"])
        elif t_err:
            res["attach_error"] = t_err
    elif created_ids and attach_mode == "new":
        t_title = new_test_title or str(paper_meta.get("title") or "").strip() or "Imported Test Paper"
        try:
            t_dur = int(new_test_duration_mins or paper_meta.get("duration_mins") or 60)
        except Exception:
            t_dur = 60
        t_pos = float(paper_meta.get("default_pos_marks") if paper_meta.get("default_pos_marks") is not None else 4.0)
        t_neg = float(paper_meta.get("default_neg_marks") if paper_meta.get("default_neg_marks") is not None else 1.0)
        t_status = "published" if new_test_status == "published" else "draft"
        t_obj, t_err = test_manager.create_test(
            {
                "title": t_title,
                "subject": str(paper_meta.get("subject") or "General"),
                "duration_mins": max(5, min(600, t_dur)),
                "default_pos_marks": t_pos,
                "default_neg_marks": t_neg,
                "negative_marking_enabled": t_neg > 0,
                "status": t_status,
                "question_ids": created_ids,
            },
            actor["role"],
            actor["id"],
            actor["name"],
        )
        if t_obj and not t_err:
            res["attached_test_id"] = int(t_obj["id"])
            res["attached_test_title"] = str(t_obj["title"])
        elif t_err:
            res["attach_error"] = t_err

    log_structured_event(
        "mock_questions_imported",
        actor["role"],
        actor["id"],
        {
            "imported": res["imported_count"],
            "failed": res["failed_count"],
            "ai_explanations": res.get("ai_explanation_count", 0),
            "tables": res.get("table_count", 0),
        },
    )
    return jsonify({"ok": True, "data": res, "error": None})


@mocktest_bp.route("/api/questions/sample-json")
def api_questions_sample_json() -> Any:
    actor, deny = _require_mock_manager()
    if deny:
        return deny
    data = importers.build_sample_paper_json()
    return Response(data, mimetype="application/json", headers={"Content-Disposition": "attachment; filename=sample_ai_paper.json"})


@mocktest_bp.route("/api/questions/export")
def api_questions_export() -> Any:
    actor, deny = _require_mock_manager()
    if deny:
        return deny
    fmt = (request.args.get("format") or "json").strip().lower()
    filters = {
        "subject": (request.args.get("subject") or "").strip(),
        "topic": (request.args.get("topic") or "").strip(),
        "difficulty": (request.args.get("difficulty") or "").strip(),
        "owner_role": "" if actor["role"] == "admin" else "teacher",
        "owner_id": None if actor["role"] == "admin" else actor["id"],
    }
    if fmt == "csv":
        data = importers.export_questions_csv(filters)
        return Response(data, mimetype="text/csv", headers={"Content-Disposition": "attachment; filename=question_bank.csv"})
    data = importers.export_questions_json(filters)
    return Response(data, mimetype="application/json", headers={"Content-Disposition": "attachment; filename=question_bank.json"})


@mocktest_bp.route("/api/categories", methods=["GET", "POST"])
def api_categories() -> Any:
    actor, deny = _require_mock_manager()
    if deny:
        return deny
    if request.method == "GET":
        return jsonify({"ok": True, "data": {"categories": test_manager.list_categories(include_counts=True)}, "error": None})
    body = request.get_json(silent=True) or request.form
    cat, err = test_manager.create_category(
        str(body.get("name_en") or body.get("name") or ""),
        name_hi=str(body.get("name_hi") or ""),
        code=str(body.get("code") or ""),
        description=str(body.get("description") or ""),
    )
    if err or not cat:
        return jsonify({"ok": False, "error": err or "Could not create category."}), 400
    return jsonify({"ok": True, "data": cat, "categories": test_manager.list_categories(include_counts=True), "error": None}), 201


@mocktest_bp.route("/api/tests/parse-preview", methods=["POST"])
@mocktest_bp.route("/api/tests/parse-file", methods=["POST"])
def api_parse_test_preview() -> Any:
    """Zero-DB-write staged parser for JSON/HTML/CSV/XLSX question papers so Admin can edit before seeding."""
    actor, deny = _require_mock_manager()
    if deny:
        return deny
    if is_rate_limited("mock_test_parse_preview", max_attempts=60, window_sec=300):
        return jsonify({"ok": False, "error": "Too many parse requests. Please wait."}), 429

    f = request.files.get("file") or request.files.get("paper_file")
    if f and f.filename:
        fname = (f.filename or "").strip()[:140]
        raw = f.read(8 * 1024 * 1024 + 1)
        if len(raw) > 8 * 1024 * 1024:
            return jsonify({"ok": False, "error": "Uploaded question paper file exceeds 8 MB limit."}), 400
        fmt = (request.form.get("format") or request.args.get("format") or "").strip().lower()
        parsed = importers.parse_paper_for_preview(raw, filename=fname, fmt=fmt)
    else:
        body = request.get_json(silent=True) or {}
        raw_text = body.get("json_text") or body.get("content") or body.get("raw_text") or request.form.get("json_text") or ""
        fname = str(body.get("filename") or request.form.get("filename") or "paper.json").strip()[:140]
        fmt = str(body.get("format") or request.form.get("format") or "").strip().lower()
        if not raw_text and isinstance(body, dict) and "questions" in body:
            raw_text = json.dumps(body, ensure_ascii=False)
        if not raw_text:
            return jsonify({"ok": False, "error": "Please upload a file or provide json_text."}), 400
        parsed = importers.parse_paper_for_preview(str(raw_text), filename=fname, fmt=fmt)

    if not parsed.get("ok"):
        return jsonify({
            "ok": False,
            "error": parsed.get("error") or "Failed to parse question paper.",
            "warnings": parsed.get("warnings") or [],
        }), 400

    # Read-only category hint lookup (ZERO DB WRITES)
    paper_meta = dict(parsed["paper_meta"])
    if not paper_meta.get("category_id") and paper_meta.get("exam_category"):
        econn = get_exam_db_connection()
        try:
            hint = str(paper_meta["exam_category"]).strip()
            crow = econn.execute(
                "SELECT id FROM exam_categories WHERE UPPER(code) = UPPER(?) OR LOWER(name_en) = LOWER(?) OR LOWER(name_en) LIKE LOWER(?) LIMIT 1",
                (hint, hint, f"%{hint}%"),
            ).fetchone()
            if crow:
                paper_meta["category_id"] = int(crow["id"])
        finally:
            econn.close()

    return jsonify({
        "ok": True,
        "paper_meta": paper_meta,
        "questions": parsed["questions"],
        "warnings": parsed.get("warnings") or [],
        "stats": parsed.get("stats") or {},
        "filename": parsed.get("filename") or fname,
        "data": {
            "paper_meta": paper_meta,
            "questions": parsed["questions"],
            "warnings": parsed.get("warnings") or [],
            "stats": parsed.get("stats") or {},
        },
        "error": None,
    }), 200


@mocktest_bp.route("/api/tests/seed-from-preview", methods=["POST"])
@mocktest_bp.route("/api/tests/commit-staged", methods=["POST"])
def api_seed_test_from_preview() -> Any:
    """Atomically seed an edited preview configuration and questions list into the Exam DB in ONE transaction."""
    actor, deny = _require_mock_manager()
    if deny:
        return deny
    if is_rate_limited("mock_test_seed_file", max_attempts=30, window_sec=300):
        return jsonify({"ok": False, "error": "Too many seed requests. Please wait."}), 429

    body = request.get_json(silent=True) or {}
    config = body.get("config") or body.get("paper_meta") or {}
    questions = body.get("questions")
    source_filename = str(body.get("source_filename") or (config.get("source_filename") if isinstance(config, dict) else "") or "").strip()[:140]
    if not isinstance(questions, list) or len(questions) == 0:
        return jsonify({"ok": False, "error": "At least one question is required to seed a mock test."}), 400

    t, err, import_res = test_manager.seed_test_from_preview(
        config if isinstance(config, dict) else {},
        questions,
        actor["role"],
        actor["id"],
        actor_name=actor["name"],
        source_filename=source_filename,
        allow_empty_questions=False,
    )
    if err or not t:
        return jsonify({"ok": False, "error": err or "Could not seed mock test.", "import_result": import_res}), 400

    log_structured_event(
        "mock_test_seeded_from_preview",
        actor["role"],
        actor["id"],
        {"test_id": t["id"], "seeded_questions": import_res.get("imported_count", 0)},
    )
    record_audit_event(
        "mock_test_seeded_from_preview",
        actor_role=actor["role"],
        actor_id=actor["id"],
        actor_name=actor["name"],
        target_type="mock_test",
        target_id=t["id"],
        summary=f"Seeded mock test #{t['id']} ({t['title']}) with {import_res.get('imported_count', 0)} questions",
        metadata={"test_id": t["id"], "imported_count": import_res.get("imported_count", 0)},
    )
    return jsonify({"ok": True, "data": t, "test": t, "import_result": import_res, "error": None}), 201


@mocktest_bp.route("/api/tests/create-from-file", methods=["POST"])
def api_create_test_from_file() -> Any:
    """Create a categorized Mock Test while atomically seeding all questions, options, tables & figures from an uploaded JSON/HTML/CSV/XLSX file."""
    actor, deny = _require_mock_manager()
    if deny:
        return deny
    if is_rate_limited("mock_test_seed_file", max_attempts=30, window_sec=300):
        return jsonify({"ok": False, "error": "Too many upload requests. Please wait."}), 429

    f = request.files.get("paper_file") or request.files.get("file")
    source_fname = ""
    paper_meta: Dict[str, Any] = {}
    parsed_questions: list[Dict[str, Any]] = []
    has_file = bool(f and f.filename)
    if has_file:
        source_fname = (f.filename or "").strip()[:140]
        raw = f.read(8 * 1024 * 1024 + 1)
        if len(raw) > 8 * 1024 * 1024:
            return jsonify({"ok": False, "error": "Uploaded question paper file exceeds 8 MB limit."}), 400
        parsed = importers.parse_paper_for_preview(raw, filename=source_fname)
        if not parsed.get("ok") or not parsed.get("questions"):
            return jsonify({
                "ok": False,
                "error": f"Question paper import failed: {parsed.get('error') or 'No valid questions found in uploaded file.'}",
                "import_result": {"imported_count": 0, "failed_count": 1, "created_ids": [], "errors": [{"row": 0, "error": parsed.get("error") or ""}]},
            }), 400
        paper_meta = dict(parsed.get("paper_meta") or {})
        parsed_questions = list(parsed.get("questions") or [])

    form = request.form
    manual_qids = [int(x.strip()) for x in str(form.get("question_ids") or "").split(",") if x.strip().isdigit() and int(x.strip()) > 0]
    raw_title = (form.get("title") or paper_meta.get("title") or "").strip()
    raw_cat_id = (form.get("category_id") or "").strip()
    raw_cat_new = (form.get("new_category_name") or "").strip()
    cat_id_val: Optional[int] = int(raw_cat_id) if raw_cat_id.isdigit() else paper_meta.get("category_id")

    def _cb(name: str, default: bool = False) -> bool:
        val = form.get(name)
        if val is None:
            return default
        return str(val).strip().lower() in ("1", "true", "on", "yes")

    status_req = (form.get("status") or "draft").strip().lower()
    if status_req == "published" and not parsed_questions and not manual_qids:
        status_req = "draft"

    payload: Dict[str, Any] = {
        "title": raw_title,
        "description": (form.get("description") or paper_meta.get("subtitle") or "").strip(),
        "category_id": cat_id_val,
        "new_category_name": raw_cat_new,
        "category_code": str(form.get("category_code") or paper_meta.get("exam_category") or ""),
        "subject": (form.get("subject") or paper_meta.get("subject") or "General").strip(),
        "test_type": (form.get("test_type") or paper_meta.get("test_type") or "full_length").strip(),
        "ui_mode": (form.get("ui_mode") or paper_meta.get("ui_mode") or "standard").strip(),
        "strict_section_order": _cb("strict_section_order", bool(paper_meta.get("strict_section_order", False))),
        "default_lang": (form.get("default_lang") or paper_meta.get("default_lang") or "en").strip(),
        "duration_mins": int(form.get("duration_mins") or paper_meta.get("duration_mins") or 60),
        "per_question_time_limit_sec": int(form.get("per_question_time_limit_sec") or 0),
        "max_attempts": int(form.get("max_attempts") or 0),
        "default_pos_marks": float(form.get("default_pos_marks") if form.get("default_pos_marks") not in (None, "") else (paper_meta.get("default_pos_marks") or 4.0)),
        "default_neg_marks": float(form.get("default_neg_marks") if form.get("default_neg_marks") not in (None, "") else (paper_meta.get("default_neg_marks") or 1.0)),
        "passing_marks": float(form.get("passing_marks") or paper_meta.get("passing_marks") or 0.0),
        "result_visibility": (form.get("result_visibility") or "immediate").strip(),
        "explanation_visibility": (form.get("explanation_visibility") or "immediate").strip(),
        "negative_marking_enabled": _cb("negative_marking_enabled", True),
        "randomize_questions": _cb("randomize_questions", False),
        "randomize_options": _cb("randomize_options", False),
        "allow_pause": _cb("allow_pause", True),
        "allow_resume": _cb("allow_resume", True),
        "auto_submit_on_timeout": _cb("auto_submit_on_timeout", True),
        "instructions": (form.get("instructions") or paper_meta.get("instructions") or "").strip(),
        "instructions_hi": (form.get("instructions_hi") or paper_meta.get("instructions_hi") or "").strip(),
        "syllabus": paper_meta.get("syllabus"),
        "sections": paper_meta.get("sections") or [],
        "status": status_req,
    }

    t, err, import_res = test_manager.seed_test_from_preview(
        payload,
        parsed_questions,
        actor["role"],
        actor["id"],
        actor_name=actor["name"],
        source_filename=source_fname,
        existing_question_ids=manual_qids,
        allow_empty_questions=(not has_file),
    )
    if err or not t:
        return jsonify({"ok": False, "error": err or "Could not create test.", "import_result": import_res}), 400

    log_structured_event(
        "mock_test_created_from_file",
        actor["role"],
        actor["id"],
        {"test_id": t["id"], "seeded_questions": import_res.get("imported_count", 0), "category_id": t.get("category_id")},
    )
    return jsonify({"ok": True, "data": t, "import_result": import_res, "error": None}), 201


# ------------------------------------------------------------------------------
# JSON APIs: Test Management
# ------------------------------------------------------------------------------
@mocktest_bp.route("/api/tests", methods=["GET", "POST"])
def api_tests() -> Any:
    actor, deny = _require_mock_manager()
    if deny:
        return deny
    if request.method == "GET":
        tests = test_manager.list_tests_for_manager(actor["role"], actor["id"], status=(request.args.get("status") or "").strip())
        return jsonify({"ok": True, "data": {"tests": tests}, "error": None})
    body = request.get_json(silent=True) or {}
    t, err = test_manager.create_test(body, actor["role"], actor["id"], actor["name"])
    if err or not t:
        return jsonify({"ok": False, "error": err or "Could not create test."}), 400
    log_structured_event("mock_test_created", actor["role"], actor["id"], {"test_id": t["id"], "title": t["title"]})
    return jsonify({"ok": True, "data": t, "error": None}), 201


@mocktest_bp.route("/api/tests/<int:test_id>", methods=["GET", "PUT", "DELETE"])
def api_test_detail(test_id: int) -> Any:
    if request.method == "DELETE":
        actor, deny = _require_admin_only()
        if deny:
            return deny
        raw_purge = request.args.get("purge_orphan_questions")
        purge_orphans = True if raw_purge is None else str(raw_purge).strip().lower() not in ("0", "false", "no")
        res, err, code = test_manager.delete_test(
            test_id,
            actor["role"],
            actor["id"],
            purge_orphan_questions=purge_orphans,
        )
        if err or not res:
            return jsonify({"ok": False, "error": err or "Delete failed."}), code
        log_structured_event("mock_test_deleted", actor["role"], actor["id"], {"test_id": test_id, "counts": res["counts"]})
        record_audit_event(
            "mock_test_deleted",
            actor_role=actor["role"],
            actor_id=actor["id"],
            actor_name=actor["name"],
            target_type="mock_test",
            target_id=test_id,
            summary=f"Hard-deleted mock test #{test_id}: {res.get('deleted_title', '')}",
            metadata={
                "deleted_test_id": test_id,
                "purge_orphan_questions": purge_orphans,
                "counts": res.get("counts") or {},
            },
        )
        return jsonify({
            "ok": True,
            "deleted_test_id": int(test_id),
            "counts": res["counts"],
            "data": res,
            "error": None,
        }), 200

    actor, deny = _require_mock_manager()
    if deny:
        return deny
    if request.method == "GET":
        t = test_manager.get_test(test_id, include_questions=True, include_answers=True)
        if not t:
            return jsonify({"ok": False, "error": "Mock test not found."}), 404
        if actor["role"] == "teacher" and (t.get("created_by_role") != "teacher" or int(t.get("created_by_id") or 0) != actor["id"]):
            return jsonify({"ok": False, "error": "Permission denied."}), 403
        return jsonify({"ok": True, "data": t, "error": None})
    body = request.get_json(silent=True) or {}
    t, err = test_manager.update_test(test_id, body, actor["role"], actor["id"])
    if err or not t:
        return jsonify({"ok": False, "error": err or "Update failed."}), 403 if "permission" in (err or "").lower() else 400
    return jsonify({"ok": True, "data": t, "error": None})


@mocktest_bp.route("/api/tests/<int:test_id>/questions/<int:question_id>", methods=["DELETE"])
def api_remove_test_question(test_id: int, question_id: int) -> Any:
    actor, deny = _require_mock_manager()
    if deny:
        return deny
    delete_if_orphan = str(request.args.get("delete_if_orphan") or "0").strip().lower() in ("1", "true", "yes")
    res, err, code = test_manager.remove_question_from_test(
        test_id,
        question_id,
        actor["role"],
        actor["id"],
        delete_if_orphan=delete_if_orphan,
    )
    if err or not res:
        return jsonify({"ok": False, "error": err or "Could not remove question."}), code
    log_structured_event(
        "mock_test_question_removed",
        actor["role"],
        actor["id"],
        {"test_id": test_id, "question_id": question_id, "orphan_deleted": res["orphan_deleted"]},
    )
    record_audit_event(
        "mock_test_question_removed",
        actor_role=actor["role"],
        actor_id=actor["id"],
        actor_name=actor["name"],
        target_type="mock_test",
        target_id=test_id,
        summary=f"Removed question #{question_id} from mock test #{test_id}",
        metadata={"test_id": test_id, "question_id": question_id, "orphan_deleted": res["orphan_deleted"]},
    )
    return jsonify({
        "ok": True,
        "test_id": int(test_id),
        "question_id": int(question_id),
        "total_questions": int(res["total_questions"]),
        "total_marks": float(res["total_marks"]),
        "orphan_deleted": bool(res["orphan_deleted"]),
        "data": res,
        "error": None,
    }), 200


@mocktest_bp.route("/api/tests/<int:test_id>/syllabus")
def api_test_syllabus(test_id: int) -> Any:
    actor = _get_current_actor()
    syl = test_manager.get_test_syllabus(test_id)
    if not syl:
        return jsonify({"ok": False, "error": "Mock test not found."}), 404
    if syl.get("status") not in ("published", "scheduled"):
        if not actor or actor["role"] not in ("admin", "teacher"):
            return jsonify({"ok": False, "error": "Syllabus is not available for unpublished tests."}), 403
        if actor["role"] == "teacher" and (
            syl.get("created_by_role") != "teacher" or int(syl.get("created_by_id") or 0) != actor["id"]
        ):
            return jsonify({"ok": False, "error": "Permission denied."}), 403
    public_syl = {k: v for k, v in syl.items() if k not in ("created_by_role", "created_by_id")}
    return jsonify({
        "ok": True,
        "test_id": public_syl["test_id"],
        "title": public_syl["title"],
        "duration_mins": public_syl["duration_mins"],
        "total_questions": public_syl["total_questions"],
        "total_marks": public_syl["total_marks"],
        "pos_marks": public_syl["pos_marks"],
        "neg_marks": public_syl["neg_marks"],
        "sections": public_syl["sections"],
        "subjects": public_syl["subjects"],
        "topics": public_syl["topics"],
        "syllabus": public_syl.get("syllabus"),
        "data": public_syl,
        "error": None,
    }), 200


@mocktest_bp.route("/api/tests/<int:test_id>/status", methods=["POST"])
def api_test_status(test_id: int) -> Any:
    actor, deny = _require_mock_manager()
    if deny:
        return deny
    body = request.get_json(silent=True) or {}
    new_status = str(body.get("status") or request.form.get("status") or "").strip().lower()
    t, err = test_manager.set_test_status(test_id, new_status, actor["role"], actor["id"])
    if err or not t:
        return jsonify({"ok": False, "error": err or "Status update failed."}), 403 if "permission" in (err or "").lower() else 400
    return jsonify({"ok": True, "data": t, "error": None})


@mocktest_bp.route("/api/tests/<int:test_id>/duplicate", methods=["POST"])
def api_test_duplicate(test_id: int) -> Any:
    actor, deny = _require_mock_manager()
    if deny:
        return deny
    t, err = test_manager.duplicate_test(test_id, actor["role"], actor["id"], actor["name"])
    if err or not t:
        return jsonify({"ok": False, "error": err or "Duplicate failed."}), 403 if "permission" in (err or "").lower() else 400
    return jsonify({"ok": True, "data": t, "error": None}), 201


@mocktest_bp.route("/api/tests/<int:test_id>/analytics")
def api_test_analytics(test_id: int) -> Any:
    actor, deny = _require_mock_manager()
    if deny:
        return deny
    data, err, code = analytics.get_test_analytics_for_manager(test_id, actor["role"], actor["id"])
    if err:
        return jsonify({"ok": False, "error": err}), code
    return jsonify({"ok": True, "data": data, "error": None})


# ------------------------------------------------------------------------------
# JSON APIs: Examination Runtime (Start, State, Visit, Answer, Pause, Resume, Submit)
# ------------------------------------------------------------------------------
@mocktest_bp.route("/api/tests/<int:test_id>/start", methods=["POST"])
def api_start_attempt(test_id: int) -> Any:
    actor, deny = _require_authenticated_user()
    if deny:
        return deny
    exam_engine.purge_expired_guest_paused_attempts()
    body = request.get_json(silent=True) or {}
    practice_from = (body.get("practice_incorrect_from") or "").strip() or None
    chosen_lang = (body.get("selected_lang") or "").strip().lower() or None
    state, err, code = exam_engine.start_attempt(
        test_id,
        actor["role"],
        actor["id"],
        actor["name"],
        practice_incorrect_from_attempt_uid=practice_from,
        selected_lang=chosen_lang,
        is_guest_access=bool(actor.get("is_guest")),
        guest_session_uid=str(actor.get("guest_session_uid") or ""),
        candidate_admission_no=str(actor.get("admission_number") or ""),
    )
    if err:
        return jsonify({"ok": False, "error": err}), code
    return jsonify({"ok": True, "data": state, "error": None}), code


@mocktest_bp.route("/api/attempts/<attempt_uid>/state")
def api_attempt_state(attempt_uid: str) -> Any:
    actor, deny = _require_authenticated_user()
    if deny:
        return deny
    claim = request.args.get("claim_tab") == "1"
    state, err, code = exam_engine.get_attempt_state(attempt_uid, actor["role"], actor["id"], claim_tab=claim)
    if err:
        if code == 410 or (isinstance(state, dict) and state.get("expired")):
            return jsonify({"ok": False, "expired": True, "error": err}), 410
        return jsonify({"ok": False, "error": err}), code
    return jsonify({"ok": True, "data": state, "error": None})


@mocktest_bp.route("/api/attempts/<attempt_uid>/visit", methods=["POST"])
def api_attempt_visit(attempt_uid: str) -> Any:
    actor, deny = _require_authenticated_user()
    if deny:
        return deny
    body = request.get_json(silent=True) or {}
    qid = body.get("question_id")
    if not qid:
        return jsonify({"ok": False, "error": "question_id is required."}), 400
    data, err, code = exam_engine.visit_question(
        attempt_uid,
        actor["role"],
        actor["id"],
        int(qid),
        question_index=body.get("question_index"),
        previous_question_id=body.get("previous_question_id"),
        previous_delta_sec=body.get("previous_delta_sec"),
        tab_token=str(body.get("tab_token") or ""),
    )
    if err:
        return jsonify({"ok": False, "error": err}), code
    return jsonify({"ok": True, "data": data, "error": None})


@mocktest_bp.route("/api/attempts/<attempt_uid>/answer", methods=["POST"])
def api_attempt_answer(attempt_uid: str) -> Any:
    actor, deny = _require_authenticated_user()
    if deny:
        return deny
    body = request.get_json(silent=True) or {}
    qid = body.get("question_id")
    if not qid:
        return jsonify({"ok": False, "error": "question_id is required."}), 400
    selected_opts = body.get("selected_options")
    selected_opt = body.get("selected_option") if "selected_option" in body else None
    data, err, code = exam_engine.save_answer(
        attempt_uid,
        actor["role"],
        actor["id"],
        int(qid),
        selected_options=selected_opts,
        selected_option=selected_opt,
        numeric_answer=body.get("numeric_answer"),
        text_answer=body.get("text_answer"),
        is_marked_for_review=body.get("is_marked_for_review") if "is_marked_for_review" in body else None,
        clear_response=bool(body.get("clear_response", False)),
        time_spent_delta_sec=body.get("time_spent_delta_sec"),
        current_question_index=body.get("current_question_index"),
        tab_token=str(body.get("tab_token") or ""),
    )
    if err:
        return jsonify({"ok": False, "error": err}), code
    return jsonify({"ok": True, "data": data, "error": None})


@mocktest_bp.route("/api/attempts/<attempt_uid>/submit-section", methods=["POST"])
def api_attempt_submit_section(attempt_uid: str) -> Any:
    actor, deny = _require_authenticated_user()
    if deny:
        return deny
    body = request.get_json(silent=True) or {}
    raw_sid = body.get("section_id")
    if not str(raw_sid or "").isdigit() or int(raw_sid) <= 0:
        return jsonify({"ok": False, "error": "Valid section_id is required."}), 400
    data, err, code = exam_engine.submit_section(
        attempt_uid,
        int(raw_sid),
        actor["role"],
        actor["id"],
        tab_token=str(body.get("tab_token") or ""),
        guest_session_uid=str(actor.get("guest_session_uid") or ""),
    )
    if err:
        if code == 410 or (isinstance(data, dict) and data.get("expired")):
            return jsonify({"ok": False, "expired": True, "error": err}), 410
        return jsonify({"ok": False, "error": err}), code
    return jsonify({
        "ok": True,
        "submitted_sections": data["submitted_sections"],
        "active_section_id": data["active_section_id"],
        "remaining_sec": data["remaining_sec"],
        "section_summary": data["section_summary"],
        "data": data,
        "error": None,
    }), 200


@mocktest_bp.route("/api/attempts/<attempt_uid>/bookmark", methods=["POST"])
def api_attempt_bookmark(attempt_uid: str) -> Any:
    actor, deny = _require_authenticated_user()
    if deny:
        return deny
    body = request.get_json(silent=True) or {}
    raw_qid = body.get("question_id")
    if not str(raw_qid or "").isdigit() or int(raw_qid) <= 0:
        return jsonify({"ok": False, "error": "Valid question_id is required."}), 400
    bm_opt = body.get("bookmarked") if "bookmarked" in body else None
    data, err, code = exam_engine.toggle_bookmark(
        attempt_uid,
        int(raw_qid),
        actor["role"],
        actor["id"],
        bookmarked=bm_opt,
        guest_session_uid=str(actor.get("guest_session_uid") or ""),
    )
    if err or not data:
        return jsonify({"ok": False, "error": err or "Could not update bookmark."}), code
    return jsonify({
        "ok": True,
        "question_id": int(raw_qid),
        "bookmarked": bool(data["bookmarked"]),
        "bookmarked_question_ids": data["bookmarked_question_ids"],
        "data": data,
        "error": None,
    }), 200


@mocktest_bp.route("/api/student/bookmarks")
def api_student_bookmarks() -> Any:
    actor, deny = _require_authenticated_user()
    if deny:
        return deny
    test_id = request.args.get("test_id", type=int)
    items = exam_engine.list_bookmarks(
        actor["role"],
        actor["id"],
        test_id=test_id,
        guest_session_uid=str(actor.get("guest_session_uid") or ""),
    )
    return jsonify({
        "ok": True,
        "items": items,
        "question_ids": [int(i["question_id"]) for i in items],
        "total": len(items),
        "data": {"items": items, "total": len(items)},
        "error": None,
    }), 200


@mocktest_bp.route("/api/attempts/<attempt_uid>/pause", methods=["POST"])
def api_attempt_pause(attempt_uid: str) -> Any:
    actor, deny = _require_authenticated_user()
    if deny:
        return deny
    body = request.get_json(silent=True) or {}
    data, err, code = exam_engine.pause_attempt(
        attempt_uid,
        actor["role"],
        actor["id"],
        current_question_index=body.get("current_question_index"),
        current_question_id=body.get("current_question_id"),
        time_spent_delta_sec=body.get("time_spent_delta_sec"),
        tab_token=str(body.get("tab_token") or ""),
    )
    if err:
        return jsonify({"ok": False, "error": err}), code
    return jsonify({"ok": True, "data": data, "error": None})


@mocktest_bp.route("/api/attempts/<attempt_uid>/resume", methods=["POST"])
def api_attempt_resume(attempt_uid: str) -> Any:
    actor, deny = _require_authenticated_user()
    if deny:
        return deny
    data, err, code = exam_engine.resume_attempt(attempt_uid, actor["role"], actor["id"])
    if err:
        if code == 410 or (isinstance(data, dict) and data.get("expired")):
            return jsonify({"ok": False, "expired": True, "error": err}), 410
        return jsonify({"ok": False, "error": err}), code
    return jsonify({"ok": True, "data": data, "error": None})


@mocktest_bp.route("/api/attempts/<attempt_uid>/submit", methods=["POST"])
def api_attempt_submit(attempt_uid: str) -> Any:
    actor, deny = _require_authenticated_user()
    if deny:
        return deny
    if is_rate_limited("mock_submit", max_attempts=30, window_sec=300):
        return jsonify({"ok": False, "error": "Rate limit exceeded."}), 429
    body = request.get_json(silent=True) or {}
    data, err, code = exam_engine.submit_attempt(
        attempt_uid,
        actor["role"],
        actor["id"],
        auto_submitted=bool(body.get("auto_submitted", False)),
        tab_token=str(body.get("tab_token") or ""),
    )
    if err:
        return jsonify({"ok": False, "error": err}), code
    return jsonify({"ok": True, "data": data, "error": None})


@mocktest_bp.route("/api/attempts/<attempt_uid>/result")
def api_attempt_result(attempt_uid: str) -> Any:
    actor, deny = _require_authenticated_user()
    if deny:
        return deny
    data, err, code = analytics.get_attempt_result_and_review(attempt_uid, actor["role"], actor["id"])
    if err:
        return jsonify({"ok": False, "error": err}), code
    return jsonify({"ok": True, "data": data, "error": None})


@mocktest_bp.route("/api/student/analytics")
def api_student_analytics() -> Any:
    actor, deny = _require_authenticated_user()
    if deny:
        return deny
    data = analytics.get_student_performance_dashboard(actor["role"], actor["id"])
    return jsonify({"ok": True, "data": data, "error": None})


@mocktest_bp.route("/api/attempts/<attempt_uid>/report", methods=["POST"])
def api_attempt_report_question(attempt_uid: str) -> Any:
    actor, deny = _require_authenticated_user()
    if deny:
        return deny
    body = request.get_json(silent=True) or {}
    qid = body.get("question_id")
    reason = str(body.get("reason") or "")
    if not str(qid or "").isdigit():
        return jsonify({"ok": False, "error": "Valid question_id is required."}), 400
    err_cat = str(body.get("error_category") or "question_error").strip().lower() or "question_error"
    route_path = str(body.get("route_path") or request.path or "").strip()[:240]
    ok, msg, code = exam_engine.report_question(
        attempt_uid,
        int(qid),
        reason,
        actor["role"],
        actor["id"],
        reporter_name=str(actor.get("name") or actor["role"]),
        error_category=err_cat,
        route_path=route_path,
    )
    return jsonify({"ok": ok, "message": msg, "error": None if ok else msg}), code


# ------------------------------------------------------------------------------
# Unified Error Reporting Console & APIs (Admin + Faculty Scoped)
# ------------------------------------------------------------------------------
@mocktest_bp.route("/reports")
def error_reports_console() -> Any:
    actor, deny = _require_report_viewer()
    if deny:
        return deny
    from app.services.portal_helpers import resolve_per_page
    report_data = analytics.list_error_reports(
        actor["role"],
        actor["id"],
        status=(request.args.get("status") or "all").strip().lower(),
        source=(request.args.get("source") or "all").strip().lower(),
        test_id=request.args.get("test_id", type=int),
        page=max(1, request.args.get("page", 1, type=int) or 1),
        per_page=resolve_per_page(request.args, default=25),
        teacher_can_manage_mock_tests=bool(actor.get("can_manage_mock_tests")),
    )
    try:
        return render_template(
            "mocktest/error_reports.html",
            actor=actor,
            reports=report_data["items"],
            open_count=report_data["open_count"],
            question_open_count=report_data["question_open_count"],
            route_open_count=report_data["route_open_count"],
            total=report_data["total"],
            page=report_data["page"],
            per_page=report_data["per_page"],
        )
    except TemplateNotFound:
        if is_api_request():
            return jsonify({"ok": True, **report_data, "data": report_data, "error": None})
        html = (
            "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
            "<title>CBT &amp; Route Error Reports</title></head><body>"
            "<h1>CBT &amp; Route Error Reports</h1>"
            f"<p>Open: {int(report_data['open_count'])} | Total: {int(report_data['total'])}</p>"
            "</body></html>"
        )
        return Response(html, status=200, mimetype="text/html")


@mocktest_bp.route("/api/reports", methods=["GET", "POST"])
def api_error_reports() -> Any:
    if request.method == "GET":
        actor, deny = _require_report_viewer()
        if deny:
            return deny
        data = analytics.list_error_reports(
            actor["role"],
            actor["id"],
            status=(request.args.get("status") or "all").strip().lower(),
            source=(request.args.get("source") or "all").strip().lower(),
            test_id=request.args.get("test_id", type=int),
            page=max(1, request.args.get("page", 1, type=int) or 1),
            per_page=min(100, max(1, request.args.get("per_page", 25, type=int) or 25)),
            teacher_can_manage_mock_tests=bool(actor.get("can_manage_mock_tests")),
        )
        return jsonify({
            "ok": True,
            "items": data["items"],
            "open_count": data["open_count"],
            "question_open_count": data["question_open_count"],
            "route_open_count": data["route_open_count"],
            "total": data["total"],
            "page": data["page"],
            "per_page": data["per_page"],
            "data": data,
            "error": None,
        }), 200

    actor, deny = _require_authenticated_user()
    if deny:
        return deny
    if is_rate_limited("mock_error_report", max_attempts=30, window_sec=300):
        return jsonify({"ok": False, "error": "Too many error reports submitted. Please wait."}), 429
    body = request.get_json(silent=True) or {}
    row, err, code = analytics.create_error_report(body, actor["role"], actor["id"], actor["name"])
    if err or not row:
        return jsonify({"ok": False, "error": err or "Could not create error report."}), code
    return jsonify({
        "ok": True,
        "id": row["id"],
        "source": row["source"],
        "status": row["status"],
        "data": row,
        "error": None,
    }), 201


@mocktest_bp.route("/api/reports/<int:report_id>/resolve", methods=["POST", "PATCH"])
def api_resolve_error_report(report_id: int) -> Any:
    actor, deny = _require_report_viewer()
    if deny:
        return deny
    body = request.get_json(silent=True) or {}
    status_val = str(body.get("status") or "resolved").strip().lower()
    note = str(body.get("resolution_note") or "").strip()[:1000]
    src = str(body.get("source") or "").strip().lower()
    row, err, code = analytics.resolve_error_report(
        report_id,
        status=status_val,
        resolution_note=note,
        source=src,
        actor_role=actor["role"],
        actor_id=actor["id"],
        actor_name=actor["name"],
        teacher_can_manage_mock_tests=bool(actor.get("can_manage_mock_tests")),
    )
    if err or not row:
        return jsonify({"ok": False, "error": err or "Could not resolve report."}), code
    record_audit_event(
        "error_report_resolved",
        actor_role=actor["role"],
        actor_id=actor["id"],
        actor_name=actor["name"],
        target_type=f"{row['source']}_report",
        target_id=report_id,
        summary=f"Marked {row['source']} report #{report_id} as {status_val}",
        metadata={"report_id": report_id, "source": row["source"], "status": status_val},
    )
    return jsonify({
        "ok": True,
        "report": row,
        "data": row,
        "error": None,
    }), 200

