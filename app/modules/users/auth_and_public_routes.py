"""
Coaching Management Portal — Public, Authentication, Account Recovery, Password Reset,
Single-Session Takeover, QR Verification & Play Store Legal Routes
(`core/routes/public_auth.py`)
"""

from __future__ import annotations

import hmac
import json
import math
import os
import re
import secrets as py_secrets
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple

from flask import (
    Blueprint,
    Response,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_from_directory,
    session,
    url_for,
)
from werkzeug.utils import secure_filename

from app.config.settings import (
    PHOTOS_DIR,
    PRIVATE_DOCS_DIR,
    UPLOAD_DIR,
    get_default_academic_session,
    get_institute_config,
    load_secrets,
    now_in_timezone,
)
from app.database.schema import get_all_settings, get_db_connection
from app.core.audit.service import record_audit_event
from app.core.authentication.mfa import is_mfa_enabled, verify_mfa_challenge
from app.core.india_geography_data import normalize_address, validate_address_fields
from app.services.notifications.service import issue_otp, verify_otp
from app.core.security import (
    ROLE_TABLE_MAP,
    check_bruteforce_lock,
    check_other_device_login_cooldown,
    clear_bruteforce_failures,
    clear_web_db_token,
    clear_web_role_session,
    get_active_web_session,
    get_csrf_token,
    has_any_other_web_role,
    hash_password,
    is_rate_limited,
    is_safe_redirect,
    issue_web_session_token,
    record_bruteforce_failure,
    require_module,
    rotate_csrf_token,
    touch_web_session_activity,
    verify_password,
)
from app.services.portal_helpers import (
    ALLOWED_DOC_EXTS,
    ALLOWED_PHOTO_EXTS,
    DEFAULT_PAGE_SIZE,
    MAX_DOC_BYTES,
    MAX_PHOTO_BYTES,
    check_admission_number_available,
    check_roll_number_available,
    generate_next_roll_number,
    log_app,
    mask_phone_value,
    mask_sensitive,
    normalize_mobile_10,
    save_validated_upload,
    search_students_cached,
    validate_aadhaar_12,
    validate_phone,
)

public_bp = Blueprint("public", __name__)


@public_bp.route("/health")
def health_check() -> Any:
    """Lightweight uptime & database connectivity healthcheck."""
    from app.version import APP_VERSION
    try:
        conn = get_db_connection()
        try:
            conn.execute("SELECT 1").fetchone()
        finally:
            conn.close()
        return jsonify({"ok": True, "status": "healthy", "version": APP_VERSION}), 200
    except Exception:
        return jsonify({"ok": False, "status": "unhealthy"}), 503


_SENSITIVE_STATE_KEY_RE = re.compile(
    r"(pass(word|wd)?|otp|mfa|totp|csrf|secret|token|pin|cvv|auth_code|recovery|master_key)",
    re.IGNORECASE,
)

_ROLE_RESUME_PREFIXES: Dict[str, Tuple[str, ...]] = {
    "admin": ("/admin/", "/setup/"),
    "teacher": ("/teacher/",),
    "student": ("/student/", "/mock-tests/"),
    "developer": ("/developer/", "/coder/"),
}


def _normalize_state_path(raw_path: str) -> str:
    """Normalize a URL path + canonical query string into a compact, safe `user_drafts` page_key."""
    raw = (raw_path or "").strip().split("#", 1)[0]
    if "?" in raw:
        p, q = raw.split("?", 1)
    else:
        p, q = raw, ""
    if not p.startswith("/"):
        p = "/" + p
    p = re.sub(r"/{2,}", "/", p)
    clean_p = re.sub(r"[^a-zA-Z0-9_./:-]", "", p)[:96] or "/"
    if not q:
        return clean_p
    # Keep stable context query params (exam_id, subject_id, tab, date, school_class, batch, load, etc.)
    parts: List[str] = []
    for seg in q.split("&")[:16]:
        if not seg:
            continue
        k = seg.split("=", 1)[0].strip().lower()
        if not k or _SENSITIVE_STATE_KEY_RE.search(k) or k in ("msg", "flash", "reason", "next"):
            continue
        clean_seg = re.sub(r"[^a-zA-Z0-9_.=%+-]", "", seg)[:64]
        if clean_seg:
            parts.append(clean_seg)
    parts.sort()
    if not parts:
        return clean_p
    return f"{clean_p}?{'&'.join(parts)}"[:160]


def _sanitize_state_payload(raw_payload: Any) -> Dict[str, Any]:
    """Strip passwords, OTPs, MFA codes, CSRF tokens, secrets, and oversized values from saved UI state."""
    if not isinstance(raw_payload, dict):
        return {}
    clean_out: Dict[str, Any] = {}
    url_val = str(raw_payload.get("url") or "").strip()[:320]
    if url_val and is_safe_redirect(url_val):
        clean_out["url"] = url_val
    path_val = _normalize_state_path(str(raw_payload.get("path") or url_val or "/"))
    clean_out["path"] = path_val
    try:
        clean_out["scroll_y"] = max(0, min(500000, int(raw_payload.get("scroll_y") or 0)))
    except (TypeError, ValueError):
        clean_out["scroll_y"] = 0
    clean_out["auto_logout"] = bool(raw_payload.get("auto_logout"))
    clean_out["saved_at"] = time.time()

    def _clean_kv_map(raw_map: Any, max_items: int = 1200) -> Dict[str, Any]:
        if not isinstance(raw_map, dict):
            return {}
        out_map: Dict[str, Any] = {}
        for k, v in list(raw_map.items())[:max_items]:
            sk = str(k or "").strip()[:120]
            if not sk or _SENSITIVE_STATE_KEY_RE.search(sk):
                continue
            if isinstance(v, list):
                out_map[sk] = [str(item)[:500] for item in v[:120]]
            elif isinstance(v, bool):
                out_map[sk] = v
            elif v is None:
                continue
            else:
                out_map[sk] = str(v)[:4000]
        return out_map

    raw_forms = raw_payload.get("forms")
    clean_forms: Dict[str, Dict[str, Any]] = {}
    if isinstance(raw_forms, dict):
        for fkey, fields in list(raw_forms.items())[:24]:
            sfkey = re.sub(r"[^a-zA-Z0-9_.:/#-]", "", str(fkey or ""))[:96]
            if not sfkey:
                continue
            cleaned = _clean_kv_map(fields, max_items=1200)
            if cleaned:
                clean_forms[sfkey] = cleaned
    if clean_forms:
        clean_out["forms"] = clean_forms

    standalone = _clean_kv_map(raw_payload.get("standalone"), max_items=1200)
    if standalone:
        clean_out["standalone"] = standalone

    raw_widgets = raw_payload.get("widgets")
    if isinstance(raw_widgets, dict):
        clean_widgets: Dict[str, Any] = {}
        if isinstance(raw_widgets.get("open_details"), list):
            clean_widgets["open_details"] = [str(x)[:64] for x in raw_widgets["open_details"][:30]]
        if isinstance(raw_widgets.get("attendance"), dict):
            att_clean = _clean_kv_map(raw_widgets.get("attendance"), max_items=600)
            if att_clean:
                clean_widgets["attendance"] = att_clean
        if clean_widgets:
            clean_out["widgets"] = clean_widgets

    return clean_out


def _is_role_resume_url_allowed(role: str, target_url: str) -> bool:
    if not target_url or not is_safe_redirect(target_url):
        return False
    low = target_url.lower()
    if any(bad in low for bad in ("/logout", "/login", "/auth/", "/api/")):
        return False
    prefixes = _ROLE_RESUME_PREFIXES.get(role, ())
    return any(target_url.startswith(pref) for pref in prefixes)


def _pop_auto_logout_resume_url(conn: Any, role: str, uid: int) -> Optional[str]:
    """Return the pre-timeout page URL if the user was auto-logged out recently, and consume the flag."""
    sess_resume = (session.pop("post_login_resume_url", None) or "").strip()
    draft_target: Optional[str] = None
    draft_has_edits = False
    try:
        row = conn.execute(
            "SELECT payload_json FROM user_drafts WHERE role = ? AND user_id = ? AND page_key = '__session_state__'",
            (role, int(uid)),
        ).fetchone()
        if row and row["payload_json"]:
            data = json.loads(row["payload_json"])
            if isinstance(data, dict) and data.get("auto_logout"):
                saved_at = float(data.get("saved_at") or 0.0)
                if saved_at <= 0 or (time.time() - saved_at) <= 86400:
                    cand = str(data.get("url") or "").strip()
                    if _is_role_resume_url_allowed(role, cand):
                        draft_target = cand
                        draft_has_edits = bool(data.get("has_forms"))
                # Clear auto_logout flag so subsequent normal logins go to dashboard
                data["auto_logout"] = False
                conn.execute(
                    "UPDATE user_drafts SET payload_json = ?, updated_at = ? WHERE role = ? AND user_id = ? AND page_key = '__session_state__'",
                    (json.dumps(data)[:65536], now_in_timezone().strftime("%Y-%m-%d %H:%M:%S"), role, int(uid)),
                )
                conn.commit()
    except (ValueError, TypeError, KeyError):
        draft_target = None

    if draft_target and draft_has_edits:
        return draft_target
    if _is_role_resume_url_allowed(role, sess_resume):
        return sess_resume
    if draft_target:
        return draft_target
    return None


def _complete_role_web_login(conn: Any, role: str, user_row: Dict[str, Any], client_tab_id: str = "") -> Any:
    """
    Finalize web session creation after password + optional 2-min takeover check.
    Supports ALL 4 roles (`admin`, `teacher`, `student`, `developer`) and simultaneous
    multi-role login in separate tabs of the same browser without clearing other active roles.
    """
    if not has_any_other_web_role(except_role=role):
        rotate_csrf_token()
    else:
        get_csrf_token()
    uid = int(user_row["id"])
    now_ts = time.time()
    tab_id = (client_tab_id or request.form.get("client_tab_id") or "").strip()[:64]

    if role == "developer":
        now_str = now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")
        conn.execute("UPDATE developers SET last_login = ? WHERE id = ?", (now_str, uid))
        conn.commit()
        tok = issue_web_session_token("developers", uid)
        session["developer_logged_in"] = True
        session["developer_id"] = uid
        session["developer_username"] = user_row["username"]
        session["developer_name"] = user_row.get("full_name") or user_row["username"]
        session["developer_session_token"] = tok
        session["developer_last_activity"] = now_ts
        if tab_id:
            session["developer_tab_id"] = tab_id
        log_app(f"Developer login: {user_row['username']}")
        record_audit_event(
            "developer_login",
            actor_role="developer",
            actor_id=uid,
            actor_name=user_row["username"],
            summary="Developer authenticated.",
        )
        resume_url = _pop_auto_logout_resume_url(conn, "developer", uid)
        if resume_url:
            flash("Welcome back! Restored your previous page and unsaved form state.", "info")
            return redirect(resume_url)
        return redirect(url_for("developer.developer_console"))

    if role == "admin":
        tok = issue_web_session_token("admins", uid)
        session["admin_logged_in"] = True
        session["admin_id"] = uid
        session["admin_username"] = user_row["username"]
        session["admin_name"] = user_row.get("full_name") or user_row["username"]
        session["admin_session_token"] = tok
        session["admin_last_activity"] = now_ts
        if tab_id:
            session["admin_tab_id"] = tab_id
        log_app(f"Admin web login: {user_row['username']}")
        resume_url = _pop_auto_logout_resume_url(conn, "admin", uid)
        if resume_url:
            flash(f"Welcome back, {session['admin_name']}! Restored your previous page and unsaved form draft.", "success")
            return redirect(resume_url)
        flash(f"Welcome back, {session['admin_name']}!", "success")
        return redirect(url_for("admin.admin_dashboard"))

    if role == "teacher":
        t_status = str(user_row.get("status") or "Active").strip()
        tok = issue_web_session_token("teachers", uid)
        session["teacher_id"] = uid
        session["teacher_username"] = user_row["username"]
        session["teacher_name"] = user_row.get("full_name") or user_row["username"]
        session["teacher_session_token"] = tok
        session["teacher_last_activity"] = now_ts
        session["teacher_pending"] = t_status == "Pending"
        if tab_id:
            session["teacher_tab_id"] = tab_id
        now_str = now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")
        conn.execute(
            "INSERT INTO teacher_activity_log (teacher_id, action_type, detail, created_at) VALUES (?, 'LOGIN', ?, ?)",
            (uid, f"Signed in via Web Portal ({t_status})", now_str),
        )
        conn.commit()
        if t_status == "Pending":
            clear_web_role_session("teacher")
            flash("Your faculty registration is awaiting Admin approval. Please sign in after approval.", "warning")
            return redirect(url_for("public.portal_home", role="teacher"))
        resume_url = _pop_auto_logout_resume_url(conn, "teacher", uid)
        if resume_url:
            flash(f"Welcome back, {session['teacher_name']}! Restored your previous page and unsaved form draft.", "success")
            return redirect(resume_url)
        flash(f"Welcome, {session['teacher_name']}!", "success")
        return redirect(url_for("teacher.teacher_dashboard"))

    # Student
    s_status = str(user_row.get("status") or "Active").strip()
    tok = issue_web_session_token("students", uid)
    session["student_id"] = uid
    session["student_username"] = user_row["username"]
    session["student_name"] = user_row.get("name") or user_row["username"]
    session["student_session_token"] = tok
    session["student_last_activity"] = now_ts
    session["student_pending"] = s_status == "Pending"
    if tab_id:
        session["student_tab_id"] = tab_id
    session.pop("pending_reg_id", None)
    next_url = (session.pop("post_login_next", None) or request.form.get("next") or request.args.get("next") or "").strip()
    if next_url and is_safe_redirect(next_url):
        flash(f"Welcome, {session['student_name']}!", "success")
        return redirect(next_url)
    resume_url = _pop_auto_logout_resume_url(conn, "student", uid)
    if resume_url:
        flash(f"Welcome back, {session['student_name']}! Restored your previous page and unsaved form draft.", "success")
        return redirect(resume_url)
    flash(f"Welcome, {session['student_name']}!", "success")
    return redirect(url_for("student.student_dashboard"))


