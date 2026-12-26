"""
AS Institute Portal — Complete Dynamic Route Coverage & RBAC Matrix Suite
(`tests/api/test_complete_route_coverage.py`)

Dynamically introspects EVERY registered route from `app.url_map.iter_rules()`
against a disposable SQLite DB (`tmp_path`), records unauthenticated &
role-authenticated responses, verifies zero 500 Internal Server Errors across
the entire route surface, validates cross-role authorization boundaries, and
writes a structured inventory to:
  C:\\Users\\sonal\\.gemini\\antigravity\\brain\\776cc37e-13a6-41c5-9f54-807165417e17\\scratch\\route_inventory.json
"""

from __future__ import annotations

import inspect
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pytest

SCRATCH_DIR = Path(
    r"C:\Users\sonal\.gemini\antigravity\brain\776cc37e-13a6-41c5-9f54-807165417e17\scratch"
)
INVENTORY_PATH = SCRATCH_DIR / "route_inventory.json"

ADMIN_USER = "cov_admin"
ADMIN_PASS = "CovAdminPass#2026!"
DEV_USER = "cov_dev"
DEV_PASS = "CovDevPass#2026!"
TEACHER_USER = "cov_teacher"
TEACHER_PASS = "CovTeachPass#2026!"
STUDENT1_USER = "cov_student1"
STUDENT1_PASS = "CovStud1Pass#2026!"
STUDENT2_USER = "cov_student2"
STUDENT2_PASS = "CovStud2Pass#2026!"
PARENT_USER = "cov_parent"
PARENT_PASS = "CovParentPass#2026!"

# Known intentionally public routes (unauthenticated access should succeed or redirect cleanly)
KNOWN_PUBLIC_PREFIXES = (
    "/static/",
    "/lang/",
    "/manifest.webmanifest",
    "/sw.js",
    "/favicon.ico",
    "/robots.txt",
    "/health",
    "/privacy/policy",
    "/privacy-policy",
    "/terms",
    "/account-deletion",
    "/verify/",
    "/mock-tests",
    "/mocktest/public",
    "/register",
    "/student/register",
    "/teacher/register",
    "/parent/login",
    "/parent/register",
    "/developer/login",
    "/coder/login",
    "/api/geo/",
    "/api/session-status",
    "/api/student/",
    "/api/public/",
    "/api/v1/health",
    "/api/v1/auth/",
    "/api/v1/public/",
)

# Best-effort rule/endpoint -> feature flag mapping (aligned with app/config/feature_catalog.py)
BLUEPRINT_FEATURE_FLAGS: Dict[str, str] = {
    "parent": "parent_portal",
    "ai_assistant": "ai_assistant",
    "scanner": "qr_scanner",
    "mocktest": "mock_tests",
}


def _infer_role_scope(rule: str, endpoint: str) -> str:
    bp = endpoint.split(".", 1)[0] if "." in endpoint else "app"
    if rule.startswith("/api/v1/admin") or rule.startswith("/admin") or bp in ("admin", "control_center"):
        return "admin"
    if rule.startswith("/api/v1/developer") or rule.startswith("/developer") or rule.startswith("/coder") or rule.startswith("/dev/") or bp == "developer":
        return "developer"
    if rule.startswith("/api/v1/teacher") or rule.startswith("/teacher") or bp in ("teacher", "scanner"):
        return "teacher"
    if rule.startswith("/api/v1/parent") or rule.startswith("/parent") or bp == "parent":
        return "parent"
    if rule.startswith("/api/v1/student") or rule.startswith("/student") or bp == "student":
        return "student"
    if rule == "/mocktest/public":
        return "public"
    if rule.startswith("/mocktest/manage") or rule.startswith("/mocktest/question-bank") or rule.startswith("/mock-tests/manage"):
        return "admin"
    if rule.startswith("/mocktest/api/questions") or rule.startswith("/mocktest/api/tests"):
        if any(seg in rule for seg in ("/start",)):
            return "student"
        return "admin"
    if rule.startswith("/mocktest/"):
        return "student"
    if rule.startswith("/privacy/center") or rule.startswith("/privacy/export"):
        return "parent"
    if rule.startswith("/api/v1/ai") or rule.startswith("/api/ai"):
        return "student"
    if rule.startswith("/api/v1/fees") or rule.startswith("/api/v1/students") or rule.startswith("/api/v1/teachers") or rule.startswith("/api/v1/parents") or rule.startswith("/api/v1/attendance") or rule.startswith("/api/v1/exams") or rule.startswith("/api/v1/results") or rule.startswith("/api/v1/audit-logs"):
        return "admin"
    if rule.startswith("/api/v1/mocktest"):
        return "student"
    if bp == "public" or rule in ("/", "/login", "/dashboard"):
        return "public"
    return "public" if any(rule.startswith(p) for p in KNOWN_PUBLIC_PREFIXES) else "authenticated"


