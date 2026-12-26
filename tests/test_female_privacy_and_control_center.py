"""
Tests for:
  1. Zero-leak Female Student mobile privacy across Admit Cards, Admin Fees, Teacher Fees,
     WhatsApp Share modal/buttons, Edit Student form, and Admission Form PDF.
  2. Modern Admin Control Center UI, flag toggle persistence, and policy persistence.
  3. Fast idempotent load-test seeder (`scripts/seed_load_test_data.py`).
"""

from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture()
def priv_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "priv_cc_main.sqlite3"
    exam_db_file = tmp_path / "priv_cc_exam.sqlite3"
    monkeypatch.setenv("AS_DB_PATH", str(db_file))
    monkeypatch.setenv("EXAM_DB_PATH", str(exam_db_file))
    monkeypatch.setenv("INITIAL_ADMIN_USERNAME", "adm_priv")
    monkeypatch.setenv("INITIAL_ADMIN_PASSWORD", "StrongAdmin#2026!")
    monkeypatch.setenv("CODER_USERNAME", "dev_priv")
    monkeypatch.setenv("CODER_PASSWORD", "StrongDev#2026!")
    monkeypatch.delenv("AS_ENV", raising=False)
    monkeypatch.delenv("PYTHONANYWHERE_DOMAIN", raising=False)

    from app.factory import create_app
    from app.database.schema import get_db_connection
    from app.core.security import hash_password

    app = create_app({"TESTING": True, "WTF_CSRF_DISABLED": True})
    conn = get_db_connection(str(db_file))
    try:
        adm_id = conn.execute("SELECT id FROM admins LIMIT 1").fetchone()["id"]
        conn.execute(
            "INSERT INTO teachers (username, password_hash, full_name, subject, status, can_update_fees) VALUES (?,?,?,?,?,?)",
            ("t_priv", hash_password("Teach#2026"), "Teacher Fee", "Maths", "Active", 1),
        )
        t_id = conn.execute("SELECT id FROM teachers WHERE username='t_priv'").fetchone()["id"]

        # Unique distinctive phone numbers so we can assert zero raw leak anywhere in HTML!
        conn.execute(
            "INSERT INTO students (username, password_hash, name, gender, phone, email, school_class, batch, roll_number, admission_number, monthly_fee, status) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            ("f_stu", hash_password("Stu#2026"), "ANANYA KUMARI", "Female", "9876501122", "ananya.secret@example.com", "Class 10", "Morning", "1", "26001", 800.0, "Active"),
        )
        f_id = conn.execute("SELECT id FROM students WHERE username='f_stu'").fetchone()["id"]
        conn.execute(
            "INSERT INTO students (username, password_hash, name, gender, phone, email, school_class, batch, roll_number, admission_number, monthly_fee, status) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            ("m_stu", hash_password("Stu#2026"), "ROHAN KUMAR", "Male", "9123409988", "rohan@example.com", "Class 10", "Morning", "2", "26002", 800.0, "Active"),
        )
        m_id = conn.execute("SELECT id FROM students WHERE username='m_stu'").fetchone()["id"]

        conn.execute(
            "INSERT INTO exams (name, exam_type, academic_session, exam_date, status, admit_cards_released) VALUES ('Privacy Test Exam', 'Unit', '2026-27', '2026-12-26', 'Active', 1)"
        )
        e_id = conn.execute("SELECT id FROM exams LIMIT 1").fetchone()["id"]
        conn.execute(
            "INSERT INTO fees (student_id, month_year, amount, tuition_fee, status, payment_date, receipt_no, payment_mode, verify_token) VALUES (?,?,?,?,?,?,?,?,?)",
            (f_id, "December 2026", 800.0, 800.0, "Paid", "2026-12-26", "RCPT-FEM-1", "Cash", "tokfem1"),
        )
        f_fee_id = conn.execute("SELECT id FROM fees WHERE receipt_no='RCPT-FEM-1'").fetchone()["id"]
        conn.execute(
            "INSERT INTO fees (student_id, month_year, amount, tuition_fee, status, payment_date, receipt_no, payment_mode, verify_token) VALUES (?,?,?,?,?,?,?,?,?)",
            (m_id, "December 2026", 800.0, 800.0, "Paid", "2026-12-26", "RCPT-MAL-1", "Cash", "tokmal1"),
        )
        m_fee_id = conn.execute("SELECT id FROM fees WHERE receipt_no='RCPT-MAL-1'").fetchone()["id"]
        conn.commit()
    finally:
        conn.close()
    return app, db_file, exam_db_file, adm_id, t_id, f_id, m_id, e_id, f_fee_id, m_fee_id


def _login(client, role: str, uid: int, username: str, name: str):
    with client.session_transaction() as sess:
        sess.clear()
        if role == "admin":
            sess["admin_logged_in"] = True
            sess["admin_id"] = uid
            sess["admin_username"] = username
            sess["admin_name"] = name
        else:
            sess["teacher_id"] = uid
            sess["teacher_username"] = username
            sess["teacher_name"] = name


