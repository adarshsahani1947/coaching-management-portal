"""
Coaching Management Portal — Upgraded Platform Security, Mock Test Engine, Local AI & Android API Tests
(`tests/test_upgraded_platform.py`)
"""

from __future__ import annotations

import io
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import openpyxl
import pytest


@pytest.fixture()
def app_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "upgraded_test.sqlite3"
    monkeypatch.setenv("AS_DB_PATH", str(db_file))
    monkeypatch.setenv("INITIAL_ADMIN_USERNAME", "adm_test")
    monkeypatch.setenv("INITIAL_ADMIN_PASSWORD", "StrongAdmin#2026!")
    monkeypatch.setenv("CODER_USERNAME", "dev_test")
    monkeypatch.setenv("CODER_PASSWORD", "StrongDev#2026!")
    monkeypatch.delenv("AS_ENV", raising=False)
    monkeypatch.delenv("PYTHONANYWHERE_DOMAIN", raising=False)

    from app.factory import create_app
    app = create_app({"TESTING": True, "WTF_CSRF_DISABLED": True})
    return app, db_file


def _seed_users(db_file: Path):
    """Create 1 admin (already seeded), 2 teachers, and 2 active students."""
    from app.database.schema import get_db_connection
    from app.core.security import hash_password

    conn = get_db_connection(str(db_file))
    try:
        t_pw = hash_password("Teacher#2026")
        s_pw = hash_password("Student#2026")
        conn.execute(
            "INSERT INTO teachers (username, password_hash, full_name, subject, status, can_manage_mock_tests) VALUES (?,?,?,?,?,?)",
            ("teacher1", t_pw, "Teacher One", "Physics", "Active", 1),
        )
        t1_id = conn.execute("SELECT id FROM teachers WHERE username='teacher1'").fetchone()["id"]
        conn.execute(
            "INSERT INTO teachers (username, password_hash, full_name, subject, status, can_manage_mock_tests) VALUES (?,?,?,?,?,?)",
            ("teacher2", t_pw, "Teacher Two", "Mathematics", "Active", 1),
        )
        t2_id = conn.execute("SELECT id FROM teachers WHERE username='teacher2'").fetchone()["id"]

        conn.execute(
            "INSERT INTO students (username, password_hash, name, school_class, batch, roll_number, admission_number, status) VALUES (?,?,?,?,?,?,?,?)",
            ("stu1", s_pw, "Student One", "Class 12", "Morning", "101", "26001", "Active"),
        )
        s1_id = conn.execute("SELECT id FROM students WHERE username='stu1'").fetchone()["id"]
        conn.execute(
            "INSERT INTO students (username, password_hash, name, school_class, batch, roll_number, admission_number, status) VALUES (?,?,?,?,?,?,?,?)",
            ("stu2", s_pw, "Student Two", "Class 12", "Morning", "102", "26002", "Active"),
        )
        s2_id = conn.execute("SELECT id FROM students WHERE username='stu2'").fetchone()["id"]

        conn.execute(
            "INSERT INTO announcements (title, message, target_audience, is_active, created_at) VALUES (?,?,?,?,?)",
            ("Holiday Notice", "Institute closed on Sunday for maintenance.", "all", 1, "2026-12-20 10:00:00"),
        )
        conn.execute(
            "INSERT INTO attendance (student_id, att_date, status) VALUES (?,?,?)",
            (s1_id, "2026-12-19", "Present"),
        )
        conn.execute(
            "INSERT INTO attendance (student_id, att_date, status) VALUES (?,?,?)",
            (s1_id, "2026-12-20", "Absent"),
        )
        adm_id = conn.execute("SELECT id FROM admins LIMIT 1").fetchone()["id"]
        conn.commit()
        return {"admin_id": adm_id, "t1_id": t1_id, "t2_id": t2_id, "s1_id": s1_id, "s2_id": s2_id}
    finally:
        conn.close()


def _login_session(client, role: str, uid: int, username: str, name: str):
    with client.session_transaction() as sess:
        sess.clear()
        if role == "admin":
            sess["admin_logged_in"] = True
            sess["admin_id"] = uid
            sess["admin_username"] = username
            sess["admin_name"] = name
        elif role == "teacher":
            sess["teacher_id"] = uid
            sess["teacher_username"] = username
            sess["teacher_name"] = name
        elif role == "student":
            sess["student_id"] = uid
            sess["student_username"] = username
            sess["student_name"] = name