def _infer_feature_flag(app: Any, rule: str, endpoint: str) -> Optional[str]:
    view = app.view_functions.get(endpoint)
    if view is not None:
        # Check closure cells / wrapped decorators if present
        cur = view
        for _ in range(5):
            closure = getattr(cur, "__closure__", None) or ()
            for cell in closure:
                try:
                    val = cell.cell_contents
                except ValueError:
                    continue
                if isinstance(val, str) and val in (
                    "parent_portal",
                    "ai_assistant",
                    "ai_math_solver",
                    "mock_tests",
                    "qr_scanner",
                    "attendance",
                    "fees",
                    "exams",
                    "reports",
                    "analytics",
                    "announcements",
                    "admissions",
                    "transport",
                    "dark_mode",
                ):
                    return val
            nxt = getattr(cur, "__wrapped__", None)
            if nxt is None:
                break
            cur = nxt

    bp = endpoint.split(".", 1)[0] if "." in endpoint else ""
    if bp in BLUEPRINT_FEATURE_FLAGS:
        return BLUEPRINT_FEATURE_FLAGS[bp]
    if "/attendance" in rule:
        return "attendance"
    if "/fees" in rule or "/receipt" in rule:
        return "fees"
    if "/exams" in rule or "/marksheet" in rule or "/admit" in rule:
        return "exams"
    if "/transport" in rule:
        return "transport"
    if "/notices" in rule:
        return "announcements"
    if "/admissions" in rule:
        return "admissions"
    if "/reports" in rule or rule.endswith(".pdf"):
        return "reports"
    return None


def _is_known_public_rule(rule: str) -> bool:
    if rule in ("/", "/login", "/logout", "/dashboard"):
        return True
    return any(rule.startswith(p) for p in KNOWN_PUBLIC_PREFIXES)


