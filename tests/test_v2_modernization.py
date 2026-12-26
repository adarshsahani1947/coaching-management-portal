"""Comprehensive regression tests for Coaching Management Portal v2.0 modernization."""

from __future__ import annotations

import concurrent.futures
import os
import sqlite3
import tempfile

import pytest

from app.core.security import hash_password
from app.database.schema import get_db_connection
from app.factory import create_app
from app.modules.examinations.engine import analytics, exam_engine, test_manager
from app.services.admission_numbers import (
    AdmissionNumberExhaustedError,
    allocate_admission_number,
    reserve_manual_admission_number,
    validate_admission_number,
    void_reserved_admission_number,
)
from exam_system.database.connection import get_exam_db_connection
from exam_system.services import exam_service


@pytest.fixture()
def v2_app(tmp_path, monkeypatch):
    main_db = str(tmp_path / "main.sqlite3")
    exam_db = str(tmp_path / "exams.sqlite3")
    monkeypatch.setenv("AS_DB_PATH", main_db)
    monkeypatch.setenv("EXAM_DB_PATH", exam_db)
    monkeypatch.setenv("AS_ENV", "testing")
    app = create_app({"TESTING": True, "WTF_CSRF_ENABLED": True})
    return app, main_db, exam_db


def _csrf(client, path="/"):
    client.get(path)
    with client.session_transaction() as sess:
        return sess.get("_csrf_token", "")


def test_removed_android_and_parent_routes_return_404(v2_app):
    app, _, _ = v2_app
    client = app.test_client()
    for path in (
        "/parent/login",
        "/parent/dashboard",
        "/parent/register",
        "/api/v1/auth/login",
        "/api/v1/auth/token-pair",
        "/api/v1/auth/refresh",
        "/api/v1/notifications/register-device",
        "/api/v1/parents",
        "/api/v1/parent/dashboard",
    ):
        assert client.get(path).status_code == 404, f"Expected 404 for removed route {path}"
    assert client.get("/health").status_code == 200


def test_five_digit_admission_concurrency_triggers_and_exhaustion(v2_app):
    app, main_db, _ = v2_app
    with app.app_context():
        def _alloc(_i):
            c = get_db_connection(main_db)
            try:
                num = allocate_admission_number(c, manage_tx=True, admission_year=2026)
                c.commit()
                return num
            finally:
                c.close()

        with concurrent.futures.ThreadPoolExecutor(max_workers=10) as ex:
            nums = list(ex.map(_alloc, range(12)))
        assert len(set(nums)) == 12
        assert all(len(n) == 5 and n.isdigit() and n.startswith("26") for n in nums)

        # Voided number must never be silently reused
        conn = get_db_connection(main_db)
        void_reserved_admission_number(conn, nums[0])
        nxt = allocate_admission_number(conn, admission_year=2026)
        assert nxt not in nums and nxt == "26013"

        # SQLite validation triggers reject malformed admission numbers
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO students (name, admission_number, status, username, password_hash) VALUES ('Bad', '1234', 'Active', 'bad_adm_1', 'h')"
            )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO students (name, admission_number, status, username, password_hash) VALUES ('Bad2', '00000', 'Active', 'bad_adm_2', 'h')"
            )

        # Yearly YYNNN exhaustion at 999
        conn.execute(
            "UPDATE admission_sequences SET last_seq = 999 WHERE tenant_id = 1 AND branch_code = 'DEFAULT' AND academic_year = '26' AND prefix = 'YYNNN'"
        )
        conn.commit()
        with pytest.raises(AdmissionNumberExhaustedError):
            allocate_admission_number(conn, admission_year=2026)
        # Next year still starts cleanly at 27001
        assert allocate_admission_number(conn, admission_year=2027) == "27001"
        conn.close()

        assert validate_admission_number("26042")[0] == "26042"
        assert validate_admission_number("00000")[1] is not None
        assert validate_admission_number("123456")[1] is not None


def test_guest_exam_7_step_flow_and_strict_isolation(v2_app):
    app, main_db, exam_db = v2_app
    with app.app_context():
        conn = get_db_connection(main_db)
        adm = allocate_admission_number(conn)
        conn.execute(
            """INSERT INTO students (name, admission_number, dob, gender, phone, address_line, school_class, batch, status, username, password_hash)
               VALUES ('Ananya Kumari', ?, '2007-08-15', 'Female', '9876543210', 'Teghra Village', 'Class 10', 'Morning', 'Active', 'ananya_v2', ?)""",
            (adm, hash_password("StrongPass@9")),
        )
        conn.commit()
        conn.close()
        econn = get_exam_db_connection(exam_db, reuse_request=False)
        first_test_id = econn.execute("SELECT id FROM mock_tests ORDER BY id LIMIT 1").fetchone()[0]
        econn.close()

    client = app.test_client()
    tok = _csrf(client, "/mocktest/guest")

    # Wrong DOB yields generic error (does not leak which field failed)
    bad = client.post("/mocktest/guest", data={"admission_number": adm, "dob": "2000-01-01", "csrf_token": tok})
    assert bad.status_code == 401
    assert b"Could not verify candidate details" in bad.data

    # Valid entry -> Confirm (Name + Village only) -> Eligible Tests
    ok = client.post("/mocktest/guest", data={"admission_number": adm, "dob": "2007-08-15", "csrf_token": tok}, follow_redirects=False)
    assert ok.status_code == 302 and "/mocktest/guest/confirm" in ok.headers["Location"]
    conf_page = client.get("/mocktest/guest/confirm")
    assert conf_page.status_code == 200 and b"Ananya Kumari" in conf_page.data and b"Teghra Village" in conf_page.data
    assert b"9876543210" not in conf_page.data  # no PII leak

    tok = _csrf(client, "/mocktest/guest/confirm")
    r_conf = client.post("/mocktest/guest/confirm", data={"confirm": "yes", "csrf_token": tok}, follow_redirects=False)
    assert r_conf.status_code == 302 and "/mocktest/guest/tests" in r_conf.headers["Location"]
    assert client.get("/mocktest/guest/tests").status_code == 200

    # 2-page Pre-Exam gate
    assert client.get(f"/mocktest/pre-exam/{first_test_id}").status_code == 200
    assert client.get(f"/mocktest/pre-exam/{first_test_id}/ready").status_code == 200

    # STRICT ISOLATION: guest session MUST NEVER grant /student/dashboard access
    assert client.get("/student/dashboard", follow_redirects=False).status_code in (302, 401, 403)
    with client.session_transaction() as sess:
        assert "student_id" not in sess
        assert "guest_exam_sid" in sess