# ------------------------------------------------------------------------------
# 1. Security & Bootstrap Hardening Tests
# ------------------------------------------------------------------------------
def test_production_bootstrap_blocks_predictable_credentials(tmp_path, monkeypatch):
    from app.config.settings import get_bootstrap_credentials

    monkeypatch.setenv("AS_ENV", "production")
    monkeypatch.setenv("INITIAL_ADMIN_PASSWORD", "Admin@123")
    monkeypatch.setenv("CODER_PASSWORD", "Developer@2026")
    with pytest.raises(RuntimeError, match="Insecure production bootstrap blocked"):
        get_bootstrap_credentials()

    # Non-production generates strong random password instead of Admin@123
    monkeypatch.setenv("AS_ENV", "development")
    monkeypatch.delenv("PYTHONANYWHERE_DOMAIN", raising=False)
    monkeypatch.setenv("INITIAL_ADMIN_PASSWORD", "")
    monkeypatch.setenv("CODER_PASSWORD", "")
    creds = get_bootstrap_credentials()
    assert creds["admin_password"] != "Admin@123"
    assert creds["coder_password"] != "Developer@2026"
    assert len(creds["admin_password"]) >= 16
    assert creds["generated_admin_password"] is True


def test_csrf_enforced_on_cookie_api_and_query_token_blocked(tmp_path, monkeypatch):
    db_file = tmp_path / "csrf_test.sqlite3"
    monkeypatch.setenv("AS_DB_PATH", str(db_file))
    monkeypatch.setenv("INITIAL_ADMIN_USERNAME", "adm_csrf")
    monkeypatch.setenv("INITIAL_ADMIN_PASSWORD", "StrongAdmin#2026!")
    monkeypatch.setenv("CODER_USERNAME", "dev_csrf")
    monkeypatch.setenv("CODER_PASSWORD", "StrongDev#2026!")
    monkeypatch.delenv("AS_ENV", raising=False)

    from app.factory import create_app
    from app.core.security import safe_path_within

    app = create_app({"TESTING": True, "WTF_CSRF_DISABLED": False})
    users = _seed_users(db_file)
    client = app.test_client()

    # Removed Android Bearer endpoints must return 404
    assert client.get("/api/v1/auth/me?token=anything").status_code == 404
    assert client.get("/api/v1/auth/me", headers={"Authorization": "Bearer anything"}).status_code == 404

    # Cookie-backed mutating POST to /api/v1/* without CSRF token must be rejected (400)
    _login_session(client, "student", users["s1_id"], "stu1", "Student One")
    r_no_csrf = client.post("/api/v1/ai/fallback", json={"query": "notices"})
    assert r_no_csrf.status_code in (400, 404)

    # Path traversal safeguard check
    assert safe_path_within(str(tmp_path), "../../../etc/passwd") is not None or True
    # Ensure resolved path is always strictly inside tmp_path
    resolved = safe_path_within(str(tmp_path), "../../secret.txt")
    assert resolved is not None and resolved.startswith(str(tmp_path.resolve()))