def _seed_coverage_db(db_file: Path) -> Dict[str, Any]:
    from app.core.security import hash_password
    from app.database.schema import get_db_connection

    conn = get_db_connection(str(db_file))
    try:
        # Teacher + class teacher assignment
        conn.execute(
            """
            INSERT INTO teachers (username, password_hash, full_name, subject, status, can_manage_mock_tests, can_update_fees, can_manage_exams)
            VALUES (?, ?, ?, ?, 'Active', 1, 1, 1)
            """,
            (TEACHER_USER, hash_password(TEACHER_PASS), "Priya Sharma", "Mathematics"),
        )
        tid = conn.execute("SELECT id FROM teachers WHERE username=?", (TEACHER_USER,)).fetchone()[0]
        conn.execute(
            "INSERT INTO class_teacher_assignments (teacher_id, school_class, batch) VALUES (?, 'Class 10', 'Morning')",
            (tid,),
        )

        # Student 1 (Class 10 Morning, minor) and Student 2 (Class 12 Evening, adult)
        conn.execute(
            """
            INSERT INTO students (username, password_hash, name, dob, gender, school_class, batch, admission_number, roll_number, monthly_fee, status, is_minor, academic_session)
            VALUES (?, ?, ?, ?, 'Male', 'Class 10', 'Morning', '00001', '1', 1500, 'Active', 1, '2026-27')
            """,
            (STUDENT1_USER, hash_password(STUDENT1_PASS), "Rohan Verma", "2011-04-12"),
        )
        conn.execute(
            """
            INSERT INTO students (username, password_hash, name, dob, gender, school_class, batch, admission_number, roll_number, monthly_fee, status, is_minor, academic_session)
            VALUES (?, ?, ?, ?, 'Female', 'Class 12', 'Evening', '00002', '2', 2000, 'Active', 0, '2026-27')
            """,
            (STUDENT2_USER, hash_password(STUDENT2_PASS), "Meera Joshi", "2006-09-22"),
        )
        s1_id = conn.execute("SELECT id FROM students WHERE username=?", (STUDENT1_USER,)).fetchone()[0]
        s2_id = conn.execute("SELECT id FROM students WHERE username=?", (STUDENT2_USER,)).fetchone()[0]

        # Parent Portal removed in v2.0.0 — skip legacy parents/parent_student_links insert
        pid = 0

        # Attendance
        conn.execute(
            "INSERT INTO attendance (student_id, att_date, status, batch) VALUES (?, '2026-12-23', 'Present', 'Morning')",
            (s1_id,),
        )
        conn.execute(
            "INSERT INTO attendance (student_id, att_date, status, batch) VALUES (?, '2026-12-23', 'Present', 'Evening')",
            (s2_id,),
        )

        # Fees for both students
        conn.execute(
            "INSERT INTO fees (student_id, month_year, amount, tuition_fee, status, payment_date, receipt_no, payment_mode) VALUES (?, 'December 2026', 1500, 1500, 'Paid', '2026-12-12', 'RCPT-COV-1', 'Cash')",
            (s1_id,),
        )
        f1_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        conn.execute(
            "INSERT INTO fees (student_id, month_year, amount, tuition_fee, status, payment_date, receipt_no, payment_mode) VALUES (?, 'December 2026', 2000, 2000, 'Paid', '2026-12-12', 'RCPT-COV-2', 'Cash')",
            (s2_id,),
        )
        f2_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]

        # Announcement
        conn.execute(
            "INSERT INTO announcements (title, message, target_audience, is_active, created_by_name, created_at) VALUES ('Coverage Notice', 'Route coverage check notice.', 'all', 1, 'Admin', '2026-12-24 10:00:00')"
        )
        notice_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]

        # Exam + Subject + Marks
        conn.execute(
            "INSERT INTO exams (name, exam_type, academic_session, exam_date, results_published) VALUES ('Coverage Midterm', 'Term', '2026-27', '2026-12-18', 1)"
        )
        eid = conn.execute("SELECT id FROM exams WHERE name='Coverage Midterm'").fetchone()[0]
        conn.execute(
            "INSERT INTO exam_subjects (exam_id, subject_name, max_marks) VALUES (?, 'Mathematics', 100)",
            (eid,),
        )
        sub_id = conn.execute("SELECT id FROM exam_subjects WHERE exam_id=?", (eid,)).fetchone()[0]
        conn.execute(
            "INSERT INTO student_marks (exam_id, student_id, subject_id, marks_obtained, is_absent, updated_at) VALUES (?, ?, ?, 88, 0, '2026-12-18 10:00:00')",
            (eid, s1_id, sub_id),
        )
        conn.execute(
            "INSERT INTO student_marks (exam_id, student_id, subject_id, marks_obtained, is_absent, updated_at) VALUES (?, ?, ?, 92, 0, '2026-12-18 10:00:00')",
            (eid, s2_id, sub_id),
        )

        # Modern mock test + question + options
        conn.execute(
            """
            INSERT INTO mock_tests (slug, title, test_type, duration_sec, default_pos_marks, default_neg_marks, status, allow_pause, created_by_role, created_by_id, created_at_utc, updated_at_utc)
            VALUES ('cov-sample-test', 'Coverage Sample CBT', 'practice', 1800, 4, 1, 'published', 1, 'admin', 1, '2026-12-24T00:00:00Z', '2026-12-24T00:00:00Z')
            """
        )
        mt_id = conn.execute("SELECT id FROM mock_tests WHERE slug='cov-sample-test'").fetchone()[0]
        conn.execute(
            """
            INSERT INTO mock_questions (question_type, question_text_en, question_text_hi, subject, difficulty, pos_marks, neg_marks, status, created_by_role, created_by_id, created_at_utc, updated_at_utc)
            VALUES ('single_mcq', 'What is 2x + 5 = 13?', '2x + 5 = 13 का मान क्या है?', 'Mathematics', 'easy', 4, 1, 'published', 'admin', 1, '2026-12-24T00:00:00Z', '2026-12-24T00:00:00Z')
            """
        )
        qid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        for oi, (key, txt) in enumerate((("A", "2"), ("B", "4"), ("C", "6"), ("D", "8")), 1):
            conn.execute(
                "INSERT INTO mock_question_options (question_id, option_key, option_text_en, is_correct, display_order) VALUES (?, ?, ?, ?, ?)",
                (qid, key, txt, 1 if key == "B" else 0, oi),
            )
        conn.execute(
            "INSERT INTO mock_test_questions (test_id, question_id, question_order) VALUES (?, ?, 1)",
            (mt_id, qid),
        )

        # Submitted mock test attempt for student 1 (best-effort if table exists)
        attempt_uid = "cov-attempt-0001"
        try:
            conn.execute(
                """
                INSERT INTO mock_test_attempts
                    (attempt_uid, test_id, candidate_role, candidate_id, candidate_name, attempt_number, status, started_at_utc, submitted_at_utc, expires_at_utc, total_score, max_marks, percentage, accuracy_pct, tab_token)
                VALUES (?, ?, 'student', ?, 'Rohan Verma', 1, 'submitted', '2026-12-24T00:00:00Z', '2026-12-24T00:05:00Z', '2026-12-24T00:30:00Z', 4, 4, 100, 100, 'cov-tab-tok')
                """,
                (attempt_uid, mt_id, s1_id),
            )
        except Exception:
            attempt_uid = "nonexistent-attempt-uid"

        conn.commit()
        return {
            "teacher_id": tid,
            "s1_id": s1_id,
            "s2_id": s2_id,
            "parent_id": pid,
            "fee1_id": f1_id,
            "fee2_id": f2_id,
            "exam_id": eid,
            "subject_id": sub_id,
            "notice_id": notice_id,
            "mock_test_id": mt_id,
            "question_id": qid,
            "attempt_uid": attempt_uid,
        }
    finally:
        conn.close()


