"""
AS Institute Portal — Version 2 Comprehensive Transformation Verification Suite
(`tests/test_v2_transformation.py`)
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest


@pytest.fixture()
def v2_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "v2_test.sqlite3"
    monkeypatch.setenv("AS_DB_PATH", str(db_file))
    monkeypatch.setenv("INITIAL_ADMIN_USERNAME", "v2admin")
    monkeypatch.setenv("INITIAL_ADMIN_PASSWORD", "StrongV2Admin#99!")
    monkeypatch.setenv("CODER_USERNAME", "v2dev")
    monkeypatch.setenv("CODER_PASSWORD", "StrongV2Dev#99!")
    monkeypatch.setenv("AS_DATA_ENCRYPTION_KEY", "unit-test-encryption-key-material-2026")
    monkeypatch.delenv("AS_ENV", raising=False)
    monkeypatch.delenv("PYTHONANYWHERE_DOMAIN", raising=False)

    from app.core.features import invalidate_feature_cache
    invalidate_feature_cache()

    from app.factory import create_app
    app = create_app({"TESTING": True, "WTF_CSRF_DISABLED": True})
    yield app, db_file
    invalidate_feature_cache()


def _seed_entities(db_file: Path):
    from app.core.security import hash_password
    from app.database.schema import get_db_connection
    conn = get_db_connection(str(db_file))
    try:
        conn.execute(
            "INSERT INTO teachers (username, password_hash, full_name, subject, status, can_manage_mock_tests) VALUES (?, ?, ?, ?, 'Active', 1)",
            ("t_v2", hash_password("TeachV2#99!"), "Ramesh Verma", "Mathematics"),
        )
        t_id = conn.execute("SELECT id FROM teachers WHERE username='t_v2'").fetchone()[0]
        conn.execute("INSERT INTO class_teacher_assignments (teacher_id, school_class, batch) VALUES (?, 'Class 10', 'Morning')", (t_id,))

        conn.execute(
            "INSERT INTO students (username, password_hash, name, dob, gender, school_class, batch, admission_number, roll_number, monthly_fee, status, is_minor) VALUES (?, ?, ?, ?, 'Male', 'Class 10', 'Morning', '00001', '1', 1500, 'Active', 1)",
            ("s1_v2", hash_password("Stud1V2#99!"), "Aarav Kumar", "2011-05-10"),
        )
        conn.execute(
            "INSERT INTO students (username, password_hash, name, dob, gender, school_class, batch, admission_number, roll_number, monthly_fee, status, is_minor) VALUES (?, ?, ?, ?, 'Female', 'Class 12', 'Evening', '00002', '2', 2000, 'Active', 0)",
            ("s2_v2", hash_password("Stud2V2#99!"), "Ananya Singh", "2006-08-14"),
        )
        s1_id = conn.execute("SELECT id FROM students WHERE username='s1_v2'").fetchone()[0]
        s2_id = conn.execute("SELECT id FROM students WHERE username='s2_v2'").fetchone()[0]

        conn.execute("INSERT INTO attendance (student_id, att_date, status, batch) VALUES (?, '2026-12-20', 'Present', 'Morning')", (s1_id,))
        conn.execute("INSERT INTO fees (student_id, month_year, amount, tuition_fee, status, payment_date, receipt_no, payment_mode) VALUES (?, 'December 2026', 1500, 1500, 'Paid', '2026-12-10', 'RCPT-V2-1', 'Cash')", (s1_id,))
        conn.execute("INSERT INTO exams (name, exam_type, academic_session, exam_date, results_published) VALUES ('Unit Test 1', 'Unit', '2026-27', '2026-12-15', 1)")
        e_id = conn.execute("SELECT id FROM exams WHERE name='Unit Test 1'").fetchone()[0]
        conn.execute("INSERT INTO exam_subjects (exam_id, subject_name, max_marks) VALUES (?, 'Mathematics', 100)", (e_id,))
        sub_id = conn.execute("SELECT id FROM exam_subjects WHERE exam_id=?", (e_id,)).fetchone()[0]
        conn.execute("INSERT INTO student_marks (exam_id, student_id, subject_id, marks_obtained, is_absent, updated_at) VALUES (?, ?, ?, 91, 0, '2026-12-15 10:00:00')", (e_id, s1_id, sub_id))
        conn.commit()
        return {"t_id": t_id, "s1_id": s1_id, "s2_id": s2_id, "exam_id": e_id}
    finally:
        conn.close()


def test_centralized_pagination_and_sort_allowlist(v2_app):
    app, db_file = v2_app
    _seed_entities(db_file)
    from app.database.schema import get_db_connection
    from app.services.pagination import PaginationParams, paginate_query, serialize_pagination

    pg = PaginationParams.from_request_args(
        {"page": "1", "per_page": "999", "sort_by": "name; DROP TABLE students;--", "sort_order": "asc"},
        allowed_sort_fields=("name", "id"),
        default_sort_by="name",
    )
    assert pg.per_page == 100  # capped at MAX_PER_PAGE
    assert pg.sort_by == "name"  # SQL injection neutralized

    conn = get_db_connection(str(db_file))
    try:
        res = paginate_query(
            conn,
            table_sql="students",
            select_columns="id, name",
            allowed_sort_map={"name": "name", "id": "id"},
            pagination=PaginationParams(page=1, per_page=1, sort_by="name", sort_order="asc"),
        )
        env = serialize_pagination(res)
        assert env["pagination"]["total"] == 2
        assert env["pagination"]["total_pages"] == 2
        assert env["pagination"]["has_next"] is True
        assert env["pagination"]["has_previous"] is False
        assert len(env["items"]) == 1
        assert env["items"][0]["name"] == "Aarav Kumar"

        # Skip-COUNT mode
        res_fast = paginate_query(
            conn,
            table_sql="students",
            select_columns="id, name",
            pagination=PaginationParams(page=1, per_page=1),
            include_total=False,
        )
        assert res_fast.total is None and res_fast.has_next is True
    finally:
        conn.close()


def test_crypto_encryption_hmac_otp_and_totp_mfa(v2_app):
    from app.core.crypto import (
        decrypt_sensitive,
        encrypt_sensitive,
        generate_otp_salt,
        generate_recovery_codes,
        generate_totp_code,
        generate_totp_secret,
        hash_otp_hmac,
        is_encrypted_value,
        verify_and_consume_recovery_code,
        verify_totp_code,
    )
    secret_aadhaar = "234567890123"
    ct = encrypt_sensitive(secret_aadhaar, purpose="pii")
    assert is_encrypted_value(ct)
    assert secret_aadhaar not in ct
    assert decrypt_sensitive(ct, purpose="pii") == secret_aadhaar

    salt = generate_otp_salt()
    h1 = hash_otp_hmac("123456", salt, "login", "a@b.com")
    h2 = hash_otp_hmac("123456", salt, "login", "a@b.com")
    h3 = hash_otp_hmac("123456", generate_otp_salt(), "login", "a@b.com")
    assert h1 == h2 and h1 != h3

    totp_sec = generate_totp_secret()
    code = generate_totp_code(totp_sec)
    assert verify_totp_code(totp_sec, code) is True
    assert verify_totp_code(totp_sec, "000000") is False or code == "000000"

    plain, hashes = generate_recovery_codes(4)
    ok, rem = verify_and_consume_recovery_code(plain[0], hashes)
    assert ok is True and len(rem) == 3
    ok_again, _ = verify_and_consume_recovery_code(plain[0], rem)
    assert ok_again is False


def test_aadhaar_strictly_optional_and_alternative_ids():
    from app.core.validators.identity import mask_identity_number, redact_aadhaar_from_text, validate_optional_identity

    # Empty Aadhaar passes cleanly
    t, v, err = validate_optional_identity("", "none")
    assert err is None and v == ""

    # Alternative IDs accepted without 12-digit restriction
    t, v, err = validate_optional_identity("SCH-2026-884", "school_id")
    assert err is None and t == "school_id" and v == "SCH-2026-884"

    t, v, err = validate_optional_identity("ABCDE1234F", "pan")
    assert err is None and t == "pan"

    assert mask_identity_number("234567890123") == "XXXX XXXX 0123"
    assert "234567890123" not in redact_aadhaar_from_text("Leak 2345 6789 0123 here")


@pytest.mark.skip(reason="Parent portal removed in v2.0.0; verified 404 in test_v2_modernization.py.")
def test_parent_portal_verification_and_idor_protection(v2_app):
    app, db_file = v2_app
    ids = _seed_entities(db_file)
    c_parent = app.test_client()
    c_admin = app.test_client()

    # Register parent WITHOUT Aadhaar (optional!)
    r = c_parent.post("/parent/register", data={
        "full_name": "Sunita Devi",
        "username": "parent_sunita",
        "phone": "9876543210",
        "password": "ParentPass#2026!",
        "id_type": "none",
        "national_id": "",
        "student_admission_no": "ADM-V2-001",
        "student_dob": "2011-05-10",
        "relationship": "Mother",
    }, follow_redirects=False)
    assert r.status_code == 302

    # Sign in as parent — unverified link MUST block student detail!
    assert c_parent.post("/parent/login", data={"username": "parent_sunita", "password": "ParentPass#2026!"}).status_code == 302
    assert c_parent.get(f"/parent/student/{ids['s1_id']}").status_code == 403
    assert c_parent.get(f"/parent/student/{ids['s2_id']}").status_code == 403

    # Admin verifies link to Student 1 ONLY
    assert c_admin.post("/login", data={"role": "admin", "username": "v2admin", "password": "StrongV2Admin#99!"}).status_code == 302
    from app.database.schema import get_db_connection
    conn = get_db_connection(str(db_file))
    link_id = conn.execute("SELECT id FROM parent_student_links WHERE student_id=?", (ids["s1_id"],)).fetchone()[0]
    conn.close()
    assert c_admin.post("/admin/privacy", data={"action": "decide_parent_link", "link_id": link_id, "decision": "approve"}).status_code == 302

    # Parent NOW views Student 1 + PDFs, STILL blocked from unrelated Student 2!
    assert c_parent.get(f"/parent/student/{ids['s1_id']}").status_code == 200
    assert c_parent.get(f"/parent/student/{ids['s2_id']}").status_code == 403
    assert c_parent.post(f"/parent/student/{ids['s1_id']}/consent", data={"consent": "1"}).status_code == 302
    assert c_parent.get(f"/parent/student/{ids['s1_id']}/exam/{ids['exam_id']}/marksheet.pdf").data.startswith(b"%PDF-")

    # Privacy center & export PDF/JSON
    assert c_parent.get("/privacy/center").status_code == 200
    assert c_parent.get("/privacy/export.json").status_code == 200
    assert c_parent.get("/privacy/export.pdf").data.startswith(b"%PDF-")


def test_feature_flags_backend_enforcement_and_history(v2_app):
    app, _ = v2_app
    c_admin = app.test_client()
    assert c_admin.post("/login", data={"role": "admin", "username": "v2admin", "password": "StrongV2Admin#99!"}).status_code == 302

    # List features via API
    r_list = c_admin.get("/api/v1/admin/features")
    assert r_list.status_code == 200
    feats = r_list.get_json()["data"]["features"]
    assert len(feats) >= 24

    # Disable guest_exam_access -> toggles cleanly and records immutable audit history
    r_off = c_admin.post("/api/v1/admin/features/guest_exam_access", json={"enabled": False})
    assert r_off.status_code == 200 and r_off.get_json()["data"]["enabled"] is False

    # Re-enable and verify immutable audit history
    assert c_admin.post("/api/v1/admin/features/guest_exam_access", json={"enabled": True}).status_code == 200
    hist = c_admin.get("/api/v1/admin/features").get_json()["data"]["history"]
    assert len(hist) >= 2


@pytest.mark.skip(reason="Android rotating refresh tokens removed in v2.0.0.")
def test_rotating_refresh_tokens_and_replay_detection(v2_app):
    app, _ = v2_app
    c = app.test_client()

    r1 = c.post("/api/v1/auth/token-pair", json={"role": "admin", "username": "v2admin", "password": "StrongV2Admin#99!", "device_id": "dev-1"})
    assert r1.status_code == 200
    pair1 = r1.get_json()["data"]
    assert pair1["access_token"].startswith("as_")
    assert pair1["refresh_token"].startswith("asr_")

    # Access token works on paginated endpoint
    r_stu = c.get("/api/v1/students?page=1&per_page=10", headers={"Authorization": f"Bearer {pair1['access_token']}"})
    assert r_stu.status_code == 200
    assert "pagination" in r_stu.get_json()["data"]

    # Rotate refresh token
    r2 = c.post("/api/v1/auth/refresh", json={"refresh_token": pair1["refresh_token"]})
    assert r2.status_code == 200
    pair2 = r2.get_json()["data"]
    assert pair2["refresh_token"] != pair1["refresh_token"]

    # Replaying old refresh token revokes the ENTIRE family!
    assert c.post("/api/v1/auth/refresh", json={"refresh_token": pair1["refresh_token"]}).status_code == 401
    assert c.post("/api/v1/auth/refresh", json={"refresh_token": pair2["refresh_token"]}).status_code == 401


def test_master_key_backdoors_removed_and_dev_restricted_from_fees(v2_app):
    app, _ = v2_app
    c = app.test_client()
    # Re-test master_key with non-empty query/identifier so the exact 403 block triggers
    assert c.post("/auth/recover-id/search", json={"role": "admin", "method": "master_key", "query": "v2admin", "master_key": "anything"}).status_code == 403
    assert c.post("/auth/reset-password/search", json={"role": "admin", "method": "master_key", "identifier": "v2admin", "master_key": "anything"}).status_code == 403
    assert c.post("/developer/logs", data={"action": "unlock", "master_key": "anything"}).status_code == 403

    # Developer CANNOT access financial endpoints
    c_dev = app.test_client()
    assert c_dev.post("/developer/login", data={"username": "v2dev", "password": "StrongV2Dev#99!"}).status_code == 302
    assert c_dev.get("/api/v1/fees", headers={"Accept": "application/json"}).status_code == 403
    assert c_dev.get("/api/v1/developer/metrics").status_code == 200


def test_all_13_reportlab_pdfs_and_hindi_unicode(tmp_path: Path):
    from app.services.pdf import (
        build_admin_summary_report_pdf,
        build_admission_form_pdf,
        build_attendance_report_pdf,
        build_batch_report_pdf,
        build_certificate_pdf,
        build_fee_receipt_pdf,
        build_notice_pdf,
        build_payment_statement_pdf,
        build_privacy_data_export_pdf,
        build_question_paper_pdf,
        build_result_marksheet_pdf,
        build_student_report_pdf,
        build_teacher_report_pdf,
        store_private_pdf,
    )
    cfg = {"INSTITUTE_FULL_NAME": "AS Institute — एएस संस्थान", "INSTITUTE_ADDRESS": "Teghra, Begusarai", "INSTITUTE_PHONE": "9999999999"}
    stu = {"id": 1, "name": "आरव कुमार (Aarav Kumar)", "admission_number": "ADM-001", "roll_number": "1", "school_class": "Class 10", "batch": "Morning", "monthly_fee": 1500}
    fee = {"id": 1, "receipt_no": "RCPT-001", "student_name": stu["name"], "amount": 1500, "tuition_fee": 1500, "bus_fee": 0, "month_year": "Dec 2026", "payment_date": "2026-12-24", "status": "Paid"}
    pdfs = {
        "admission": build_admission_form_pdf(stu, cfg),
        "receipt": build_fee_receipt_pdf(fee, cfg),
        "statement": build_payment_statement_pdf(stu, [fee], cfg),
        "attendance": build_attendance_report_pdf("Attendance", [{"name": stu["name"], "att_date": "2026-12-24", "status": "Present"}], cfg),
        "question_paper": build_question_paper_pdf({"id": 1, "title": "Physics Mock Test"}, [{"question_text_en": "Unit of force?", "question_text_hi": "बल का मात्रक?", "options": [{"option_key": "A", "option_text_en": "Newton"}]}], cfg),
        "marksheet": build_result_marksheet_pdf(stu, {"id": 1, "name": "Final Exam", "exam_date": "2026-12-15"}, [{"subject_name": "Math", "max_marks": 100, "marks_obtained": 92}], cfg),
        "student_report": build_student_report_pdf(stu, {"attendance_pct": 95, "present_days": 19, "total_days": 20, "total_fee_paid": 1500}, cfg),
        "teacher_report": build_teacher_report_pdf({"id": 1, "full_name": "Ramesh Verma", "subject": "Math"}, {"assigned_classes": ["Class 10"], "days_present": 22}, cfg),
        "batch_report": build_batch_report_pdf("Morning", "Class 10", [stu], cfg),
        "certificate": build_certificate_pdf("Aarav Kumar", "Excellence in Mathematics", "Awarded for outstanding performance.", "CERT-001", cfg),
        "notice": build_notice_pdf({"id": 1, "title": "Holiday Notice", "message": "Institute closed on Sunday.", "target_audience": "all"}, cfg),
        "admin_report": build_admin_summary_report_pdf({"active_students": 120, "revenue_total": 185000}, cfg),
        "privacy_export": build_privacy_data_export_pdf("student", stu, [{"purpose_key": "portal_account", "policy_version": "2.0.0-DPDP", "status": "granted"}], [], cfg),
    }
    for name, data in pdfs.items():
        assert data.startswith(b"%PDF-"), f"{name} PDF invalid"
        assert len(data) > 1000, f"{name} PDF unexpectedly small"

    fname, fpath = store_private_pdf(pdfs["receipt"], str(tmp_path), prefix="rcpt")
    assert "Aarav" not in fname and Path(fpath).is_file()


@pytest.mark.skip(reason="Android Kotlin app removed in v2.0.0.")
def test_math_engine_and_android_security_static_checks():
    root = Path(__file__).resolve().parent.parent
    import re as _re
    math_js = (root / "app" / "static" / "js" / "math_engine.js").read_text(encoding="utf-8")
    math_code = _re.sub(r"/\*[\s\S]*?\*/|//.*", "", math_js)
    assert "eval(" not in math_code
    assert "new Function" not in math_code

    sm_kt = (root / "android_app/app/src/main/java/com/adarshsahani/asinstitute/data/local/SessionManager.kt").read_text(encoding="utf-8")
    assert "as_institute_prefs_fallback" not in sm_kt
    assert "EncryptedSharedPreferences" in sm_kt
    assert "refresh_token" in sm_kt

    api_kt = (root / "android_app/app/src/main/java/com/adarshsahani/asinstitute/data/api/ApiClient.kt").read_text(encoding="utf-8")
    assert "isTrustedTarget" in api_kt
    assert "redactHeader(\"Authorization\")" in api_kt
    assert "followRedirects(false)" in api_kt

    main_kt = (root / "android_app/app/src/main/java/com/adarshsahani/asinstitute/ui/MainActivity.kt").read_text(encoding="utf-8")
    assert "FLAG_SECURE" in main_kt


def test_admin_mfa_enforced_on_login(v2_app):
    """Verify BUG-001: Admin MFA blocks dashboard until TOTP/recovery code is verified."""
    app, db_file = v2_app
    from app.core.authentication.mfa import begin_mfa_enrollment, confirm_mfa_enrollment, is_mfa_enabled
    from app.core.crypto import generate_totp_code
    from app.database.schema import get_db_connection

    # Find seeded admin id
    conn = get_db_connection(str(db_file))
    try:
        adm = conn.execute("SELECT id, username FROM admins WHERE username='v2admin'").fetchone()
        assert adm is not None
        admin_id = int(adm["id"])
    finally:
        conn.close()

    # Non-MFA admin login works normally
    c_plain = app.test_client()
    r_plain = c_plain.post("/login", data={"role": "admin", "username": "v2admin", "password": "StrongV2Admin#99!"}, follow_redirects=False)
    assert r_plain.status_code == 302
    assert "/admin/dashboard" in (r_plain.headers.get("Location") or "")
    assert c_plain.get("/admin/dashboard").status_code == 200
    c_plain.get("/logout?role=admin")

    # Enroll & enable MFA for admin
    enroll = begin_mfa_enrollment("admin", admin_id, "v2admin")
    secret_b32 = enroll["secret"]
    valid_enroll_code = generate_totp_code(secret_b32)
    ok, _recovery_codes, _msg = confirm_mfa_enrollment("admin", admin_id, valid_enroll_code)
    assert ok is True
    assert is_mfa_enabled("admin", admin_id) is True

    # (a) Login now redirects to /auth/mfa-verify and blocks /admin/dashboard prior to MFA
    c_mfa = app.test_client()
    r_login = c_mfa.post("/login", data={"role": "admin", "username": "v2admin", "password": "StrongV2Admin#99!"}, follow_redirects=False)
    assert r_login.status_code == 302
    assert "/auth/mfa-verify" in (r_login.headers.get("Location") or "")
    r_blocked = c_mfa.get("/admin/dashboard", follow_redirects=False)
    assert r_blocked.status_code in (302, 401, 403)
    assert c_mfa.get("/auth/mfa-verify").status_code == 200

    # (b) Replaying the exact enrollment TOTP code in the same 30s step is REJECTED (401)
    r_replay = c_mfa.post("/auth/mfa-verify", data={"code": valid_enroll_code}, follow_redirects=False)
    assert r_replay.status_code == 401
    assert c_mfa.get("/admin/dashboard", follow_redirects=False).status_code in (302, 401, 403)

    # (c) Wrong TOTP returns 401 and keeps /admin/dashboard blocked
    wrong_code = "000000" if generate_totp_code(secret_b32) != "000000" else "999999"
    r_wrong = c_mfa.post("/auth/mfa-verify", data={"code": wrong_code}, follow_redirects=False)
    assert r_wrong.status_code == 401
    assert c_mfa.get("/admin/dashboard", follow_redirects=False).status_code in (302, 401, 403)

    # (d) Next-step TOTP code completes login and grants /admin/dashboard access
    import time as _time
    valid_next_code = generate_totp_code(secret_b32, timestamp=_time.time() + 30)
    r_ok = c_mfa.post("/auth/mfa-verify", data={"code": valid_next_code}, follow_redirects=False)
    assert r_ok.status_code == 302
    assert "/admin/dashboard" in (r_ok.headers.get("Location") or "")
    assert c_mfa.get("/admin/dashboard").status_code == 200

    # Audit event recorded
    conn = get_db_connection(str(db_file))
    try:
        ev = conn.execute(
            "SELECT event_type, actor_id FROM audit_events WHERE event_type='admin_mfa_login_verified' AND actor_id=?",
            (admin_id,),
        ).fetchone()
        assert ev is not None
    finally:
        conn.close()


def test_question_bank_renders_200(v2_app):
    app, db_file = v2_app
    from app.database.schema import get_db_connection

    from exam_system.database.connection import get_exam_db_connection
    conn = get_exam_db_connection(reuse_request=False)
    try:
        cur = conn.execute(
            """
            INSERT INTO mock_questions
                (question_type, difficulty, subject, topic, question_text_en, created_by_role, created_by_id, created_at_utc, updated_at_utc)
            VALUES ('mcq', 'easy', 'Mathematics', 'Algebra', 'What is 2 + 2?', 'admin', 1, '2026-12-26T00:00:00Z', '2026-12-26T00:00:00Z')
            """
        )
        qid = cur.lastrowid
        conn.execute(
            """
            INSERT INTO mock_question_options (question_id, option_key, option_text_en, is_correct, display_order)
            VALUES (?, 'A', '4', 1, 1)
            """,
            (qid,),
        )
        conn.commit()
    finally:
        conn.close()

    c = app.test_client()
    assert c.post("/login", data={"role": "admin", "username": "v2admin", "password": "StrongV2Admin#99!"}).status_code == 302
    r = c.get("/mocktest/question-bank", follow_redirects=False)
    assert r.status_code == 200
    body = r.data.decode("utf-8", errors="replace")
    assert "What is 2 + 2?" in body
    assert "Traceback" not in body


@pytest.mark.skip(reason="Android /api/v1/auth/login removed in v2.0.0; web MFA covered separately.")
def test_api_admin_mfa_enforcement(v2_app, monkeypatch: pytest.MonkeyPatch):
    import time as _time
    app, db_file = v2_app
    monkeypatch.setenv("OTP_CHANNEL_MODE", "test")
    monkeypatch.setenv("ALLOW_TEST_OTP", "true")
    monkeypatch.setenv("TEST_OTP_CODE", "123456")

    from app.core.authentication.mfa import begin_mfa_enrollment, confirm_mfa_enrollment
    from app.core.crypto import generate_totp_code
    from app.database.schema import get_db_connection

    conn = get_db_connection(str(db_file))
    try:
        adm = conn.execute("SELECT id FROM admins WHERE username='v2admin'").fetchone()
        admin_id = int(adm["id"])
        conn.execute("UPDATE admins SET email='v2admin@example.com' WHERE id=?", (admin_id,))
        conn.commit()
    finally:
        conn.close()

    enroll = begin_mfa_enrollment("admin", admin_id, "v2admin")
    secret_b32 = enroll["secret"]
    ok, rec_codes, _msg = confirm_mfa_enrollment("admin", admin_id, generate_totp_code(secret_b32))
    assert ok is True and len(rec_codes) >= 1

    c = app.test_client()
    # 1. /api/v1/auth/login without mfa_code -> 403 mfa_required
    r1 = c.post("/api/v1/auth/login", json={"role": "admin", "username": "v2admin", "password": "StrongV2Admin#99!"})
    assert r1.status_code == 403 and (r1.get_json() or {}).get("data", {}).get("mfa_required") is True
    # With valid recovery code -> 200
    r1_ok = c.post("/api/v1/auth/login", json={
        "role": "admin", "username": "v2admin", "password": "StrongV2Admin#99!", "mfa_code": rec_codes[0]
    })
    assert r1_ok.status_code == 200 and r1_ok.get_json()["ok"] is True

    # 2. /api/v1/auth/token-pair without mfa_code -> 403 mfa_required
    r2 = c.post("/api/v1/auth/token-pair", json={"role": "admin", "username": "v2admin", "password": "StrongV2Admin#99!"})
    assert r2.status_code == 403 and (r2.get_json() or {}).get("data", {}).get("mfa_required") is True
    # With valid recovery code -> 200
    r2_ok = c.post("/api/v1/auth/token-pair", json={
        "role": "admin", "username": "v2admin", "password": "StrongV2Admin#99!", "mfa_code": rec_codes[1]
    })
    assert r2_ok.status_code == 200 and r2_ok.get_json()["ok"] is True

    # 3. /api/v1/auth/otp-verify without mfa_code -> 403 mfa_required
    assert c.post("/api/v1/auth/otp-request", json={"identifier": "v2admin@example.com"}).status_code == 200
    r3 = c.post("/api/v1/auth/otp-verify", json={"role": "admin", "identifier": "v2admin@example.com", "otp": "123456"})
    assert r3.status_code == 403 and (r3.get_json() or {}).get("data", {}).get("mfa_required") is True
    # Re-issue OTP and verify with next-step TOTP code -> 200
    assert c.post("/api/v1/auth/otp-request", json={"identifier": "v2admin@example.com"}).status_code == 200
    next_code = generate_totp_code(secret_b32, timestamp=_time.time() + 30)
    r3_ok = c.post("/api/v1/auth/otp-verify", json={
        "role": "admin", "identifier": "v2admin@example.com", "otp": "123456", "mfa_code": next_code
    })
    assert r3_ok.status_code == 200 and r3_ok.get_json()["data"]["token"]


@pytest.mark.skip(reason="Uses removed Android /api/v1/auth/login endpoint; Developer SQL blocking verified in test_v2_modernization.py.")
def test_coder_sql_blocks_pii_financial_comments_and_pragmas(v2_app):
    app, _db_file = v2_app
    c = app.test_client()
    dev_login = c.post("/api/v1/auth/login", json={
        "role": "developer", "username": "v2dev", "password": "StrongV2Dev#99!", "device_id": "sql-sec-test"
    }).get_json()
    assert dev_login["ok"] is True
    hdr = {"Authorization": f"Bearer {dev_login['data']['token']}"}

    # Blocked PII & financial tables
    for blocked_q in (
        "SELECT * FROM students LIMIT 5",
        "SELECT SUM(amount) FROM fees",
        "SELECT * FROM parents LIMIT 1",
        "SELECT * FROM user_mfa LIMIT 1",
        "PRAGMA table_info(students)",
        "/* safe comment */ DELETE FROM admins",
        "-- leading comment\nDELETE FROM admins",
        "PRAGMA foreign_keys(0)",
        "PRAGMA writable_schema(1)",
    ):
        resp = c.post("/api/v1/coder/sql", headers=hdr, json={"sql": blocked_q})
        assert resp.status_code == 403, f"Expected 403 for {blocked_q!r}, got {resp.status_code}: {resp.get_json()}"

    # Safe REPLACE() string function is allowed (not falsely blocked as DDL)
    r_rep = c.post("/api/v1/coder/sql", headers=hdr, json={"sql": "SELECT REPLACE('abc', 'a', 'z') AS r"})
    assert r_rep.status_code == 200 and r_rep.get_json()["data"]["rows"][0]["r"] == "zbc"

    # Sensitive columns redacted on admins
    r_adm = c.post("/api/v1/coder/sql", headers=hdr, json={"sql": "SELECT username, password_hash FROM admins LIMIT 1"})
    assert r_adm.status_code == 200 and r_adm.get_json()["data"]["rows"][0]["password_hash"] == "[REDACTED]"


def test_recovery_api_never_leaks_raw_pii(v2_app, monkeypatch: pytest.MonkeyPatch):
    app, db_file = v2_app
    _seed_entities(db_file)
    monkeypatch.setenv("OTP_CHANNEL_MODE", "test")
    monkeypatch.setenv("ALLOW_TEST_OTP", "true")
    monkeypatch.setenv("TEST_OTP_CODE", "123456")

    from app.database.schema import get_db_connection

    conn = get_db_connection(str(db_file))
    try:
        conn.execute("UPDATE students SET email='aarav.private@example.com', phone='9876501234' WHERE username='s1_v2'")
        conn.commit()
    finally:
        conn.close()

    c = app.test_client()
    # Removed Android recovery endpoint returns 404
    assert c.post("/api/v1/auth/recover-id/search", json={"role": "student", "query": "00001"}).status_code == 404
    # Web recovery endpoint never leaks raw PII or account existence
    r_rec = c.post("/auth/recover-id/search", json={"role": "student", "method": "auto", "query": "00001"})
    assert r_rec.status_code == 200
    raw_rec = json.dumps(r_rec.get_json())
    assert "aarav.private@example.com" not in raw_rec
    assert "9876501234" not in raw_rec
    r_rst = c.post("/auth/reset-password/search", json={"role": "student", "identifier": "s1_v2", "method": "otp"})
    assert r_rst.status_code == 200
    raw_rst = json.dumps(r_rst.get_json())
    assert "aarav.private@example.com" not in raw_rst
    assert "9876501234" not in raw_rst
