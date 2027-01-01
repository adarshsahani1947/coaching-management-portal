"""Regression tests verifying all Phase 1 P0 security, crash, CBT, PDF, and infra fixes."""

from __future__ import annotations

import io
import sqlite3
import zipfile
from pathlib import Path
from typing import Any, Callable, Dict

import pytest


def test_analyze_test_items_uses_real_tables(isolated_env: Dict[str, Path], app: Any) -> None:
    """Regression: exams_service.analyze_test_items previously queried non-existent mock_attempt_answers."""
    from app.services.domains.exams_service import analyze_test_items

    items = analyze_test_items(1)
    assert isinstance(items, list)


def test_mask_aadhaar_decrypts_before_masking(isolated_env: Dict[str, Path], app: Any) -> None:
    """Regression: mask_aadhaar_value must decrypt enc:v1:... before taking the last 4 digits."""
    from app.core.encryption_service import encrypt_sensitive
    from app.services.portal_helpers import mask_aadhaar_value

    enc = encrypt_sensitive("234567890123", purpose="pii")
    assert enc.startswith("enc:v1:")
    assert mask_aadhaar_value(enc, "Female") == "**** **** 0123"


def test_sw_does_not_cache_authenticated_student_pages(client: Any) -> None:
    """Regression: Service worker must not cache /student/* authenticated pages."""
    resp = client.get("/sw.js")
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert "/student/" not in body


def test_disabled_admin_and_developer_cannot_login(app: Any, client: Any) -> None:
    """Regression: Disabled/Suspended admins & developers must be blocked at login."""
    from app.database.schema import get_db_connection

    conn = get_db_connection()
    try:
        conn.execute("UPDATE admins SET status = 'Disabled' WHERE username = 'testadmin'")
        conn.execute("UPDATE developers SET status = 'Disabled' WHERE username = 'testdev'")
        conn.commit()
    finally:
        conn.close()

    resp_adm = client.post(
        "/login",
        data={"role": "admin", "username": "testadmin", "password": "AdminPass!2026", "csrf_token": _get_csrf(client, "/login")},
        follow_redirects=True,
    )
    assert b"disabled" in resp_adm.data.lower()

    resp_dev = client.post(
        "/developer/login",
        data={"username": "testdev", "password": "DevPass!2026", "csrf_token": _get_csrf(client, "/developer/login")},
        follow_redirects=False,
    )
    assert resp_dev.status_code == 403


def _get_csrf(client: Any, url: str) -> str:
    import re
    html = client.get(url).get_data(as_text=True)
    m = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
    return m.group(1) if m else ""


def test_developer_mfa_enrollment_and_sql_allowlist(client: Any, login_as: Callable[..., Any]) -> None:
    """Regression: Developers can enroll/confirm/disable MFA and SQL Explorer blocks institute_settings."""
    from app.core.authentication.mfa import begin_mfa_enrollment, is_mfa_enabled
    from app.core.encryption_service import generate_totp_code
    from app.database.schema import get_db_connection
    from app.modules.developer.developer_routes import _run_safe_readonly_sql

    dev_cli = login_as("developer", "testdev", "DevPass!2026")
    resp = dev_cli.get("/developer/console")
    assert resp.status_code == 200
    assert b"Developer Authenticator MFA" in resp.data

    conn = get_db_connection()
    try:
        res_blocked = _run_safe_readonly_sql(conn, "SELECT * FROM institute_settings LIMIT 5")
        assert res_blocked["ok"] is False
        res_ok = _run_safe_readonly_sql(conn, "SELECT key, enabled FROM feature_flags LIMIT 5")
        assert res_ok["ok"] is True

        dev_id = int(conn.execute("SELECT id FROM developers WHERE username = 'testdev'").fetchone()[0])
    finally:
        conn.close()

    # Enroll via console endpoint
    csrf = _get_csrf(dev_cli, "/developer/console")
    r_start = dev_cli.post("/developer/console", data={"csrf_token": csrf, "action": "dev_mfa_start"})
    assert r_start.status_code == 200
    # Confirm using real TOTP code and capture one-time recovery codes
    data = begin_mfa_enrollment("developer", dev_id, account_name="testdev")
    code = generate_totp_code(data["secret"])
    r_conf = dev_cli.post("/developer/console", data={"csrf_token": csrf, "action": "dev_mfa_confirm", "totp_code": code})
    assert r_conf.status_code == 200
    assert is_mfa_enabled("developer", dev_id) is True

    import re
    rec_codes = re.findall(r"<code>([A-F0-9]{4}-[A-F0-9]{4}-[A-F0-9]{4})</code>", r_conf.get_data(as_text=True))
    assert len(rec_codes) >= 1

    # Disable requires BOTH password AND TOTP/recovery code (password alone must fail)
    dev_cli.post("/developer/console", data={"csrf_token": csrf, "action": "dev_mfa_disable", "current_password": "DevPass!2026"})
    assert is_mfa_enabled("developer", dev_id) is True

    # Replaying the exact same TOTP code within the same 30s window must also fail
    dev_cli.post(
        "/developer/console",
        data={"csrf_token": csrf, "action": "dev_mfa_disable", "current_password": "DevPass!2026", "totp_code": code},
    )
    assert is_mfa_enabled("developer", dev_id) is True

    # Password + valid one-time recovery code succeeds
    dev_cli.post(
        "/developer/console",
        data={"csrf_token": csrf, "action": "dev_mfa_disable", "current_password": "DevPass!2026", "totp_code": rec_codes[0]},
    )
    assert is_mfa_enabled("developer", dev_id) is False