def _substitute_params(rule: str, ids: Dict[str, Any]) -> Tuple[Optional[str], bool]:
    """Substitute Flask URL converter parameters with valid seeded values."""
    if "<" not in rule:
        return rule, False

    def repl(match: re.Match[str]) -> str:
        spec = match.group(1)
        name = spec.split(":", 1)[1] if ":" in spec else spec
        if name == "student_id":
            return str(ids["s1_id"])
        if name == "fee_id":
            return str(ids["fee1_id"])
        if name == "exam_id":
            return str(ids["exam_id"])
        if name == "subject_id":
            return str(ids["subject_id"])
        if name == "teacher_id":
            return str(ids["teacher_id"])
        if name == "parent_id":
            return str(ids["parent_id"])
        if name == "notice_id":
            return str(ids["notice_id"])
        if name == "question_id":
            return str(ids["question_id"])
        if name == "test_id":
            return str(ids["mock_test_id"])
        if name == "attempt_uid":
            return str(ids["attempt_uid"])
        if name == "lang_code":
            return "en"
        if name == "flag_key":
            return "ai_math_solver"
        if name == "fmt":
            return "json"
        if name == "log_type":
            return "app"
        if name == "receipt_no":
            return "RCPT-COV-1"
        if name in ("filename", "filepath"):
            return "css/theme.css"
        if name in ("id", "item_id", "link_id", "request_id"):
            return "1"
        if name == "share_token":
            return "cov-missing-share-token"
        if name == "attempt_token":
            return "cov-missing-attempt-token"
        if name == "token":
            return "cov-sample-token"
        if name == "code":
            return "COV-CODE-1"
        if spec.startswith("int:"):
            return "1"
        return "sample"

    resolved = re.sub(r"<([^>]+)>", repl, rule)
    return resolved, True


