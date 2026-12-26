"""Tests for search-only student fetching and unified centered pagination across the portal."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from app.core.security import hash_password
from app.database.schema import get_db_connection, init_db
from app.factory import create_app
from app.modules.examinations.engine import question_bank


@pytest.fixture()
def search_pg_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    main_db = tmp_path / "main.sqlite3"
    exam_db = tmp_path / "exams.sqlite3"
    monkeypatch.setenv("AS_DB_PATH", str(main_db))
    monkeypatch.setenv("EXAM_DB_PATH", str(exam_db))
    monkeypatch.setenv("AS_ENV", "testing")
    monkeypatch.setenv("FLASK_SECRET_KEY", "test-secret-search-first-pagination-123456")
    init_db()
    app = create_app()
    app.config["TESTING"] = True
    app.config["WTF_CSRF_ENABLED"] = False

    conn = get_db_connection(str(main_db))
    try:
        conn.execute(
            "INSERT INTO admins (username, password_hash, full_name, email) VALUES (?, ?, ?, ?)",
            ("adm_sp", hash_password("AdminTest@123"), "SP Admin", "adm@sp.local"),
        )
        conn.execute(
            "INSERT INTO teachers (username, password_hash, full_name, phone, email, subject, status, can_update_fees, can_manage_exams) "
            "VALUES (?, ?, ?, '9876543210', 'tch@sp.local', 'Mathematics', 'Active', 1, 1)",
            ("tch_sp", hash_password("TeachTest@123"), "SP Teacher"),
        )
        conn.execute(
            "INSERT INTO exams (name, exam_type, academic_session, exam_date, status, created_by, created_at) "
            "VALUES ('Midterm 2026', 'Term', '2026-27', '2026-12-26', 'Active', 'Admin', '2026-12-26 10:00:00')"
        )
        stu_pw = hash_password("StuTest@123")
        for i in range(1, 36):
            adm = f"26{i:03d}"
            conn.execute(
                """INSERT INTO students (
                    username, password_hash, name, dob, gender, phone,
                    school_class, batch, status, admission_number, monthly_fee, academic_session
                ) VALUES (?, ?, ?, '2009-01-10', ?, ?, ?, 'Morning', 'Active', ?, 500, '2026-27')""",
                (
                    f"stu_{adm}",
                    stu_pw,
                    f"Learner {i:02d}",
                    "Male" if i % 2 else "Female",
                    f"980000{i:04d}",
                    "Class 10" if i <= 20 else "BSSC CGL",
                    adm,
                ),
            )
        conn.commit()
    finally:
        conn.close()

    # Seed 25 mocktest questions so question bank spans 2 pages (20/page)
    for idx in range(1, 26):
        question_bank.create_question(
            {
                "subject": "Mathematics",
                "topic": "Algebra",
                "difficulty": "easy",
                "question_text_en": f"Sample pagination question {idx}?",
                "options": [
                    {"key": "A", "text_en": "1"},
                    {"key": "B", "text_en": "2"},
                    {"key": "C", "text_en": "3"},
                    {"key": "D", "text_en": "4"},
                ],
                "correct_options": ["A"],
            },
            actor_role="admin",
            actor_id=1,
        )

    return app, str(main_db)


def _login_admin(client, db_path: str):
    conn = get_db_connection(db_path)
    try:
        aid = int(conn.execute("SELECT id FROM admins WHERE username='adm_sp'").fetchone()["id"])
        conn.execute(
            "UPDATE admins SET active_session_token='tok_adm_sp', active_session_last_seen=strftime('%s','now') WHERE id=?",
            (aid,),
        )
        conn.commit()
    finally:
        conn.close()
    with client.session_transaction() as sess:
        sess["admin_logged_in"] = True
        sess["admin_id"] = aid
        sess["admin_username"] = "adm_sp"
        sess["admin_name"] = "SP Admin"
        sess["admin_session_token"] = "tok_adm_sp"
        sess["admin_last_activity"] = time.time()
        sess["_csrf_token"] = "csrf_sp"


def _login_teacher(client, db_path: str):
    conn = get_db_connection(db_path)
    try:
        tid = int(conn.execute("SELECT id FROM teachers WHERE username='tch_sp'").fetchone()["id"])
        conn.execute(
            "UPDATE teachers SET active_session_token='tok_tch_sp', active_session_last_seen=strftime('%s','now') WHERE id=?",
            (tid,),
        )
        conn.commit()
    finally:
        conn.close()
    with client.session_transaction() as sess:
        sess["teacher_logged_in"] = True
        sess["teacher_id"] = tid
        sess["teacher_username"] = "tch_sp"
        sess["teacher_name"] = "SP Teacher"
        sess["teacher_session_token"] = "tok_tch_sp"
        sess["teacher_last_activity"] = time.time()
        sess["_csrf_token"] = "csrf_sp"


def test_api_search_students_requires_query_unless_allow_all(search_pg_env):
    app, db_path = search_pg_env
    c = app.test_client()
    _login_admin(c, db_path)

    empty = c.get("/api/search/students?page=1").get_json()
    assert empty["ok"] is True
    assert empty["items"] == []
    assert empty["total"] == 0
    assert empty["requires_query"] is True

    by_q = c.get("/api/search/students?q=Learner&page=1").get_json()
    assert by_q["ok"] is True
    assert by_q["total"] == 35
    assert len(by_q["items"]) == 15
    assert by_q["total_pages"] == 3
    assert by_q["page_numbers"] == [1, 2, 3]

    allow_all = c.get("/api/search/students?allow_all=1&page=2").get_json()
    assert allow_all["ok"] is True
    assert allow_all["total"] == 35
    assert len(allow_all["items"]) == 15
    assert allow_all["page"] == 2


def test_fee_pickers_have_explicit_search_button_and_no_eager_rows(search_pg_env):
    app, db_path = search_pg_env
    adm = app.test_client()
    tch = app.test_client()
    _login_admin(adm, db_path)
    _login_teacher(tch, db_path)

    af = adm.get("/admin/fees").get_data(as_text=True)
    assert 'id="asFeePickerSearchBtn"' in af
    assert "Zero student records are fetched until you click Search" in af
    assert "Learner 01" not in af

    tf = tch.get("/teacher/fees").get_data(as_text=True)
    assert 'id="asTchrPickerSearchBtn"' in tf
    assert "Zero student records are fetched until you click Search" in tf
    assert "Learner 01" not in tf


def test_student_directories_are_search_first_with_unified_pagination(search_pg_env):
    app, db_path = search_pg_env
    adm = app.test_client()
    tch = app.test_client()
    _login_admin(adm, db_path)
    _login_teacher(tch, db_path)

    # Initial GET loads ZERO student rows
    for url, hint in [
        ("/admin/students", "Search or Filter to Load Students"),
        ("/admin/admit-cards", "Load Admit Cards"),
        ("/teacher/admit-cards", "Load Admit Cards"),
        ("/admin/promotion", "Load Promotion List"),
    ]:
        html = (tch if url.startswith("/teacher") else adm).get(url).get_data(as_text=True)
        assert hint in html, url
        assert "Learner 01" not in html, url
        assert "as-pagination-bar" not in html, url

    # show_all=1 / q=... loads paginated table with unified centered nav
    for url in [
        "/admin/students?show_all=1",
        "/admin/students?q=Learner",
        "/admin/admit-cards?show_all=1",
        "/teacher/admit-cards?show_all=1",
        "/admin/promotion?show_all=1",
    ]:
        html = (tch if url.startswith("/teacher") else adm).get(url).get_data(as_text=True)
        assert "Learner " in html, url
        assert "as-pagination-wrap" in html, url
        assert "as-pagination-bar" in html, url
        assert "as-pagination-meta" in html, url

    # Admin dashboard quick search does not auto-fetch on input anymore
    dash = adm.get("/admin/dashboard").get_data(as_text=True)
    assert "asDashLiveBox" not in dash


def test_question_bank_uses_unified_centered_pagination(search_pg_env):
    app, db_path = search_pg_env
    adm = app.test_client()
    _login_admin(adm, db_path)

    html = adm.get("/mocktest/question-bank").get_data(as_text=True)
    assert "as-pagination-wrap" in html
    assert "as-pagination-bar" in html
    assert "as-pagination-meta" in html
    assert "Page 1 of 2" in html
    assert "&lsaquo; Previous" not in html
    assert "Next &rsaquo;" not in html