def test_developer_blocked_from_api_v1_teachers(login_as: Callable[..., Any]) -> None:
    """Regression: /api/v1/teachers must reject developer role."""
    dev_cli = login_as("developer", "testdev", "DevPass!2026")
    resp = dev_cli.get("/api/v1/teachers")
    assert resp.status_code in (302, 403)


def test_online_backup_includes_both_dbs(isolated_env: Dict[str, Path], app: Any) -> None:
    """Regression: create_online_backup_zip must include BOTH as_institute.sqlite3 and as_exams.sqlite3."""
    from app.database.schema import create_online_backup_zip

    zbytes, _ = create_online_backup_zip()
    with zipfile.ZipFile(io.BytesIO(zbytes)) as zf:
        names = zf.namelist()
    assert any("as_institute_" in n and n.endswith(".sqlite3") for n in names)
    assert any("as_exams_" in n and n.endswith(".sqlite3") for n in names)


def test_restore_encrypted_backup_and_key_rotation(tmp_path: Path) -> None:
    """Regression: restore_database decrypts .sqlite3.enc & rotate_encryption_key rotates ai_api_key_enc."""
    import base64
    import hashlib
    from cryptography.fernet import Fernet
    from scripts.backup_database import backup_database
    from scripts.restore_database import restore_database
    from scripts.rotate_encryption_key import rotate_database_keys
    from app.core.encryption_service import decrypt_sensitive, encrypt_sensitive

    src_db = tmp_path / "src.sqlite3"
    conn = sqlite3.connect(src_db)
    conn.execute("CREATE TABLE institute_settings (setting_key TEXT PRIMARY KEY, setting_value TEXT)")
    old_key = "old-test-encryption-key-0123456789abcdef01234567"
    new_key = "new-test-encryption-key-fedcba9876543210fedcba98"
    import os
    os.environ["AS_DATA_ENCRYPTION_KEY"] = old_key
    enc_ai = encrypt_sensitive("sk-test-ai-key-12345", purpose="ai_key")
    conn.execute("INSERT INTO institute_settings VALUES ('ai_api_key_enc', ?)", (enc_ai,))
    conn.commit()
    conn.close()

    # Rotate key and confirm ai_api_key_enc was re-encrypted
    rotated = rotate_database_keys(old_key, new_key, db_path=str(src_db))
    assert rotated == 1
    os.environ["AS_DATA_ENCRYPTION_KEY"] = new_key
    conn = sqlite3.connect(src_db)
    new_enc = conn.execute("SELECT setting_value FROM institute_settings WHERE setting_key='ai_api_key_enc'").fetchone()[0]
    conn.close()
    assert decrypt_sensitive(new_enc, purpose="ai_key") == "sk-test-ai-key-12345"

    # Backup encrypted & restore with restore_database
    out_dir = tmp_path / "backups"
    bfile = backup_database(src_db, out_dir, encryption_key="my-strong-passphrase")
    assert bfile.suffix == ".enc"
    restored = tmp_path / "restored.sqlite3"
    restore_database(bfile, restored, encryption_key="my-strong-passphrase")
    assert restored.is_file()
    rconn = sqlite3.connect(restored)
    val = rconn.execute("SELECT setting_value FROM institute_settings WHERE setting_key='ai_api_key_enc'").fetchone()[0]
    rconn.close()
    assert val == new_enc


def test_3up_fee_receipt_pdf_never_drops_24_months() -> None:
    """Regression: 3-up fee receipt PDF must not silently drop 16 of 24 months."""
    from pypdf import PdfReader
    from app.services.pdf.pdf_receipt_and_marksheet_generator import build_candidate_receipts_pdf

    months = [f"Month{i} 2027" for i in range(1, 25)]
    fee_row = {
        "id": 1,
        "receipt_no": "TEST-24M-001",
        "covered_months": ", ".join(months),
        "amount": 12000.0,
        "tuition_fee": 12000.0,
        "is_lumpsum": 1,
        "payment_date": "2027-01-01",
        "payment_mode": "UPI",
        "name": "TEST STUDENT",
        "father_name": "TEST FATHER",
        "school_class": "Class 10",
        "batch": "Morning",
        "admission_number": "27001",
        "roll_number": "1",
        "updated_by": "Admin",
    }
    pdf = build_candidate_receipts_pdf([fee_row], ["https://example.edu/verify/1"], layout="3up")
    txt = PdfReader(io.BytesIO(pdf)).pages[0].extract_text() or ""
    assert "24 Months" in txt
    assert "Month24" in txt or "First:" in txt
    assert "all 24" in txt.lower()