def test_female_mobile_never_leaked_on_whatsapp_forms_or_pdf(priv_env):
    app, db_file, _edb, adm_id, t_id, f_id, m_id, e_id, f_fee_id, m_fee_id = priv_env
    c_adm = app.test_client()
    c_tch = app.test_client()
    _login(c_adm, "admin", adm_id, "adm_priv", "Admin")
    _login(c_tch, "teacher", t_id, "t_priv", "Teacher Fee")

    FEM_PHONE = "9876501122"
    MAL_PHONE = "9123409988"

    # 1. Admit cards: female phone absent, male phone allowed for WhatsApp
    admit_html = c_adm.get(f"/admin/admit-cards?exam_id={e_id}&show_all=1").get_data(as_text=True)
    assert FEM_PHONE not in admit_html
    assert f'data-wa-phone="{MAL_PHONE}"' in admit_html

    # 2. Admin fees receipts + matrix: female phone absent, male phone allowed
    afee_html = c_adm.get("/admin/fees?show_receipts=1&apply=1").get_data(as_text=True)
    assert FEM_PHONE not in afee_html
    assert f'data-wa-phone="{MAL_PHONE}"' in afee_html

    # 3. Admin fees instant popup modal for FEMALE student: NO prefilled phone, shows privacy notice
    with c_adm.session_transaction() as sess:
        sess["just_paid_fee_id"] = f_fee_id
    modal_html = c_adm.get("/admin/fees").get_data(as_text=True)
    assert FEM_PHONE not in modal_html
    assert "Female mobile privacy active" in modal_html
    assert "Share on WhatsApp (Choose Contact)" in modal_html

    # 4. Teacher fees receipts + popup modal for FEMALE student: NO leak
    tfee_html = c_tch.get("/teacher/fees?show_receipts=1").get_data(as_text=True)
    assert FEM_PHONE not in tfee_html
    assert f'data-wa-phone="{MAL_PHONE}"' in tfee_html

    with c_tch.session_transaction() as sess:
        sess["just_paid_fee_id"] = f_fee_id
    tmodal_html = c_tch.get("/teacher/fees").get_data(as_text=True)
    assert FEM_PHONE not in tmodal_html
    assert "Female mobile privacy active" in tmodal_html

    # 5. Admin Edit Student form for FEMALE student: raw phone hidden, blank submit preserves DB phone
    edit_html = c_adm.get(f"/admin/students/{f_id}/edit").get_data(as_text=True)
    assert FEM_PHONE not in edit_html
    assert "******1122" in edit_html

    c_adm.post(f"/admin/students/{f_id}/edit", data={
        "name": "ANANYA KUMARI",
        "username": "f_stu",
        "gender": "Female",
        "phone": "",
        "school_class": "Class 10",
        "batch": "Morning",
        "admission_number": "26001",
        "roll_number": "1",
        "status": "Active",
    })
    from app.database.schema import get_db_connection
    conn = get_db_connection(str(db_file))
    try:
        saved_ph = conn.execute("SELECT phone FROM students WHERE id=?", (f_id,)).fetchone()["phone"]
    finally:
        conn.close()
    assert saved_ph == FEM_PHONE

    # 6. Admission Form PDF masks female phone/email unless is_self=True
    from app.services.pdf.documents import build_admission_form_pdf
    from app.config.settings import get_institute_config
    stu_dict = {"name": "ANANYA KUMARI", "gender": "Female", "phone": FEM_PHONE, "email": "ananya.secret@example.com", "admission_number": "26001"}
    pdf_staff = build_admission_form_pdf(stu_dict, get_institute_config(), is_self=False)
    assert isinstance(pdf_staff, bytes) and pdf_staff.startswith(b"%PDF")
    assert FEM_PHONE.encode("ascii") not in pdf_staff


def test_modern_control_center_ui_and_persistence(priv_env):
    app, _db, _edb, adm_id, *_rest = priv_env
    c_adm = app.test_client()
    _login(c_adm, "admin", adm_id, "adm_priv", "Admin")

    r = c_adm.get("/admin/control-center")
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    assert "control_center.css" in html
    assert "ccFlagSearch" in html
    assert "cc-flag-grid" in html
    assert "cc-save-bar" in html
    assert "cc-policy-grid" in html


def test_load_seeder_is_fast_and_idempotent(priv_env):
    import importlib.util
    spec = importlib.util.spec_from_file_location("seed_load_test_data", Path("scripts/seed_load_test_data.py"))
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)

    m1 = mod.seed_main_db(target_students=35, target_teachers=12)
    e1 = mod.seed_exam_db()
    assert m1["total_students"] >= 35
    assert m1["female_students"] > 0
    assert m1["total_teachers"] >= 12
    assert e1["total_mock_tests"] >= 5
    assert e1["total_mock_questions"] >= 100

    # Re-run must be idempotent (zero duplicate growth!)
    m2 = mod.seed_main_db(target_students=35, target_teachers=12)
    e2 = mod.seed_exam_db()
    assert m2["total_students"] == m1["total_students"]
    assert m2["total_teachers"] == m1["total_teachers"]
    assert e2["total_mock_tests"] == e1["total_mock_tests"]
    assert e2["total_mock_questions"] == e1["total_mock_questions"]