def _check_single_session_takeover(
    role: str,
    user_row: Dict[str, Any],
    confirm_flag: bool,
    client_tab_id: str = "",
) -> Optional[Any]:
    """
    Enforce the 2-minute cooldown (`OTHER_DEVICE_LOGIN_WAIT_SEC`) across ALL roles when
    an account is actively signed in on another tab, browser, or device.
    """
    tab_id = (client_tab_id or request.form.get("client_tab_id") or "").strip()[:64]
    pending = check_other_device_login_cooldown(
        role,
        user_row,
        confirm_flag=confirm_flag,
        client_tab_id=tab_id,
    )
    if not pending:
        return None
    session["pending_takeover"] = pending
    if role == "developer":
        return redirect(url_for("developer.developer_login"))
    return redirect(url_for("public.portal_home", role=role))


def _process_login(expected_role: str = "any") -> Any:
    from app.core.security import is_rate_limited_with_remaining
    limited, rl_rem = is_rate_limited_with_remaining("web_login", max_attempts=25, window_sec=120)
    if limited:
        session["login_lockout_until"] = time.time() + rl_rem
        flash("Too many login attempts. Please wait for the countdown timer.", "danger")
        return redirect(url_for("public.portal_home"))

    role = (request.form.get("role") or expected_role or "student").strip().lower()
    if expected_role in ("admin", "teacher", "student"):
        role = expected_role
    identifier = (request.form.get("username") or request.form.get("identifier") or "").strip()
    password = request.form.get("password") or ""
    confirm_takeover = (request.form.get("confirm_takeover") or "").strip() == "1"
    client_tab_id = (request.form.get("client_tab_id") or "").strip()[:64]

    if not identifier or not password:
        flash("Please enter both username/ID and password.", "danger")
        return redirect(url_for("public.portal_home", role=role))

    bf_scope = f"web_login_{role}"
    locked, rem = check_bruteforce_lock(bf_scope, identifier)
    if locked:
        session["login_lockout_until"] = time.time() + rem
        flash("Too many failed attempts. Please wait for the countdown timer before trying again.", "danger")
        return redirect(url_for("public.portal_home", role=role))

    norm_phone, _ = normalize_mobile_10(identifier, required=False)
    phone_cand = norm_phone or identifier

    conn = get_db_connection()
    try:
        if role == "admin":
            adm = conn.execute(
                "SELECT * FROM admins WHERE LOWER(TRIM(username)) = LOWER(?) OR LOWER(TRIM(COALESCE(email,''))) = LOWER(?) OR phone = ? OR phone = ?",
                (identifier, identifier, identifier, phone_cand),
            ).fetchone()
            if not adm or not verify_password(adm["password_hash"], password):
                record_bruteforce_failure(bf_scope, identifier)
                flash("Invalid Administrator credentials.", "danger")
                return redirect(url_for("public.portal_home", role="admin"))
            if str(adm["status"] if "status" in adm.keys() and adm["status"] is not None else "Active") != "Active":
                flash("This Administrator account is disabled or suspended.", "danger")
                return redirect(url_for("public.portal_home", role="admin"))
            clear_bruteforce_failures(bf_scope, identifier)
            if is_mfa_enabled("admin", int(adm["id"]), conn=conn):
                session["pending_admin_mfa"] = {
                    "admin_id": int(adm["id"]),
                    "username": adm["username"],
                    "exp": time.time() + 300,
                    "confirm_takeover": confirm_takeover,
                    "client_tab_id": client_tab_id,
                }
                return redirect(url_for("public.admin_mfa_verify"))
            adm_d = dict(adm)
            prompt = _check_single_session_takeover("admin", adm_d, confirm_takeover, client_tab_id=client_tab_id)
            if prompt:
                return prompt
            return _complete_role_web_login(conn, "admin", adm_d, client_tab_id=client_tab_id)

        if role == "teacher":
            tchr = conn.execute(
                "SELECT * FROM teachers WHERE LOWER(TRIM(username)) = LOWER(?) OR LOWER(TRIM(COALESCE(email,''))) = LOWER(?) OR phone = ? OR phone = ?",
                (identifier, identifier, identifier, phone_cand),
            ).fetchone()
            if not tchr or not verify_password(tchr["password_hash"], password):
                record_bruteforce_failure(bf_scope, identifier)
                flash("Invalid Faculty credentials.", "danger")
                return redirect(url_for("public.portal_home", role="teacher"))
            t_status = str(tchr["status"] or "Active").strip()
            if t_status not in ("Active", "Pending"):
                flash(f"Your faculty account is '{t_status}'. Please contact Administration.", "danger")
                return redirect(url_for("public.portal_home", role="teacher"))
            clear_bruteforce_failures(bf_scope, identifier)
            t_d = dict(tchr)
            prompt = _check_single_session_takeover("teacher", t_d, confirm_takeover, client_tab_id=client_tab_id)
            if prompt:
                return prompt
            return _complete_role_web_login(conn, "teacher", t_d, client_tab_id=client_tab_id)

        stu = conn.execute(
            """
            SELECT * FROM students
            WHERE LOWER(TRIM(username)) = LOWER(?)
               OR LOWER(TRIM(COALESCE(email,''))) = LOWER(?)
               OR phone = ? OR phone = ?
               OR (TRIM(COALESCE(admission_number,'')) != '' AND TRIM(admission_number) = ?)
            """,
            (identifier, identifier, identifier, phone_cand, identifier),
        ).fetchone()
        if not stu:
            pend = conn.execute(
                "SELECT * FROM pending_registrations WHERE LOWER(TRIM(username)) = LOWER(?) AND status = 'Pending' ORDER BY id DESC LIMIT 1",
                (identifier,),
            ).fetchone()
            if pend and verify_password(pend["password_hash"], password):
                clear_bruteforce_failures(bf_scope, identifier)
                for _r in ("admin", "teacher", "student"):
                    _rr, _uid, _, _, _tbl = get_active_web_session(preferred_role=_r)
                    if _rr == _r and _uid and _tbl:
                        clear_web_db_token(_tbl, _uid)
                    clear_web_role_session(_r)
                rotate_csrf_token()
                session["pending_reg_id"] = int(pend["id"])
                session["student_pending"] = True
                session["student_name"] = pend["name"]
                session["student_last_activity"] = time.time()
                flash("Your admission application is under review.", "info")
                return redirect(url_for("student.application_status"))
            record_bruteforce_failure(bf_scope, identifier)
            flash("Invalid Student credentials.", "danger")
            return redirect(url_for("public.portal_home", role="student"))

        if not verify_password(stu["password_hash"], password):
            record_bruteforce_failure(bf_scope, identifier)
            flash("Invalid Student credentials.", "danger")
            return redirect(url_for("public.portal_home", role="student"))

        s_status = str(stu["status"] or "Active").strip()
        if s_status not in ("Active", "Pending"):
            flash(f"Your student account is '{s_status}'. Please contact Administration.", "danger")
            return redirect(url_for("public.portal_home", role="student"))

        clear_bruteforce_failures(bf_scope, identifier)
        s_d = dict(stu)
        prompt = _check_single_session_takeover("student", s_d, confirm_takeover, client_tab_id=client_tab_id)
        if prompt:
            return prompt
        return _complete_role_web_login(conn, "student", s_d, client_tab_id=client_tab_id)
    finally:
        conn.close()


@public_bp.route("/", methods=["GET", "POST"])
@public_bp.route("/login", methods=["GET", "POST"])
def portal_home() -> Any:
    if request.method == "POST":
        return _process_login("any")
    try:
        from app.modules.setup.setup_wizard_routes import get_setup_status
        if get_setup_status().get("admin_count", 1) == 0:
            return redirect(url_for("setup.public_setup_wizard"))
    except Exception:
        pass
    pending_takeover = session.get("pending_takeover")
    if isinstance(pending_takeover, dict):
        if float(pending_takeover.get("exp") or 0) < time.time():
            session.pop("pending_takeover", None)
            pending_takeover = None
        elif pending_takeover.get("role") == "developer":
            # Developer takeovers are shown on /developer/login, not public portal_home
            pending_takeover = None
        else:
            unlock_at = float(pending_takeover.get("unlock_at") or 0.0)
            rem_w = max(0, int(math.ceil(unlock_at - time.time()))) if unlock_at > 0 else 0
            pending_takeover = dict(pending_takeover)
            pending_takeover["remaining_wait"] = rem_w
    role = (
        (pending_takeover["role"] if isinstance(pending_takeover, dict) and pending_takeover.get("role") else None)
        or (request.args.get("role") or "student").strip().lower()
    )
    if role not in ("student", "teacher", "admin"):
        role = "student"
    next_url = (request.args.get("next") or "").strip()
    if next_url and is_safe_redirect(next_url):
        session["post_login_next"] = next_url
    else:
        next_url = ""
    lock_until = float(session.pop("login_lockout_until", 0) or 0)
    lock_rem = max(0, min(120, int(lock_until - time.time()))) if lock_until > time.time() else 0

    # Real DB-driven landing page stats & featured public mock tests (safe fallbacks)
    public_cbt_count = 0
    featured_tests: List[Dict[str, Any]] = []
    try:
        from exam_system.database.connection import get_exam_db_connection
        ec = get_exam_db_connection()
        try:
            row_cnt = ec.execute(
                "SELECT COUNT(*) FROM mock_tests WHERE LOWER(COALESCE(status,'')) = 'published' AND COALESCE(allow_guest, 1) = 1"
            ).fetchone()
            public_cbt_count = int(row_cnt[0] if row_cnt else 0)
            ft_rows = ec.execute(
                """
                SELECT id, title, subject, test_type, total_questions, total_marks, duration_sec
                FROM mock_tests
                WHERE LOWER(COALESCE(status,'')) = 'published' AND COALESCE(allow_guest, 1) = 1
                ORDER BY id DESC LIMIT 3
                """
            ).fetchall()
            featured_tests = [dict(r) for r in ft_rows]
        finally:
            ec.close()
    except Exception:
        public_cbt_count = 0
        featured_tests = []

    # Real DB-driven batch timings / rooms / capacities from academic_batches
    batch_cards: List[Dict[str, Any]] = []
    try:
        mconn = get_db_connection()
        try:
            brows = mconn.execute(
                "SELECT name, name_hi, timing_label, room_label, seat_capacity FROM academic_batches WHERE is_active=1 AND (TRIM(COALESCE(timing_label,''))!='' OR TRIM(COALESCE(room_label,''))!='' OR COALESCE(seat_capacity,0)>0) ORDER BY sort_order ASC, id ASC LIMIT 8"
            ).fetchall()
            batch_cards = [dict(r) for r in brows]
        finally:
            mconn.close()
    except Exception:
        batch_cards = []

    return render_template(
        "public/portal_home.html",
        selected_role=role,
        pending_takeover=pending_takeover,
        next_url=next_url,
        lockout_remaining_sec=lock_rem,
        public_cbt_count=public_cbt_count,
        featured_tests=featured_tests,
        batch_cards=batch_cards,
    )


@public_bp.route("/auth/session-takeover", methods=["POST"])
def confirm_session_takeover() -> Any:
    pending = session.pop("pending_takeover", None)
    action = (request.form.get("takeover_action") or "confirm").strip().lower()
    sent_tok = (request.form.get("takeover_token") or "").strip()
    pending_role = str(pending.get("role") or "") if isinstance(pending, dict) else ""

    def _redirect_login_for_role(r: str) -> Any:
        if r == "developer":
            return redirect(url_for("developer.developer_login"))
        return redirect(url_for("public.portal_home", role=r if r in ("admin", "teacher", "student") else "student"))

    if action == "cancel":
        flash("Sign-in cancelled. The other session remains logged in.", "info")
        return _redirect_login_for_role(pending_role)

    now_ts = time.time()
    if (
        not isinstance(pending, dict)
        or float(pending.get("exp") or 0) < now_ts
        or not pending.get("token")
        or not hmac.compare_digest(sent_tok, str(pending["token"]))
    ):
        flash("Session confirmation expired. Please sign in again.", "warning")
        return _redirect_login_for_role(pending_role)

    role = str(pending["role"])
    tbl = ROLE_TABLE_MAP.get(role)
    if not tbl:
        return redirect(url_for("public.portal_home"))
    conn = get_db_connection()
    try:
        row = conn.execute(f"SELECT * FROM {tbl} WHERE id = ?", (int(pending["user_id"]),)).fetchone()  # nosec B608
        if not row:
            flash("Account not found.", "danger")
            return _redirect_login_for_role(role)
        row_d = dict(row)
        acc_status = str(row_d.get("status") if row_d.get("status") is not None else "Active").strip()
        if role in ("admin", "developer") and acc_status != "Active":
            flash("Your account is no longer active. Please contact Administration.", "danger")
            return _redirect_login_for_role(role)
        if role in ("teacher", "student") and acc_status not in ("Active", "Pending" if role == "student" else "Active"):
            flash("Your account is no longer active. Please contact Administration.", "danger")
            return _redirect_login_for_role(role)

        # Strict server-side enforcement of the 2-minute other-device/tab cooldown
        wait_sec = int(get_institute_config().get("OTHER_DEVICE_LOGIN_WAIT_SEC", 120))
        unlock_at = float(pending.get("unlock_at") or 0.0)
        db_active_tok = str(row_d.get("active_session_token") or "").strip()
        db_last_seen = float(row_d.get("active_session_last_seen") or 0.0)
        other_still_fresh = bool(db_active_tok) and (db_last_seen <= 0.0 or (now_ts - db_last_seen) < wait_sec)
        if wait_sec > 0 and unlock_at > now_ts and other_still_fresh:
            rem_sec = max(1, int(math.ceil(unlock_at - now_ts)))
            pending["remaining_wait"] = rem_sec
            session["pending_takeover"] = pending
            mins, secs = divmod(rem_sec, 60)
            flash(
                f"Another session is still active. Please wait {mins:02d}:{secs:02d} more before signing in here.",
                "warning",
            )
            return _redirect_login_for_role(role)

        return _complete_role_web_login(
            conn,
            role,
            row_d,
            client_tab_id=str(pending.get("client_tab_id") or request.form.get("client_tab_id") or ""),
        )
    finally:
        conn.close()


