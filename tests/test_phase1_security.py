"""Phase 1 comprehensive security regression tests covering every critical & high remediation."""

from __future__ import annotations

import io
import os
import re
import time
from pathlib import Path
from typing import Any, Callable

import pytest

from tests.conftest import PDF_BYTES, PNG_BYTES


def test_pending_student_role_isolated_and_blocked_from_approved_routes(
    app: Any,
    isolated_env: Dict[str, Path],
    login_as: Callable[..., Any],
) -> None:
    from app.database.schema import get_db_connection

    # Seed a study material matching pend1's Class 10 / Morning
    (isolated_env["docs_dir"] / "notes_c10.pdf").write_bytes(PDF_BYTES)
    conn = get_db_connection()
    try:
        cur = conn.execute(
            """
            INSERT INTO study_materials (title, school_class, batch, subject, material_type, file_name, uploaded_by_name, uploaded_by_role, created_at)
            VALUES ('Algebra Sheet', 'Class 10', 'Morning', 'Math', 'Notes', 'notes_c10.pdf', 'Admin', 'Admin', '2026-01-01 00:00:00')
            """
        )
        mat_id = int(cur.lastrowid)
        conn.commit()
    finally:
        conn.close()

    pend = login_as("student", "pend1", "UserPass!2026")
    # Pending student can access dedicated Application Under Review page
    r_status = pend.get("/student/application-status")
    assert r_status.status_code == 200
    assert "Under Review" in r_status.get_data(as_text=True)

    # Blocked from approved student routes (redirected to application-status)
    for blocked in ("/student/dashboard", "/student/fees", "/student/profile"):
        r = pend.get(blocked, follow_redirects=False)
        assert r.status_code == 302
        assert "/student/application-status" in r.headers.get("Location", "")

    # Blocked from study material download (horizontal IDOR closed)
    assert pend.get(f"/productivity/material/{mat_id}/file").status_code == 403

    # Blocked from platform settings / appearance preference API
    r_api = pend.get("/api/session-status")
    assert r_api.status_code in (401, 403) or (r_api.is_json and not r_api.get_json().get("authenticated"))

    # Pending applicant CAN view own uploaded doc (sandboxed attachment), CANNOT view approved stu1 doc
    r_own = pend.get("/media/pend1_doc.pdf")
    assert r_own.status_code == 200
    assert r_own.headers.get("Content-Security-Policy") == "sandbox"
    assert "attachment" in (r_own.headers.get("Content-Disposition") or "").lower()
    assert pend.get("/media/stu1_doc.pdf").status_code == 403