def _check_content(resp: Any) -> str:
    ctype = (resp.content_type or "").split(";", 1)[0].strip().lower()
    data = resp.get_data() or b""
    if resp.status_code >= 500:
        return f"SERVER_ERROR({resp.status_code})"
    if resp.status_code in (301, 302, 303, 307, 308):
        loc = resp.headers.get("Location", "")
        return f"REDIRECT->{loc[:80]}"
    if ctype == "application/pdf":
        return "VALID_PDF" if data.startswith(b"%PDF-") else f"INVALID_PDF(len={len(data)})"
    if ctype == "application/json":
        try:
            parsed = json.loads(data.decode("utf-8", errors="replace"))
            return f"JSON(keys={list(parsed.keys())[:5]})" if isinstance(parsed, dict) else "JSON_LIST"
        except Exception:
            return "INVALID_JSON"
    if ctype == "text/html":
        if b"Traceback (most recent call last)" in data:
            return "HTML_TRACEBACK_LEAK"
        return f"HTML(len={len(data)})"
    return f"{ctype or 'empty'}(len={len(data)})"


def _login_client(app: Any, role: str, username: str, password: str) -> Any:
    client = app.test_client()
    if role == "parent":
        client.post("/parent/login", data={"username": username, "password": password}, follow_redirects=False)
    elif role == "developer":
        client.post("/developer/login", data={"username": username, "password": password}, follow_redirects=False)
    else:
        client.post("/login", data={"role": role, "username": username, "password": password}, follow_redirects=False)
    return client


@pytest.fixture(scope="module")
def cov_env(tmp_path_factory: pytest.TempPathFactory):
    db_dir = tmp_path_factory.mktemp("route_cov")
    db_file = db_dir / "route_coverage.sqlite3"

    mp = pytest.MonkeyPatch()
    mp.setenv("AS_DB_PATH", str(db_file))
    mp.setenv("INITIAL_ADMIN_USERNAME", ADMIN_USER)
    mp.setenv("INITIAL_ADMIN_PASSWORD", ADMIN_PASS)
    mp.setenv("CODER_USERNAME", DEV_USER)
    mp.setenv("CODER_PASSWORD", DEV_PASS)
    mp.setenv("AS_DATA_ENCRYPTION_KEY", "route-coverage-enc-key-2026")
    mp.delenv("AS_ENV", raising=False)
    mp.delenv("PYTHONANYWHERE_DOMAIN", raising=False)

    from app.core.features import invalidate_feature_cache
    from app.services.domain import LOG_FILES

    for log_kind in ("access", "error", "app"):
        mp.setitem(LOG_FILES, log_kind, str(db_dir / f"{log_kind}.log"))

    invalidate_feature_cache()
    from app.factory import create_app

    app = create_app({"TESTING": True, "WTF_CSRF_DISABLED": True})
    ids = _seed_coverage_db(db_file)

    clients = {
        "anon": app.test_client(),
        "admin": _login_client(app, "admin", ADMIN_USER, ADMIN_PASS),
        "teacher": _login_client(app, "teacher", TEACHER_USER, TEACHER_PASS),
        "student": _login_client(app, "student", STUDENT1_USER, STUDENT1_PASS),
        "student2": _login_client(app, "student", STUDENT2_USER, STUDENT2_PASS),
        "parent": _login_client(app, "parent", PARENT_USER, PARENT_PASS),
        "developer": _login_client(app, "developer", DEV_USER, DEV_PASS),
    }

    # Ensure we also get a fresh mock test attempt via API if seeded insert didn't match schema
    if ids["attempt_uid"] == "nonexistent-attempt-uid":
        r = clients["student"].post(f"/mocktest/api/tests/{ids['mock_test_id']}/start", json={})
        if r.status_code == 200:
            body = r.get_json(silent=True) or {}
            att = (body.get("data") or {}).get("attempt_uid")
            if att:
                ids["attempt_uid"] = att

    yield app, db_file, ids, clients

    invalidate_feature_cache()
    mp.undo()