@public_bp.route("/auth/mfa-verify", methods=["GET", "POST"])
def admin_mfa_verify() -> Any:
    pending = session.get("pending_admin_mfa")
    expired_or_missing = not isinstance(pending, dict) or float(pending.get("exp") or 0) < time.time()
    if request.method == "GET":
        if expired_or_missing:
            session.pop("pending_admin_mfa", None)
            flash("MFA verification session expired. Please sign in again.", "warning")
            return redirect(url_for("public.portal_home", role="admin"))
        return render_template("public/mfa_verify.html", username=str(pending.get("username") or ""), error="")

    if is_rate_limited("admin_mfa_verify", max_attempts=10, window_sec=300):
        flash("Too many MFA verification attempts. Please wait a few minutes.", "danger")
        return render_template(
            "public/mfa_verify.html",
            username=str(pending.get("username") or "") if isinstance(pending, dict) else "",
            error="Too many MFA verification attempts. Please wait a few minutes.",
        ), 429

    if expired_or_missing:
        session.pop("pending_admin_mfa", None)
        flash("MFA verification session expired. Please sign in again.", "warning")
        return render_template(
            "public/mfa_verify.html",
            username="",
            error="MFA verification session expired. Please sign in again.",
        ), 400

    admin_id = int(pending["admin_id"])
    username = str(pending.get("username") or "")
    confirm_takeover = bool(pending.get("confirm_takeover"))
    client_tab_id = str(pending.get("client_tab_id") or "")
    emg_uid = str(pending.get("emergency_grant_uid") or "")
    emg_exp = float(pending.get("emergency_grant_exp") or 0.0)
    code = (request.form.get("code") or request.form.get("totp_code") or "").strip()

    locked, rem = check_bruteforce_lock("admin_mfa_verify", username)
    if locked:
        msg_l = f"Too many failed MFA attempts. Account locked for {max(1, (rem + 59) // 60)} minute(s)."
        flash(msg_l, "danger")
        return render_template("public/mfa_verify.html", username=username, error=msg_l), 429

    if not code or not verify_mfa_challenge("admin", admin_id, code):
        record_bruteforce_failure("admin_mfa_verify", username)
        flash("Invalid authenticator or recovery code. Please try again.", "danger")
        return render_template(
            "public/mfa_verify.html",
            username=username,
            error="Invalid authenticator or recovery code. Please try again.",
        ), 401

    clear_bruteforce_failures("admin_mfa_verify", username)
    session.pop("pending_admin_mfa", None)
    conn = get_db_connection()
    try:
        adm = conn.execute("SELECT * FROM admins WHERE id = ?", (admin_id,)).fetchone()
        if not adm:
            flash("Administrator account not found.", "danger")
            return redirect(url_for("public.portal_home", role="admin"))
        adm_d = dict(adm)
        record_audit_event(
            "admin_mfa_login_verified",
            actor_role="admin",
            actor_id=admin_id,
            actor_name=adm_d.get("username") or username,
            target_type="admin",
            target_id=admin_id,
            summary="Administrator login passed TOTP/recovery MFA verification.",
            conn=conn,
        )
        conn.commit()
        if not emg_uid:
            prompt = _check_single_session_takeover("admin", adm_d, confirm_takeover, client_tab_id=client_tab_id)
            if prompt:
                return prompt
        resp = _complete_role_web_login(conn, "admin", adm_d, client_tab_id=client_tab_id)
        if emg_uid and emg_exp > time.time():
            session["emergency_grant_uid"] = emg_uid
            session["emergency_grant_exp"] = emg_exp
        return resp
    finally:
        conn.close()


@public_bp.route("/logout", methods=["GET", "POST"])
def logout() -> Any:
    target_role = (request.values.get("role") or "").strip().lower()
    reason = (request.values.get("reason") or "").strip().lower()
    resume_next = (request.values.get("next") or "").strip()
    if target_role in ("admin", "teacher", "student", "developer"):
        role, uid, _, _, tbl = get_active_web_session(preferred_role=target_role)
        if role == target_role and uid and tbl:
            clear_web_db_token(tbl, uid)
        clear_web_role_session(target_role)
        if reason == "timeout" and _is_role_resume_url_allowed(target_role, resume_next):
            session["post_login_resume_url"] = resume_next
        msg = (
            "Signed out automatically after 10 minutes of browser inactivity. Your page and unsaved form state have been saved."
            if reason == "timeout"
            else f"Signed out of {target_role.title()} portal safely."
        )
        flash(msg, "warning" if reason == "timeout" else "info")
        if target_role == "developer":
            return redirect(url_for("developer.developer_login"))
        return redirect(url_for("public.portal_home", role=target_role))

    # No specific role requested -> sign out all active web roles cleanly
    for r in ("admin", "teacher", "student", "developer"):
        rr, uid, _, _, tbl = get_active_web_session(preferred_role=r)
        if rr == r and uid and tbl:
            clear_web_db_token(tbl, uid)
        clear_web_role_session(r)
    session.pop("pending_takeover", None)
    if reason == "timeout" and resume_next and is_safe_redirect(resume_next):
        session["post_login_resume_url"] = resume_next
    flash(
        "Signed out automatically after 10 minutes of browser inactivity. Your page and unsaved form state have been saved."
        if reason == "timeout"
        else "You have been signed out safely.",
        "warning" if reason == "timeout" else "info",
    )
    return redirect(url_for("public.portal_home"))


# ------------------------------------------------------------------------------
# Multi-Way Account Recovery & Password Reset (Zero Test-OTP Leakage)
# ------------------------------------------------------------------------------
def _configured_master_key() -> str:
    mk = (load_secrets().get("MASTER_KEY") or "").strip()
    return "" if (not mk or mk.startswith("CHANGE_THIS")) else mk


def _find_account_for_recovery(conn: Any, role: str, query: str) -> Optional[Dict[str, Any]]:
    q = (query or "").strip()
    if not q or role not in ("student", "teacher", "admin"):
        return None
    tbl = ROLE_TABLE_MAP[role]
    phone10, _ = normalize_mobile_10(q, required=False)
    p_cand = phone10 or q
    if role == "student":
        row = conn.execute(
            """
            SELECT id, username, name AS display_name, email, phone, dob, admission_number
            FROM students
            WHERE LOWER(TRIM(COALESCE(email,''))) = LOWER(?)
               OR phone = ? OR phone = ?
               OR LOWER(TRIM(username)) = LOWER(?)
               OR (TRIM(COALESCE(admission_number,'')) != '' AND TRIM(admission_number) = ?)
            LIMIT 1
            """,
            (q, q, p_cand, q, q),
        ).fetchone()
    else:
        row = conn.execute(
            f"""
            SELECT id, username, full_name AS display_name, email, phone, dob
            FROM {tbl}
            WHERE LOWER(TRIM(COALESCE(email,''))) = LOWER(?)
               OR phone = ? OR phone = ?
               OR LOWER(TRIM(username)) = LOWER(?)
            LIMIT 1
            """,
            (q, q, p_cand, q),
        ).fetchone()
    return dict(row) if row else None


def _find_account_by_personal_details(conn: Any, role: str, full_name: str, dob: str, mobile_raw: str) -> Optional[Dict[str, Any]]:
    if role not in ("student", "teacher", "admin"):
        return None
    clean_name = (full_name or "").strip().lower()
    clean_dob = (dob or "").strip()[:10]
    phone10, p_err = normalize_mobile_10(mobile_raw, required=True)
    if not clean_name or not clean_dob or p_err or not phone10:
        return None
    tbl = ROLE_TABLE_MAP[role]
    name_col = "name" if role == "student" else "full_name"
    extra_cols = ", admission_number" if role == "student" else ""
    row = conn.execute(
        f"""
        SELECT id, username, {name_col} AS display_name, email, phone, dob{extra_cols}
        FROM {tbl}
        WHERE LOWER(TRIM(COALESCE({name_col},''))) = ?
          AND TRIM(COALESCE(dob,'')) = ?
          AND (phone = ? OR substr(replace(replace(phone,'+',''),' ',''), -10) = ?)
        LIMIT 1
        """,
        (clean_name, clean_dob, phone10, phone10),
    ).fetchone()
    return dict(row) if row else None


@public_bp.route("/auth/recover-id/search", methods=["POST"])
def recover_id_search() -> Any:
    if is_rate_limited("recover_id", max_attempts=20, window_sec=300):
        return jsonify({"ok": False, "error": "Too many recovery requests. Please try again in a few minutes."}), 429

    body = request.get_json(silent=True) or request.form
    role = (body.get("role") or "student").strip().lower()
    if role not in ("student", "teacher", "admin"):
        return jsonify({"ok": False, "error": "Select a valid role (student, teacher, or admin)."}), 400
    method = (body.get("method") or "auto").strip().lower()
    query = (body.get("query") or body.get("identifier") or "").strip()
    preferred_channel = (body.get("channel") or "").strip().lower()

    conn = get_db_connection()
    try:
        # Way 1: Direct Name + Date of Birth + 10-Digit Mobile match (brute-force protected)
        if method == "details":
            full_name = (body.get("full_name") or body.get("name") or "").strip()
            dob = (body.get("dob") or "").strip()
            mobile = (body.get("phone") or body.get("mobile") or "").strip()
            phone10, p_err = normalize_mobile_10(mobile, required=True)
            if not full_name or not dob or p_err:
                return jsonify({"ok": False, "error": p_err or "Full Name, Date of Birth, and 10-digit Mobile are all required."}), 400
            locked, rem = check_bruteforce_lock("recover_details", phone10)
            if locked:
                return jsonify({"ok": False, "error": f"Too many attempts. Try again in {max(1, rem)} seconds."}), 429
            acc = _find_account_by_personal_details(conn, role, full_name, dob, phone10)
            if not acc:
                record_bruteforce_failure("recover_details", phone10)
                return jsonify({"ok": False, "error": "No matching account found for the Name, DOB, and Mobile entered."}), 404
            clear_bruteforce_failures("recover_details", phone10)
            return jsonify({
                "ok": True,
                "direct_verified": True,
                "role": role,
                "username": acc["username"],
                "display_name": acc["display_name"],
                "admission_number": acc.get("admission_number") or "",
                "message": "Identity verified via personal details.",
            })

        # Way 2: Unrestricted MASTER_KEY recovery disabled for ordinary auth security policy
        if method == "master_key":
            log_app(f"Blocked ordinary MASTER_KEY ID recovery attempt for role={role}")
            return jsonify({
                "ok": False,
                "error": "Direct MASTER_KEY recovery is disabled in production security mode. Use verified Email/SMS OTP recovery or the audited MFA-protected emergency workflow.",
            }), 403

        # Way 3/4/5: Email / Mobile / Admission Number OTP verification
        if not query:
            return jsonify({"ok": False, "error": "Enter your registered email, 10-digit mobile number, or admission number."}), 400
        acc = _find_account_for_recovery(conn, role, query)
    finally:
        conn.close()

    if not acc:
        return jsonify({
            "ok": True,
            "direct_verified": False,
            "display_name": "Registered Account",
            "masked_target": "registered contact",
            "delivery_message": "If a matching account exists, a 6-digit verification OTP has been dispatched.",
        })

    if preferred_channel == "sms" and acc.get("phone"):
        target = acc["phone"]
        otp_chan = "sms"
    elif preferred_channel == "email" and acc.get("email"):
        target = acc["email"]
        otp_chan = "email"
    elif method == "mobile" and acc.get("phone"):
        target = acc["phone"]
        otp_chan = "sms"
    elif method == "email" and acc.get("email"):
        target = acc["email"]
        otp_chan = "email"
    else:
        target = acc.get("email") or acc.get("phone") or acc["username"]
        otp_chan = None

    otp_res = issue_otp("recover_id", target, channel=otp_chan)
    session["recover_id_ctx"] = {
        "role": role,
        "user_id": int(acc["id"]),
        "username": acc["username"],
        "display_name": acc["display_name"],
        "admission_number": acc.get("admission_number") or "",
        "email": acc.get("email") or "",
        "phone": acc.get("phone") or "",
        "target": target,
        "exp": time.time() + 600,
    }
    return jsonify({
        "ok": True,
        "direct_verified": False,
        "display_name": acc["display_name"],
        "masked_target": mask_sensitive(target, 4),
        "has_email": bool(acc.get("email")),
        "has_phone": bool(acc.get("phone")),
        "delivery_message": otp_res["message"],
    })


@public_bp.route("/auth/recover-id/resend", methods=["POST"])
def recover_id_resend() -> Any:
    if is_rate_limited("recover_id_resend", max_attempts=10, window_sec=300):
        return jsonify({"ok": False, "error": "Please wait before requesting another OTP."}), 429
    body = request.get_json(silent=True) or request.form
    ctx = session.get("recover_id_ctx")
    if not isinstance(ctx, dict) or float(ctx.get("exp") or 0) < time.time():
        return jsonify({"ok": False, "error": "Recovery session expired. Please search again."}), 400
    ch = (body.get("channel") or "").strip().lower()
    target = ctx["target"]
    otp_chan = None
    if ch == "sms" and ctx.get("phone"):
        target = ctx["phone"]
        otp_chan = "sms"
    elif ch == "email" and ctx.get("email"):
        target = ctx["email"]
        otp_chan = "email"
    ctx["target"] = target
    ctx["exp"] = time.time() + 600
    session["recover_id_ctx"] = ctx
    otp_res = issue_otp("recover_id", target, channel=otp_chan)
    return jsonify({"ok": True, "masked_target": mask_sensitive(target, 4), "delivery_message": otp_res["message"]})


@public_bp.route("/auth/recover-id/verify", methods=["POST"])
def recover_id_verify() -> Any:
    if is_rate_limited("recover_id_verify", max_attempts=15, window_sec=300):
        return jsonify({"ok": False, "error": "Too many verification attempts. Please wait a few minutes."}), 429
    body = request.get_json(silent=True) or request.form
    otp_code = (body.get("otp") or "").strip()
    if not otp_code:
        return jsonify({"ok": False, "error": "Verification OTP is required and cannot be left blank."}), 400
    ctx = session.get("recover_id_ctx")
    if not isinstance(ctx, dict) or float(ctx.get("exp") or 0) < time.time():
        return jsonify({"ok": False, "error": "Recovery session expired. Please search again."}), 400
    ok, msg = verify_otp("recover_id", ctx["target"], otp_code)
    if not ok:
        return jsonify({"ok": False, "error": msg}), 400
    session.pop("recover_id_ctx", None)
    return jsonify({
        "ok": True,
        "role": ctx["role"],
        "username": ctx["username"],
        "display_name": ctx["display_name"],
        "admission_number": ctx.get("admission_number") or "",
    })