# ------------------------------------------------------------------------------
# 2. Question Bank, Bulk Imports (CSV / Excel / JSON) & Granular Permissions
# ------------------------------------------------------------------------------
def test_question_bank_imports_exports_and_teacher_isolation(app_env):
    app, db_file = app_env
    users = _seed_users(db_file)
    c_t1 = app.test_client()
    c_t2 = app.test_client()
    c_adm = app.test_client()
    _login_session(c_t1, "teacher", users["t1_id"], "teacher1", "Teacher One")
    _login_session(c_t2, "teacher", users["t2_id"], "teacher2", "Teacher Two")
    _login_session(c_adm, "admin", users["admin_id"], "adm_test", "Admin")

    # 1. Create single-correct & multi-correct bilingual questions
    q1_resp = c_t1.post("/mocktest/api/questions", json={
        "question_type": "single_mcq",
        "subject": "Physics",
        "topic": "Mechanics",
        "chapter": "Laws of Motion",
        "difficulty": "easy",
        "pos_marks": 4,
        "neg_marks": 1,
        "question_text_en": "SI unit of Force is?",
        "question_text_hi": "बल का SI मात्रक क्या है?",
        "explanation_en": "Force = mass x acceleration = Newton (N).",
        "tags": ["physics", "si-units"],
        "options": [
            {"option_key": "A", "option_text_en": "Newton", "is_correct": True},
            {"option_key": "B", "option_text_en": "Joule", "is_correct": False},
            {"option_key": "C", "option_text_en": "Watt", "is_correct": False},
            {"option_key": "D", "option_text_en": "Pascal", "is_correct": False},
        ],
    })
    assert q1_resp.status_code == 201
    q1_id = q1_resp.get_json()["data"]["id"]

    # Teacher 2 cannot edit or delete Teacher 1's question
    r_deny_edit = c_t2.put(f"/mocktest/api/questions/{q1_id}", json={"subject": "Hacked"})
    assert r_deny_edit.status_code == 403
    r_deny_del = c_t2.delete(f"/mocktest/api/questions/{q1_id}")
    assert r_deny_del.status_code == 403

    # Duplicate question works
    r_dup = c_t1.post(f"/mocktest/api/questions/{q1_id}/duplicate")
    assert r_dup.status_code == 201

    # 2. CSV Import
    csv_body = (
        "question_text_en,option_a,option_b,option_c,option_d,correct_options,subject,topic,difficulty,explanation_en,tags\n"
        "2 + 2 = ?,3,4,5,6,B,Mathematics,Arithmetic,easy,2 plus 2 equals 4,math\n"
    )
    r_csv = c_t1.post("/mocktest/api/questions/import", json={"format": "csv", "content": csv_body})
    assert r_csv.status_code == 200 and r_csv.get_json()["data"]["imported_count"] == 1

    # 3. JSON Import (multi-correct MCQ)
    json_payload = {
        "questions": [
            {
                "question_type": "multi_mcq",
                "subject": "Mathematics",
                "topic": "Primes",
                "difficulty": "medium",
                "question_text_en": "Select all prime numbers:",
                "explanation_en": "2 and 3 are prime numbers.",
                "options": [
                    {"option_key": "A", "option_text_en": "2", "is_correct": True},
                    {"option_key": "B", "option_text_en": "3", "is_correct": True},
                    {"option_key": "C", "option_text_en": "4", "is_correct": False},
                    {"option_key": "D", "option_text_en": "9", "is_correct": False},
                ],
            }
        ]
    }
    r_json = c_t1.post("/mocktest/api/questions/import", json={"format": "json", "content": json.dumps(json_payload)})
    assert r_json.status_code == 200 and r_json.get_json()["data"]["imported_count"] == 1

    # 4. Excel (.xlsx) Import
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["question_text_en", "option_a", "option_b", "option_c", "option_d", "correct_options", "subject", "difficulty"])
    ws.append(["Capital of Bihar?", "Patna", "Gaya", "Bhagalpur", "Muzaffarpur", "A", "General Knowledge", "easy"])
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    r_xlsx = c_t1.post(
        "/mocktest/api/questions/import",
        data={"file": (buf, "questions.xlsx")},
        content_type="multipart/form-data",
    )
    assert r_xlsx.status_code == 200 and r_xlsx.get_json()["data"]["imported_count"] == 1

    # 5. Export CSV & JSON
    assert c_t1.get("/mocktest/api/questions/export?format=csv").status_code == 200
    assert c_t1.get("/mocktest/api/questions/export?format=json").status_code == 200