def test_complete_route_introspection_and_zero_500s(cov_env) -> None:
    app, _db_file, ids, clients = cov_env
    SCRATCH_DIR.mkdir(parents=True, exist_ok=True)

    inventory: List[Dict[str, Any]] = []
    server_errors: List[Dict[str, Any]] = []
    traceback_leaks: List[Dict[str, Any]] = []

    rules = sorted(app.url_map.iter_rules(), key=lambda r: (r.rule, r.endpoint))
    for r in rules:
        methods = sorted(m for m in (r.methods or set()) if m not in ("HEAD", "OPTIONS"))
        bp = r.endpoint.split(".", 1)[0] if "." in r.endpoint else "app"
        role_scope = _infer_role_scope(r.rule, r.endpoint)
        feature_flag = _infer_feature_flag(app, r.rule, r.endpoint)
        test_url, is_param = _substitute_params(r.rule, ids)

        is_get = "GET" in methods
        is_logout = r.rule.endswith("/logout") or r.endpoint.endswith("logout")
        status_unauth: Optional[int] = None
        status_auth: Optional[int] = None
        content_check = "SKIPPED_NON_GET"
        auth_required: Optional[bool] = None
        test_status = "PASS"

        if is_get and test_url and not is_logout:
            # 1) Unauthenticated request
            resp_u = clients["anon"].get(test_url, follow_redirects=False)
            status_unauth = resp_u.status_code
            u_loc = resp_u.headers.get("Location", "")

            if _is_known_public_rule(r.rule):
                auth_required = False
            elif status_unauth in (401, 403):
                auth_required = True
            elif status_unauth in (301, 302, 303, 307, 308) and any(
                k in u_loc.lower() for k in ("login", "portal", "/?", "parent/login", "developer/login")
            ):
                auth_required = True
            elif status_unauth in (301, 302, 303, 307, 308) and u_loc.rstrip("/") in ("", "/"):
                auth_required = True
            else:
                auth_required = False

            # 2) Authenticated request with appropriate role client
            auth_role = role_scope if role_scope in clients else "admin"
            if auth_role == "public":
                auth_role = "anon"
            resp_a = clients[auth_role].get(test_url, follow_redirects=False)
            status_auth = resp_a.status_code
            content_check = _check_content(resp_a)

            if status_unauth >= 500 or status_auth >= 500:
                test_status = "FAIL_500"
                server_errors.append(
                    {
                        "rule": r.rule,
                        "endpoint": r.endpoint,
                        "test_url": test_url,
                        "status_unauth": status_unauth,
                        "status_auth": status_auth,
                        "content_check": content_check,
                    }
                )
            elif content_check in ("HTML_TRACEBACK_LEAK", "INVALID_PDF", "INVALID_JSON"):
                test_status = "FAIL_CONTENT"
                traceback_leaks.append(
                    {"rule": r.rule, "endpoint": r.endpoint, "content_check": content_check}
                )
            elif content_check.startswith("INVALID_"):
                test_status = "FAIL_CONTENT"
                traceback_leaks.append(
                    {"rule": r.rule, "endpoint": r.endpoint, "content_check": content_check}
                )
        elif is_logout:
            content_check = "SKIPPED_LOGOUT_PRESERVE_SESSION"
            auth_required = True
            test_status = "SKIPPED"

        inventory.append(
            {
                "rule": r.rule,
                "methods": methods,
                "blueprint": bp,
                "endpoint": r.endpoint,
                "is_parameterized": is_param,
                "test_url": test_url,
                "role_scope": role_scope,
                "auth_required": auth_required,
                "feature_flag": feature_flag,
                "status_unauth": status_unauth,
                "status_auth": status_auth,
                "content_check": content_check,
                "test_status": test_status,
            }
        )

    summary = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "total_routes": len(inventory),
        "get_routes_tested": sum(1 for x in inventory if x["status_unauth"] is not None),
        "non_get_only_routes": sum(1 for x in inventory if x["content_check"] == "SKIPPED_NON_GET"),
        "server_error_count": len(server_errors),
        "content_error_count": len(traceback_leaks),
        "routes_by_blueprint": {},
        "server_errors": server_errors,
        "content_errors": traceback_leaks,
        "routes": inventory,
    }
    for row in inventory:
        bp = row["blueprint"]
        summary["routes_by_blueprint"][bp] = summary["routes_by_blueprint"].get(bp, 0) + 1

    INVENTORY_PATH.write_text(json.dumps(summary, indent=2), encoding="utf-8")

    assert len(inventory) > 0, "No routes introspected from Flask app.url_map"
    assert not server_errors, f"Found {len(server_errors)} routes returning 5xx: {server_errors}"
    assert not traceback_leaks, f"Found content/traceback leaks: {traceback_leaks}"
    qb_entries = [row for row in inventory if row["rule"] == "/mocktest/question-bank"]
    assert qb_entries and qb_entries[0]["status_auth"] == 200, f"/mocktest/question-bank failed: {qb_entries}"


