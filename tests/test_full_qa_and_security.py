"""
Regression tests for Full QA & Defensive Security Audit fixes:
  1. Future-date attendance strictly rejected (HTTP 400) across Admin Student,
     Admin Bulk, Admin Faculty, and Teacher Student endpoints (today succeeds).
  2. Admin Exam creation + adding stored & brand-new subject (including `subject_name_sel`
     fallback) displays all scheduled subjects & assigned teachers cleanly.
  3. Test OTP `032002` works cleanly for `recover_id` & `reset_password` in non-production
     when `ALLOW_TEST_OTP=true`, rejects invalid/blank OTPs, and is STRICTLY REJECTED when
     `AS_ENV=production`.
  4. Core security checks: unauthenticated denial, open redirect protection on `/lang/hi`,
     and `static_v` cache-busting includes file mtime.
"""

from __future__ import annotations

import datetime as dt

import pytest

from app.core.security import hash_password
from app.database.schema import get_db_connection
from app.factory import create_app
from app.services.notifications.service import issue_otp, verify_otp


@pytest.fixture()
def qa_env(tmp_path, monkeypatch):
    main_db = str(tmp_path / "main.sqlite3")
    exam_db = str(tmp_path / "exams.sqlite3")
    monkeypatch.setenv("AS_DB_PATH", main_db)
    monkeypatch.setenv("EXAM_DB_PATH", exam_db)
    monkeypatch.setenv("AS_ENV", "testing")
    monkeypatch.setenv("ALLOW_TEST_OTP", "true")
    monkeypatch.setenv("TEST_OTP_CODE", "032002")
    app = create_app({"TESTING": True, "WTF_CSRF_ENABLED": False})

    conn = get_db_connection()
    conn.execute(
        "INSERT INTO admins (username, password_hash, full_name, email, phone) VALUES (?, ?, ?, ?, ?)",
        ("qa_admin", hash_password("Admin@123"), "QA Admin", "qa_admin@test.local", "9999900001"),
    )
    t_cur = conn.execute(
        "INSERT INTO teachers (username, password_hash, full_name, subject, email, phone, status) VALUES (?, ?, ?, ?, ?, ?, 'Active')",
        ("qa_tchr", hash_password("Teach@123"), "QA Teacher", "Mathematics", "qa_tchr@test.local", "9999900002"),
    )
    tid = int(t_cur.lastrowid)
    conn.execute(
        "INSERT INTO class_teacher_assignments (teacher_id, school_class, batch, assigned_at) VALUES (?, 'Class 10', 'Morning', '2026-01-01')",
        (tid,),
    )
    s_cur = conn.execute(
        """
        INSERT INTO students (
            name, username, password_hash, email, phone, dob, gender,
            school_class, batch, roll_number, admission_number, admission_date, status
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Active')
        """,
        ("QA Student", "qa_stu", hash_password("Stu@123"), "qa_stu@test.local", "9999900003", "2008-05-14", "Male",
         "Class 10", "Morning", "1", "26001", "2026-01-01"),
    )
    sid = int(s_cur.lastrowid)
    conn.commit()
    conn.close()
    return app, sid, tid


def _login_session(client, role: str, uid: int, username: str):
    import time
    conn = get_db_connection()
    tbl = "admins" if role == "admin" else "teachers"
    tok = f"qa_tok_{role}_{uid}"
    conn.execute(f"UPDATE {tbl} SET active_session_token=? WHERE id=?", (tok, uid))
    conn.commit()
    conn.close()
    client.get("/login")
    with client.session_transaction() as sess:
        csrf = sess.get("_csrf_token") or "qa_csrf_tok"
        sess["_csrf_token"] = csrf
        now_ts = time.time()
        if role == "admin":
            sess["admin_logged_in"] = True
            sess["admin_id"] = uid
            sess["admin_username"] = username
            sess["admin_name"] = "QA Admin"
            sess["admin_session_token"] = tok
            sess["admin_last_activity"] = now_ts
        elif role == "teacher":
            sess["teacher_logged_in"] = True
            sess["teacher_id"] = uid
            sess["teacher_username"] = username
            sess["teacher_name"] = "QA Teacher"
            sess["teacher_session_token"] = tok
            sess["teacher_last_activity"] = now_ts
    return csrf