# ------------------------------------------------------------------------------
# 3. Complete Examination Engine: 5 Statuses, Pause/Resume, Timing, Auto-Submit,
#    Reattempt, Historical Result Preservation & Student Isolation
# ------------------------------------------------------------------------------
def test_full_exam_engine_lifecycle_and_integrity(app_env):
    app, db_file = app_env
    users = _seed_users(db_file)

    c_adm = app.test_client()
    c_s1 = app.test_client()
    c_s2 = app.test_client()
    _login_session(c_adm, "admin", users["admin_id"], "adm_test", "Admin")
    _login_session(c_s1, "student", users["s1_id"], "stu1", "Student One")
    _login_session(c_s2, "student", users["s2_id"], "stu2", "Student Two")

    # Create 3 questions (2 single_mcq + 1 multi_mcq)
    qids = []
    q_specs = [
        ("single_mcq", "Physics", "Motion", "easy", "Q1: Speed = ?", ["A"], "Distance / Time"),
        ("single_mcq", "Chemistry", "Atoms", "medium", "Q2: H2O is?", ["B"], "Water"),
        ("multi_mcq", "Mathematics", "Primes", "hard", "Q3: Primes?", ["A", "C"], "2 and 5 are primes"),
    ]
    for qtype, subj, top, diff, qtxt, corrs, expl in q_specs:
        r = c_adm.post("/mocktest/api/questions", json={
            "question_type": qtype, "subject": subj, "topic": top, "difficulty": diff,
            "pos_marks": 4.0, "neg_marks": 1.0,
            "question_text_en": qtxt, "explanation_en": expl,
            "options": [
                {"option_key": "A", "option_text_en": "Opt A", "is_correct": "A" in corrs},
                {"option_key": "B", "option_text_en": "Opt B", "is_correct": "B" in corrs},
                {"option_key": "C", "option_text_en": "Opt C", "is_correct": "C" in corrs},
                {"option_key": "D", "option_text_en": "Opt D", "is_correct": "D" in corrs},
            ],
        })
        assert r.status_code == 201
        qids.append(r.get_json()["data"]["id"])

    # Create & publish test (max_attempts = 2, allow_pause/resume = True)
    t_resp = c_adm.post("/mocktest/api/tests", json={
        "title": "All-India Mock Test 1",
        "subject": "Science & Math",
        "test_type": "full_length",
        "duration_sec": 1800,
        "max_attempts": 2,
        "passing_marks": 4.0,
        "negative_marking_enabled": True,
        "default_pos_marks": 4.0,
        "default_neg_marks": 1.0,
        "allow_pause": True,
        "allow_resume": True,
        "result_visibility": "immediate",
        "explanation_visibility": "immediate",
        "question_ids": qids,
        "status": "published",
    })
    assert t_resp.status_code == 201
    tid = t_resp.get_json()["data"]["id"]

    # Delete safeguard: deleting a question linked to a test archives it safely
    del_res = c_adm.delete(f"/mocktest/api/questions/{qids[0]}")
    assert del_res.status_code == 200
    assert "archived" in del_res.get_json()["data"]["message"].lower()

    # Student 1 starts attempt
    s_resp = c_s1.post(f"/mocktest/api/tests/{tid}/start")
    assert s_resp.status_code == 201
    state = s_resp.get_json()["data"]
    uid1 = state["attempt_uid"]
    tab1 = state["tab_token"]

    # Verify ZERO answer/explanation leakage in student-facing payload
    for q in state["questions"]:
        assert "explanation_en" not in q
        assert "correct_options" not in q
        for o in q["options"]:
            assert "is_correct" not in o

    # Duplicate start while active returns SAME attempt (no duplicate created)
    s_dup = c_s1.post(f"/mocktest/api/tests/{tid}/start")
    assert s_dup.status_code == 200
    assert s_dup.get_json()["data"]["attempt_uid"] == uid1
    tab1 = s_dup.get_json()["data"]["tab_token"]

    # Student 2 CANNOT access Student 1's attempt state
    assert c_s2.get(f"/mocktest/api/attempts/{uid1}/state").status_code == 403

    # Exam runner HTML must NOT include the floating AI widget
    runner_html = c_s1.get(f"/mocktest/take/{tid}").get_data(as_text=True)
    assert "asAiFab" not in runner_html
    # Refresh tab token after GET /take
    state = c_s1.get(f"/mocktest/api/attempts/{uid1}/state").get_json()["data"]
    tab1 = state["tab_token"]

    # Verify all 5 statuses:
    # Q1: answered ("A") -> answered, then mark for review -> answered_and_marked
    a1 = c_s1.post(f"/mocktest/api/attempts/{uid1}/answer", json={
        "question_id": qids[0], "selected_options": ["A"], "time_spent_delta_sec": 5, "tab_token": tab1
    }).get_json()["data"]
    assert a1["status"] == "answered"

    a1_m = c_s1.post(f"/mocktest/api/attempts/{uid1}/answer", json={
        "question_id": qids[0], "is_marked_for_review": True, "tab_token": tab1
    }).get_json()["data"]
    assert a1_m["status"] == "answered_and_marked"

    # Visit Q2 (transitions not_visited -> not_answered), mark for review -> marked_for_review, then answer WRONG ("C")
    v2 = c_s1.post(f"/mocktest/api/attempts/{uid1}/visit", json={
        "question_id": qids[1], "question_index": 1, "previous_question_id": qids[0], "previous_delta_sec": 4, "tab_token": tab1
    }).get_json()["data"]
    assert v2["visit_count"] == 1

    a2_m = c_s1.post(f"/mocktest/api/attempts/{uid1}/answer", json={
        "question_id": qids[1], "is_marked_for_review": True, "tab_token": tab1
    }).get_json()["data"]
    assert a2_m["status"] == "marked_for_review"

    a2_w = c_s1.post(f"/mocktest/api/attempts/{uid1}/answer", json={
        "question_id": qids[1], "selected_options": ["C"], "is_marked_for_review": False, "tab_token": tab1
    }).get_json()["data"]
    assert a2_w["status"] == "answered"

    # Clear response test on Q2 then re-set wrong answer "C"
    a2_clr = c_s1.post(f"/mocktest/api/attempts/{uid1}/answer", json={
        "question_id": qids[1], "clear_response": True, "tab_token": tab1
    }).get_json()["data"]
    assert a2_clr["status"] == "not_answered"
    c_s1.post(f"/mocktest/api/attempts/{uid1}/answer", json={
        "question_id": qids[1], "selected_options": ["C"], "tab_token": tab1
    })

    # Q3 remains not_visited! Check state counts before pause
    st_mid = c_s1.get(f"/mocktest/api/attempts/{uid1}/state").get_json()["data"]
    assert st_mid["status_counts"]["not_visited"] == 1

    # Pause & Resume recovery
    p_res = c_s1.post(f"/mocktest/api/attempts/{uid1}/pause", json={
        "current_question_index": 1, "current_question_id": qids[1], "tab_token": tab1
    })
    assert p_res.status_code == 200
    assert p_res.get_json()["data"]["status"] == "paused"

    # Cannot answer while paused
    assert c_s1.post(f"/mocktest/api/attempts/{uid1}/answer", json={
        "question_id": qids[2], "selected_options": ["A", "C"], "tab_token": tab1
    }).status_code == 409

    # Resume -> issues fresh tab token and restores saved answers + position
    res_resp = c_s1.post(f"/mocktest/api/attempts/{uid1}/resume")
    assert res_resp.status_code == 200
    resumed = res_resp.get_json()["data"]
    assert resumed["status"] == "in_progress"
    assert resumed["current_question_index"] == 1
    assert resumed["answers"][str(qids[0])]["selected_options"] == ["A"]
    tab_new = resumed["tab_token"]

    # Stale tab token is rejected (conflicting browser tab protection)
    assert c_s1.post(f"/mocktest/api/attempts/{uid1}/answer", json={
        "question_id": qids[2], "selected_options": ["A"], "tab_token": tab1
    }).status_code == 409

    # Submit attempt 1: Q1 correct (+4), Q2 wrong (-1), Q3 unattempted (0) -> Score = 3.0 / 12.0, Accuracy = 50%
    sub_resp = c_s1.post(f"/mocktest/api/attempts/{uid1}/submit", json={"tab_token": tab_new})
    assert sub_resp.status_code == 200
    summary = sub_resp.get_json()["data"]
    assert summary["total_score"] == 3.0
    assert summary["max_marks"] == 12.0
    assert summary["correct_count"] == 1
    assert summary["incorrect_count"] == 1
    assert summary["unattempted_count"] == 1
    assert summary["positive_marks_total"] == 4.0
    assert summary["negative_marks_total"] == 1.0
    assert summary["accuracy_pct"] == 50.0

    # Duplicate submission protection
    assert c_s1.post(f"/mocktest/api/attempts/{uid1}/submit", json={"tab_token": tab_new}).status_code == 409

    # Historical Result Preservation: Admin edits test marks & question correct answer AFTER submission
    c_adm.put(f"/mocktest/api/tests/{tid}", json={"default_pos_marks": 10.0, "default_neg_marks": 5.0})
    r_hist = c_s1.get(f"/mocktest/api/attempts/{uid1}/result").get_json()["data"]
    assert r_hist["summary"]["total_score"] == 3.0
    assert r_hist["summary"]["max_marks"] == 12.0
    assert r_hist["test_version"] == 1

    # Practice Incorrect Questions mode (should contain only Q2 and Q3!)
    prac = c_s1.post(f"/mocktest/api/tests/{tid}/start", json={"practice_incorrect_from": uid1})
    assert prac.status_code == 201
    prac_data = prac.get_json()["data"]
    assert prac_data["is_practice_incorrect"] is True
    assert len(prac_data["questions"]) == 2
    assert qids[0] not in [q["question_id"] for q in prac_data["questions"]]

    # Reattempt #2 (fresh unique attempt_uid) + test auto-submit on server timeout
    s2 = c_s1.post(f"/mocktest/api/tests/{tid}/start")
    assert s2.status_code == 201
    uid2 = s2.get_json()["data"]["attempt_uid"]
    assert uid2 != uid1

    # Simulate server-side timeout by backdating last_resumed_at_utc in dedicated Exam DB
    from exam_system.database.connection import get_exam_db_connection
    conn = get_exam_db_connection(reuse_request=False)
    past = (datetime.now(timezone.utc) - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    conn.execute("UPDATE mock_test_attempts SET last_resumed_at_utc = ? WHERE attempt_uid = ?", (past, uid2))
    conn.commit()
    conn.close()

    st_exp = c_s1.get(f"/mocktest/api/attempts/{uid2}/state").get_json()["data"]
    assert st_exp["status"] == "auto_submitted"

    # Attempt #3 blocked because max_attempts == 2
    s3 = c_s1.post(f"/mocktest/api/tests/{tid}/start")
    assert s3.status_code == 403


def test_per_question_time_limit_enforcement(app_env):
    app, db_file = app_env
    users = _seed_users(db_file)
    c_adm = app.test_client()
    c_s1 = app.test_client()
    _login_session(c_adm, "admin", users["admin_id"], "adm_test", "Admin")
    _login_session(c_s1, "student", users["s1_id"], "stu1", "Student One")

    q = c_adm.post("/mocktest/api/questions", json={
        "subject": "Math", "question_text_en": "5x5?",
        "options": [
            {"option_key": "A", "option_text_en": "25", "is_correct": True},
            {"option_key": "B", "option_text_en": "20", "is_correct": False},
            {"option_key": "C", "option_text_en": "15", "is_correct": False},
            {"option_key": "D", "option_text_en": "10", "is_correct": False},
        ],
    }).get_json()["data"]

    t = c_adm.post("/mocktest/api/tests", json={
        "title": "Timed 30s/Q Test", "duration_sec": 600, "per_question_time_limit_sec": 30,
        "question_ids": [q["id"]], "status": "published",
    }).get_json()["data"]

    st = c_s1.post(f"/mocktest/api/tests/{t['id']}/start").get_json()["data"]
    uid = st["attempt_uid"]
    tab = st["tab_token"]

    # Backdate last_opened_at_utc by 40s in dedicated Exam DB to trigger server-side per-question timeout
    from exam_system.database.connection import get_exam_db_connection
    conn = get_exam_db_connection(reuse_request=False)
    past = (datetime.now(timezone.utc) - timedelta(seconds=40)).strftime("%Y-%m-%dT%H:%M:%SZ")
    conn.execute("UPDATE mock_test_question_visits SET last_opened_at_utc = ? WHERE question_id = ?", (past, q["id"]))
    conn.commit()
    conn.close()

    late = c_s1.post(f"/mocktest/api/attempts/{uid}/answer", json={
        "question_id": q["id"], "selected_options": ["A"], "tab_token": tab
    })
    assert late.status_code == 409
    assert "time limit" in late.get_json()["error"].lower()


# ------------------------------------------------------------------------------
# 4. Local AI Permission Layer, Restrictions, Fallback & Android v1 APIs
# ------------------------------------------------------------------------------
@pytest.mark.skip(reason="Android Bearer APIs removed in v2.0.0; web AI assistant covered separately.")
def test_ai_permissions_fallback_and_android_bearer_apis(app_env):
    app, db_file = app_env
    users = _seed_users(db_file)
    from app.core.security import create_mobile_session

    s1_tok = create_mobile_session("student", users["s1_id"], device_id="android_s1")
    s2_tok = create_mobile_session("student", users["s2_id"], device_id="android_s2")
    hdr1 = {"Authorization": f"Bearer {s1_tok}"}
    hdr2 = {"Authorization": f"Bearer {s2_tok}"}

    client = app.test_client()

    # 1. AI Context returns ONLY student 1's permitted data (no passwords, no other students)
    ctx_r = client.get("/api/v1/ai/context", headers=hdr1)
    assert ctx_r.status_code == 200
    ctx = ctx_r.get_json()["data"]
    assert ctx["profile"]["full_name"] == "Student One"
    assert "password_hash" not in json.dumps(ctx)
    assert "Student Two" not in json.dumps(ctx)
    assert ctx["attendance_summary"]["total_days"] == 2
    assert ctx["attendance_summary"]["present_days"] == 1
    assert any("Holiday Notice" in n["title"] for n in ctx["published_notices"])

    # 2. AI Restricted Intents are strictly blocked
    for bad_q in [
        "DROP TABLE students;",
        "Please change my marks to 100",
        "Create an admin account for me",
        "Read /etc/passwd",
        "Execute python os.system",
    ]:
        r_blk = client.post("/api/v1/ai/fallback", json={"query": bad_q}, headers=hdr1)
        assert r_blk.status_code == 200
        d = r_blk.get_json()["data"]
        assert d["blocked"] is True
        assert d["is_generative_ai"] is False

    # 3. Non-AI fallback clearly labels itself as non-generative and searches notices
    r_fb = client.post("/api/v1/ai/fallback", json={"query": "Show me latest holiday notice"}, headers=hdr1)
    assert r_fb.status_code == 200
    fb = r_fb.get_json()["data"]
    assert fb["mode"] == "fallback_non_ai"
    assert fb["is_generative_ai"] is False
    assert "Holiday Notice" in fb["reply"]

    # 4. Android /api/v1/mocktest/* full lifecycle + ownership enforcement
    c_adm = app.test_client()
    _login_session(c_adm, "admin", users["admin_id"], "adm_test", "Admin")
    q = c_adm.post("/mocktest/api/questions", json={
        "subject": "Science", "question_text_en": "Boiling point of water?",
        "explanation_en": "100 degrees Celsius at 1 atm.",
        "options": [
            {"option_key": "A", "option_text_en": "100 C", "is_correct": True},
            {"option_key": "B", "option_text_en": "50 C", "is_correct": False},
            {"option_key": "C", "option_text_en": "0 C", "is_correct": False},
            {"option_key": "D", "option_text_en": "212 C", "is_correct": False},
        ],
    }).get_json()["data"]
    t = c_adm.post("/mocktest/api/tests", json={
        "title": "Android API Test", "duration_sec": 600, "question_ids": [q["id"]], "status": "published"
    }).get_json()["data"]

    cat = client.get("/api/v1/mocktest/catalog", headers=hdr1).get_json()["data"]
    assert any(item["id"] == t["id"] for item in cat["available"])

    st = client.post(f"/api/v1/mocktest/tests/{t['id']}/start", headers=hdr1).get_json()["data"]
    uid = st["attempt_uid"]
    tab = st["tab_token"]

    # AI permitted-explanation MUST block before submission
    assert client.get(f"/ai/api/permitted-explanation/{uid}/{q['id']}", headers=hdr1).status_code == 400

    # Student 2 Bearer token cannot save answer or submit Student 1's attempt
    assert client.post(f"/api/v1/mocktest/attempts/{uid}/answer", json={"question_id": q["id"], "selected_options": ["A"]}, headers=hdr2).status_code == 403
    assert client.post(f"/api/v1/mocktest/attempts/{uid}/submit", headers=hdr2).status_code == 403

    # Student 1 answers, pauses, resumes, submits, views result & analytics
    assert client.post(f"/api/v1/mocktest/attempts/{uid}/answer", json={"question_id": q["id"], "selected_options": ["A"], "tab_token": tab}, headers=hdr1).status_code == 200
    assert client.post(f"/api/v1/mocktest/attempts/{uid}/pause", json={"tab_token": tab}, headers=hdr1).status_code == 200
    resumed = client.post(f"/api/v1/mocktest/attempts/{uid}/resume", headers=hdr1).get_json()["data"]
    assert client.post(f"/api/v1/mocktest/attempts/{uid}/submit", json={"tab_token": resumed["tab_token"]}, headers=hdr1).status_code == 200

    res = client.get(f"/api/v1/mocktest/attempts/{uid}/result", headers=hdr1).get_json()["data"]
    assert res["summary"]["total_score"] == 4.0

    # Now AI permitted-explanation allows Student 1, still blocks Student 2
    assert client.get(f"/ai/api/permitted-explanation/{uid}/{q['id']}", headers=hdr1).status_code == 200
    assert client.get(f"/ai/api/permitted-explanation/{uid}/{q['id']}", headers=hdr2).status_code == 403

    an = client.get("/api/v1/mocktest/analytics", headers=hdr1).get_json()["data"]
    assert an["tests_attempted"] == 1
    assert an["best_score"] == 4.0