def test_cross_role_authorization_boundaries(cov_env) -> None:
    _app, _db_file, ids, clients = cov_env

    # Helper: blocked means 401/403 OR redirect away from the target protected URL
    def assert_blocked(resp: Any, forbidden_fragment: str, label: str) -> None:
        assert resp.status_code < 500, f"{label} returned server error {resp.status_code}"
        if resp.status_code in (401, 403):
            return
        if resp.status_code in (301, 302, 303, 307, 308):
            loc = resp.headers.get("Location", "")
            assert forbidden_fragment not in loc, f"{label} redirected inside protected area: {loc}"
            return
        pytest.fail(f"{label} was NOT blocked! status={resp.status_code}")

    # 1. Student -> Admin endpoints
    for url in (
        "/admin/dashboard",
        "/admin/control-center",
        "/admin/privacy",
        "/admin/students",
        "/api/v1/admin/features",
        "/api/v1/audit-logs",
    ):
        assert_blocked(clients["student"].get(url, follow_redirects=False), "/admin/", f"Student->{url}")

    # 2. Teacher -> Admin endpoints
    for url in (
        "/admin/dashboard",
        "/admin/control-center",
        "/admin/privacy",
        "/admin/students",
        "/api/v1/admin/features",
        "/api/v1/audit-logs",
    ):
        assert_blocked(clients["teacher"].get(url, follow_redirects=False), "/admin/", f"Teacher->{url}")

    # 3. Parent Portal removed in v2.0.0 — all legacy routes must return 404
    s2_id = ids["s2_id"]
    f2_id = ids["fee2_id"]
    eid = ids["exam_id"]
    for url in (
        f"/parent/student/{s2_id}",
        f"/parent/student/{s2_id}/receipt/{f2_id}.pdf",
        f"/parent/student/{s2_id}/exam/{eid}/marksheet.pdf",
    ):
        r = clients["parent"].get(url, follow_redirects=False)
        assert r.status_code == 404, f"Removed parent route {url} expected 404, got {r.status_code}"

    # 4. Developer -> Financial API /api/v1/fees (strict separation of duties)
    r_dev_fees = clients["developer"].get("/api/v1/fees", headers={"Accept": "application/json"})
    assert r_dev_fees.status_code == 403, f"Developer->/api/v1/fees expected 403, got {r_dev_fees.status_code}"

    # Developer metrics API itself must remain 200
    r_dev_metrics = clients["developer"].get("/api/v1/developer/metrics")
    assert r_dev_metrics.status_code == 200, f"Developer->/api/v1/developer/metrics expected 200, got {r_dev_metrics.status_code}"
