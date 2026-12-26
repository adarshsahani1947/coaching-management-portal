"""Tests confirming offline exam creation & management load classes/subjects strictly from DB."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from app.core.security import hash_password
from app.database.schema import get_db_connection, init_db
from app.factory import create_app


@pytest.fixture()
def isolated_exam_opts_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    main_db = tmp_path / "main.sqlite3"
    exam_db = tmp_path / "exams.sqlite3"
    monkeypatch.setenv("AS_DB_PATH", str(main_db))
    monkeypatch.setenv("EXAM_DB_PATH", str(exam_db))
    monkeypatch.setenv("AS_ENV", "testing")
    monkeypatch.setenv("FLASK_SECRET_KEY", "test-secret-key-offline-exam-db-options-987654")
    init_db()

    conn = get_db_connection(str(main_db))
    try:
        conn.execute(
            "INSERT INTO admins (username, password_hash, full_name, email) VALUES (?, ?, ?, ?)",
            ("adm_dbopt", hash_password("AdminTest@123"), "DB Opt Admin", "adm@dbopt.local"),
        )
        # Active students: BSSC CGL (2) and Class 10 (1)
        for idx, (adm, cls, status) in enumerate([
            ("26001", "BSSC CGL", "Active"),
            ("26002", "BSSC CGL", "Active"),
            ("26003", "Class 10", "Active"),
            ("26004", "Old Class", "Left"),
        ], start=1):
            conn.execute(
                """INSERT INTO students (
                    username, password_hash, name, dob, gender, phone,
                    school_class, batch, status, admission_number, monthly_fee, academic_session
                ) VALUES (?, ?, ?, '2008-01-10', 'Male', ?, ?, 'Morning', ?, ?, 500, '2026-27')""",
                (f"stu_{adm}", hash_password("StuTest@123"), f"Student {idx}", f"987650000{idx}", cls, status, adm),
            )

        # Active teachers: Mathematics and General Awareness (NO teacher for Sanskrit or Biology)
        conn.execute(
            "INSERT INTO teachers (username, password_hash, full_name, phone, email, subject, status) "
            "VALUES (?, ?, ?, ?, ?, ?, 'Active')",
            ("tch_m", hash_password("TeachTest@123"), "Math Sir", "9876511111", "m@dbopt.local", "Mathematics"),
        )
        conn.execute(
            "INSERT INTO teachers (username, password_hash, full_name, phone, email, subject, status) "
            "VALUES (?, ?, ?, ?, ?, ?, 'Active')",
            ("tch_ga", hash_password("TeachTest@123"), "GA Ma'am", "9876511112", "ga@dbopt.local", "General Awareness, Polity"),
        )
        # Inactive teacher whose subject should NOT appear
        conn.execute(
            "INSERT INTO teachers (username, password_hash, full_name, phone, email, subject, status) "
            "VALUES (?, ?, ?, ?, ?, ?, 'Left')",
            ("tch_old", hash_password("TeachTest@123"), "Old Teacher", "9876511113", "old@dbopt.local", "Astrology"),
        )
        # Class teacher assignment with 0 students yet should appear in classes
        t_id = int(conn.execute("SELECT id FROM teachers WHERE username='tch_m'").fetchone()["id"])
        conn.execute(
            "INSERT INTO class_teacher_assignments (teacher_id, school_class, batch, assigned_by, assigned_at) "
            "VALUES (?, 'BPSC Prelims', 'Morning', 'Admin', '2026-12-01 10:00:00')",
            (t_id,),
        )
        # Ensure untouched 'System' pre-seed rows exist for negative assertions
        for nm, ck in (("Sanskrit", "sanskrit"), ("Biology", "biology")):
            conn.execute(
                "INSERT OR IGNORE INTO subjects_catalog (name, canonical_key, created_by, created_at) "
                "VALUES (?, ?, 'System', '2026-12-01 10:00:00')",
                (nm, ck),
            )
        conn.commit()
    finally:
        conn.close()

    app = create_app()
    app.config["TESTING"] = True
    app.config["WTF_CSRF_ENABLED"] = False
    return app, str(main_db)


def _login_admin(client, db_path: str) -> str:
    conn = get_db_connection(db_path)
    try:
        aid = int(conn.execute("SELECT id FROM admins WHERE username='adm_dbopt'").fetchone()["id"])
        conn.execute(
            "UPDATE admins SET active_session_token='tok_adm_dbopt', active_session_last_seen=strftime('%s','now') WHERE id=?",
            (aid,),
        )
        conn.commit()
    finally:
        conn.close()
    client.get("/login")
    with client.session_transaction() as sess:
        sess["admin_logged_in"] = True
        sess["admin_id"] = aid
        sess["admin_username"] = "adm_dbopt"
        sess["admin_name"] = "DB Opt Admin"
        sess["admin_session_token"] = "tok_adm_dbopt"
        sess["admin_last_activity"] = time.time()
        sess["_csrf_token"] = "testcsrf"
    return "testcsrf"


def test_offline_exam_create_shows_only_db_classes_and_subjects(isolated_exam_opts_env):
    app, db_path = isolated_exam_opts_env
    client = app.test_client()
    csrf = _login_admin(client, db_path)

    resp = client.get("/admin/exams?view=create")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)

    # DB classes MUST be rendered with active student counts
    assert 'name="target_classes[]" value="BSSC CGL"' in html
    assert 'name="target_classes[]" value="Class 10"' in html
    assert 'name="target_classes[]" value="BPSC Prelims"' in html
    assert "(2)" in html  # BSSC CGL has 2 active students

    # Hardcoded unused defaults and inactive classes MUST NOT appear
    for forbidden_cls in ("Nursery", "LKG", "UKG", "Undergraduate", "Postgraduate", "Old Class"):
        assert f'value="{forbidden_cls}"' not in html

    # DB subjects from active teachers MUST appear
    assert 'name="initial_subjects[]" value="Mathematics"' in html
    assert 'name="initial_subjects[]" value="General Awareness"' in html
    assert 'name="initial_subjects[]" value="Polity"' in html

    # Untouched 'System' pre-seeds and inactive teacher subjects MUST NOT appear
    for forbidden_sub in ("Sanskrit", "Biology", "Astrology"):
        assert f'name="initial_subjects[]" value="{forbidden_sub}"' not in html

    # Promote 'System'-seeded Sanskrit via scope=db API
    api_get = client.get("/admin/api/subjects?scope=db")
    assert api_get.status_code == 200
    assert "Sanskrit" not in api_get.get_json()["subjects"]
    assert "Mathematics" in api_get.get_json()["subjects"]

    api_post = client.post(
        "/admin/api/subjects?scope=db",
        json={"name": "Sanskrit"},
        headers={"X-CSRFToken": csrf},
    )
    assert api_post.status_code == 200
    data = api_post.get_json()
    assert data["ok"] is True
    assert "Sanskrit" in data["subjects"]
    assert "Biology" not in data["subjects"]

    # Confirm DB owner was promoted from 'System'
    conn = get_db_connection(db_path)
    try:
        owner = conn.execute("SELECT created_by FROM subjects_catalog WHERE canonical_key='sanskrit'").fetchone()["created_by"]
        assert str(owner).lower() != "system"
    finally:
        conn.close()

    # Now Sanskrit MUST show on create form, while Biology STILL does not
    html_after = client.get("/admin/exams?view=create").get_data(as_text=True)
    assert 'name="initial_subjects[]" value="Sanskrit"' in html_after
    assert 'name="initial_subjects[]" value="Biology"' not in html_after

    # Create exam with DB class, DB subject, and a brand-new subject
    create_resp = client.post(
        "/admin/exams",
        data={
            "csrf_token": csrf,
            "action": "create_exam",
            "name": "BSSC Test Term Exam",
            "exam_type": "Term",
            "academic_session": "2026-27",
            "exam_date": "2026-12-28",
            "exam_end_date": "2026-12-30",
            "target_classes[]": ["BSSC CGL"],
            "initial_subjects[]": ["General Awareness"],
            "initial_subject_new": "Bihar GK",
        },
        follow_redirects=True,
    )
    assert create_resp.status_code == 200
    tab_html = create_resp.get_data(as_text=True)
    assert "BSSC Test Term Exam" in tab_html
    assert "Bihar GK" in tab_html
    assert "General Awareness" in tab_html

    # Tab 1 Add Subject picker must be scoped to DB subjects only (no Biology)
    assert 'scope=db' in tab_html
    picker_start = tab_html.find('id="asExamAddSubWrap"')
    assert picker_start != -1
    picker_chunk = tab_html[picker_start : picker_start + 1500]
    assert 'value="Bihar GK"' in picker_chunk
    assert 'value="General Awareness"' in picker_chunk
    assert 'value="Mathematics"' in picker_chunk
    assert 'value="Sanskrit"' in picker_chunk
    assert 'value="Biology"' not in picker_chunk


def test_offline_exam_create_empty_db_shows_clean_empty_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    main_db = tmp_path / "empty_main.sqlite3"
    exam_db = tmp_path / "empty_exams.sqlite3"
    monkeypatch.setenv("AS_DB_PATH", str(main_db))
    monkeypatch.setenv("EXAM_DB_PATH", str(exam_db))
    monkeypatch.setenv("AS_ENV", "testing")
    monkeypatch.setenv("FLASK_SECRET_KEY", "test-secret-key-empty-exam-opts-123456")
    init_db()
    conn = get_db_connection(str(main_db))
    try:
        conn.execute(
            "INSERT INTO admins (username, password_hash, full_name, email) VALUES (?, ?, ?, ?)",
            ("adm_dbopt", hash_password("AdminTest@123"), "Empty Admin", "empty@dbopt.local"),
        )
        conn.commit()
    finally:
        conn.close()

    app = create_app()
    app.config["TESTING"] = True
    app.config["WTF_CSRF_ENABLED"] = False
    client = app.test_client()
    _login_admin(client, str(main_db))

    html = client.get("/admin/exams?view=create").get_data(as_text=True)
    assert "No active classes found in the database yet." in html
    assert "No subjects saved in the database yet" in html
    assert 'name="target_classes[]"' not in html
    assert 'name="initial_subjects[]"' not in html