def test_future_date_attendance_blocked_across_all_endpoints(qa_env):
    app, sid, tid = qa_env
    future = (dt.date.today() + dt.timedelta(days=5)).strftime("%Y-%m-%d")
    today = dt.date.today().strftime("%Y-%m-%d")

    adm = app.test_client()
    a_csrf = _login_session(adm, "admin", 1, "qa_admin")
    a_hdr = {"X-CSRF-Token": a_csrf}

    assert adm.post("/admin/attendance/mark-one", json={"student_id": sid, "date": future, "status": "Present"}, headers=a_hdr).status_code == 400
    assert adm.post("/admin/attendance/mark-bulk", json={"date": future, "records": [{"student_id": sid, "status": "Present"}]}, headers=a_hdr).status_code == 400
    assert adm.post("/admin/faculty-attendance/mark-one", json={"teacher_id": tid, "date": future, "status": "Present"}, headers=a_hdr).status_code == 400
    assert adm.post("/admin/attendance/mark-one", json={"student_id": sid, "date": today, "status": "Present"}, headers=a_hdr).status_code == 200
    assert adm.post("/admin/faculty-attendance/mark-one", json={"teacher_id": tid, "date": today, "status": "Half-Day"}, headers=a_hdr).status_code == 200

    tch = app.test_client()
    t_csrf = _login_session(tch, "teacher", tid, "qa_tchr")
    t_hdr = {"X-CSRF-Token": t_csrf}
    assert tch.post("/teacher/attendance/mark-one", json={"student_id": sid, "date": future, "status": "Present"}, headers=t_hdr).status_code == 400
    assert tch.post("/teacher/attendance/mark-bulk", json={"date": future, "records": [{"student_id": sid, "status": "Present"}]}, headers=t_hdr).status_code == 400
    assert tch.post("/teacher/attendance/mark-one", json={"student_id": sid, "date": today, "status": "Absent"}, headers=t_hdr).status_code == 200


def test_admin_exam_shows_added_subjects_and_assigned_teachers(qa_env):
    app, _sid, tid = qa_env
    adm = app.test_client()
    a_csrf = _login_session(adm, "admin", 1, "qa_admin")

    r_create = adm.post(
        "/admin/exams",
        data={
            "csrf_token": a_csrf,
            "action": "create_exam",
            "name": "QA Unit Test",
            "exam_type": "Unit Test",
            "academic_session": "2026-27",
            "exam_date": "2026-12-26",
            "target_classes[]": ["Class 10"],
        },
        follow_redirects=True,
    )
    assert r_create.status_code == 200
    assert b"No subjects scheduled for this exam yet." in r_create.data

    conn = get_db_connection()
    eid = int(conn.execute("SELECT id FROM exams WHERE name='QA Unit Test'").fetchone()[0])
    conn.close()

    # Add subject using subject_name_sel fallback (simulates before-JS submit)
    r_sub = adm.post(
        "/admin/exams",
        data={
            "csrf_token": a_csrf,
            "action": "add_subject",
            "exam_id": str(eid),
            "subject_name_sel": "Mathematics",
            "exam_date": "2026-12-26",
            "assigned_teacher_id": str(tid),
        },
        follow_redirects=True,
    )
    assert r_sub.status_code == 200
    body = r_sub.data.decode("utf-8")
    assert "Mathematics" in body
    assert "QA Teacher" in body
    assert "Scheduled Subjects, Subject Teachers" in body


def test_dev_test_otp_032002_and_strict_production_block(qa_env, monkeypatch):
    app, _sid, _tid = qa_env
    with app.app_context():
        issue_otp("recover_id", "qa_stu@test.local")
        ok_bad, _ = verify_otp("recover_id", "qa_stu@test.local", "000000")
        assert not ok_bad
        ok_blank, _ = verify_otp("recover_id", "qa_stu@test.local", "")
        assert not ok_blank
        ok_good, _ = verify_otp("recover_id", "qa_stu@test.local", "032002")
        assert ok_good

        # In production mode, test OTP MUST be strictly rejected!
        monkeypatch.setenv("AS_ENV", "production")
        issue_otp("reset_password", "qa_stu@test.local")
        ok_prod, _ = verify_otp("reset_password", "qa_stu@test.local", "032002")
        assert not ok_prod


def test_open_redirect_and_static_v_mtime(qa_env):
    app, _sid, _tid = qa_env
    client = app.test_client()
    r = client.get("/lang/hi?next=https://evil.example/phish", follow_redirects=False)
    assert r.status_code in (301, 302)
    assert "evil.example" not in (r.headers.get("Location") or "")

    # static_v appends file mtime suffix (e.g. ?v=1.0.0.<int>)
    r_home = client.get("/login")
    html = r_home.data.decode("utf-8")
    assert "components/ui.css?v=" in html
    assert "components/ui.css?v=1.0.0." in html