@public_bp.route("/auth/reset-password/search", methods=["POST"])
def reset_password_search() -> Any:
    if is_rate_limited("reset_pw", max_attempts=20, window_sec=300):
        return jsonify({"ok": False, "error": "Too many password reset requests. Please try again later."}), 429

    body = request.get_json(silent=True) or request.form
    role = (body.get("role") or "student").strip().lower()
    if role not in ("student", "teacher", "admin"):
        return jsonify({"ok": False, "error": "Invalid role."}), 400
    method = (body.get("method") or "otp").strip().lower()
    identifier = (body.get("identifier") or body.get("username") or "").strip()
    channel = (body.get("channel") or "").strip().lower()

    if not identifier:
        return jsonify({"ok": False, "error": "Enter your username, email, 10-digit mobile, or admission number."}), 400

    conn = get_db_connection()
    try:
        acc = _find_account_for_recovery(conn, role, identifier)
    finally:
        conn.close()
    if not acc:
        return jsonify({"ok": False, "error": f"No {role} account found for '{identifier}'."}), 404

    if method == "master_key":
        log_app(f"Blocked ordinary MASTER_KEY password reset attempt for role={role}")
        return jsonify({
            "ok": False,
            "error": "Direct MASTER_KEY password reset is disabled in production security mode. Use verified Email/SMS OTP recovery or the audited MFA-protected emergency workflow.",
        }), 403

    if channel == "sms" and acc.get("phone"):
        target = acc["phone"]
        otp_chan = "sms"
    elif channel == "email" and acc.get("email"):
        target = acc["email"]
        otp_chan = "email"
    else:
        target = acc.get("email") or acc.get("phone") or acc["username"]
        otp_chan = None

    otp_res = issue_otp("reset_password", target, channel=otp_chan)
    session["reset_pw_ctx"] = {
        "role": role,
        "user_id": int(acc["id"]),
        "username": acc["username"],
        "display_name": acc["display_name"],
        "email": acc.get("email") or "",
        "phone": acc.get("phone") or "",
        "target": target,
        "verified": False,
        "exp": time.time() + 600,
    }
    return jsonify({
        "ok": True,
        "direct_verified": False,
        "display_name": acc["display_name"],
        "masked_target": mask_sensitive(target, 4),
        "has_email": bool(acc.get("email")),
        "has_phone": bool(acc.get("phone")),
        "delivery_message": otp_res["message"],
    })


@public_bp.route("/auth/reset-password/resend", methods=["POST"])
def reset_password_resend() -> Any:
    if is_rate_limited("reset_pw_resend", max_attempts=10, window_sec=300):
        return jsonify({"ok": False, "error": "Please wait before requesting another OTP."}), 429
    body = request.get_json(silent=True) or request.form
    ctx = session.get("reset_pw_ctx")
    if not isinstance(ctx, dict) or float(ctx.get("exp") or 0) < time.time():
        return jsonify({"ok": False, "error": "Password reset session expired. Start again."}), 400
    ch = (body.get("channel") or "").strip().lower()
    target = ctx["target"]
    otp_chan = None
    if ch == "sms" and ctx.get("phone"):
        target = ctx["phone"]
        otp_chan = "sms"
    elif ch == "email" and ctx.get("email"):
        target = ctx["email"]
        otp_chan = "email"
    ctx["target"] = target
    ctx["exp"] = time.time() + 600
    session["reset_pw_ctx"] = ctx
    otp_res = issue_otp("reset_password", target, channel=otp_chan)
    return jsonify({"ok": True, "masked_target": mask_sensitive(target, 4), "delivery_message": otp_res["message"]})


@public_bp.route("/auth/reset-password/verify-otp", methods=["POST"])
def reset_password_verify_otp() -> Any:
    if is_rate_limited("reset_pw_verify", max_attempts=15, window_sec=300):
        return jsonify({"ok": False, "error": "Too many verification attempts. Please wait a few minutes."}), 429
    body = request.get_json(silent=True) or request.form
    otp_code = (body.get("otp") or "").strip()
    if not otp_code:
        return jsonify({"ok": False, "error": "Verification OTP is required and cannot be left blank."}), 400
    ctx = session.get("reset_pw_ctx")
    if not isinstance(ctx, dict) or float(ctx.get("exp") or 0) < time.time():
        return jsonify({"ok": False, "error": "Password reset session expired. Start again."}), 400
    ok, msg = verify_otp("reset_password", ctx["target"], otp_code)
    if not ok:
        return jsonify({"ok": False, "error": msg}), 400
    ctx["verified"] = True
    session["reset_pw_ctx"] = ctx
    return jsonify({"ok": True, "message": "OTP verified. Enter your new password."})


@public_bp.route("/auth/reset-password/confirm", methods=["POST"])
def reset_password_confirm() -> Any:
    body = request.get_json(silent=True) or request.form
    new_pw = body.get("new_password") or ""
    confirm_pw = body.get("confirm_password") if "confirm_password" in body else new_pw
    ctx = session.get("reset_pw_ctx")
    if not isinstance(ctx, dict) or not ctx.get("verified") or float(ctx.get("exp") or 0) < time.time():
        return jsonify({"ok": False, "error": "Please complete OTP verification first."}), 400
    if len(new_pw) < 8:
        return jsonify({"ok": False, "error": "New password must be at least 8 characters."}), 400
    if new_pw != confirm_pw:
        return jsonify({"ok": False, "error": "Passwords do not match."}), 400

    role = str(ctx["role"])
    uid = int(ctx["user_id"])
    tbl = ROLE_TABLE_MAP.get(role)
    if not tbl:
        return jsonify({"ok": False, "error": "Invalid role."}), 400
    now_str = now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")
    conn = get_db_connection()
    try:
        conn.execute(
            f"UPDATE {tbl} SET password_hash = ?, active_session_token = '', updated_at = ? WHERE id = ?",
            (hash_password(new_pw), now_str, uid),
        )
        conn.commit()
    finally:
        conn.close()
    from app.core.sessions import revoke_all_user_web_sessions
    revoke_all_user_web_sessions(role, uid)
    session.pop("reset_pw_ctx", None)
    log_app(f"Password reset completed via OTP for {role}:{ctx['username']}")
    return jsonify({"ok": True, "message": f"Password updated for @{ctx['username']}! You can sign in now."})


# ------------------------------------------------------------------------------
# Registration OTP Endpoints & Next Admission/Roll Number Preview API
# ------------------------------------------------------------------------------
@public_bp.route("/auth/reg-otp/send", methods=["POST"])
@require_module("module_admissions")
def send_reg_otp() -> Any:
    if is_rate_limited("reg_otp_send", max_attempts=15, window_sec=300):
        return jsonify({"ok": False, "error": "Too many OTP requests. Please wait a few minutes."}), 429
    body = request.get_json(silent=True) or request.form
    raw_target = (body.get("target") or body.get("email") or body.get("phone") or "").strip()
    if not raw_target:
        return jsonify({"ok": False, "error": "Provide email or 10-digit mobile number to receive OTP."}), 400
    target = raw_target
    if "@" not in raw_target:
        phone10, p_err = normalize_mobile_10(raw_target, required=True)
        if p_err:
            return jsonify({"ok": False, "error": p_err}), 400
        target = phone10
    res = issue_otp("self_registration", target)
    session["reg_otp_target"] = target.lower()
    session["reg_otp_verified"] = False
    return jsonify({"ok": True, "message": res["message"], "channel": res["channel"]})


@public_bp.route("/auth/reg-otp/verify", methods=["POST"])
@require_module("module_admissions")
def verify_reg_otp() -> Any:
    if is_rate_limited("reg_otp_verify", max_attempts=15, window_sec=300):
        return jsonify({"ok": False, "error": "Too many verification attempts. Please wait a few minutes."}), 429
    body = request.get_json(silent=True) or request.form
    otp = (body.get("otp") or "").strip()
    if not otp:
        return jsonify({"ok": False, "error": "Verification OTP is required and cannot be left blank."}), 400
    sess_target = str(session.get("reg_otp_target") or "").strip().lower()
    if not sess_target:
        return jsonify({"ok": False, "error": "Request a verification OTP first."}), 400
    raw_target = (body.get("target") or sess_target).strip()
    target = raw_target
    if raw_target and "@" not in raw_target:
        phone10, _ = normalize_mobile_10(raw_target, required=False)
        if phone10:
            target = phone10
    if target.lower() != sess_target:
        return jsonify({"ok": False, "error": "Verification target does not match the OTP recipient."}), 400
    ok, msg = verify_otp("self_registration", sess_target, otp)
    if not ok:
        return jsonify({"ok": False, "error": msg}), 400
    session["reg_otp_verified"] = True
    return jsonify({"ok": True, "message": "Contact verified successfully!"})


@public_bp.route("/api/search/students")
def api_cached_student_search() -> Any:
    """
    Reusable 5-minute cached typo-tolerant Student Picker API (15 students/page).
    Used across Admin & Teacher portals (Fees, Admissions, Dossier Picker, etc.)
    so even 50,000+ students never require manual dropdown scrolling or repeated full scans.
    """
    is_admin = bool(session.get("admin_logged_in") and session.get("admin_id"))
    is_teacher = bool(session.get("teacher_id") and not session.get("teacher_pending"))
    if not (is_admin or is_teacher):
        return jsonify({"ok": False, "error": "Authentication required."}), 401
    teacher_can_fees = is_admin
    teacher_allowed_pairs: Optional[set[tuple[str, str]]] = None
    if is_teacher and not is_admin:
        _tc = get_db_connection()
        try:
            _tr = _tc.execute(
                "SELECT status, COALESCE(can_update_fees, 0) AS can_update_fees FROM teachers WHERE id = ?",
                (int(session["teacher_id"]),),
            ).fetchone()
            if not _tr or str(_tr["status"] or "") != "Active":
                return jsonify({"ok": False, "error": "Active faculty account required."}), 403
            teacher_can_fees = int(_tr["can_update_fees"] or 0) == 1
            from app.modules.upgrades.portal_upgrades_routes import _teacher_assigned_pairs
            teacher_allowed_pairs = _teacher_assigned_pairs(_tc, int(session["teacher_id"]))
        finally:
            _tc.close()

    q = (request.args.get("q") or "").strip()
    cls = (request.args.get("school_class") or "").strip()
    batch = (request.args.get("batch") or "").strip()
    status = (request.args.get("status") or "Active").strip()
    gender = (request.args.get("gender") or "").strip()
    page = request.args.get("page", 1, type=int) or 1
    from app.services.portal_helpers import resolve_per_page
    per_page = resolve_per_page(request.args, default=DEFAULT_PAGE_SIZE)
    search_id = (request.args.get("search_id") or "").strip()
    allow_all = (request.args.get("allow_all") or "").strip() == "1"

    if not (q or cls or batch or search_id or allow_all):
        return jsonify({
            "ok": True,
            "items": [],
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
            "cache_ttl_sec": 0,
            "requires_query": True,
            "message": "Enter a student name, admission number, roll number, or mobile and click Search.",
        })

    conn = get_db_connection()
    try:
        pager = search_students_cached(
            conn,
            query=q,
            school_class=cls,
            batch=batch,
            status=status,
            gender=gender,
            page=page,
            per_page=per_page,
            search_id=search_id,
        )
    finally:
        conn.close()

    raw_items = pager["items"]
    if is_teacher and not is_admin:
        from app.modules.upgrades.portal_upgrades_routes import _pair_allowed
        raw_items = [
            r for r in raw_items
            if _pair_allowed(teacher_allowed_pairs or set(), r.get("school_class"), r.get("batch"))
        ]
    items = []
    for r in raw_items:
        item = {
            "id": int(r["id"]),
            "name": r.get("name") or "",
            "username": r.get("username") or "",
            "father_name": r.get("father_name") or "",
            "school_class": r.get("school_class") or "",
            "batch": r.get("batch") or "",
            "roll_number": r.get("roll_number") or "",
            "admission_number": r.get("admission_number") or "",
            "phone": mask_phone_value(r.get("phone") or "", r.get("gender") or ""),
            "gender": r.get("gender") or "",
            "status": r.get("status") or "Active",
        }
        if teacher_can_fees:
            item["monthly_fee"] = float(r.get("monthly_fee") or 0.0)
            item["bus_monthly_fee"] = float(r.get("bus_monthly_fee") or 0.0)
        items.append(item)
    return jsonify({
        "ok": True,
        "items": items,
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
        "cache_ttl_sec": pager["cache_ttl_sec"],
    })


@public_bp.route("/api/student/next-numbers")
def api_student_next_numbers() -> Any:
    """Authorized staff preview of next 5-digit Admission Number & Roll Number."""
    if not (session.get("admin_logged_in") or (session.get("teacher_id") and not session.get("teacher_pending"))):
        return jsonify({"ok": False, "error": "Authentication required."}), 401
    if is_rate_limited("student_next_nums", max_attempts=60, window_sec=300):
        return jsonify({"ok": False, "error": "Too many requests."}), 429
    school_class = (request.args.get("school_class") or "").strip()
    batch = (request.args.get("batch") or "").strip()
    acad_sess = (request.args.get("academic_session") or get_default_academic_session()).strip()
    from app.services.admission_numbers import peek_next_admission_number
    conn = get_db_connection()
    try:
        adm_no = peek_next_admission_number(conn, tenant_id=1)
        roll_no = generate_next_roll_number(conn, school_class, batch) if school_class else ""
    finally:
        conn.close()
    return jsonify({"ok": True, "admission_number": adm_no, "roll_number": roll_no, "academic_session": acad_sess})


@public_bp.route("/api/student/check-availability")
def api_student_check_availability() -> Any:
    """Authorized staff availability check for 5-digit Admission Number & Roll Number (no PII leaked)."""
    if not (session.get("admin_logged_in") or (session.get("teacher_id") and not session.get("teacher_pending"))):
        return jsonify({"ok": False, "error": "Authentication required."}), 401
    if is_rate_limited("student_check_avail", max_attempts=60, window_sec=300):
        return jsonify({"ok": False, "error": "Too many requests."}), 429
    adm = (request.args.get("admission_number") or "").strip()
    roll = (request.args.get("roll_number") or "").strip()
    school_class = (request.args.get("school_class") or "").strip()
    batch = (request.args.get("batch") or "").strip()
    exclude_id = request.args.get("exclude_id", type=int) or None
    res: Dict[str, Any] = {"ok": True}
    conn = get_db_connection()
    try:
        if adm:
            ok_a, msg_a = check_admission_number_available(conn, adm, exclude_student_id=exclude_id)
            res["admission_available"] = ok_a
            res["admission_message"] = msg_a
        if roll and school_class:
            ok_r, msg_r = check_roll_number_available(conn, school_class, batch, roll, exclude_student_id=exclude_id)
            res["roll_available"] = ok_r
            res["roll_message"] = msg_r
    finally:
        conn.close()
    return jsonify(res)