def test_unified_exam_db_cbt_rules_and_peer_analytics(v2_app):
    app, _, exam_db = v2_app
    with app.app_context():
        ok, msg, ex = exam_service.create_exam_definition(
            {"title": "V2 Unified Test", "duration_minutes": 10, "default_pos_marks": 4, "default_neg_marks": 1, "status": "published"},
            db_path=exam_db,
        )
        assert ok and ex, msg
        saved = exam_service.save_exam_questions(
            ex["id"],
            [
                {
                    "question_text_en": "Capital of Bihar?",
                    "question_text_hi": "बिहार की राजधानी क्या है?",
                    "options": [{"key": "A", "text_en": "Gaya"}, {"key": "B", "text_en": "Patna"}, {"key": "C", "text_en": "Bhagalpur"}, {"key": "D", "text_en": "Darbhanga"}],
                    "correct_answer": "B",
                    "explanation_en": "Patna is the capital.",
                    "marks": 4,
                    "negative_marks": 1,
                }
            ],
            db_path=exam_db,
        )
        assert saved == 1

        t_no_res, err = test_manager.create_test(
            {
                "title": "Strict No Resume",
                "duration_mins": 5,
                "allow_pause": False,
                "allow_resume": False,
                "auto_submit_on_timeout": False,
                "question_ids": [test_manager.get_test(ex["id"], include_questions=True)["questions"][0]["id"]],
                "status": "published",
            },
            "admin",
            1,
        )
        assert t_no_res and not err
        assert int(t_no_res["allow_resume"]) == 0 and int(t_no_res["auto_submit_on_timeout"]) == 0

        s1, _, c1 = exam_engine.start_attempt(t_no_res["id"], "student", 501, "Alice")
        assert c1 == 201 and s1
        _, _, c2 = exam_engine.start_attempt(t_no_res["id"], "student", 501, "Alice")
        assert c2 == 409

        ok_r, _, code_r = exam_engine.report_question(s1["attempt_uid"], t_no_res["questions"][0]["id"], "Option spacing", "student", 501)
        assert ok_r and code_r == 201

        st = exam_service.start_attempt(ex["id"], 601)
        qid = st["questions"][0]["question_id"]
        res = exam_service.submit_attempt(st["attempt_uid"], 601, {str(qid): "B"})
        assert res["total_score"] == 4.0

        rev, err_r, code_res = analytics.get_attempt_result_and_review(st["attempt_uid"], "student", 601)
        assert not err_r and code_res == 200
        assert len(rev["peer_stats"]["distribution"]) == 6
        assert rev["peer_stats"]["rank"] == 1


def test_security_hardening_developer_and_recovery_oracle(v2_app):
    app, main_db, _ = v2_app
    with app.app_context():
        conn = get_db_connection(main_db)
        conn.execute(
            "INSERT INTO developers (username, password_hash, full_name) VALUES ('dev_v2', ?, 'Dev User')",
            (hash_password("DevStrong@99"),),
        )
        conn.commit()
        conn.close()

    client = app.test_client()
    tok = _csrf(client, "/developer/login")
    assert client.post("/developer/login", data={"username": "dev_v2", "password": "DevStrong@99", "csrf_token": tok}).status_code == 302
    with client.session_transaction() as sess:
        tok = sess["_csrf_token"]

    # Developer CANNOT download full PII backup ZIP
    assert client.get("/developer/backup").status_code == 403

    # Developer SQL explorer & table browser block sensitive tables
    sql_resp = client.post("/developer/console", data={"action": "run_sql", "sql_query": "SELECT name FROM students LIMIT 5", "csrf_token": tok})
    assert b"blocked" in sql_resp.data.lower()
    br_resp = client.get("/developer/console?browse_table=students")
    assert b"restricted" in br_resp.data.lower()

    # Recovery endpoint returns generic message (no user enumeration)
    pub = app.test_client()
    ptok = _csrf(pub, "/")
    rec = pub.post("/auth/recover-id/search", json={"role": "student", "method": "auto", "query": "nonexistent_xyz_999"}, headers={"X-CSRF-Token": ptok})
    assert rec.status_code == 200
    assert "if a matching account exists" in rec.get_json()["delivery_message"].lower()

    # Sidebar prefs persistence API
    st_r = client.post("/api/ui/sidebar-prefs", json={"collapsed": True, "pinned": ["dev_con"]}, headers={"X-CSRF-Token": tok})
    assert st_r.status_code == 200 and st_r.get_json()["prefs"]["collapsed"] is True
    got = client.get("/api/ui/sidebar-prefs").get_json()
    assert got["prefs"]["pinned"] == ["dev_con"]