def test_media_object_level_authorization_all_roles(
    app: Any,
    login_as: Callable[..., Any],
) -> None:
    from app.database.schema import get_db_connection

    # 1. Developer is strictly DENIED student/teacher photos & private docs
    dev = login_as("developer", "testdev", "DevPass!2026")
    assert dev.get("/media/stu1_photo.png").status_code == 403
    assert dev.get("/media/stu1_doc.pdf").status_code == 403
    assert dev.get("/media/tch1_photo.png").status_code == 403

    # 2. Teacher tch1 (assigned ONLY to Class 10 / Morning, set can_approve_admissions=0)
    conn = get_db_connection()
    try:
        conn.execute("UPDATE teachers SET can_approve_admissions=0 WHERE username='tch1'")
        stu1_id = int(conn.execute("SELECT id FROM students WHERE username='stu1'").fetchone()["id"])
        conn.commit()
    finally:
        conn.close()

    tch = login_as("teacher", "tch1", "UserPass!2026")
    assert tch.get("/media/tch1_photo.png").status_code == 200
    assert tch.get("/media/tch1_doc.pdf").status_code == 200
    assert tch.get("/media/stu1_photo.png").status_code == 200
    assert tch.get("/media/stu1_doc.pdf").status_code == 200
    # Unassigned student (Class 9 Evening) photo & doc BOTH blocked!
    assert tch.get("/media/stu2_photo.png").status_code == 403
    assert tch.get("/media/stu2_doc.pdf").status_code == 403
    # Pending applicant doc blocked when can_approve_admissions=0!
    assert tch.get("/media/pend1_doc.pdf").status_code == 403

    # 3. Admin viewing stu1_doc.pdf records actual student target_id (NOT 0) + sandbox header
    adm = login_as("admin", "testadmin", "AdminPass!2026")
    r_doc = adm.get("/media/stu1_doc.pdf")
    assert r_doc.status_code == 200
    assert r_doc.headers.get("Content-Security-Policy") == "sandbox"
    assert "attachment" in (r_doc.headers.get("Content-Disposition") or "").lower()

    conn = get_db_connection()
    try:
        audit = conn.execute(
            "SELECT target_role, target_id FROM sensitive_access_audit WHERE actor_role='admin' AND field_accessed='private_doc_view' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        assert audit is not None
        assert audit["target_role"] == "student"
        assert int(audit["target_id"]) == stu1_id
    finally:
        conn.close()


def test_exam_media_requires_auth_or_valid_hmac_and_private_cache(
    app: Any,
    isolated_env: Dict[str, Path],
    client: Any,
    login_as: Callable[..., Any],
) -> None:
    from app.core.security import sign_exam_media_url

    fname = "a1b2c3d4e5f60718293a4b5c6d7e8f90.png"
    (isolated_env["exam_media_dir"] / fname).write_bytes(PNG_BYTES)

    # Unauthenticated without signature -> 401
    assert client.get(f"/exam-media/{fname}").status_code == 401

    # Tampered signature -> 403
    assert client.get(f"/exam-media/{fname}?exp=9999999999&sig=deadbeef").status_code == 403

    # Expired signature -> 403
    assert client.get(f"/exam-media/{fname}?exp=1000&sig=deadbeef").status_code == 403

    # Valid short-lived HMAC-signed URL -> 200 + private cache
    with app.app_context():
        signed = sign_exam_media_url(fname, ttl_sec=600)
    r_sig = client.get(signed)
    assert r_sig.status_code == 200
    assert r_sig.headers.get("Cache-Control") == "private, max-age=3600"

    # Authenticated student -> 200 + private cache
    stu = login_as("student", "stu1", "UserPass!2026")
    r_stu = stu.get(f"/exam-media/{fname}")
    assert r_stu.status_code == 200
    assert r_stu.headers.get("Cache-Control") == "private, max-age=3600"


def test_upload_hardening_exif_strip_svg_reject_and_csv_formula() -> None:
    from PIL import Image
    from app.core.security import sanitize_and_reencode_image, sanitize_csv_cell, validate_file_magic_bytes

    # Reject SVG & script payloads
    assert validate_file_magic_bytes(b"<svg onload=alert(1)></svg>", ".svg") is False
    assert validate_file_magic_bytes(b"\x89PNG\r\n\x1a\n<script>alert(1)</script>", ".png") is False
    assert validate_file_magic_bytes(b"col1,col2\n1,2\n", ".csv") is True

    # EXIF stripping on JPEG re-encoding
    img = Image.new("RGB", (8, 8), color=(12, 34, 56))
    exif = img.getexif()
    exif[0x010E] = "SENSITIVE_GPS_TAG_12345"
    buf = io.BytesIO()
    img.save(buf, format="JPEG", exif=exif.tobytes())
    raw_jpg = buf.getvalue()
    assert b"SENSITIVE_GPS_TAG_12345" in raw_jpg

    cleaned, err = sanitize_and_reencode_image(raw_jpg, ".jpg")
    assert err is None and cleaned is not None
    assert b"SENSITIVE_GPS_TAG_12345" not in cleaned
    assert validate_file_magic_bytes(cleaned, ".jpg") is True

    # CSV formula injection neutralization
    assert sanitize_csv_cell("=CMD|' /C calc'!A0").startswith("'")
    assert sanitize_csv_cell("+1+1").startswith("'")
    assert sanitize_csv_cell("-2+3").startswith("'")
    assert sanitize_csv_cell("@SUM(A1:A2)").startswith("'")
    assert sanitize_csv_cell("Normal Name") == "Normal Name"


def test_host_header_allowlist_and_sqlite_rate_limit_and_backoff(
    app: Any,
    client: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.core.security import check_bruteforce_lock, is_rate_limited_with_remaining, record_bruteforce_failure

    # 1. Host header validation when ALLOWED_HOSTS configured
    app.config["ALLOWED_HOSTS"] = "portal.example.edu,localhost"
    assert client.get("/health", headers={"Host": "portal.example.edu"}).status_code == 200
    assert client.get("/health", headers={"Host": "evil.attacker.com"}).status_code == 400
    app.config["ALLOWED_HOSTS"] = ""

    # 2. SQLite-backed rate limiter
    with app.test_request_context("/", environ_base={"REMOTE_ADDR": "10.0.0.5"}):
        assert is_rate_limited_with_remaining("unit_rl", max_attempts=2, window_sec=60)[0] is False
        assert is_rate_limited_with_remaining("unit_rl", max_attempts=2, window_sec=60)[0] is False
        limited, rem = is_rate_limited_with_remaining("unit_rl", max_attempts=2, window_sec=60)
        assert limited is True and rem > 0

    # 3. Account-level lockout + exponential backoff > 120s
    monkeypatch.setenv("BRUTEFORCE_MAX_LOCKOUT_SECONDS", "900")
    with app.test_request_context("/login", environ_base={"REMOTE_ADDR": "10.0.0.11"}):
        for _ in range(7):
            record_bruteforce_failure("login_admin", "target_user")
        locked, rem_ip = check_bruteforce_lock("login_admin", "target_user")
        assert locked is True and rem_ip > 120

    # Simulate distributed IP spray from a second IP hitting account-level threshold
    with app.test_request_context("/login", environ_base={"REMOTE_ADDR": "10.0.0.99"}):
        for _ in range(5):
            record_bruteforce_failure("login_admin", "target_user")
    with app.test_request_context("/login", environ_base={"REMOTE_ADDR": "10.0.0.200"}):
        acct_locked, _ = check_bruteforce_lock("login_admin", "target_user")
        assert acct_locked is True


def test_developer_console_mfa_sql_sandbox_log_rotation_and_forced_pw_reset(
    app: Any,
    isolated_env: Dict[str, Path],
    login_as: Callable[..., Any],
    get_csrf: Callable[[str], str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.core.encryption_service import encrypt_sensitive, generate_totp_code, generate_totp_secret
    from app.database.schema import get_db_connection
    from app.modules.developer.developer_routes import _read_tail, _run_safe_readonly_sql

    dev = login_as("developer", "testdev", "DevPass!2026")
    html = dev.get("/developer/console").get_data(as_text=True)
    csrf = get_csrf(html)

    # 1. dev dict never exposes password_hash
    assert "pbkdf2:sha256" not in html

    # 2. Privileged actions blocked when Developer MFA is NOT enrolled
    r_block = dev.post(
        "/developer/console",
        data={
            "csrf_token": csrf,
            "action": "open_principal_bridge",
            "bridge_reason": "TICKET-101 investigation",
        },
        follow_redirects=True,
    )
    assert "Mandatory TOTP MFA is required" in r_block.get_data(as_text=True)

    # 3. Enroll TOTP MFA for testdev
    secret = generate_totp_secret()
    conn = get_db_connection()
    try:
        did = int(conn.execute("SELECT id FROM developers WHERE username='testdev'").fetchone()["id"])
        conn.execute(
            """
            INSERT INTO user_mfa (user_role, user_id, enabled, secret_enc, recovery_hashes_json, enrolled_at_utc)
            VALUES ('developer', ?, 1, ?, '[]', '2026-01-01T00:00:00Z')
            """,
            (did, encrypt_sensitive(secret, purpose="mfa")),
        )
        conn.commit()
    finally:
        conn.close()

    code = generate_totp_code(secret)
    csrf = get_csrf(dev.get("/developer/console").get_data(as_text=True))

    # 4. update_otp_channel rejects 'test' even with valid MFA
    r_otp = dev.post(
        "/developer/console",
        data={"csrf_token": csrf, "action": "update_otp_channel", "otp_channel_mode": "test", "mfa_code": code},
        follow_redirects=True,
    )
    assert "Invalid OTP channel" in r_otp.get_data(as_text=True)

    # 5. emergency_reset_password with valid MFA + reason sets must_change_password=1 on student
    csrf = get_csrf(dev.get("/developer/console").get_data(as_text=True))
    r_rst = dev.post(
        "/developer/console",
        data={
            "csrf_token": csrf,
            "action": "emergency_reset_password",
            "target_role": "student",
            "target_username": "stu1",
            "new_password": "TempReset!2026",
            "reset_reason": "TICKET-404 student locked out",
            "mfa_code": generate_totp_code(secret, timestamp=time.time() + 30),
        },
        follow_redirects=True,
    )
    assert "password change required on next login" in r_rst.get_data(as_text=True)

    # Verify stu1 is forced to /student/profile upon next login
    stu = login_as("student", "stu1", "TempReset!2026")
    r_force = stu.get("/student/dashboard", follow_redirects=False)
    assert r_force.status_code == 302
    assert "/student/profile" in r_force.headers.get("Location", "")

    # 6. SQLITE_RECURSIVE blocked in _run_safe_readonly_sql
    conn = get_db_connection()
    try:
        res_rec = _run_safe_readonly_sql(
            conn,
            "WITH RECURSIVE cnt(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM cnt WHERE x < 10) SELECT x FROM cnt",
        )
        assert res_rec["ok"] is False
    finally:
        conn.close()

    # 7. Append-only log rotation (not destructive wipe) + EOF-seeking _read_tail + streaming download
    tmp_log = isolated_env["root"] / "err_test.log"
    tmp_log.write_text("\n".join(f"line-{i}" for i in range(1, 51)) + "\n", encoding="utf-8")
    tail = _read_tail(str(tmp_log), limit=5)
    assert tail == ["line-46", "line-47", "line-48", "line-49", "line-50"]

    import app.modules.developer.developer_routes as dev_mod

    monkeypatch.setitem(dev_mod.LOG_FILES, "error", str(tmp_log))
    csrf = get_csrf(dev.get("/developer/logs").get_data(as_text=True))
    dev.post("/developer/logs", data={"csrf_token": csrf, "action": "clear", "log_type": "error"}, follow_redirects=True)
    rotated_files = list(isolated_env["root"].glob("err_test.log.*.rotated"))
    assert len(rotated_files) == 1 and "line-50" in rotated_files[0].read_text(encoding="utf-8")


def test_sessions_crypto_passwords_hmac_and_csp_nonce(
    app: Any,
    client: Any,
    login_as: Callable[..., Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.core.encryption_service import decrypt_sensitive, encrypt_sensitive, rotate_encrypted_value
    from app.core.security import generate_verify_token, hash_password, verify_password
    from app.database.schema import get_db_connection

    # 1. Password whitespace preservation (no silent .strip())
    h = hash_password("  Sec ret!99  ")
    assert verify_password(h, "  Sec ret!99  ") is True
    assert verify_password(h, "Sec ret!99") is False
    assert hash_password("     ") == ""

    # 2. HMAC verification token format
    tok = generate_verify_token("rcpt", 42)
    assert tok.startswith("RCPT-42-") and len(tok.split("-")) == 4

    # 3. Key rotation helper & production fail-fast when AS_DATA_ENCRYPTION_KEY missing
    ct_old = encrypt_sensitive("123456789012", purpose="pii", secret_override="old-key-secret-0001")
    ct_new = rotate_encrypted_value(ct_old, old_secret="old-key-secret-0001", new_secret="new-key-secret-0002", purpose="pii")
    assert decrypt_sensitive(ct_new, purpose="pii", secret_override="new-key-secret-0002") == "123456789012"

    monkeypatch.setenv("AS_ENV", "production")
    monkeypatch.delenv("AS_DATA_ENCRYPTION_KEY", raising=False)
    import app.config.settings as st_mod
    monkeypatch.setattr(st_mod, "load_secrets", lambda: {})
    with pytest.raises(RuntimeError):
        encrypt_sensitive("fail-fast-check")

    # 4. Disabling Admin immediately invalidates active server session
    monkeypatch.setenv("AS_ENV", "testing")
    adm = login_as("admin", "testadmin", "AdminPass!2026")
    assert adm.get("/admin/dashboard").status_code == 200
    conn = get_db_connection()
    try:
        conn.execute("UPDATE admins SET status='Disabled' WHERE username='testadmin'")
        conn.commit()
    finally:
        conn.close()
    r_disabled = adm.get("/admin/dashboard", follow_redirects=False)
    assert r_disabled.status_code == 302

    # 5. CSP nonce present with ZERO 'unsafe-inline' in script-src, and telemetry hidden outside debug/testing
    app.config["TESTING"] = False
    app.debug = False
    r_home = client.get("/")
    csp = r_home.headers.get("Content-Security-Policy") or ""
    assert re.search(r"script-src 'self' 'nonce-[A-Za-z0-9_-]+'", csp), f"Missing CSP nonce in: {csp}"
    script_directive = [d.strip() for d in csp.split(";") if d.strip().startswith("script-src")][0]
    assert "'unsafe-inline'" not in script_directive
    assert "X-Response-Time-Ms" not in r_home.headers
    assert "X-Query-Count" not in r_home.headers
    app.config["TESTING"] = True