def test_save_exam_media_rejects_javascript_scheme() -> None:
    """Regression: save_exam_media_if_inline must reject javascript: and data:text/html URIs."""
    from exam_system.services.media_storage import save_exam_media_if_inline

    assert save_exam_media_if_inline("javascript:alert(1)") == ""
    assert save_exam_media_if_inline("data:text/html;base64,PHNjcmlwdD4=") == ""
    assert save_exam_media_if_inline("/exam-media/abc123.png") == "/exam-media/abc123.png"


def test_exam_scan_offline_pack_no_500_crash(login_as: Callable[..., Any]) -> None:
    """Regression: /exam/scan/offline-pack previously passed a str to dict() and crashed with HTTP 500."""
    from app.database.schema import get_db_connection, set_setting

    conn = get_db_connection()
    try:
        set_setting("module_exams", "1", conn=conn)
        set_setting("module_qr_scan", "1", conn=conn)
        stu_id = int(conn.execute("SELECT id FROM students WHERE username='stu1'").fetchone()[0])
        cur = conn.execute(
            """
            INSERT INTO exams (name, academic_session, exam_date, status, target_class, created_at)
            VALUES ('Unit Test QA', '2026-27', '2027-01-10', 'Active', 'Class 10', '2027-01-01 00:00:00')
            """
        )
        eid = int(cur.lastrowid)
        conn.execute(
            """
            INSERT INTO exam_admit_cards (exam_id, student_id, exam_roll_number, verify_token, room_no, seat_no, issued_at)
            VALUES (?, ?, '270101001', 'VER-OFFLINE-QA', 'Room 101', 'R1C1-S1', '2027-01-01 00:00:00')
            """,
            (eid, stu_id),
        )
        conn.commit()
    finally:
        conn.close()

    adm_cli = login_as("admin", "testadmin", "AdminPass!2026")
    resp = adm_cli.get(f"/exam/scan/offline-pack?exam_id={eid}")
    assert resp.status_code == 200
    payload = resp.get_json()
    assert payload and payload["ok"] is True
    assert len(payload["candidates"]) == 1
    assert "subject" in payload["candidates"][0]


def test_api_search_students_scoped_for_teacher(login_as: Callable[..., Any]) -> None:
    """Regression: Teachers must only see students in their assigned classes/batches (stu2 is Class 9 / Evening)."""
    tch_cli = login_as("teacher", "tch1", "UserPass!2026")
    resp = tch_cli.get("/api/search/students?allow_all=1")
    assert resp.status_code == 200
    payload = resp.get_json()
    assert payload and payload["ok"] is True
    usernames = [r["username"] for r in payload["items"]]
    assert "stu1" in usernames
    assert "stu2" not in usernames


def test_cbt_print_attempt_blocks_hidden_results(login_as: Callable[..., Any]) -> None:
    """Regression: /mocktest/result/<uid>/print must NOT leak answer key when result_visibility='hidden'."""
    from app.modules.examinations.engine.exam_engine import save_answer, start_attempt, submit_attempt
    from app.modules.examinations.engine.question_bank import create_question
    from app.modules.examinations.engine.test_manager import attach_questions_to_test, create_test
    from app.database.schema import get_db_connection

    conn = get_db_connection()
    stu_id = int(conn.execute("SELECT id FROM students WHERE username='stu1'").fetchone()[0])
    conn.close()

    q, q_err = create_question(
        {
            "question_type": "single_mcq",
            "subject": "Math",
            "question_text_en": "What is 3 + 3?",
            "options": [
                {"option_key": "A", "option_text_en": "6", "is_correct": True},
                {"option_key": "B", "option_text_en": "7", "is_correct": False},
                {"option_key": "C", "option_text_en": "8", "is_correct": False},
                {"option_key": "D", "option_text_en": "9", "is_correct": False},
            ],
            "status": "published",
        },
        actor_role="admin",
        actor_id=1,
    )
    assert not q_err and q
    t, t_err = create_test(
        {
            "title": "Hidden Result Exam",
            "subject": "Math",
            "duration_sec": 600,
            "result_visibility": "hidden",
            "status": "published",
        },
        actor_role="admin",
        actor_id=1,
    )
    assert not t_err and t
    attach_questions_to_test(int(t["id"]), [int(q["id"])], "admin", 1)

    att, err, code = start_attempt(int(t["id"]), "student", stu_id, "STUDENT ONE")
    assert code in (200, 201) and att and not err
    tab_tok = att.get("tab_token") or ""
    save_answer(att["attempt_uid"], "student", stu_id, int(q["id"]), selected_options=["A"], tab_token=tab_tok)
    submit_attempt(att["attempt_uid"], "student", stu_id, tab_token=tab_tok)

    stu_cli = login_as("student", "stu1", "UserPass!2026")
    resp = stu_cli.get(f"/mocktest/result/{att['attempt_uid']}/print", follow_redirects=False)
    assert resp.status_code == 302
    assert "/mocktest/student" in (resp.headers.get("Location") or "")