# ------------------------------------------------------------------------------
# Student & Teacher Self-Registration (Module-Guarded: `module_admissions`)
# ------------------------------------------------------------------------------
@public_bp.route("/register/student", methods=["GET", "POST"])
@require_module("module_admissions")
def student_register_step1() -> Any:
    settings = get_all_settings()
    if not settings.get("student_registration_open", True):
        flash("Online student registration is currently closed.", "warning")
        return redirect(url_for("public.portal_home"))

    if request.method == "POST":
        name = (request.form.get("name") or "").strip().upper()
        name_hi = (request.form.get("name_hi") or "").strip()[:120]
        father_name = (request.form.get("father_name") or "").strip().upper()
        father_name_hi = (request.form.get("father_name_hi") or "").strip()[:120]
        mother_name = (request.form.get("mother_name") or "").strip().upper()
        mother_name_hi = (request.form.get("mother_name_hi") or "").strip()[:120]
        username = (request.form.get("username") or "").strip()
        password = request.form.get("password") or ""
        confirm_password = request.form.get("confirm_password")
        if confirm_password is not None and confirm_password != password:
            flash("Password and confirm password do not match.", "danger")
            return render_template("student/register_step1.html", form_data=request.form), 400
        email = (request.form.get("email") or "").strip().lower()
        phone, p_err = validate_phone(request.form.get("phone"), required=True)
        raw_dob = (request.form.get("dob") or "").strip()
        from app.core.validators.identity import normalize_and_validate_dob
        dob, is_minor, dob_err = normalize_and_validate_dob(raw_dob, required=False)
        if dob_err:
            flash(dob_err, "danger")
            return render_template("student/register_step1.html", form_data=request.form)
        gender = (request.form.get("gender") or "").strip()
        school_class = (request.form.get("school_class") or "").strip()
        batch = (request.form.get("batch") or "").strip()
        stream = (request.form.get("stream") or "").strip()

        from app.config.settings import validate_configured_class_batch
        school_class, batch, cb_err = validate_configured_class_batch(
            school_class,
            batch,
            settings=settings,
            require_class=True,
            require_batch=True,
        )
        if cb_err:
            flash(cb_err, "danger")
            return render_template("student/register_step1.html", form_data=request.form), 400

        if not name or not username or len(password) < 6 or p_err:
            flash(p_err or "Name, username, and password (min 6 characters) are required.", "danger")
            return render_template("student/register_step1.html", form_data=request.form)

        if settings.get("require_reg_otp"):
            otp_target = str(session.get("reg_otp_target") or "").strip().lower()
            phone10 = "".join(ch for ch in (phone or "") if ch.isdigit())[-10:]
            target_digits = "".join(ch for ch in otp_target if ch.isdigit())[-10:]
            matches_target = bool(otp_target) and (
                (email and otp_target == email) or (phone10 and target_digits and phone10 == target_digits)
            )
            if not session.get("reg_otp_verified") or not matches_target:
                flash("OTP verification is required for the email/mobile submitted. Please verify your 6-digit OTP.", "danger")
                return render_template("student/register_step1.html", form_data=request.form)

        conn = get_db_connection()
        try:
            dup = conn.execute("SELECT 1 FROM students WHERE LOWER(username)=LOWER(?)", (username,)).fetchone()
            dup2 = conn.execute("SELECT 1 FROM pending_registrations WHERE LOWER(username)=LOWER(?) AND status='Pending'", (username,)).fetchone()
            if dup or dup2:
                flash(f"Username '{username}' is already taken.", "danger")
                return render_template("student/register_step1.html", form_data=request.form)
        finally:
            conn.close()

        session["reg_step1"] = {
            "name": name,
            "name_hi": name_hi,
            "father_name": father_name,
            "father_name_hi": father_name_hi,
            "mother_name": mother_name,
            "mother_name_hi": mother_name_hi,
            "username": username,
            "password_hash": hash_password(password),
            "email": email,
            "phone": phone,
            "dob": dob,
            "is_minor": 1 if is_minor else 0,
            "gender": gender,
            "school_class": school_class,
            "batch": batch,
            "stream": stream,
        }
        return redirect(url_for("public.student_register_step2"))

    return render_template("student/register_step1.html", form_data=session.get("reg_step1") or {})


@public_bp.route("/register/student/address", methods=["GET", "POST"])
@require_module("module_admissions")
def student_register_step2() -> Any:
    step1 = session.get("reg_step1")
    if not step1:
        return redirect(url_for("public.student_register_step1"))

    settings = get_all_settings()
    if not settings.get("student_registration_open", True):
        session.pop("reg_step1", None)
        flash("Online student registration is currently closed.", "warning")
        return redirect(url_for("public.portal_home"))

    cfg = get_institute_config()
    if request.method == "POST":
        if settings.get("require_reg_otp"):
            otp_target = str(session.get("reg_otp_target") or "").strip().lower()
            s_email = str(step1.get("email") or "").strip().lower()
            s_phone10 = "".join(ch for ch in str(step1.get("phone") or "") if ch.isdigit())[-10:]
            target_digits = "".join(ch for ch in otp_target if ch.isdigit())[-10:]
            if not session.get("reg_otp_verified") or not (
                otp_target and ((s_email and otp_target == s_email) or (s_phone10 and target_digits and s_phone10 == target_digits))
            ):
                flash("OTP verification expired or does not match registration contact. Please restart Step 1.", "danger")
                return redirect(url_for("public.student_register_step1"))

        from app.core.encryption_service import encrypt_sensitive
        from app.core.validators.identity import mask_identity_number, validate_optional_identity
        addr = normalize_address(request.form, default_country=cfg.get("DEFAULT_COUNTRY", "India"))
        address_line_hi = (request.form.get("address_line_hi") or "").strip()[:200]
        addr_err = validate_address_fields(addr, require_village=True, require_pin=True)
        id_type, nat_id_plain, nid_err = validate_optional_identity(request.form.get("national_id"), request.form.get("id_type") or "none")
        nat_id = encrypt_sensitive(nat_id_plain, purpose="pii") if nat_id_plain else ""
        nat_id_masked = mask_identity_number(nat_id_plain) if nat_id_plain else ""
        photo_name, p_err = save_validated_upload(request.files.get("photo"), step1["username"], ALLOWED_PHOTO_EXTS, MAX_PHOTO_BYTES, "Photo", PHOTOS_DIR)
        doc_name, d_err = save_validated_upload(request.files.get("id_doc"), f"{step1['username']}_doc", ALLOWED_DOC_EXTS, MAX_DOC_BYTES, "Supporting Document", PRIVATE_DOCS_DIR)
        if addr_err or nid_err or p_err or d_err:
            flash(" ".join(e for e in (addr_err, nid_err, p_err, d_err) if e), "danger")
            return render_template("student/register_step2.html", step1=step1, form_data=request.form)

        now_str = now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")
        acad_sess = get_default_academic_session()
        from app.database.schema import db_transaction
        from app.services.admission_numbers import (
            AdmissionNumberExhaustedError,
            allocate_admission_number,
        )
        try:
            with db_transaction(immediate=True) as tx:
                if tx.execute("SELECT 1 FROM students WHERE LOWER(username)=LOWER(?)", (step1["username"],)).fetchone() or tx.execute(
                    "SELECT 1 FROM pending_registrations WHERE LOWER(username)=LOWER(?) AND status='Pending'", (step1["username"],)
                ).fetchone():
                    flash(f"Username '{step1['username']}' is already taken.", "danger")
                    return redirect(url_for("public.student_register_step1"))
                adm_no = allocate_admission_number(tx, tenant_id=1, state="reserved")
                roll_no = generate_next_roll_number(tx, step1["school_class"], step1["batch"])
                cur = tx.execute(
                    """
                    INSERT INTO pending_registrations (
                        name, name_hi, father_name, father_name_hi, mother_name, mother_name_hi, email, phone, username, password_hash,
                        dob, is_minor, gender, roll_number, admission_number, academic_session, batch,
                        school_class, stream, admission_date,
                        address_line, address_line_hi, post_office, police_station, city_block, subdivision, district, state, country, postal_code,
                        national_id, id_type, national_id_masked, photo, id_doc, status, submitted_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Pending', ?)
                    """,
                    (
                        step1["name"], step1.get("name_hi", ""), step1["father_name"], step1.get("father_name_hi", ""),
                        step1["mother_name"], step1.get("mother_name_hi", ""), step1["email"], step1["phone"],
                        step1["username"], step1["password_hash"], step1["dob"], int(step1.get("is_minor") or 0), step1["gender"],
                        roll_no, adm_no, acad_sess, step1["batch"], step1["school_class"], step1["stream"],
                        now_str[:10],
                        addr["address_line"], address_line_hi, addr["post_office"], addr["police_station"], addr["city_block"], addr["subdivision"],
                        addr["district"], addr["state"], addr["country"], addr["postal_code"],
                        nat_id, id_type, nat_id_masked, photo_name, doc_name, now_str,
                    ),
                )
                tx.execute(
                    "UPDATE admission_number_ledger SET pending_registration_id = ? WHERE tenant_id = 1 AND admission_number = ?",
                    (int(cur.lastrowid), adm_no),
                )
        except AdmissionNumberExhaustedError as exc:
            flash(str(exc), "danger")
            return render_template("student/register_step2.html", step1=step1, form_data=request.form)
        session.pop("reg_step1", None)
        session.pop("reg_otp_verified", None)
        session.pop("reg_otp_target", None)
        return render_template("student/register_complete.html", student_name=step1["name"], username=step1["username"], admission_number=adm_no)

    return render_template("student/register_step2.html", step1=step1, form_data={})


@public_bp.route("/register/teacher", methods=["GET", "POST"])
@require_module("module_admissions")
def teacher_self_register() -> Any:
    settings = get_all_settings()
    if not settings.get("teacher_registration_open", True):
        flash("Online faculty registration is currently closed.", "warning")
        return redirect(url_for("public.portal_home"))

    cfg = get_institute_config()
    if request.method == "POST":
        full_name = (request.form.get("full_name") or "").strip().upper()
        full_name_hi = (request.form.get("full_name_hi") or "").strip()[:120]
        username = (request.form.get("username") or "").strip()
        password = request.form.get("password") or ""
        confirm_password = request.form.get("confirm_password")
        if confirm_password is not None and confirm_password != password:
            flash("Password and confirm password do not match.", "danger")
            return render_template("teacher/self_register.html", form_data=request.form), 400
        email = (request.form.get("email") or "").strip().lower()
        phone, p_err = validate_phone(request.form.get("phone"), required=True)
        nat_id, nid_err = validate_aadhaar_12(request.form.get("national_id"), required=False)
        from app.core.encryption_service import encrypt_sensitive as _enc_pii
        nat_id_enc = _enc_pii(nat_id) if nat_id else ""
        raw_sub = (request.form.get("subject") or "").strip()
        if raw_sub == "__NEW__":
            raw_sub = (request.form.get("subject_new") or "").strip()
        subject = raw_sub[:80] or "General"
        qualification = (request.form.get("qualification") or "").strip()
        addr = normalize_address(request.form, default_country=cfg.get("DEFAULT_COUNTRY", "India"))
        address_line_hi = (request.form.get("address_line_hi") or "").strip()[:200]
        addr_err = validate_address_fields(
            addr,
            require_village=("address_line" in request.form),
            require_pin=("postal_code" in request.form and bool((request.form.get("postal_code") or "").strip())),
        )

        if not full_name or not username or len(password) < 6 or p_err or nid_err or addr_err:
            flash(p_err or nid_err or addr_err or "Full name, username, and password (min 6 chars) are required.", "danger")
            return render_template("teacher/self_register.html", form_data=request.form)

        if settings.get("require_reg_otp"):
            otp_target = str(session.get("reg_otp_target") or "").strip().lower()
            phone10 = "".join(ch for ch in (phone or "") if ch.isdigit())[-10:]
            target_digits = "".join(ch for ch in otp_target if ch.isdigit())[-10:]
            matches_target = bool(otp_target) and (
                (email and otp_target == email) or (phone10 and target_digits and phone10 == target_digits)
            )
            if not session.get("reg_otp_verified") or not matches_target:
                flash("OTP verification is required for the email/mobile submitted before faculty registration.", "danger")
                return render_template("teacher/self_register.html", form_data=request.form)

        conn = get_db_connection()
        try:
            if conn.execute("SELECT 1 FROM teachers WHERE LOWER(username)=LOWER(?)", (username,)).fetchone():
                flash(f"Username '{username}' already exists.", "danger")
                return render_template("teacher/self_register.html", form_data=request.form)
            now_str = now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")
            conn.execute(
                """
                INSERT INTO teachers (
                    username, password_hash, full_name, full_name_hi, phone, email, national_id, subject, qualification,
                    address_line, address_line_hi, post_office, police_station, city_block, subdivision, district, state, country, postal_code,
                    status, joining_date, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Pending', ?, ?, ?)
                """,
                (
                    username, hash_password(password), full_name, full_name_hi, phone, email, nat_id_enc, subject, qualification,
                    addr["address_line"], address_line_hi, addr["post_office"], addr["police_station"], addr["city_block"], addr["subdivision"],
                    addr["district"], addr["state"], addr["country"], addr["postal_code"],
                    now_str[:10], now_str, now_str,
                ),
            )
            conn.commit()
        finally:
            conn.close()
        session.pop("reg_otp_verified", None)
        session.pop("reg_otp_target", None)
        flash("Faculty registration submitted! Please wait for Admin approval.", "success")
        return redirect(url_for("public.portal_home", role="teacher"))

    return render_template("teacher/self_register.html", form_data={})


# ------------------------------------------------------------------------------
# Public Privacy-Safe QR Verification Pages (Receipts & Admit Cards)
# ------------------------------------------------------------------------------
@public_bp.route("/verify/receipt/<token>")
def verify_receipt(token: str) -> Any:
    from app.services.portal_helpers import get_fee_row_with_student

    tok = (token or "").strip()
    if not tok:
        return render_template("public/verify_receipt.html", receipt=None, token=""), 404
    conn = get_db_connection()
    try:
        first = conn.execute(
            "SELECT id FROM fees WHERE verify_token = ? AND TRIM(COALESCE(verify_token, '')) <> '' ORDER BY id ASC LIMIT 1",
            (tok,),
        ).fetchone()
        rec = get_fee_row_with_student(conn, int(first["id"])) if first else None
    finally:
        conn.close()
    if rec:
        rec["student_name"] = rec.get("name") or rec.get("student_name") or "-"
    return render_template("public/verify_receipt.html", receipt=rec, token=tok)


@public_bp.route("/verify/receipt/<token>/pdf")
def verify_receipt_pdf(token: str) -> Any:
    """Serve the token-verified Official Student Copy Receipt PDF (for WhatsApp PDF + details sharing)."""
    from werkzeug.utils import secure_filename as _sf
    from app.services.pdf.pdf_receipt_and_marksheet_generator import build_candidate_receipts_pdf
    from app.services.portal_helpers import get_fee_row_with_student

    tok = (token or "").strip()
    if not tok:
        return "Receipt not found", 404
    conn = get_db_connection()
    try:
        first = conn.execute(
            "SELECT id FROM fees WHERE verify_token = ? AND TRIM(COALESCE(verify_token, '')) <> '' ORDER BY id ASC LIMIT 1",
            (tok,),
        ).fetchone()
        rec = get_fee_row_with_student(conn, int(first["id"])) if first else None
    finally:
        conn.close()
    if not rec:
        return "Receipt not found", 404

    v_url = f"{request.host_url.rstrip('/')}/verify/receipt/{tok}"
    pdf = build_candidate_receipts_pdf([rec], [v_url], layout="1up")
    safe_fname = _sf(f"{rec.get('receipt_no') or rec.get('id')}_student_receipt.pdf") or "fee_receipt.pdf"
    resp = Response(pdf, mimetype="application/pdf", headers={"Content-Disposition": f'inline; filename="{safe_fname}"'})
    resp.headers["Cache-Control"] = "private, max-age=300"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    return resp


@public_bp.route("/verify/admit/<token>")
def verify_admit(token: str) -> Any:
    from app.services.portal_helpers import ensure_exam_subject_scoping_schema, get_student_exam_subjects

    tok = (token or "").strip()
    if not tok:
        return render_template("public/verify_admit.html", admit=None, subjects=[], token=""), 404
    conn = get_db_connection()
    try:
        ensure_exam_subject_scoping_schema(conn)
        row = conn.execute(
            """
            SELECT ac.exam_roll_number, ac.seat_no, ac.room_no, ac.issued_at,
                   e.id AS exam_id, e.name AS exam_name, e.academic_session,
                   e.admit_cards_released, COALESCE(e.results_published, 0) AS results_published,
                   s.id AS student_id, s.name AS student_name, s.school_class, s.batch,
                   COALESCE(s.stream, '') AS stream, COALESCE(s.enrolled_subjects, '') AS enrolled_subjects,
                   s.admission_number
            FROM exam_admit_cards ac
            JOIN exams e ON e.id = ac.exam_id
            JOIN students s ON s.id = ac.student_id
            WHERE ac.verify_token = ?
              AND TRIM(COALESCE(ac.verify_token, '')) <> ''
              AND COALESCE(e.admit_cards_released, 0) = 1
            """,
            (tok,),
        ).fetchone()
        subjects = []
        if row:
            rd = dict(row)
            stu_scope = {
                "id": rd["student_id"],
                "school_class": rd["school_class"],
                "stream": rd["stream"],
                "enrolled_subjects": rd["enrolled_subjects"],
            }
            subjects = get_student_exam_subjects(conn, int(rd["exam_id"]), stu_scope)
    finally:
        conn.close()
    return render_template("public/verify_admit.html", admit=dict(row) if row else None, subjects=subjects, token=tok)


def _normalize_dob_iso(raw: Any) -> str:
    """Normalize YYYY-MM-DD / DD-MM-YYYY / DD/MM/YYYY date strings into canonical YYYY-MM-DD."""
    from datetime import datetime as _dt

    s = str(raw or "").strip()
    if not s:
        return ""
    s10 = s[:10]
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%Y/%m/%d"):
        try:
            return _dt.strptime(s10, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return ""


def _normalize_id_text(raw: Any) -> str:
    return re.sub(r"\s+", " ", str(raw or "").strip().lower())


def _select_alt_verification_fields(student_row: Dict[str, Any]) -> List[Dict[str, str]]:
    """
    Pick up to 2 populated identity fields from the student record when DOB is not on file.
    Never discloses that DOB is missing. Prefers fields not shown on public notice boards.
    """
    candidates: List[Dict[str, str]] = []
    if _normalize_id_text(student_row.get("father_name")):
        candidates.append({
            "key": "father_name",
            "label": "Father / Guardian Name",
            "type": "text",
            "placeholder": "Enter Father / Guardian Name",
        })
    phone_digits = re.sub(r"\D+", "", str(student_row.get("phone") or ""))
    if len(phone_digits) >= 4:
        candidates.append({
            "key": "phone_last4",
            "label": "Last 4 Digits of Registered Mobile",
            "type": "text",
            "pattern": "[0-9]{4}",
            "maxlength": "4",
            "placeholder": "e.g. 4563",
        })
    if _normalize_id_text(student_row.get("admission_number")):
        candidates.append({
            "key": "admission_number",
            "label": "Admission Number",
            "type": "text",
            "placeholder": "e.g. 26010",
        })
    if _normalize_id_text(student_row.get("mother_name")):
        candidates.append({
            "key": "mother_name",
            "label": "Mother's Name",
            "type": "text",
            "placeholder": "Enter Mother's Name",
        })
    if len(candidates) < 2 and _normalize_id_text(student_row.get("name")):
        candidates.append({
            "key": "name",
            "label": "Candidate Full Name",
            "type": "text",
            "placeholder": "Enter Candidate Full Name",
        })
    return candidates[:2]


def _verify_alt_identity_field(student_row: Dict[str, Any], field_key: str, submitted: Any) -> bool:
    """Constant-time verification of an alternate identity field against the student DB record."""
    if field_key == "phone_last4":
        sub_d = re.sub(r"\D+", "", str(submitted or ""))
        st_d = re.sub(r"\D+", "", str(student_row.get("phone") or ""))
        if len(sub_d) != 4 or len(st_d) < 4:
            return False
        return hmac.compare_digest(sub_d, st_d[-4:])
    if field_key in ("father_name", "mother_name", "admission_number", "name"):
        sub_n = _normalize_id_text(submitted)
        st_n = _normalize_id_text(student_row.get(field_key))
        if not sub_n or not st_n:
            return False
        return hmac.compare_digest(sub_n, st_n)
    return False


_ALT_FIELD_CATALOG: Dict[str, Dict[str, str]] = {
    "father_name": {"key": "father_name", "label": "Father / Guardian Name", "type": "text", "placeholder": "Enter Father / Guardian Name"},
    "phone_last4": {"key": "phone_last4", "label": "Last 4 Digits of Registered Mobile", "type": "text", "pattern": "[0-9]{4}", "maxlength": "4", "placeholder": "e.g. 4563"},
    "admission_number": {"key": "admission_number", "label": "Admission Number", "type": "text", "placeholder": "e.g. 26010"},
    "mother_name": {"key": "mother_name", "label": "Mother's Name", "type": "text", "placeholder": "Enter Mother's Name"},
    "name": {"key": "name", "label": "Candidate Full Name", "type": "text", "placeholder": "Enter Candidate Full Name"},
}


@public_bp.route("/results", methods=["GET", "POST"])
@require_module("module_exams")
def public_result_lookup() -> Any:
    """
    Public No-Login Exam Result Portal.
    Requires:
      1) Admit card released (`admit_cards_released = 1`),
      2) Results published (`results_published = 1`), AND
      3) Subject marks actually entered for the student.
    Verifies identity via Exam Roll Number + DOB; if DOB is not stored on the student
    record, silently transitions to alternate identity verification without disclosing
    that DOB is absent.
    """
    from app.services.portal_helpers import build_report_card_dataset

    conn = get_db_connection()
    try:
        published_exams = [
            dict(r)
            for r in conn.execute(
                """
                SELECT id, name, academic_session, exam_date, target_class, target_classes
                FROM exams
                WHERE COALESCE(admit_cards_released, 0) = 1
                  AND COALESCE(results_published, 0) = 1
                ORDER BY academic_session DESC, id DESC
                """
            ).fetchall()
        ]
    finally:
        conn.close()

    prefill_roll = re.sub(r"\s+", "", (request.args.get("roll") or request.form.get("exam_roll_number") or "").strip())
    prefill_exam_id = request.args.get("exam_id", type=int) or request.form.get("exam_id", type=int) or 0
    error_msg: Optional[str] = None
    challenge_fields: List[Dict[str, str]] = []
    challenge_token = ""
    result_data: Optional[Dict[str, Any]] = None

    generic_err = "We could not verify your details or this result is not published yet. Please check your Exam Roll Number and details and try again."

    if request.method == "POST":
        if is_rate_limited("public_result_lookup", max_attempts=15, window_sec=300):
            return (
                render_template(
                    "public/result_lookup.html",
                    published_exams=published_exams,
                    prefill_roll=prefill_roll,
                    prefill_exam_id=prefill_exam_id,
                    error_msg="Too many result verification attempts. Please wait a few minutes and try again.",
                    challenge_fields=[],
                    challenge_token="",
                    result_data=None,
                ),
                429,
            )

        step = (request.form.get("step") or "primary").strip().lower()

        def _fetch_eligible_candidate(c_conn: Any, roll_val: str, ex_id_filter: int) -> Optional[Dict[str, Any]]:
            sql = """
                SELECT ac.exam_id, ac.student_id, ac.exam_roll_number, ac.room_no, ac.seat_no,
                       e.name AS exam_name, e.academic_session,
                       s.name, s.father_name, s.mother_name, s.dob, s.phone, s.admission_number,
                       s.roll_number, s.school_class, s.batch, COALESCE(s.stream, '') AS stream, s.gender
                FROM exam_admit_cards ac
                JOIN exams e ON e.id = ac.exam_id
                JOIN students s ON s.id = ac.student_id
                WHERE TRIM(COALESCE(ac.exam_roll_number, '')) = ?
                  AND COALESCE(e.admit_cards_released, 0) = 1
                  AND COALESCE(e.results_published, 0) = 1
            """
            params: List[Any] = [roll_val]
            if ex_id_filter > 0:
                sql += " AND e.id = ?"
                params.append(ex_id_filter)
            sql += " ORDER BY e.id DESC LIMIT 1"
            row = c_conn.execute(sql, tuple(params)).fetchone()
            if not row:
                return None
            d = dict(row)
            entered_cnt = int(
                c_conn.execute(
                    """
                    SELECT COUNT(*) FROM student_marks
                    WHERE exam_id = ? AND student_id = ?
                      AND (marks_obtained IS NOT NULL OR COALESCE(is_absent, 0) = 1)
                    """,
                    (int(d["exam_id"]), int(d["student_id"])),
                ).fetchone()[0]
            )
            if entered_cnt <= 0:
                return None
            return d

        def _load_public_result(c_conn: Any, cand: Dict[str, Any]) -> Optional[Dict[str, Any]]:
            ds = build_report_card_dataset(c_conn, int(cand["exam_id"]), student_id=int(cand["student_id"]))
            if not ds or not ds.get("entries"):
                return None
            entry = ds["entries"][0]
            # Strip sensitive student fields before rendering publicly
            stu_pub = {
                "name": entry["student"].get("name") or cand.get("name") or "-",
                "father_name": entry["student"].get("father_name") or cand.get("father_name") or "-",
                "school_class": entry["student"].get("school_class") or cand.get("school_class") or "-",
                "batch": entry["student"].get("batch") or cand.get("batch") or "-",
                "stream": entry["student"].get("stream") or cand.get("stream") or "",
                "admission_number": entry["student"].get("admission_number") or cand.get("admission_number") or "-",
                "roll_number": entry["student"].get("roll_number") or cand.get("roll_number") or "-",
                "gender": entry["student"].get("gender") or cand.get("gender") or "-",
            }
            return {
                "exam": ds["exam"],
                "student": stu_pub,
                "exam_roll_number": cand["exam_roll_number"],
                "room_no": cand.get("room_no") or "",
                "seat_no": cand.get("seat_no") or "",
                "subjects": entry["subjects"],
                "summary": entry["summary"],
                "rank": entry["rank"],
            }

        if step == "alt_verify":
            submitted_tok = (request.form.get("challenge_token") or "").strip()
            ch = session.get("_pub_res_challenge")
            if (
                not isinstance(ch, dict)
                or not submitted_tok
                or not hmac.compare_digest(submitted_tok, str(ch.get("token") or ""))
                or time.time() > float(ch.get("exp") or 0)
            ):
                session.pop("_pub_res_challenge", None)
                error_msg = "Your verification session expired. Please enter your Exam Roll Number again."
            else:
                roll_val = str(ch.get("roll") or "")
                ex_id_val = int(ch.get("exam_id") or 0)
                req_keys = [k for k in (ch.get("fields") or []) if k in _ALT_FIELD_CATALOG]
                prefill_roll = roll_val
                prefill_exam_id = ex_id_val
                conn = get_db_connection()
                try:
                    cand = _fetch_eligible_candidate(conn, roll_val, ex_id_val)
                    if cand and req_keys and all(
                        _verify_alt_identity_field(cand, fk, request.form.get(f"alt_{fk}"))
                        for fk in req_keys
                    ):
                        result_data = _load_public_result(conn, cand)
                        session.pop("_pub_res_challenge", None)
                    else:
                        error_msg = "Verification details did not match our records. Please check and try again."
                        challenge_fields = [_ALT_FIELD_CATALOG[k] for k in req_keys]
                        challenge_token = submitted_tok
                finally:
                    conn.close()
        else:
            session.pop("_pub_res_challenge", None)
            if not prefill_roll:
                error_msg = "Please enter your Exam Roll Number."
            else:
                sub_dob = _normalize_dob_iso(request.form.get("dob") or "")
                conn = get_db_connection()
                try:
                    cand = _fetch_eligible_candidate(conn, prefill_roll, prefill_exam_id)
                    if not cand:
                        error_msg = generic_err
                    else:
                        stored_dob = _normalize_dob_iso(cand.get("dob"))
                        if stored_dob:
                            if sub_dob and hmac.compare_digest(sub_dob, stored_dob):
                                result_data = _load_public_result(conn, cand)
                                if not result_data:
                                    error_msg = generic_err
                            else:
                                error_msg = generic_err
                        else:
                            # DOB is not registered — do NOT tell the user! Smoothly ask for alternate identity fields.
                            alt_fields = _select_alt_verification_fields(cand)
                            if alt_fields:
                                tok = py_secrets.token_hex(16)
                                session["_pub_res_challenge"] = {
                                    "token": tok,
                                    "roll": cand["exam_roll_number"],
                                    "exam_id": int(cand["exam_id"]),
                                    "fields": [f["key"] for f in alt_fields],
                                    "exp": time.time() + 300.0,
                                }
                                challenge_fields = alt_fields
                                challenge_token = tok
                                prefill_exam_id = int(cand["exam_id"])
                            else:
                                error_msg = "Additional identity verification is required at the institute office to access this result."
                finally:
                    conn.close()

    return render_template(
        "public/result_lookup.html",
        published_exams=published_exams,
        prefill_roll=prefill_roll,
        prefill_exam_id=prefill_exam_id,
        error_msg=error_msg,
        challenge_fields=challenge_fields,
        challenge_token=challenge_token,
        result_data=result_data,
    )


# ------------------------------------------------------------------------------
# Google Play Store Mandatory Compliance Pages
# ------------------------------------------------------------------------------
@public_bp.route("/privacy-policy")
def privacy_policy() -> Any:
    return redirect(url_for("privacy.privacy_policy_versioned"))


@public_bp.route("/terms")
def terms_of_service() -> Any:
    return render_template("public/terms.html")


@public_bp.route("/account-deletion", methods=["GET", "POST"])
def account_deletion() -> Any:
    submitted = False
    if request.method == "POST":
        if is_rate_limited("account_deletion", max_attempts=5, window_sec=600):
            flash("Too many deletion requests submitted. Please wait before trying again.", "warning")
            return render_template("public/account_deletion.html", submitted=False), 429
        user_role = (request.form.get("user_role") or "student").strip().lower()
        if user_role not in ("student", "teacher", "admin"):
            user_role = "student"
        identifier = (request.form.get("identifier") or "").strip()[:120]
        email = (request.form.get("email") or "").strip().lower()[:160]
        reason = (request.form.get("reason") or "").strip()[:400]
        if not identifier:
            flash("Please provide your username, Student ID, or registered email.", "danger")
        elif email and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
            flash("Please provide a valid contact email address.", "danger")
        else:
            now_str = now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")
            conn = get_db_connection()
            try:
                conn.execute(
                    "INSERT INTO account_deletion_requests (user_role, identifier, email, reason, status, requested_at) VALUES (?, ?, ?, ?, 'Pending', ?)",
                    (user_role, identifier, email, reason, now_str),
                )
                conn.commit()
            finally:
                conn.close()
            submitted = True
            flash("Your account deletion request has been logged and will be processed by the Institute Data Protection Officer.", "success")
    return render_template("public/account_deletion.html", submitted=submitted)


# ------------------------------------------------------------------------------
# Browser Session Clock, Heartbeat, Drafts, Media & PWA Shell
# ------------------------------------------------------------------------------
@public_bp.route("/api/session/clock")
def session_clock() -> Any:
    now = now_in_timezone()
    cfg = get_institute_config()
    timeout_sec = int(cfg.get("INACTIVITY_TIMEOUT_SEC", 600))
    role, _, _, act_key, _ = get_active_web_session()
    rem = timeout_sec
    if role and act_key:
        try:
            rem = max(0, int(timeout_sec - (time.time() - float(session.get(act_key) or time.time()))))
        except (TypeError, ValueError):
            rem = timeout_sec
    return jsonify({
        "ok": True,
        "logged_in": bool(role),
        "role": role or "",
        "date_str": now.strftime("%d %b %Y"),
        "time_str": now.strftime("%I:%M:%S %p"),
        "remaining_seconds": rem,
        "timeout_seconds": timeout_sec,
    })


@public_bp.route("/api/session/heartbeat", methods=["POST"])
def session_heartbeat() -> Any:
    """
    Periodic session heartbeat.
    - Refreshes session activity ONLY when client reports active user interaction
      (click/keydown) AND the session has not already exceeded the 10-minute idle limit.
    - Verifies the DB single-session token so another-device takeovers are detected promptly.
    - When client reports active=false, returns true remaining seconds without extending.
    """
    cfg = get_institute_config()
    timeout_sec = int(cfg.get("INACTIVITY_TIMEOUT_SEC", 600))
    body = request.get_json(silent=True) or {}
    req_role = str(body.get("role") or request.args.get("role") or "").strip().lower() or None
    role, uid, tok_key, act_key, tbl = get_active_web_session(preferred_role=req_role)
    if not role or not uid or not act_key:
        return jsonify({"ok": False, "session_expired": True}), 401
    if tbl and tok_key and session.get(tok_key):
        conn_chk = get_db_connection()
        try:
            row_chk = conn_chk.execute(
                f"SELECT active_session_token FROM {tbl} WHERE id = ?",  # nosec B608
                (int(uid),),
            ).fetchone()
        finally:
            conn_chk.close()
        db_tok = str(row_chk["active_session_token"] or "") if row_chk else ""
        sess_tok = str(session.get(tok_key) or "")
        if not db_tok or not sess_tok or not hmac.compare_digest(db_tok, sess_tok):
            clear_web_role_session(role)
            return jsonify({"ok": False, "kicked_out": True, "session_expired": True}), 401
    now_ts = time.time()
    try:
        last_f = float(session.get(act_key) or 0)
    except (TypeError, ValueError):
        last_f = 0.0
    if last_f <= 0 or (now_ts - last_f) > timeout_sec:
        if tbl:
            clear_web_db_token(tbl, uid)
        clear_web_role_session(role)
        return jsonify({"ok": False, "session_expired": True}), 401
    is_active = body.get("active", True) is not False
    if is_active:
        session[act_key] = now_ts
        if tbl:
            touch_web_session_activity(tbl, uid, now_ts)
        sid_val = str(session.get(f"{role}_sid") or "")
        if sid_val and uid:
            from app.core.sessions import validate_and_touch_server_session
            validate_and_touch_server_session(sid_val, role, int(uid), idle_timeout_sec=timeout_sec, slide=True, now_ts=now_ts)
        return jsonify({"ok": True, "role": role, "remaining_seconds": timeout_sec, "extended": True})
    rem = max(0, int(timeout_sec - (now_ts - last_f)))
    return jsonify({"ok": True, "role": role, "remaining_seconds": rem, "extended": False})


@public_bp.route("/api/session/save-state", methods=["POST"])
def session_save_state() -> Any:
    """
    Persist current page URL, scroll offset, and half-filled form fields for the active
    authenticated user (e.g. debounced on input or immediately before 10-minute auto-logout).
    Does NOT slide the inactivity timeout. Strips passwords, OTPs, MFA, and CSRF tokens.
    """
    if is_rate_limited("session_save_state", max_attempts=60, window_sec=120):
        return jsonify({"ok": False, "error": "Too many state save requests."}), 429
    body = request.get_json(silent=True) or {}
    req_role = str(body.get("role") or request.args.get("role") or "").strip().lower() or None
    role, uid, _, _, _ = get_active_web_session(preferred_role=req_role)
    if not role or not uid or role not in ("admin", "teacher", "student", "developer"):
        return jsonify({"ok": False, "error": "Authentication required."}), 401

    clean = _sanitize_state_payload(body)
    if not clean:
        return jsonify({"ok": False, "error": "Empty state payload."}), 400

    path_key = _normalize_state_path(clean.get("path") or clean.get("url") or "/")
    page_draft_key = f"page:{path_key}"[:170]
    now_str = now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")

    has_edits = bool(clean.get("forms") or clean.get("standalone") or clean.get("widgets"))
    session_meta = {
        "url": clean.get("url") or path_key,
        "path": path_key,
        "scroll_y": clean.get("scroll_y", 0),
        "auto_logout": bool(clean.get("auto_logout")),
        "saved_at": clean.get("saved_at", time.time()),
        "has_forms": has_edits,
    }
    conn = get_db_connection()
    try:
        conn.execute(
            """
            INSERT INTO user_drafts (role, user_id, page_key, payload_json, updated_at)
            VALUES (?, ?, '__session_state__', ?, ?)
            ON CONFLICT(role, user_id, page_key) DO UPDATE SET payload_json = excluded.payload_json, updated_at = excluded.updated_at
            """,
            (role, int(uid), json.dumps(session_meta)[:16384], now_str),
        )
        if has_edits or clean.get("scroll_y") or clean.get("auto_logout"):
            conn.execute(
                """
                INSERT INTO user_drafts (role, user_id, page_key, payload_json, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(role, user_id, page_key) DO UPDATE SET payload_json = excluded.payload_json, updated_at = excluded.updated_at
                """,
                (role, int(uid), page_draft_key, json.dumps(clean)[:131072], now_str),
            )
        conn.commit()
    finally:
        conn.close()
    return jsonify({
        "ok": True,
        "path": path_key,
        "saved_forms": len(clean.get("forms") or {}),
        "saved_standalone": len(clean.get("standalone") or {}),
    })


@public_bp.route("/api/session/restore-state", methods=["GET"])
def session_restore_state() -> Any:
    """Return saved page state & half-filled form/marks/attendance draft for the active authenticated user."""
    req_role = str(request.args.get("role") or "").strip().lower() or None
    role, uid, _, _, _ = get_active_web_session(preferred_role=req_role)
    if not role or not uid or role not in ("admin", "teacher", "student", "developer"):
        return jsonify({"ok": False, "error": "Authentication required."}), 401

    raw_path = (request.args.get("path") or "").strip()
    path_key = _normalize_state_path(raw_path) if raw_path else ""
    page_draft_key = f"page:{path_key}"[:170] if path_key else ""

    page_state: Dict[str, Any] = {}
    session_state: Dict[str, Any] = {}
    conn = get_db_connection()
    try:
        if page_draft_key:
            prow = conn.execute(
                "SELECT payload_json, updated_at FROM user_drafts WHERE role = ? AND user_id = ? AND page_key = ?",
                (role, int(uid), page_draft_key),
            ).fetchone()
            if prow and prow["payload_json"]:
                try:
                    parsed = json.loads(prow["payload_json"])
                    if isinstance(parsed, dict):
                        page_state = parsed
                        page_state["updated_at"] = prow["updated_at"]
                except ValueError:
                    page_state = {}
        srow = conn.execute(
            "SELECT payload_json, updated_at FROM user_drafts WHERE role = ? AND user_id = ? AND page_key = '__session_state__'",
            (role, int(uid)),
        ).fetchone()
        if srow and srow["payload_json"]:
            try:
                parsed_s = json.loads(srow["payload_json"])
                if isinstance(parsed_s, dict):
                    session_state = parsed_s
                    session_state["updated_at"] = srow["updated_at"]
            except ValueError:
                session_state = {}
    finally:
        conn.close()
    return jsonify({
        "ok": True,
        "role": role,
        "path": path_key,
        "state": page_state,
        "session_state": session_state,
    })


@public_bp.route("/api/session/clear-state", methods=["POST"])
def session_clear_state() -> Any:
    """Clear saved page form/marks/attendance draft after successful submit or user discard."""
    body = request.get_json(silent=True) or {}
    req_role = str(body.get("role") or request.args.get("role") or "").strip().lower() or None
    role, uid, _, _, _ = get_active_web_session(preferred_role=req_role)
    if not role or not uid or role not in ("admin", "teacher", "student", "developer"):
        return jsonify({"ok": False, "error": "Authentication required."}), 401

    raw_path = str(body.get("path") or request.args.get("path") or "").strip()
    clear_all = bool(body.get("clear_all"))
    conn = get_db_connection()
    try:
        if clear_all:
            conn.execute(
                "DELETE FROM user_drafts WHERE role = ? AND user_id = ? AND (page_key = '__session_state__' OR page_key LIKE 'page:%')",
                (role, int(uid)),
            )
        elif raw_path:
            page_draft_key = f"page:{_normalize_state_path(raw_path)}"[:170]
            conn.execute(
                "DELETE FROM user_drafts WHERE role = ? AND user_id = ? AND page_key = ?",
                (role, int(uid), page_draft_key),
            )
        conn.commit()
    finally:
        conn.close()
    return jsonify({"ok": True})


@public_bp.route("/api/draft/save", methods=["POST"])
def draft_save() -> Any:
    if is_rate_limited("draft_save", max_attempts=40, window_sec=120):
        return jsonify({"ok": False, "error": "Too many draft save requests."}), 429
    role, uid, _, _, _ = get_active_web_session()
    owner_role = role or "guest"
    owner_id = int(uid or 0)
    body = request.get_json(silent=True) or {}
    key = re.sub(r"[^a-zA-Z0-9_.:-]", "", str(body.get("page_key") or "default"))[:64] or "default"
    if not owner_id:
        tok = session.setdefault("guest_draft_tok", uuid.uuid4().hex[:12])
        key = f"{tok}:{key}"[:64]
    data_str = json.dumps(body.get("payload") or {})[:65536]
    now_str = now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")
    conn = get_db_connection()
    try:
        if not owner_id:
            cnt = int(conn.execute("SELECT COUNT(*) FROM user_drafts WHERE role = 'guest' AND page_key LIKE ?", (f"{session['guest_draft_tok']}:%",)).fetchone()[0])
            if cnt >= 10:
                return jsonify({"ok": False, "error": "Guest draft limit reached."}), 429
        conn.execute(
            """
            INSERT INTO user_drafts (role, user_id, page_key, payload_json, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(role, user_id, page_key) DO UPDATE SET payload_json = excluded.payload_json, updated_at = excluded.updated_at
            """,
            (owner_role, owner_id, key, data_str, now_str),
        )
        conn.commit()
    finally:
        conn.close()
    return jsonify({"ok": True})


@public_bp.route("/api/draft/load")
def draft_load() -> Any:
    role, uid, _, _, _ = get_active_web_session()
    owner_role = role or "guest"
    owner_id = int(uid or 0)
    key = re.sub(r"[^a-zA-Z0-9_.:-]", "", str(request.args.get("page_key") or "default"))[:64] or "default"
    if not owner_id:
        tok = session.get("guest_draft_tok", "")
        if not tok:
            return jsonify({"ok": True, "payload": None})
        key = f"{tok}:{key}"[:64]
    conn = get_db_connection()
    try:
        row = conn.execute(
            "SELECT payload_json FROM user_drafts WHERE role = ? AND user_id = ? AND page_key = ?",
            (owner_role, owner_id, key),
        ).fetchone()
    finally:
        conn.close()
    if not row:
        return jsonify({"ok": True, "payload": None})
    try:
        return jsonify({"ok": True, "payload": json.loads(row["payload_json"])})
    except Exception:
        return jsonify({"ok": True, "payload": None})


_SAFE_INLINE_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif"}


def _send_private_media_file(folder: str, safe_name: str) -> Response:
    """Serve private media with strict nosniff/private caching and sandbox+attachment for non-images."""
    ext = os.path.splitext(safe_name)[1].lower()
    is_raster_img = ext in _SAFE_INLINE_IMAGE_EXTS
    resp = send_from_directory(folder, safe_name, as_attachment=not is_raster_img)
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Cache-Control"] = "private, no-store, max-age=0"
    if not is_raster_img:
        resp.headers["Content-Security-Policy"] = "sandbox"
    return resp


def _resolve_media_owner_target(conn: Any, safe_name: str) -> Tuple[str, int]:
    """Resolve actual `(target_role, target_id)` owning a private media file for accurate audit trails."""
    row = conn.execute("SELECT id FROM students WHERE id_doc = ? OR photo = ? LIMIT 1", (safe_name, safe_name)).fetchone()
    if row:
        return "student", int(row["id"])
    row = conn.execute("SELECT id FROM pending_registrations WHERE id_doc = ? OR photo = ? LIMIT 1", (safe_name, safe_name)).fetchone()
    if row:
        return "pending_registration", int(row["id"])
    row = conn.execute("SELECT student_id FROM profile_edit_requests WHERE proof_doc = ? OR id_doc = ? OR photo = ? LIMIT 1", (safe_name, safe_name, safe_name)).fetchone()
    if row:
        return "student", int(row["student_id"])
    row = conn.execute("SELECT id FROM teachers WHERE id_doc = ? OR photo = ? OR signature_path = ? LIMIT 1", (safe_name, safe_name, safe_name)).fetchone()
    if row:
        return "teacher", int(row["id"])
    row = conn.execute("SELECT teacher_id FROM teacher_edit_requests WHERE proof_doc = ? OR id_doc = ? OR photo = ? LIMIT 1", (safe_name, safe_name, safe_name)).fetchone()
    if row:
        return "teacher", int(row["teacher_id"])
    return "document", 0


@public_bp.route("/media/<path:filename>")
def serve_private_media(filename: str) -> Any:
    import sqlite3 as _sq3
    from app.config.settings import LEGACY_PHOTOS_DIR
    from app.core.audit.service import record_sensitive_access

    role, uid, _, _, _ = get_active_web_session()
    if not role:
        return "Authentication required", 401
    # Developers NEVER access student/teacher photos, uploads, or private documents
    if role == "developer":
        return "Forbidden", 403
    safe = secure_filename(os.path.basename(filename or ""))
    if not safe:
        return "Invalid filename", 400

    for folder in (PHOTOS_DIR, PRIVATE_DOCS_DIR, LEGACY_PHOTOS_DIR, UPLOAD_DIR):
        real_folder = os.path.realpath(folder)
        cand = os.path.realpath(os.path.join(real_folder, safe))
        if not cand.startswith(real_folder + os.sep):
            return "Invalid filename", 400
        if not os.path.isfile(cand):
            continue

        if role == "admin":
            if folder == PRIVATE_DOCS_DIR:
                conn = get_db_connection()
                try:
                    t_role, t_id = _resolve_media_owner_target(conn, safe)
                    record_sensitive_access(
                        actor_role="admin",
                        actor_id=uid,
                        actor_name=str(session.get("admin_username") or "admin"),
                        target_role=t_role,
                        target_id=t_id,
                        field_accessed="private_doc_view",
                        reason=safe[:120],
                        conn=conn,
                    )
                    conn.commit()
                finally:
                    conn.close()
            return _send_private_media_file(folder, safe)

        if role == "teacher":
            conn = get_db_connection()
            try:
                tid = int(session.get("teacher_id") or 0)
                if not tid:
                    return "Forbidden", 403
                # Own files (photo, id_doc, signature, edit request uploads)
                own_t = conn.execute(
                    "SELECT 1 FROM teachers WHERE id=? AND (photo=? OR id_doc=? OR signature_path=?)",
                    (tid, safe, safe, safe),
                ).fetchone()
                if not own_t:
                    try:
                        own_t = conn.execute(
                            "SELECT 1 FROM teacher_edit_requests WHERE teacher_id=? AND (photo=? OR id_doc=? OR proof_doc=?)",
                            (tid, safe, safe, safe),
                        ).fetchone()
                    except _sq3.Error:
                        own_t = None
                if own_t:
                    return _send_private_media_file(folder, safe)

                if session.get("teacher_pending"):
                    return "Forbidden", 403
                trow = conn.execute("SELECT status, can_approve_admissions FROM teachers WHERE id=?", (tid,)).fetchone()
                if not trow or str(trow["status"] or "") != "Active":
                    return "Forbidden", 403

                # Allow official Principal Signature for admit cards/marksheets
                settings_map = get_all_settings(conn)
                sig_base = secure_filename(os.path.basename(str(settings_map.get("principal_signature_path") or "")))
                if sig_base and safe == sig_base:
                    return _send_private_media_file(folder, safe)

                # Pending admission / edit-request files ONLY if teacher has can_approve_admissions=1
                if int(trow["can_approve_admissions"] or 0) == 1:
                    pend_reg = conn.execute(
                        "SELECT id FROM pending_registrations WHERE status='Pending' AND (id_doc=? OR photo=?) LIMIT 1",
                        (safe, safe),
                    ).fetchone()
                    if pend_reg:
                        record_sensitive_access(
                            actor_role="teacher",
                            actor_id=tid,
                            actor_name=str(session.get("teacher_username") or "teacher"),
                            target_role="pending_registration",
                            target_id=int(pend_reg["id"]),
                            field_accessed="pending_doc_view",
                            reason=safe[:120],
                            conn=conn,
                        )
                        conn.commit()
                        return _send_private_media_file(folder, safe)
                    pend_edit = conn.execute(
                        "SELECT student_id FROM profile_edit_requests WHERE status='Pending' AND (proof_doc=? OR id_doc=? OR photo=?) LIMIT 1",
                        (safe, safe, safe),
                    ).fetchone()
                    if pend_edit:
                        record_sensitive_access(
                            actor_role="teacher",
                            actor_id=tid,
                            actor_name=str(session.get("teacher_username") or "teacher"),
                            target_role="student",
                            target_id=int(pend_edit["student_id"]),
                            field_accessed="pending_edit_doc_view",
                            reason=safe[:120],
                            conn=conn,
                        )
                        conn.commit()
                        return _send_private_media_file(folder, safe)

                # Strictly scope student photo & id_doc access to assigned class_teacher_assignments
                assigned = conn.execute(
                    "SELECT school_class, batch FROM class_teacher_assignments WHERE teacher_id=?",
                    (tid,),
                ).fetchall()
                allowed_pairs = {(str(r["school_class"]), str(r["batch"] or "").strip().lower()) for r in assigned}
                stu = conn.execute(
                    "SELECT id, school_class, batch FROM students WHERE id_doc = ? OR photo = ? LIMIT 1",
                    (safe, safe),
                ).fetchone()
                if stu:
                    sc = str(stu["school_class"])
                    sb = str(stu["batch"] or "").strip().lower()
                    if (sc, "") in allowed_pairs or (sc, sb) in allowed_pairs:
                        if folder == PRIVATE_DOCS_DIR:
                            record_sensitive_access(
                                actor_role="teacher",
                                actor_id=tid,
                                actor_name=str(session.get("teacher_username") or "teacher"),
                                target_role="student",
                                target_id=int(stu["id"]),
                                field_accessed="id_doc_view",
                                reason=safe[:120],
                                conn=conn,
                            )
                            conn.commit()
                        return _send_private_media_file(folder, safe)
            finally:
                conn.close()
            return "Forbidden", 403

        if role in ("student", "pending_student"):
            conn = get_db_connection()
            try:
                own = None
                if role == "student" and session.get("student_id"):
                    settings_map = get_all_settings(conn)
                    sig_base = secure_filename(os.path.basename(str(settings_map.get("principal_signature_path") or "")))
                    if sig_base and safe == sig_base:
                        return _send_private_media_file(folder, safe)
                    sid = int(session["student_id"])
                    own = conn.execute(
                        "SELECT 1 FROM students WHERE id = ? AND (photo = ? OR id_doc = ?)",
                        (sid, safe, safe),
                    ).fetchone()
                    if not own:
                        try:
                            own = conn.execute(
                                "SELECT 1 FROM profile_edit_requests WHERE student_id = ? AND (photo = ? OR id_doc = ? OR proof_doc = ?)",
                                (sid, safe, safe, safe),
                            ).fetchone()
                        except _sq3.Error:
                            own = None
                elif role == "pending_student" and session.get("pending_reg_id"):
                    own = conn.execute(
                        "SELECT 1 FROM pending_registrations WHERE id = ? AND (photo = ? OR id_doc = ?)",
                        (int(session["pending_reg_id"]), safe, safe),
                    ).fetchone()
            finally:
                conn.close()
            if own:
                return _send_private_media_file(folder, safe)
            return "Forbidden", 403

        return "Forbidden", 403
    return "Not found", 404


@public_bp.route("/exam-media/<filename>")
def serve_exam_media(filename: str) -> Any:
    """Serve exam media requiring authentication, active guest exam session, or short-lived HMAC signature."""
    from app.core.security import verify_exam_media_signature
    from exam_system.services.media_storage import get_exam_media_dir, is_safe_exam_media_filename

    clean = str(filename or "").strip()
    if not is_safe_exam_media_filename(clean):
        return "Not found", 404

    # Authorize via (1) authenticated portal role, (2) active guest exam session, or (3) valid short-lived HMAC URL
    role, uid, _, _, _ = get_active_web_session()
    authorized = bool(role and uid and role != "pending_student")
    if not authorized and session.get("guest_exam_sid"):
        try:
            from exam_system.database.connection import get_exam_db_connection

            econn = get_exam_db_connection()
            try:
                grow = econn.execute(
                    "SELECT expires_at_ts FROM guest_exam_sessions WHERE session_uid = ? AND revoked = 0",
                    (str(session.get("guest_exam_sid")),),
                ).fetchone()
                if grow and time.time() < float(grow["expires_at_ts"] or 0.0):
                    authorized = True
            finally:
                econn.close()
        except Exception as exc:
            log_app(f"serve_exam_media guest session check error: {exc}", level="warning")

    if not authorized:
        exp_raw = (request.args.get("exp") or "").strip()
        sig = (request.args.get("sig") or "").strip()
        if exp_raw or sig:
            if not verify_exam_media_signature(clean, exp_raw, sig):
                return "Forbidden", 403
            authorized = True
        else:
            return "Authentication required", 401

    media_dir = get_exam_media_dir()
    real_dir = os.path.realpath(media_dir)
    cand = os.path.realpath(os.path.join(real_dir, clean))
    if not cand.startswith(real_dir + os.sep) or not os.path.isfile(cand):
        return "Not found", 404

    resp = send_from_directory(real_dir, clean)
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Cache-Control"] = "private, max-age=3600"
    if clean.lower().endswith(".svg"):
        resp.headers["Content-Security-Policy"] = "default-src 'none'; sandbox"
    return resp


@public_bp.route("/manifest.json")
def pwa_manifest() -> Any:
    from app.factory import build_pwa_manifest_payload
    return Response(json.dumps(build_pwa_manifest_payload()), mimetype="application/manifest+json")


@public_bp.route("/sw.js")
def pwa_service_worker() -> Any:
    from app.version import APP_VERSION
    js = (
        f"const CACHE='cmp-v{APP_VERSION}';"
        "const PRECACHE=['/static/css/core/tokens.css','/static/css/core/base.css','/static/css/core/layout.css','/static/css/components/ui.css','/static/js/core/app.js'];"
        "const OFFLINE_PAGES=['/','/exam/scan'];"
        "self.addEventListener('install',e=>{e.waitUntil(caches.open(CACHE).then(c=>c.addAll(PRECACHE)).catch(()=>{}));self.skipWaiting();});"
        "self.addEventListener('activate',e=>{e.waitUntil(caches.keys().then(ks=>Promise.all(ks.filter(k=>k!==CACHE).map(k=>caches.delete(k)))));self.clients.claim();});"
        "self.addEventListener('fetch',e=>{"
        "if(e.request.method!=='GET')return;"
        "const u=new URL(e.request.url);"
        "if(u.origin!==self.location.origin)return;"
        "if(u.pathname.startsWith('/static/uploads/')||u.pathname.startsWith('/media/')||u.pathname.startsWith('/exam-media/')||u.pathname.startsWith('/api/'))return;"
        "const isAsset=u.pathname.startsWith('/static/css/')||u.pathname.startsWith('/static/js/')||u.pathname.startsWith('/static/image/');"
        "const isOfflinePage=OFFLINE_PAGES.indexOf(u.pathname)!==-1;"
        "if(isAsset||isOfflinePage){"
        "e.respondWith(fetch(e.request).then(r=>{if(r&&r.ok&&r.type==='basic'){const cl=r.clone();caches.open(CACHE).then(c=>c.put(e.request,cl)).catch(()=>{});}return r;}).catch(()=>caches.match(e.request)));"
        "}});"
    )
    return Response(js, mimetype="application/javascript", headers={"Service-Worker-Allowed": "/"})
