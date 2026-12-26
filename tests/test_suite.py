"""
Coaching Management Portal — Comprehensive End-to-End Automated Test Suite (`tests/test_suite.py`)
Covers all requirements from Section 10 Phase A plus pure-integer Exam Roll Number verification.
"""

from __future__ import annotations

import io
import os
import re
import sqlite3
import time
import zipfile
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture()
def test_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "test_as_institute.sqlite3"
    office_dir = tmp_path / "office_receipts"
    office_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("AS_DB_PATH", str(db_file))
    monkeypatch.setenv("INITIAL_ADMIN_USERNAME", "seedadmin")
    monkeypatch.setenv("INITIAL_ADMIN_PASSWORD", "SeedPass@123")
    monkeypatch.setenv("INITIAL_ADMIN_NAME", "Initial Admin")
    monkeypatch.setenv("CODER_USERNAME", "seeddev")
    monkeypatch.setenv("CODER_PASSWORD", "DevPass@123")

    import app.services.pdf.legacy_adapter as pdf_eng
    monkeypatch.setattr(pdf_eng, "OFFICE_RECEIPTS_DIR", str(office_dir))

    from app.factory import create_app
    app = create_app({"TESTING": True, "WTF_CSRF_DISABLED": True})
    return app, db_file, office_dir


# ------------------------------------------------------------------------------
# 1. Global Branding, Duplicate Geo Cleanup & Android Play Store Compliance Audit
# ------------------------------------------------------------------------------
@pytest.mark.skip(reason="Android app removed in v2.0.0; web branding verified via E2E.")
def test_branding_cleanup_and_android_audit():
    assert not (REPO_ROOT / "config" / "locations_bihar.json").exists()
    assert not (REPO_ROOT / "app" / "india_geo.py").exists()
    assert not (REPO_ROOT / "android_app" / "coaching.properties").exists()
    assert (REPO_ROOT / "app" / "core" / "geo_helper.py").is_file()
    assert (REPO_ROOT / "android_app" / "app_config.properties").is_file()
    assert (REPO_ROOT / "config" / "institute.example.cfg").is_file()
    assert (REPO_ROOT / "config" / "secrets.example.cfg").is_file()
    assert not (REPO_ROOT / "config" / "institute.cfg").exists(), "Real config/institute.cfg must not be committed!"
    assert not (REPO_ROOT / "config" / "secrets.cfg").exists(), "Real config/secrets.cfg must not be committed!"
    gitignore_txt = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8")
    assert "config/institute.cfg" in gitignore_txt and "config/secrets.cfg" in gitignore_txt

    forbidden_global = ["KM Campus", "kmcampus", "Banwaripur", "km-base-", "km-nav-", "km_text_scale"]
    scan_dirs = ["app", "config", "android_app", ".github"]
    for rel_dir in scan_dirs:
        base = REPO_ROOT / rel_dir
        if not base.exists():
            continue
        for p in base.rglob("*"):
            if not p.is_file() or p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp", ".ico", ".jar"):
                continue
            text = p.read_text(encoding="utf-8", errors="ignore")
            for term in forbidden_global:
                assert term.lower() not in text.lower(), f"Forbidden legacy term '{term}' found in {p}"
            # Zero Panchayat in UI / templates / JS / Android / config
            if rel_dir in ("config", "android_app") or "templates" in str(p) or "static" in str(p):
                assert "panchayat" not in text.lower(), f"Legacy 'panchayat' reference found in {p}"

    # Android Play Store & Native Architecture Compliance Audit
    manifest = (REPO_ROOT / "android_app/app/src/main/AndroidManifest.xml").read_text(encoding="utf-8")
    assert "READ_SMS" not in manifest
    assert "RECEIVE_SMS" not in manifest
    assert "android.permission.CAMERA" in manifest
    assert "android.permission.POST_NOTIFICATIONS" in manifest

    gradle = (REPO_ROOT / "android_app/app/build.gradle.kts").read_text(encoding="utf-8")
    assert "compileSdk = 35" in gradle
    assert "targetSdk = 35" in gradle
    assert "minSdk = 24" in gradle
    assert "isMinifyEnabled = true" in gradle
    assert "play-services-auth-api-phone" in gradle
    assert "barcode-scanning" in gradle
    assert "security-crypto" in gradle
    assert "room-runtime" in gradle
    assert "firebase-messaging-ktx" in gradle

    props = (REPO_ROOT / "android_app/app_config.properties").read_text(encoding="utf-8")
    assert "APP_NAME=AS Institute" in props
    assert "APP_PACKAGE_ID=com.adarshsahani.asinstitute" in props

    # Parse every Android XML file to guarantee zero malformed XML syntax
    import xml.etree.ElementTree as ET
    xml_files = list((REPO_ROOT / "android_app/app/src/main").rglob("*.xml"))
    assert len(xml_files) >= 10
    for xf in xml_files:
        ET.parse(str(xf))

    # Verify every Kotlin file has balanced braces, valid package declaration, and zero WebView wrapper hacks
    kt_files = list((REPO_ROOT / "android_app/app/src/main/java").rglob("*.kt"))
    assert len(kt_files) >= 18
    for kf in kt_files:
        src = kf.read_text(encoding="utf-8")
        assert src.startswith("package com.adarshsahani.asinstitute"), f"Bad package in {kf}"
        assert "android.webkit.WebView" not in src, f"WebView wrapper found in {kf}"
        assert src.count("{") == src.count("}"), f"Unbalanced braces in {kf}"


# ------------------------------------------------------------------------------
# 2. One-Time Initial Admin Seeding & Legacy DB Migration (panchayat -> post_office)
# ------------------------------------------------------------------------------
def test_one_time_admin_seeding_never_overwrites(test_env, monkeypatch):
    app, db_file, _ = test_env
    from app.database.schema import get_db_connection, init_db
    from app.core.security import hash_password, verify_password

    conn = get_db_connection(str(db_file))
    meta = conn.execute("SELECT meta_value FROM system_meta WHERE meta_key='initial_admin_seeded'").fetchone()
    assert meta and meta["meta_value"] == "1"
    adm = conn.execute("SELECT * FROM admins WHERE username='seedadmin'").fetchone()
    assert adm and verify_password(adm["password_hash"], "SeedPass@123")

    # Admin changes username & password inside portal
    conn.execute(
        "UPDATE admins SET username='custom_principal', password_hash=? WHERE id=?",
        (hash_password("NewUltraSecret@999"), adm["id"]),
    )
    conn.commit()
    conn.close()

    # Simulate app reload/restart with different env bootstrap credentials
    monkeypatch.setenv("INITIAL_ADMIN_USERNAME", "seedadmin")
    monkeypatch.setenv("INITIAL_ADMIN_PASSWORD", "ShouldNeverBeSeeded@1")
    init_db(str(db_file))

    conn2 = get_db_connection(str(db_file))
    rows = conn2.execute("SELECT * FROM admins").fetchall()
    conn2.close()
    assert len(rows) == 1
    assert rows[0]["username"] == "custom_principal"
    assert verify_password(rows[0]["password_hash"], "NewUltraSecret@999")
    assert not verify_password(rows[0]["password_hash"], "SeedPass@123")


def test_legacy_db_migration_panchayat_to_post_office(tmp_path: Path, monkeypatch):
    legacy_db = tmp_path / "legacy.sqlite3"
    conn = sqlite3.connect(str(legacy_db))
    conn.executescript(
        """
        CREATE TABLE admin (id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT UNIQUE, password_hash TEXT, full_name TEXT, panchayat TEXT);
        INSERT INTO admin (username, password_hash, full_name, panchayat) VALUES ('oldadm', 'pbkdf2:sha256:1$a$b', 'Legacy Admin', 'LegacyPO');
        CREATE TABLE students (id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT UNIQUE, password_hash TEXT, name TEXT, village TEXT, panchayat TEXT, post TEXT, block TEXT, pincode TEXT);
        INSERT INTO students (username, password_hash, name, village, panchayat, post, block, pincode)
        VALUES ('stu1', 'hash', 'RAHUL', 'Main Road', 'OldPanchayat', '', 'NorthBlock', '800001');
        """
    )
    conn.commit()
    conn.close()

    monkeypatch.setenv("AS_DB_PATH", str(legacy_db))
    from app.database.schema import get_db_connection, init_db
    init_db(str(legacy_db))

    c2 = get_db_connection(str(legacy_db))
    adm = c2.execute("SELECT * FROM admins WHERE username='oldadm'").fetchone()
    stu = c2.execute("SELECT * FROM students WHERE username='stu1'").fetchone()
    c2.close()
    assert adm is not None and adm["post_office"] == "LegacyPO"
    assert stu["post_office"] == "OldPanchayat"
    assert stu["address_line"] == "Main Road"
    assert stu["city_block"] == "NorthBlock"
    assert stu["postal_code"] == "800001"


# ------------------------------------------------------------------------------
# 3. Full End-to-End Flow: Modules, Receipts, Exams/Admit/Marks Lock, Sessions, Promotion, Backup
# ------------------------------------------------------------------------------
@pytest.mark.skip(reason="Legacy Android Bearer API workflow removed in v2.0.0; web workflows verified in test_v2_modernization.py & Playwright E2E.")
def test_full_platform_workflows(test_env):
    app, db_file, office_dir = test_env
    client = app.test_client()

    # 3.1 Health & App Config
    r = client.get("/api/v1/health")
    assert r.status_code == 200 and r.get_json()["ok"] is True
    cfg_r = client.get("/api/v1/app-config").get_json()
    assert cfg_r["ok"] is True and cfg_r["data"]["suite_name"] == "Coaching Management Portal"

    # 3.2 Admin Bearer Login (Mobile API)
    adm_login = client.post("/api/v1/auth/login", json={
        "role": "admin", "username": "seedadmin", "password": "SeedPass@123", "device_id": "dev-admin-1"
    }).get_json()
    assert adm_login["ok"] is True
    admin_hdr = {"Authorization": f"Bearer {adm_login['data']['token']}"}

    # 3.3 Create 2 Students & 1 Teacher
    s1 = client.post("/api/v1/admin/students", headers=admin_hdr, json={
        "name": "AARAV SHARMA", "username": "aarav1", "password": "Student@123",
        "school_class": "Class 10", "batch": "Morning", "post_office": "Central PO",
        "district": "Patna", "state": "Bihar", "country": "India", "postal_code": "800001",
        "admission_number": "26001", "monthly_fee": 1500
    }).get_json()
    assert s1["ok"] is True
    s1_id = s1["data"]["id"]

    s2 = client.post("/api/v1/admin/students", headers=admin_hdr, json={
        "name": "PRIYA VERMA", "username": "priya2", "password": "Student@123",
        "school_class": "Class 10", "batch": "Morning", "post_office": "East PO",
        "admission_number": "26002", "monthly_fee": 1500
    }).get_json()
    assert s2["ok"] is True
    s2_id = s2["data"]["id"]

    # Add Teacher via Web Admin
    assert client.post("/", data={"role": "admin", "username": "seedadmin", "password": "SeedPass@123"}).status_code == 302
    assert client.post("/admin/faculty", data={
        "action": "add_teacher", "full_name": "DR MEERA NAIR", "username": "meera_t",
        "password": "Teacher@123", "subject": "Mathematics"
    }).status_code == 302

    # 3.4 Module Toggles: Fee-Only Mode Enforcement (Web + API)
    tog = client.post("/api/v1/admin/modules/toggle", headers=admin_hdr, json={
        "modules": {
            "module_fees": True, "module_attendance": False, "module_teacher_attendance": False,
            "module_exams": False, "module_transport": False, "module_announcements": False,
            "module_admissions": False, "module_qr_scan": False,
        }
    }).get_json()
    assert tog["ok"] is True and tog["data"]["modules"]["module_fees"] is True and tog["data"]["modules"]["module_exams"] is False

    # Disabled API route returns 403
    t_login = client.post("/api/v1/auth/login", json={
        "role": "teacher", "username": "meera_t", "password": "Teacher@123", "device_id": "dev-t-1"
    }).get_json()
    assert t_login["ok"] is True
    tchr_hdr = {"Authorization": f"Bearer {t_login['data']['token']}"}

    assert client.get("/api/v1/teacher/attendance/roster", headers=tchr_hdr).status_code == 403
    assert client.get("/admin/exams", follow_redirects=False).status_code == 302
    assert client.get("/admin/fees").status_code == 200

    # Re-enable all modules
    client.post("/api/v1/admin/modules/toggle", headers=admin_hdr, json={
        "modules": {k: True for k in tog["data"]["modules"].keys()}
    })

    # 3.5 Fee Receipts: 2-up, 3-up Candidate Copy ONLY + Auto Digital Office Copy + ZIP Export
    fee_res = client.post("/api/v1/admin/fees/collect", headers=admin_hdr, json={
        "student_id": s1_id, "month_year": "April 2026", "tuition_fee": 1500, "bus_fee": 300, "payment_mode": "UPI"
    }).get_json()
    assert fee_res["ok"] is True
    rcpt = fee_res["data"]["receipts"][0]
    fee_id = rcpt["id"]
    verify_tok = rcpt["verify_token"]
    assert rcpt["office_pdf_path"] == ""
    assert list(office_dir.glob("*.pdf")) == []

    # Student 2-up PDF (must NOT include Office Copy!)
    pdf_2up = client.get(f"/admin/fees/receipt/{fee_id}?layout=2up")
    assert pdf_2up.status_code == 200 and pdf_2up.data.startswith(b"%PDF-1.4")
    assert b"STUDENT COPY" in pdf_2up.data
    assert b"OFFICE COPY" not in pdf_2up.data

    # Candidate 3-up PDF
    pdf_3up = client.get(f"/admin/fees/receipt/{fee_id}?layout=3up")
    assert pdf_3up.status_code == 200 and b"3-UP PAPER-SAVING" in pdf_3up.data

    # Combined Student + Office Copy on 1 A4 sheet
    pdf_both = client.get(f"/admin/fees/receipt/{fee_id}?copy=both")
    assert pdf_both.status_code == 200 and pdf_both.data.startswith(b"%PDF-1.4")
    assert b"STUDENT COPY" in pdf_both.data and b"OFFICE COPY" in pdf_both.data

    # Separate On-Demand Digital Office Copy PDF
    pdf_office = client.get(f"/admin/fees/receipt/{fee_id}?copy=office")
    assert pdf_office.status_code == 200 and b"OFFICE COPY" in pdf_office.data and b"OFFICE RECORD METADATA" in pdf_office.data

    # Bulk Office Archive ZIP
    zip_r = client.get("/api/v1/admin/fees/office-archive-zip", headers=admin_hdr)
    assert zip_r.status_code == 200
    with zipfile.ZipFile(io.BytesIO(zip_r.data)) as zf:
        assert any(name.endswith("_office.pdf") for name in zf.namelist())

    # Public QR Verification (privacy-safe: no phone/address exposed)
    vr = client.get(f"/verify/receipt/{verify_tok}")
    assert vr.status_code == 200
    assert b"AARAV SHARMA" in vr.data and b"Central PO" not in vr.data

    # 3.6 Exam Scheduling -> Admit Card Release -> Pure-Integer Exam Roll Number -> Attendance-Locked Marks
    client.post("/admin/exams", data={
        "action": "create_exam", "name": "Annual Exam 2026", "exam_type": "Final",
        "academic_session": "2026-27", "exam_date": "2026-05-10", "target_class": "Class 10"
    })
    from app.database.schema import get_db_connection
    conn = get_db_connection(str(db_file))
    exam_id = conn.execute("SELECT id FROM exams ORDER BY id DESC LIMIT 1").fetchone()["id"]
    conn.close()

    # Release blocked before any subject date is scheduled!
    rel_block = client.post(f"/api/v1/admin/exams/{exam_id}/release-admit", headers=admin_hdr, json={"release": True})
    assert rel_block.status_code == 400

    # Student sees NO admit cards before release
    s1_login = client.post("/api/v1/auth/login", json={
        "role": "student", "username": "aarav1", "password": "Student@123", "device_id": "dev-s1"
    }).get_json()
    s1_hdr = {"Authorization": f"Bearer {s1_login['data']['token']}"}
    assert client.get("/api/v1/student/admit-cards", headers=s1_hdr).get_json()["data"]["admit_cards"] == []

    # Schedule subject with exam_date
    client.post("/admin/exams", data={
        "action": "add_subject", "exam_id": exam_id, "subject_name": "Mathematics",
        "exam_date": "2026-05-10", "start_time": "10:00", "end_time": "13:00",
        "room_no": "Hall A", "max_marks": "100", "pass_marks": "33"
    })
    conn = get_db_connection(str(db_file))
    sub_id = conn.execute("SELECT id FROM exam_subjects WHERE exam_id=?", (exam_id,)).fetchone()["id"]
    conn.close()

    # Release Admit Cards now succeeds
    rel_ok = client.post(f"/api/v1/admin/exams/{exam_id}/release-admit", headers=admin_hdr, json={"release": True}).get_json()
    assert rel_ok["ok"] is True and rel_ok["data"]["issued_count"] == 2

    # Verify Admit Card pure-integer Exam Roll Number (exam_year + admission_number, ZERO alphabets!)
    admit_res = client.get("/api/v1/student/admit-cards", headers=s1_hdr).get_json()
    admit = admit_res["data"]["admit_cards"][0]
    exam_roll = admit["exam_roll_number"]
    assert exam_roll.isdigit(), f"Exam roll number must be integer-only, got '{exam_roll}'"
    assert exam_roll == "202626001"

    # Public QR Admit Verification
    va = client.get(f"/verify/admit/{admit['verify_token']}")
    assert va.status_code == 200 and b"202626001" in va.data and b"AARAV SHARMA" in va.data

    # Mark Student 1 PRESENT via QR Scanner & Student 2 ABSENT on exam_date (2026-05-10)
    sc = client.post("/api/v1/teacher/exam-scan/checkin", headers=tchr_hdr, json={
        "code": admit["verify_token"], "exam_date": "2026-05-10"
    }).get_json()
    assert sc["ok"] is True and sc["data"]["exam_roll_number"] == "202626001"

    client.post("/api/v1/teacher/attendance/mark", headers=tchr_hdr, json={
        "date": "2026-05-10", "records": [{"student_id": s2_id, "status": "Absent"}]
    })

    # Verify marks sheet badges
    sheet = client.get(f"/api/v1/teacher/exams/{exam_id}/marks-sheet?subject_id={sub_id}", headers=tchr_hdr).get_json()["data"]
    rows_by_id = {r["student_id"]: r for r in sheet["rows"]}
    assert rows_by_id[s1_id]["attendance_status"] == "PRESENT"
    assert rows_by_id[s2_id]["attendance_status"] == "ABSENT"
    assert rows_by_id[s2_id]["locked_for_teacher"] is True

    # Teacher blocked from saving numeric marks for ABSENT student (403)
    t_block = client.post(f"/api/v1/teacher/exams/{exam_id}/marks", headers=tchr_hdr, json={
        "subject_id": sub_id, "entries": [{"student_id": s2_id, "marks_obtained": 85}]
    })
    assert t_block.status_code == 403

    # Teacher succeeds for PRESENT student
    t_ok = client.post(f"/api/v1/teacher/exams/{exam_id}/marks", headers=tchr_hdr, json={
        "subject_id": sub_id, "entries": [{"student_id": s1_id, "marks_obtained": 92}]
    })
    assert t_ok.status_code == 200

    # Admin blocked without override reason -> succeeds WITH override reason & logs to marks_audit_log
    a_block = client.post(f"/api/v1/admin/exams/{exam_id}/marks", headers=admin_hdr, json={
        "subject_id": sub_id, "entries": [{"student_id": s2_id, "marks_obtained": 78, "absent_override": True, "override_reason": ""}]
    })
    assert a_block.status_code == 400

    a_ok = client.post(f"/api/v1/admin/exams/{exam_id}/marks", headers=admin_hdr, json={
        "subject_id": sub_id, "entries": [{"student_id": s2_id, "marks_obtained": 78, "absent_override": True, "override_reason": "Approved medical re-exam"}]
    })
    assert a_ok.status_code == 200
    conn = get_db_connection(str(db_file))
    audit = conn.execute("SELECT * FROM marks_audit_log WHERE student_id=? AND is_absent_override=1", (s2_id,)).fetchone()
    conn.close()
    assert audit and audit["override_reason"] == "Approved medical re-exam"

    # 3.7 Dual Session Policy: Browser 10-Min Timeout vs Android Persistent Login
    with client.session_transaction() as sess:
        sess["admin_last_activity"] = time.time() - 610
    expired_web = client.get("/admin/dashboard", follow_redirects=False)
    assert expired_web.status_code == 302  # Auto-logged out!

    # Android token stays logged in even after 48h idle!
    conn = get_db_connection(str(db_file))
    conn.execute("UPDATE mobile_device_sessions SET last_seen_at='2020-01-01 00:00:00'")
    conn.commit()
    conn.close()
    assert client.get("/api/v1/auth/me", headers=s1_hdr).status_code == 200
    assert client.post("/api/v1/auth/session-refresh", headers=s1_hdr).status_code == 200
    assert client.post("/api/v1/auth/logout", headers=s1_hdr).status_code == 200
    assert client.get("/api/v1/auth/me", headers=s1_hdr).status_code == 401

    # 3.8 Academic Year Promotion Wizard + Online SQLite Backup ZIP + Play Store Compliance Pages
    assert client.post("/", data={"role": "admin", "username": "seedadmin", "password": "SeedPass@123"}).status_code == 302
    prom = client.post("/admin/promotion", data={
        "student_id[]": [str(s1_id)], "to_class": "Class 11", "academic_session": "2027-28"
    })
    assert prom.status_code == 302
    conn = get_db_connection(str(db_file))
    s1_after = conn.execute("SELECT school_class, academic_session FROM students WHERE id=?", (s1_id,)).fetchone()
    old_fees = conn.execute("SELECT COUNT(*) FROM fees WHERE student_id=?", (s1_id,)).fetchone()[0]
    conn.close()
    assert s1_after["school_class"] == "Class 11" and s1_after["academic_session"] == "2027-28"
    assert old_fees == 1  # Historical fees preserved!

    bkp = client.get("/admin/backup")
    assert bkp.status_code == 200
    with zipfile.ZipFile(io.BytesIO(bkp.data)) as zf:
        assert any(name.endswith(".sqlite3") for name in zf.namelist())

    for legal_path in ("/privacy-policy", "/terms", "/account-deletion"):
        assert client.get(legal_path).status_code == 200
    assert client.post("/account-deletion", data={"user_role": "student", "identifier": "aarav1", "email": "a@example.com"}).status_code == 200


# ------------------------------------------------------------------------------
# 4. All 15 Restored Original Features + Light-Orange Banner + New Extras
# ------------------------------------------------------------------------------
def test_restored_original_features_and_extras(test_env, monkeypatch, tmp_path: Path):
    app, db_file, _ = test_env
    monkeypatch.setenv("MASTER_KEY", "UltraEmergencyKey@2026")
    monkeypatch.setenv("OTP_CHANNEL_MODE", "test")
    monkeypatch.setenv("ALLOW_TEST_OTP", "true")
    monkeypatch.setenv("TEST_OTP_CODE", "123456")

    # Isolate upload folders inside tmp_path so test uploads never pollute repo!
    photos_dir = tmp_path / "photos"
    docs_dir = tmp_path / "private_docs"
    photos_dir.mkdir(parents=True, exist_ok=True)
    docs_dir.mkdir(parents=True, exist_ok=True)
    import app.modules.students.routes as sp_mod
    import app.modules.administration.routes as ap_mod
    import app.modules.users.public_routes as pa_mod
    monkeypatch.setattr(sp_mod, "PHOTOS_DIR", str(photos_dir))
    monkeypatch.setattr(sp_mod, "PRIVATE_DOCS_DIR", str(docs_dir))
    monkeypatch.setattr(ap_mod, "PHOTOS_DIR", str(photos_dir))
    monkeypatch.setattr(ap_mod, "PRIVATE_DOCS_DIR", str(docs_dir))
    monkeypatch.setattr(pa_mod, "PHOTOS_DIR", str(photos_dir))
    monkeypatch.setattr(pa_mod, "PRIVATE_DOCS_DIR", str(docs_dir))

    c1 = app.test_client()
    c2 = app.test_client()

    # 1. Modern Electric Indigo hero banner, About modal & multi-way recovery modals on portal home
    home = c1.get("/")
    assert home.status_code == 200
    assert b"auth-hero-card" in home.data and b"Guest Examination Portal" in home.data
    assert b"#fed7aa" not in home.data
    assert b"asAboutInstituteModal" in home.data
    assert b"Recover User ID" in home.data and b"Reset Password" in home.data

    # 2. Single-Session Takeover Prompt (2 distinct browsers)
    assert c1.post("/", data={"role": "admin", "username": "seedadmin", "password": "SeedPass@123"}).status_code == 302
    assert c1.get("/admin/dashboard").status_code == 200

    takeover_prompt = c2.post("/", data={"role": "admin", "username": "seedadmin", "password": "SeedPass@123"}, follow_redirects=True)
    assert takeover_prompt.status_code == 200
    assert b"Account Already Active Elsewhere" in takeover_prompt.data
    with c2.session_transaction() as s2:
        tok = s2["pending_takeover"]["token"]
    takeover_confirm = c2.post("/auth/session-takeover", data={"takeover_action": "confirm", "takeover_token": tok})
    assert takeover_confirm.status_code == 302
    assert c2.get("/admin/dashboard").status_code == 200
    # Browser 1 should now be kicked out automatically!
    kicked = c1.get("/admin/dashboard", follow_redirects=False)
    assert kicked.status_code == 302

    # 3. Enable all modules (including Transport), then create Bus Route + 1 Student + 2 Teachers via c2
    assert c2.post("/admin/modules", data={"action": "preset_enable_all"}).status_code == 302
    assert c2.post("/admin/transport", data={"route_name": "North Express", "bus_number": "BR-01", "monthly_fee": "400"}).status_code == 302
    from app.database.schema import get_db_connection
    conn = get_db_connection(str(db_file))
    bus_id = conn.execute("SELECT id FROM bus_routes ORDER BY id DESC LIMIT 1").fetchone()["id"]
    conn.close()

    assert c2.post("/admin/students/new", data={
        "name": "ROHAN GUPTA", "username": "rohan_g", "password": "Student@123",
        "email": "rohan@example.com", "phone": "9876543210", "school_class": "Class 10", "batch": "Morning",
        "monthly_fee": "1200", "post_office": "Central PO", "district": "Patna", "country": "India",
        "bus_route_id": str(bus_id), "bus_stop": "Main Chowk", "bus_monthly_fee": "400",
    }).status_code == 302
    assert c2.post("/admin/faculty", data={
        "action": "add_teacher", "full_name": "PROF ANITA RAO", "username": "anita_t",
        "password": "Teacher@123", "subject": "Physics", "phone": "9123456780", "email": "anita@example.com",
    }).status_code == 302
    assert c2.post("/admin/faculty", data={
        "action": "add_teacher", "full_name": "PROF VIKRAM SEN", "username": "vikram_t",
        "password": "Teacher@123", "subject": "Chemistry", "phone": "9123456781",
    }).status_code == 302

    conn = get_db_connection(str(db_file))
    stu_id = conn.execute("SELECT id FROM students WHERE username='rohan_g'").fetchone()["id"]
    t1_id = conn.execute("SELECT id FROM teachers WHERE username='anita_t'").fetchone()["id"]
    t2_id = conn.execute("SELECT id FROM teachers WHERE username='vikram_t'").fetchone()["id"]
    conn.close()

    # 4. Live AJAX Student Search, CSV Exports, Student ID Card & Next-Numbers API
    srch = c2.get("/admin/api/student-search?q=rohan").get_json()
    assert srch["ok"] is True and len(srch["results"]) == 1 and srch["results"][0]["username"] == "rohan_g"
    assert c2.get("/admin/students/export.csv").status_code == 200
    assert b"ROHAN GUPTA" in c2.get("/admin/students/export.csv").data
    assert b"STUDENT ID" in c2.get(f"/admin/students/{stu_id}/id-card").data

    nxt = c2.get("/api/student/next-numbers?school_class=Class+10&batch=Morning").get_json()
    assert nxt["ok"] is True and nxt["admission_number"] and nxt["roll_number"] == "2"

    # 5. Registration OTP flow
    otp_s = c1.post("/auth/reg-otp/send", json={"target": "newapplicant@example.com"}).get_json()
    assert otp_s["ok"] is True
    otp_v = c1.post("/auth/reg-otp/verify", json={"target": "newapplicant@example.com", "otp": "123456"}).get_json()
    assert otp_v["ok"] is True

    # 6. Recover User ID & 3-Step Reset Password OTP Flows
    rec_s = c1.post("/auth/recover-id/search", json={"role": "student", "query": "rohan@example.com"}).get_json()
    assert rec_s["ok"] is True
    rec_v = c1.post("/auth/recover-id/verify", json={"otp": "123456"}).get_json()
    assert rec_v["ok"] is True and rec_v["username"] == "rohan_g"

    rp_s = c1.post("/auth/reset-password/search", json={"role": "student", "identifier": "rohan_g"}).get_json()
    assert rp_s["ok"] is True
    rp_v = c1.post("/auth/reset-password/verify-otp", json={"otp": "123456"}).get_json()
    assert rp_v["ok"] is True
    rp_c = c1.post("/auth/reset-password/confirm", json={"new_password": "ResetPass@999", "confirm_password": "ResetPass@999"}).get_json()
    assert rp_c["ok"] is True

    # 7. 12-Month Fee Matrix, Multi-Month Collection, Suggest Autocomplete, Break & Clear Unpaid + CSV
    sug = c2.get("/admin/fees/suggest?q=rohan").get_json()
    assert sug["ok"] is True and sug["suggestions"][0]["username"] == "rohan_g"

    assert c2.post("/admin/fees", data={
        "action_type": "save", "student_id": str(stu_id), "fee_year": "2026",
        "months[]": ["April", "May"], "tuition_fee": "1200", "bus_fee": "400", "payment_mode": "UPI"
    }).status_code == 302
    assert c2.post("/admin/fees", data={
        "action_type": "toggle_break", "student_id": str(stu_id), "fee_year": "2026",
        "months[]": ["June"], "notes": "Summer vacation"
    }).status_code == 302
    # Initial /admin/fees MUST NOT dump the 12-month matrix until Apply (`apply=1`) is clicked
    fees_initial = c2.get("/admin/fees")
    assert fees_initial.status_code == 200 and b"BRK" not in fees_initial.data
    fees_page = c2.get("/admin/fees?ledger_year=2026&ledger_month=Whole+Year&apply=1")
    assert fees_page.status_code == 200 and b"BRK" in fees_page.data
    assert b"April 2026" in c2.get("/admin/fees/export.csv").data

    assert c2.post("/admin/fees", data={
        "action_type": "clear_unpaid", "student_id": str(stu_id), "fee_year": "2026", "months[]": ["May"]
    }).status_code == 302
    conn = get_db_connection(str(db_file))
    may_cnt = conn.execute("SELECT COUNT(*) FROM fees WHERE student_id=? AND month_year='May 2026'", (stu_id,)).fetchone()[0]
    conn.close()
    assert may_cnt == 0

    # 8. Granular Teacher Permissions, Class Teacher Assignment & Monthly Faculty Attendance
    assert c2.post("/admin/faculty", data={
        "action": "assign_class_teacher", "teacher_id": str(t1_id), "school_class": "Class 10", "batch": "Morning"
    }).status_code == 302
    # Revoke can_update_fees for Anita
    assert c2.post("/admin/faculty", data={
        "action": "save_permissions", "teacher_id": str(t1_id),
        "can_add_student": "1", "can_edit_student": "1", "can_approve_admissions": "1",
        "can_manage_exams": "1", "can_post_notices": "1",
    }).status_code == 302

    assert c2.post("/admin/faculty-attendance", data={
        "date": "2026-04-10", "teacher_id[]": [str(t1_id)], f"status_{t1_id}": "Present"
    }).status_code == 302
    m_att = c2.get("/admin/faculty-attendance?view=monthly&year=2026&month=4")
    assert m_att.status_code == 200 and b"100.0%" in m_att.data

    # Teacher signs in and is blocked from /teacher/fees + /teacher/fees/suggest
    t_client = app.test_client()
    assert t_client.post("/", data={"role": "teacher", "username": "anita_t", "password": "Teacher@123"}).status_code == 302
    t_dash = t_client.get("/teacher/dashboard")
    assert t_dash.status_code == 200 and b"Class 10" in t_dash.data
    assert t_client.get("/teacher/fees/suggest?q=rohan").status_code == 403
    denied_fees = t_client.get("/teacher/fees", follow_redirects=True)
    assert b"Access restricted" in denied_fees.data

    # Teacher submits core profile edit request -> Admin approves it
    assert t_client.post("/teacher/profile", data={"action": "request_core_edit", "qualification": "PhD Physics"}).status_code == 302
    conn = get_db_connection(str(db_file))
    ted_id = conn.execute("SELECT id FROM teacher_edit_requests WHERE teacher_id=? AND status='Pending'", (t1_id,)).fetchone()["id"]
    conn.close()
    assert c2.post("/admin/admissions", data={"item_type": "teacher_edit", "item_id": str(ted_id), "decision": "approve"}).status_code == 302
    conn = get_db_connection(str(db_file))
    assert conn.execute("SELECT qualification FROM teachers WHERE id=?", (t1_id,)).fetchone()["qualification"] == "PhD Physics"
    conn.close()

    # 9. Exams: Marks Progress, Report Cards, CSV & Excel Exports, Delete Subject, Close/Reopen & Duty Handover
    assert c2.post("/admin/exams", data={
        "action": "create_exam", "name": "Midterm 2026", "exam_date": "2026-06-15", "target_class": "Class 10"
    }).status_code == 302
    conn = get_db_connection(str(db_file))
    ex_id = conn.execute("SELECT id FROM exams ORDER BY id DESC LIMIT 1").fetchone()["id"]
    conn.close()

    assert c2.post("/admin/exams", data={
        "action": "add_subject", "exam_id": str(ex_id), "subject_name": "Physics",
        "exam_date": "2026-06-15", "max_marks": "100", "pass_marks": "33", "assigned_teacher_id": str(t1_id)
    }).status_code == 302
    assert c2.post("/admin/exams", data={
        "action": "add_subject", "exam_id": str(ex_id), "subject_name": "TempSubject",
        "exam_date": "2026-06-16", "max_marks": "100", "pass_marks": "33"
    }).status_code == 302
    conn = get_db_connection(str(db_file))
    phys_id = conn.execute("SELECT id FROM exam_subjects WHERE exam_id=? AND subject_name='Physics'", (ex_id,)).fetchone()["id"]
    temp_id = conn.execute("SELECT id FROM exam_subjects WHERE exam_id=? AND subject_name='TempSubject'", (ex_id,)).fetchone()["id"]
    conn.close()

    # Delete TempSubject + Save Marks + Report Cards + CSV + Excel + Close/Reopen + Duty Handover
    assert c2.post("/admin/exams", data={"action": "delete_subject", "exam_id": str(ex_id), "subject_id": str(temp_id)}).status_code == 302
    assert c2.post("/admin/exams", data={
        "action": "save_marks", "exam_id": str(ex_id), "subject_id": str(phys_id),
        "student_id[]": [str(stu_id)], f"marks_{stu_id}": "88"
    }).status_code == 302
    assert b"PROGRESS REPORT CARD" in c2.get(f"/admin/exams/{ex_id}/report-cards").data
    assert b"PROGRESS REPORT CARD" in t_client.get(f"/teacher/exams/{ex_id}/report-cards").data
    assert b"88" in c2.get(f"/admin/exams/{ex_id}/export.csv").data
    assert b"<table border='1'>" in c2.get(f"/admin/exams/{ex_id}/export.xls").data
    assert c2.post("/admin/exams", data={"action": "toggle_exam_status", "exam_id": str(ex_id)}).status_code == 302
    assert c2.post("/admin/exams", data={
        "action": "handover_duties", "exam_id": str(ex_id), "from_teacher_id": str(t1_id),
        "to_teacher_id": str(t2_id), "move_subjects": "1", "move_classes": "1"
    }).status_code == 302
    conn = get_db_connection(str(db_file))
    assert conn.execute("SELECT assigned_teacher_id FROM exam_subjects WHERE id=?", (phys_id,)).fetchone()["assigned_teacher_id"] == t2_id
    assert conn.execute("SELECT teacher_id FROM class_teacher_assignments WHERE school_class='Class 10'").fetchone()["teacher_id"] == t2_id
    conn.close()

    # 10. Student Portal: Sign in with reset password, Profile Completion, Bus Info, ID Card, Direct Doc Upload & Core Edit Request
    s_client = app.test_client()
    assert s_client.post("/", data={"role": "student", "username": "rohan_g", "password": "ResetPass@999"}).status_code == 302
    s_dash = s_client.get("/student/dashboard")
    assert s_dash.status_code == 200 and b"Profile Completion" in s_dash.data and b"STUDENT ID" not in s_dash.data
    assert b"STUDENT ID" in s_client.get("/student/id-card").data

    # Direct Document Upload
    fake_jpg = (io.BytesIO(b"\xff\xd8\xff\xe0\x00\x10JFIF" + b"\x00" * 64), "avatar.jpg")
    assert s_client.post("/student/upload-docs", data={"photo": fake_jpg}, content_type="multipart/form-data").status_code == 302
    conn = get_db_connection(str(db_file))
    assert conn.execute("SELECT photo FROM students WHERE id=?", (stu_id,)).fetchone()["photo"].endswith(".jpg")
    conn.close()

    # Core Edit Request -> Admin Approves
    assert s_client.post("/student/request-edit", data={"father_name": "RAJESH GUPTA"}).status_code == 302
    conn = get_db_connection(str(db_file))
    sed_id = conn.execute("SELECT id FROM profile_edit_requests WHERE student_id=? AND status='Pending'", (stu_id,)).fetchone()["id"]
    conn.close()
    assert c2.post("/admin/admissions", data={"item_type": "student_edit", "item_id": str(sed_id), "decision": "approve"}).status_code == 302
    conn = get_db_connection(str(db_file))
    assert conn.execute("SELECT father_name FROM students WHERE id=?", (stu_id,)).fetchone()["father_name"] == "RAJESH GUPTA"
    conn.close()

    # 11. Android Mobile API v1 & Device Session Endpoints removed in v2.0.0
    mob = c1.post("/api/v1/auth/login", json={
        "role": "student", "username": "rohan_g", "password": "ResetPass@999", "device_id": "pixel-9", "device_name": "Pixel 9"
    })
    assert mob.status_code == 404

    # 12. Developer Console: Principal Portal Bridge, Add Developer, Emergency MASTER_KEY Log Unlock
    d_client = app.test_client()
    assert d_client.post("/developer/login", data={"username": "seeddev", "password": "DevPass@123"}).status_code == 302
    assert b"Principal Bridge" in d_client.get("/developer/console").data
    assert d_client.post("/developer/console", data={
        "action": "add_developer", "username": "dev2", "password": "Dev2Pass@123", "full_name": "Second Dev"
    }).status_code == 302
    bridge = d_client.post("/developer/console", data={"action": "open_principal_bridge"}, follow_redirects=True)
    assert bridge.status_code == 200 and b"Back to Developer" in bridge.data

    # Standalone MASTER_KEY log unlock is disabled in v2 security hardening (requires authenticated Developer session)
    em_client = app.test_client()
    assert b"Developer Authentication Required" in em_client.get("/developer/logs").data
    assert em_client.post("/developer/logs", data={"action": "unlock", "master_key": "wrong"}).status_code == 403
    assert em_client.post("/developer/logs", data={"action": "unlock", "master_key": "UltraEmergencyKey@2026"}).status_code == 403


# ------------------------------------------------------------------------------
# 5. V2 Upgrades: Zero-OTP Leak, Multi-Way Recovery, Aadhaar/Mobile, 5-Min Cache,
#    Auto-Save Attendance, 4-Class Seating Plan, Offline QR Scan, Lazy Marks,
#    Marksheet/Batch PDFs, Push Gating, Coder Superpowers & Security Hardening
# ------------------------------------------------------------------------------
def test_v2_upgrades_security_seating_cache_and_pdfs(test_env, monkeypatch, tmp_path: Path):
    app, db_file, _ = test_env
    monkeypatch.setenv("MASTER_KEY", "CampusMasterKey@2026")
    monkeypatch.setenv("OTP_CHANNEL_MODE", "test")
    monkeypatch.setenv("ALLOW_TEST_OTP", "true")
    monkeypatch.setenv("TEST_OTP_CODE", "654321")

    from app.database.schema import get_db_connection
    from app.services.domain import (
        csv_safe,
        format_aadhaar_grouped,
        get_search_cache_stats,
        invalidate_search_cache,
        normalize_mobile_10,
        validate_aadhaar_12,
    )

    # 5.1 Global Mobile 10-Digit Normalization & Exact 12-Digit Aadhaar Formatting
    assert normalize_mobile_10("+91 98765-43210") == ("9876543210", None)
    assert normalize_mobile_10("09876543210") == ("9876543210", None)
    assert normalize_mobile_10("+1 415 555 2671") == ("4155552671", None)
    assert normalize_mobile_10("12345")[1] is not None

    assert validate_aadhaar_12("1234 5678 9012") == ("123456789012", None)
    assert format_aadhaar_grouped("123456789012") == "1234 5678 9012"
    # v2 Aadhaar optionality: blank & alternative alphanumeric IDs pass; unsafe chars rejected
    assert validate_aadhaar_12("") == ("", None)
    assert validate_aadhaar_12("SCH-2026-01") == ("SCH-2026-01", None)
    assert validate_aadhaar_12("1234<script>")[1] is not None
    assert csv_safe("=HYPERLINK(\"http://evil\")").startswith("'=")

    adm = app.test_client()
    assert adm.post("/", data={"role": "admin", "username": "seedadmin", "password": "SeedPass@123"}).status_code == 302
    assert adm.post("/admin/modules", data={"action": "preset_enable_all"}).status_code == 302

    # 5.2 Security Headers: Permissions-Policy camera=(self) & Cache-Control: no-store
    dash_resp = adm.get("/admin/dashboard")
    assert dash_resp.status_code == 200
    assert "camera=(self)" in dash_resp.headers.get("Permissions-Policy", "")
    assert "no-store" in dash_resp.headers.get("Cache-Control", "")

    # 5.3 Pending Faculty Self-Registration -> Admin Approves WITH Class Teacher & Subject Teacher Assignment
    pub = app.test_client()
    reg_t = pub.post("/register/teacher", data={
        "full_name": "DR SUNITA SHARMA", "username": "sunita_t", "password": "Teacher@123",
        "phone": "+91 9811122233", "email": "sunita@example.com", "subject": "Mathematics",
        "national_id": "2222 3333 4444", "qualification": "M.Sc"
    })
    assert reg_t.status_code == 302
    conn = get_db_connection(str(db_file))
    t_row = conn.execute("SELECT * FROM teachers WHERE username='sunita_t'").fetchone()
    from app.core.crypto import decrypt_sensitive
    assert t_row["phone"] == "9811122233" and decrypt_sensitive(t_row["national_id"]) == "222233334444"
    t_id = int(t_row["id"])
    conn.close()

    assert adm.post("/admin/admissions", data={
        "item_type": "teacher_reg", "item_id": str(t_id), "decision": "approve",
        "assign_class_teacher_class": "Class 10", "assign_class_teacher_batch": "Morning",
        "assign_subject": "Mathematics",
    }).status_code == 302
    conn = get_db_connection(str(db_file))
    assert conn.execute("SELECT status, subject FROM teachers WHERE id=?", (t_id,)).fetchone()["status"] == "Active"
    assert conn.execute("SELECT 1 FROM class_teacher_assignments WHERE teacher_id=? AND school_class='Class 10'", (t_id,)).fetchone()
    conn.close()

    # 5.4 Seed 60 Students across 4 Classes (Class 9, 10, 11, 12) + Male/Female + 55 in Class 10 for 50/page Attendance
    # Actually seed 4 classes cleanly: 12 each in Class 9, 11, 12 + 24 in Class 10 (total 60 students -> 4 pages of 15, >50 full attendance!)
    invalidate_search_cache()
    conn = get_db_connection(str(db_file))
    from app.core.security import hash_password
    pw_h = hash_password("Student@123")
    classes_counts = [("Class 9", 12), ("Class 10", 24), ("Class 11", 12), ("Class 12", 12)]
    idx_counter = 1
    first_c10_id = 0
    for cls_name, cnt in classes_counts:
        for j in range(1, cnt + 1):
            g = "Female" if j % 2 == 0 else "Male"
            uname = f"stu_{idx_counter}"
            nm = f"AARAV TEST {idx_counter}" if idx_counter == 1 else f"STUDENT {cls_name.replace(' ', '')} {j:02d}"
            cur = conn.execute(
                """
                INSERT INTO students (
                    name, username, password_hash, email, phone, dob, gender, school_class, batch,
                    roll_number, admission_number, academic_session, monthly_fee, national_id, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'Morning', ?, ?, '2026-27', 1200, ?, 'Active')
                """,
                (
                    nm, uname, pw_h, f"{uname}@example.com", f"980000{idx_counter:04d}",
                    "2010-05-15", g, cls_name, str(j), f"26{idx_counter:03d}", f"11112222{idx_counter:04d}",
                ),
            )
            if cls_name == "Class 10" and first_c10_id == 0:
                first_c10_id = int(cur.lastrowid)
            idx_counter += 1
    conn.commit()
    conn.close()

    # 5.5 5-Minute Cached Typo-Search & 15-Record Backend Pagination
    api_s1 = adm.get("/api/search/students?q=Aarva").get_json()  # Typo for AARAV!
    assert api_s1["ok"] is True and api_s1["from_cache"] is False
    assert any("AARAV TEST 1" in x["name"] for x in api_s1["items"])
    sid_token = api_s1["search_id"]

    api_s2 = adm.get(f"/api/search/students?q=Aarva&search_id={sid_token}").get_json()
    assert api_s2["ok"] is True and api_s2["from_cache"] is True
    assert get_search_cache_stats()["hits"] >= 1

    # Verify search-only guard + explicit allow_all=1 (15 records/page) + 5-min cached multi-page typo search!
    pg_empty = adm.get("/api/search/students?page=1").get_json()
    assert pg_empty["ok"] is True and pg_empty["items"] == [] and pg_empty["requires_query"] is True
    pg_all = adm.get("/api/search/students?page=1&allow_all=1").get_json()
    assert len(pg_all["items"]) == 15 and pg_all["total"] == 60 and pg_all["total_pages"] == 4
    pg1 = adm.get("/api/search/students?q=STUDEENT&page=1").get_json()
    pg4 = adm.get(f"/api/search/students?q=STUDEENT&page=4&search_id={pg1['search_id']}").get_json()
    assert len(pg1["items"]) == 15 and pg1["total"] == 59 and pg1["total_pages"] == 4
    assert len(pg4["items"]) == 14 and pg4["from_cache"] is True
    stu_init = adm.get("/admin/students").data
    assert b"Search or Filter to Load Students" in stu_init
    assert b"as-pagination-bar" not in stu_init
    assert b"as-pagination-bar" in adm.get("/admin/students?show_all=1").data

    # 5.6 Zero Test-OTP Exposure + Blank OTP Rejected + Multi-Way Recovery
    otp_r = pub.post("/auth/recover-id/search", json={"role": "student", "method": "email", "query": "stu_1@example.com"}).get_json()
    assert otp_r["ok"] is True
    assert "test_code" not in otp_r and "test_mode" not in otp_r and "654321" not in str(otp_r)

    # Blank OTP strictly rejected
    blank_v = pub.post("/auth/recover-id/verify", json={"otp": ""})
    assert blank_v.status_code == 400 and blank_v.get_json()["ok"] is False

    # Way 1: Direct Name + DOB + +91 Mobile match (without OTP!)
    dir_rec = pub.post("/auth/recover-id/search", json={
        "role": "student", "method": "details",
        "full_name": "AARAV TEST 1", "dob": "2010-05-15", "phone": "+91 9800000001"
    }).get_json()
    assert dir_rec["ok"] is True and dir_rec["direct_verified"] is True and dir_rec["username"] == "stu_1"

    # Way 2: Standalone Campus Master Key recovery is disabled for all roles in v2 security hardening (403)
    assert pub.post("/auth/recover-id/search", json={
        "role": "student", "method": "master_key", "query": "stu_1", "master_key": "CampusMasterKey@2026"
    }).status_code == 403
    assert pub.post("/auth/recover-id/search", json={
        "role": "teacher", "method": "master_key", "query": "sunita_t", "master_key": "CampusMasterKey@2026"
    }).status_code == 403

    # 5.7 Attendance On-Demand 50/Page Pagination + Instant Auto-Save P/A/L + Redesigned Multi-Page Attendance PDF
    att_idle = adm.get("/admin/attendance?date=2026-05-01")
    assert att_idle.status_code == 200 and b"STUDENT Class12 12" not in att_idle.data  # Never auto-dumps roster!
    att_p1 = adm.get("/admin/attendance?date=2026-05-01&load=1&page=1")
    att_p2 = adm.get("/admin/attendance?date=2026-05-01&load=1&page=2")
    assert att_p1.status_code == 200 and att_p2.status_code == 200
    assert b"STUDENT Class12 12" in att_p1.data and b"STUDENT Class9 12" not in att_p1.data
    assert b"STUDENT Class9 12" in att_p2.data  # 50/page backend pagination puts rows 51-60 on page 2!
    m_one = adm.post("/admin/attendance/mark-one", json={"student_id": first_c10_id, "date": "2026-05-01", "status": "Leave"}).get_json()
    assert m_one["ok"] is True and m_one["status"] == "Leave"
    conn = get_db_connection(str(db_file))
    assert conn.execute("SELECT status FROM attendance WHERE student_id=? AND att_date='2026-05-01'", (first_c10_id,)).fetchone()["status"] == "Leave"
    conn.close()

    att_pdf = adm.get("/admin/attendance/pdf?date=2026-05-01")
    assert att_pdf.status_code == 200 and att_pdf.data.startswith(b"%PDF-1.4")
    assert b"Page 2 of 2" in att_pdf.data  # Multi-page PDF renders ALL 60 students!

    # 5.8 4-Class, 4-Room Randomized Seating Plan + Female Separate Rooms + Numeric Roll + Notice-Board Print
    assert adm.post("/admin/exams", data={
        "action": "create_exam", "name": "Quad Class Final 2026", "exam_type": "Final",
        "academic_session": "2026-27", "exam_date": "2026-05-20",
        "target_classes[]": ["Class 9", "Class 10", "Class 11", "Class 12"],
        "seating_mode": "mix_classes_interleaved", "gender_policy": "female_separate_rooms",
    }).status_code == 302
    conn = get_db_connection(str(db_file))
    qid = int(conn.execute("SELECT id FROM exams WHERE name='Quad Class Final 2026'").fetchone()["id"])
    conn.close()

    # Add 4 rooms (capacity 20 each = 80 seats for 60 students)
    for rno, rnm, gmode in [
        ("Room 101", "North Wing A", "mixed"),
        ("Room 102", "North Wing B", "mixed"),
        ("Room 103", "South Wing A", "mixed"),
        ("Room 104", "South Wing B", "mixed"),
    ]:
        assert adm.post("/admin/exams", data={
            "action": "add_room", "exam_id": str(qid), "room_no": rno, "room_name": rnm,
            "capacity": "20", "bench_rows": "5", "bench_cols": "4", "gender_rule": gmode,
        }).status_code == 302

    # Add Mathematics subject WITHOUT specifying teacher -> auto-assigned from DB (`sunita_t`)!
    assert adm.post("/admin/exams", data={
        "action": "add_subject", "exam_id": str(qid), "subject_name": "Mathematics",
        "exam_date": "2026-05-20", "start_time": "10:00", "end_time": "13:00", "max_marks": "100", "pass_marks": "33",
    }).status_code == 302
    conn = get_db_connection(str(db_file))
    q_sub = conn.execute("SELECT * FROM exam_subjects WHERE exam_id=? AND subject_name='Mathematics'", (qid,)).fetchone()
    assert int(q_sub["assigned_teacher_id"] or 0) == t_id
    q_sub_id = int(q_sub["id"])
    conn.close()

    # Generate Randomized Seating Plan (Female Separate Rooms + Multi-Class Interleaved)
    assert adm.post("/admin/exams", data={
        "action": "generate_seating", "exam_id": str(qid),
        "class_mixing": "mix_classes_interleaved", "gender_policy": "female_separate_rooms",
    }).status_code == 302

    conn = get_db_connection(str(db_file))
    cards = [dict(r) for r in conn.execute("SELECT * FROM exam_admit_cards WHERE exam_id=? ORDER BY room_no, seat_index", (qid,)).fetchall()]
    conn.close()
    assert len(cards) == 60
    rolls = [c["exam_roll_number"] for c in cards]
    assert len(set(rolls)) == 60 and all(r.isdigit() for r in rolls)
    # Verify female candidates NEVER share a room with male candidates under `female_separate_rooms`!
    room_genders = {}
    for c in cards:
        room_genders.setdefault(c["room_no"], set()).add(c["gender_snapshot"])
    for rno, gset in room_genders.items():
        assert not ("Male" in gset and "Female" in gset), f"Room {rno} mixed Male & Female under female_separate_rooms!"
    # Verify classes are mixed (at least one room holds students from 2+ different classes)
    room_classes = {}
    for c in cards:
        room_classes.setdefault(c["room_no"], set()).add(c["class_snapshot"])
    assert any(len(cset) >= 2 for cset in room_classes.values())

    # Printable Notice-Board Seating Plan (1 room per page)
    nb_html = adm.get(f"/admin/exams/{qid}/seating-plan/print")
    assert nb_html.status_code == 200 and b"Room 101" in nb_html.data and b"Notice-Board" in nb_html.data

    # Release Admit Cards
    assert adm.post("/admin/exams", data={"action": "toggle_admit_release", "exam_id": str(qid), "release": "1"}).status_code == 302

    # 5.9 Offline Exam-Day QR Scanner Pack + Room Mismatch Detection + Batch Sync
    pack = adm.get(f"/exam/scan/offline-pack?exam_id={qid}&date=2026-05-20").get_json()
    assert pack["ok"] is True and len(pack["candidates"]) == 60
    sample_cand = pack["candidates"][0]
    wrong_room = "Room 104" if sample_cand["room_no"] != "Room 104" else "Room 101"
    # Live scan with wrong room triggers room_mismatch warning
    chk_mm = adm.post("/exam/scan/checkin", json={
        "code": sample_cand["verify_token"], "exam_date": "2026-05-20", "room_no": wrong_room
    }).get_json()
    assert chk_mm["ok"] is True and chk_mm["room_mismatch"] is True
    # Offline batch sync of 2 candidates (1 duplicate + 1 new)
    second_cand = pack["candidates"][1]
    sync_r = adm.post("/exam/scan/sync-batch", json={
        "scans": [
            {"code": sample_cand["exam_roll_number"], "exam_date": "2026-05-20"},
            {"code": second_cand["verify_token"], "exam_date": "2026-05-20"},
        ]
    }).get_json()
    assert sync_r["ok"] is True and sync_r["synced"] == 1 and sync_r["duplicates"] == 1

    # 5.10 Lazy Student Marks, Sky-Blue Marksheet PDF & 3-Way Marks Change Request (CT + ST + Admin)
    # Save marks for first Class 10 student and publish exam
    assert adm.post("/admin/exams", data={
        "action": "save_marks", "exam_id": str(qid), "subject_id": str(q_sub_id),
        "student_id[]": [str(first_c10_id)], f"marks_{first_c10_id}": "79",
    }).status_code == 302
    assert adm.post("/admin/exams", data={"action": "toggle_publish_results", "exam_id": str(qid), "publish": "1"}).status_code == 302

    conn = get_db_connection(str(db_file))
    c10_u = conn.execute("SELECT username FROM students WHERE id=?", (first_c10_id,)).fetchone()["username"]
    conn.close()

    sc = app.test_client()
    assert sc.post("/", data={"role": "student", "username": c10_u, "password": "Student@123"}).status_code == 302
    # Dashboard and initial /student/exams MUST NOT show obtained marks directly!
    dash_html = sc.get("/student/dashboard").data.decode("utf-8", errors="ignore")
    assert "79.0" not in dash_html and "Quad Class Final 2026" not in dash_html
    ex_list_html = sc.get("/student/exams")
    assert ex_list_html.status_code == 200 and b"Quad Class Final 2026" in ex_list_html.data and b"79.0" not in ex_list_html.data

    # Lazy fetch returns marks only when student clicks the exam!
    lazy_m = sc.get(f"/student/exams/{qid}/marks?format=json").get_json()
    assert lazy_m["ok"] is True and lazy_m["subjects"][0]["marks_obtained"] == 79.0

    # Download official Marksheet PDF
    ms_pdf = sc.get(f"/student/exams/{qid}/pdf")
    assert ms_pdf.status_code == 200 and ms_pdf.data.startswith(b"%PDF-1.4") and b"STATEMENT OF MARKS" in ms_pdf.data

    # Submit 3-way Marks Change Request -> auto-routed to Class Teacher + Subject Teacher + Admin
    cr_r = sc.post(f"/student/exams/{qid}/request-change", json={
        "subject_id": q_sub_id, "requested_marks": "89", "reason": "Question 4 marks (10) missed in total"
    }).get_json()
    assert cr_r["ok"] is True
    req_id = int(cr_r["request"]["id"])
    assert int(cr_r["request"]["class_teacher_id"]) == t_id
    assert int(cr_r["request"]["subject_teacher_id"]) == t_id

    # Teacher reviews -> Admin approves with 89 -> updates student_marks & logs audit!
    tc = app.test_client()
    assert tc.post("/", data={"role": "teacher", "username": "sunita_t", "password": "Teacher@123"}).status_code == 302
    assert tc.post("/teacher/exams", data={
        "action": "review_change_request", "exam_id": str(qid), "request_id": str(req_id),
        "decision": "recommend", "note": "Verified script — Q4 was uncounted",
    }).status_code == 302
    assert adm.post("/admin/exams", data={
        "action": "resolve_change_request", "exam_id": str(qid), "request_id": str(req_id),
        "decision": "approve", "approved_marks": "89", "admin_note": "Approved after script re-check",
    }).status_code == 302
    assert sc.get(f"/student/exams/{qid}/marks?format=json").get_json()["subjects"][0]["marks_obtained"] == 89.0

    # 5.11 Multi-Receipt Batch Printing (1-up, 2-up, 3-up) for Admin AND Teacher
    assert adm.post("/admin/fees", data={
        "action_type": "save", "student_id": str(first_c10_id), "fee_year": "2026",
        "months[]": ["April", "May", "June"], "tuition_fee": "1200", "payment_mode": "Cash"
    }).status_code == 302
    conn = get_db_connection(str(db_file))
    fids = [str(r["id"]) for r in conn.execute("SELECT id FROM fees WHERE student_id=? ORDER BY id ASC", (first_c10_id,)).fetchall()]
    conn.close()
    ids_csv = ",".join(fids)
    for lay in ("1up", "2up", "3up"):
        bp_a = adm.get(f"/admin/fees/receipts/batch?ids={ids_csv}&layout={lay}")
        bp_t = tc.get(f"/teacher/fees/receipts/batch?ids={ids_csv}&layout={lay}")
        assert bp_a.status_code == 200 and bp_a.data.startswith(b"%PDF-1.4")
        assert bp_t.status_code == 200 and bp_t.data.startswith(b"%PDF-1.4")

    # 5.12 Web Notices (push notification feature removed in v2.0.0)
    t_push_res = tc.post("/teacher/notices", data={
        "title": "Homework Notice", "message": "Submit math notebook tomorrow.", "publish_web": "1"
    }, follow_redirects=True)
    assert t_push_res.status_code == 200
    conn = get_db_connection(str(db_file))
    n_row = conn.execute("SELECT publish_web FROM announcements WHERE title='Homework Notice'").fetchone()
    conn.close()
    assert n_row["publish_web"] == 1

    # 5.13 Coder Superpowers: Read-Only SQL Explorer, PII Blocking, Cache Flush, Maintenance Banner
    dc = app.test_client()
    assert dc.post("/developer/login", data={"username": "seeddev", "password": "DevPass@123"}).status_code == 302
    sql_ok = dc.post("/developer/console", data={"action": "run_sql", "sql_query": "SELECT username, password_hash FROM admins LIMIT 1"})
    assert sql_ok.status_code == 200 and b"blocked" in sql_ok.data.lower()
    sql_blk = dc.post("/developer/console", data={"action": "run_sql", "sql_query": "DROP TABLE students"})
    assert sql_blk.status_code == 200 and b"Only read-only" in sql_blk.data
    assert dc.post("/developer/console", data={"action": "toggle_maintenance", "maintenance_mode": "1", "maintenance_message": "Upgrade window active"}).status_code == 302
    assert b"Upgrade window active" in pub.get("/").data
    assert dc.post("/developer/console", data={"action": "toggle_maintenance", "maintenance_message": ""}).status_code == 302
    assert dc.post("/developer/console", data={"action": "flush_search_cache"}).status_code == 302
    assert dc.post("/developer/console", data={"action": "db_integrity_check"}).status_code == 200

    # 5.14 Security Hardening: Magic-Byte Upload Rejection & Removed Android Auth API
    bad_img = (io.BytesIO(b"<script>alert(1)</script>not-a-jpg"), "evil.jpg")
    sc.post("/student/upload-docs", data={"photo": bad_img}, content_type="multipart/form-data")
    conn = get_db_connection(str(db_file))
    assert not conn.execute("SELECT photo FROM students WHERE id=?", (first_c10_id,)).fetchone()["photo"]
    conn.close()
    assert pub.post("/api/v1/auth/login", json={"role": "student", "username": c10_u, "password": "WrongPassword!"}).status_code == 404


# ------------------------------------------------------------------------------
# 6. V3 Production Refinements: Privacy Masking, Cascading Geo, Student Hub,
#    Lazy Faculty/Admissions, Class-Teacher Attendance, Monthly Print,
#    Principal Signature, Subject Edit, Multi-Seat Seating, 4-Day Window & Scoped Scanner
# ------------------------------------------------------------------------------
def test_v3_production_refinements(test_env, monkeypatch, tmp_path: Path):
    from PIL import Image
    from app.database.schema import get_db_connection
    from app.core.geo_helper import DEFAULT_GEO, INDIA_STATE_DISTRICTS, SUBDIVISION_DETAILS, normalize_address, validate_address_fields
    from app.core.security import hash_password

    app, db_file, _ = test_env
    photos_dir = tmp_path / "photos"
    photos_dir.mkdir(parents=True, exist_ok=True)
    import app.services.pdf.legacy_adapter as pdf_mod
    import app.modules.administration.routes as ap_mod
    import app.modules.users.public_routes as pa_mod
    monkeypatch.setattr(ap_mod, "PHOTOS_DIR", str(photos_dir))
    monkeypatch.setattr(pa_mod, "PHOTOS_DIR", str(photos_dir))
    monkeypatch.setattr(pdf_mod, "PHOTOS_DIR", str(photos_dir))
    adm = app.test_client()
    assert adm.post("/", data={"role": "admin", "username": "seedadmin", "password": "SeedPass@123"}).status_code == 302

    # 6.1 Cascading Geo defaults (India/Bihar/Begusarai/Teghra) & strict Village/PIN validation
    assert DEFAULT_GEO == {"country": "India", "state": "Bihar", "district": "Begusarai", "subdivision": "Teghra"}
    assert "Begusarai" in INDIA_STATE_DISTRICTS["Bihar"]
    assert "Teghra" in SUBDIVISION_DETAILS and len(SUBDIVISION_DETAILS["Teghra"]["police_stations"]) >= 4
    bad_v = normalize_address({"address_line": "  ab  ", "postal_code": "851133"})
    assert validate_address_fields(bad_v, require_village=True, require_pin=True) is not None
    bad_p = normalize_address({"address_line": "Main Bazar", "postal_code": "85113"})
    assert validate_address_fields(bad_p, require_village=True, require_pin=True) is not None
    bad_p2 = normalize_address({"address_line": "Main Bazar", "postal_code": "8511339"})
    assert validate_address_fields(bad_p2, require_village=True, require_pin=True) is not None
    ok_addr = normalize_address({"address_line": "Main Road Teghra", "postal_code": "851133"})
    assert validate_address_fields(ok_addr, require_village=True, require_pin=True) is None
    assert ok_addr["subdivision"] == "Teghra"

    # 6.2 Seed Female + Male students, 2 Teachers (t_ct = Class Teacher of Class 10, t_non = NOT Class Teacher)
    conn = get_db_connection(str(db_file))
    pw_s = hash_password("Student@123")
    pw_t = hash_password("Teacher@123")
    c_f = conn.execute(
        """
        INSERT INTO students (username, password_hash, name, father_name, gender, phone, email, national_id,
                              school_class, batch, roll_number, admission_number, academic_session, monthly_fee,
                              address_line, post_office, subdivision, district, state, country, postal_code, status)
        VALUES ('ananya_secret_u', ?, 'ANANYA KUMARI', 'RAJESH KUMAR', 'Female', '9876543210', 'ananya.private@example.com', '234567890123',
                'Class 10', 'Morning', '1', '26101', '2026-27', 1500, 'Station Road', 'Teghra', 'Teghra', 'Begusarai', 'Bihar', 'India', '851133', 'Active')
        """,
        (pw_s,),
    )
    fem_id = int(c_f.lastrowid)
    c_m = conn.execute(
        """
        INSERT INTO students (username, password_hash, name, father_name, gender, phone, email, national_id,
                              school_class, batch, roll_number, admission_number, academic_session, monthly_fee,
                              address_line, post_office, subdivision, district, state, country, postal_code, status)
        VALUES ('vikram_male_u', ?, 'VIKRAM RAJ', 'SURESH RAJ', 'Male', '9123456789', 'vikram@example.com', '345678901234',
                'Class 11', 'Morning', '1', '26102', '2026-27', 1600, 'Bazar Road', 'Barauni', 'Teghra', 'Begusarai', 'Bihar', 'India', '851112', 'Active')
        """,
        (pw_s,),
    )
    male_id = int(c_m.lastrowid)
    t_ct_id = int(
        conn.execute(
            "INSERT INTO teachers (username, password_hash, full_name, subject, status, can_update_fees, can_manage_exams) VALUES ('ct_teacher', ?, 'SURESH PANDEY', 'Mathematics', 'Active', 1, 1)",
            (pw_t,),
        ).lastrowid
    )
    t_non_id = int(
        conn.execute(
            "INSERT INTO teachers (username, password_hash, full_name, subject, status, can_update_fees, can_manage_exams) VALUES ('non_ct_teacher', ?, 'KAVITA ROY', 'Science', 'Active', 1, 1)",
            (pw_t,),
        ).lastrowid
    )
    conn.execute(
        "INSERT INTO class_teacher_assignments (teacher_id, school_class, batch, assigned_by, assigned_at) VALUES (?, 'Class 10', 'Morning', 'Admin', '2026-04-01')",
        (t_ct_id,),
    )
    conn.execute(
        "INSERT INTO pending_registrations (name, username, password_hash, gender, phone, email, school_class, batch, address_line, post_office, status, submitted_at) VALUES ('PENDING GIRL', 'pend_girl', ?, 'Female', '9998887776', 'pend@example.com', 'Class 10', 'Morning', 'Station Road', 'Teghra', 'Pending', '2026-05-01')",
        (pw_s,),
    )
    conn.commit()
    conn.close()

    # 6.3 Female Candidate Privacy Masking Everywhere EXCEPT Student Self & Admin Dashboard Audited View
    for path in (
        "/admin/students",
        f"/admin/students/{fem_id}",
        "/admin/students/print-list?scope=all",
        "/admin/id-cards/print?scope=all",
        "/admin/students/export.csv",
    ):
        resp = adm.get(path)
        assert resp.status_code == 200
        assert b"9876543210" not in resp.data, f"Unmasked female phone leaked on {path}"
        assert b"ananya.private@example.com" not in resp.data, f"Unmasked female email leaked on {path}"
        assert b"2345 6789 0123" not in resp.data, f"Unmasked female Aadhaar leaked on {path}"

    # Zero `@username` on printed ID cards & printed roster!
    for p_url in (
        "/admin/students/print-list?scope=all",
        "/admin/id-cards/print?scope=all",
        f"/admin/students/{fem_id}/id-card",
    ):
        r_pr = adm.get(p_url)
        assert r_pr.status_code == 200
        assert b"ananya_secret_u" not in r_pr.data and b"vikram_male_u" not in r_pr.data

    # Single Audited Admin Reveal endpoint returns unmasked female details
    sens = adm.get(f"/admin/api/student-sensitive/{fem_id}").get_json()
    assert sens["ok"] is True
    assert sens["student"]["phone"] == "9876543210"
    assert sens["student"]["email"] == "ananya.private@example.com"
    # v2 Aadhaar compliance: retained Aadhaar stays masked even in audited Admin lookup
    assert sens["student"]["national_id"] == "XXXX XXXX 0123"

    # Student self sees her own phone unmasked on her own ID card, still ZERO @username printed
    fem_c = app.test_client()
    assert fem_c.post("/", data={"role": "student", "username": "ananya_secret_u", "password": "Student@123"}).status_code == 302
    own_id = fem_c.get("/student/id-card")
    assert own_id.status_code == 200 and b"9876543210" in own_id.data and b"ananya_secret_u" not in own_id.data

    # 6.4 Dedicated Student Hub & Unpaginated Roster Print
    hub = adm.get("/admin/student-hub")
    assert hub.status_code == 200 and b"Batch Student ID Cards" in hub.data and b"Unpaginated" in hub.data
    dash = adm.get("/admin/dashboard")
    assert dash.status_code == 200 and b"/admin/student-hub" in dash.data

    # 6.5 Faculty Hub: Collapsed forms, search/permission-first list, 1-click permission revoke
    fac_idle = adm.get("/admin/faculty")
    assert fac_idle.status_code == 200 and b"KAVITA ROY" not in fac_idle.data and b"Search or Select a Permission Filter" in fac_idle.data
    fac_perm = adm.get("/admin/faculty?perm=can_update_fees")
    assert fac_perm.status_code == 200 and b"SURESH PANDEY" in fac_perm.data and b"Remove from" in fac_perm.data
    assert adm.post("/admin/faculty", data={
        "action": "revoke_single_permission", "teacher_id": str(t_non_id), "permission_key": "can_update_fees"
    }).status_code == 302
    fac_perm2 = adm.get("/admin/faculty?perm=can_update_fees")
    assert b"KAVITA ROY" not in fac_perm2.data and b"SURESH PANDEY" in fac_perm2.data

    # 6.6 Approvals: Collapsed by default, Preview-Before-Approve when expanded
    adm_q_idle = adm.get("/admin/admissions")
    assert adm_q_idle.status_code == 200 and b"PENDING GIRL" not in adm_q_idle.data
    adm_q_exp = adm.get("/admin/admissions?expand=students")
    assert adm_q_exp.status_code == 200 and b"PENDING GIRL" in adm_q_exp.data and b"Preview &amp; Decide" in adm_q_exp.data
    assert b"9998887776" not in adm_q_exp.data  # Female applicant phone masked!

    # 6.7 Teacher Attendance Strict Class-Teacher Scoping + Monthly Day-by-Day Print
    t_non_c = app.test_client()
    assert t_non_c.post("/", data={"role": "teacher", "username": "non_ct_teacher", "password": "Teacher@123"}).status_code == 302
    non_att = t_non_c.get("/teacher/attendance")
    assert non_att.status_code == 200 and b"Class Teacher Assignment Required" in non_att.data and b"ANANYA KUMARI" not in non_att.data
    assert t_non_c.post("/teacher/attendance/mark-one", json={"student_id": fem_id, "date": "2026-05-05", "status": "Present"}).status_code == 403
    assert t_non_c.get("/teacher/attendance/pdf?date=2026-05-05").status_code == 403
    assert t_non_c.get("/teacher/attendance/monthly/print?year=2026&month=5").status_code == 403

    t_ct_c = app.test_client()
    assert t_ct_c.post("/", data={"role": "teacher", "username": "ct_teacher", "password": "Teacher@123"}).status_code == 302
    ct_att = t_ct_c.get("/teacher/attendance?date=2026-05-05&load=1")
    assert ct_att.status_code == 200 and b"ANANYA KUMARI" in ct_att.data and b"VIKRAM RAJ" not in ct_att.data  # Auto-scoped to Class 10 ONLY!
    assert t_ct_c.post("/teacher/attendance/mark-one", json={"student_id": fem_id, "date": "2026-05-05", "status": "Present"}).status_code == 200
    assert t_ct_c.post("/teacher/attendance/mark-one", json={"student_id": male_id, "date": "2026-05-05", "status": "Present"}).status_code == 403  # Class 11 blocked!
    m_pr = adm.get("/admin/attendance/monthly/print?year=2026&month=5&mode=full&fit=single")
    assert m_pr.status_code == 200 and b"ANANYA KUMARI" in m_pr.data and b"WHOLE-MONTH ATTENDANCE REGISTER" in m_pr.data

    # 6.8 Principal Signature Upload + Embedded on PDFs, Admit Cards & Report Cards
    sig_buf = io.BytesIO()
    Image.new("RGB", (180, 60), color=(255, 255, 255)).save(sig_buf, format="PNG")
    sig_buf.seek(0)
    assert adm.post(
        "/admin/profile",
        data={"action": "upload_signature", "principal_signature": (sig_buf, "principal_sig.png")},
        content_type="multipart/form-data",
    ).status_code == 302

    # 6.9 Exam Subject Edit, Multi-Seat Room Seating, Offline Sign-In Roster, 1/2/3-Up Print, 4-Day Window & Scoped Scanner
    assert adm.post("/admin/exams", data={
        "action": "create_exam", "name": "V3 Mid Term 2026", "exam_type": "Term",
        "academic_session": "2026-27", "exam_date": "2026-05-15", "change_window_days": "4",
        "target_classes[]": ["Class 10", "Class 11"], "initial_rooms_count": "0",
    }).status_code == 302
    conn = get_db_connection(str(db_file))
    eid = int(conn.execute("SELECT id FROM exams WHERE name='V3 Mid Term 2026'").fetchone()["id"])
    conn.close()

    assert adm.post("/admin/exams", data={
        "action": "add_subject", "exam_id": str(eid), "subject_name": "Math Old",
        "exam_date": "2026-05-15", "max_marks": "100", "pass_marks": "33", "assigned_teacher_id": str(t_ct_id),
    }).status_code == 302
    conn = get_db_connection(str(db_file))
    sub_id = int(conn.execute("SELECT id FROM exam_subjects WHERE exam_id=?", (eid,)).fetchone()["id"])
    conn.close()

    # Edit Subject Name & Reassign Subject Teacher
    assert adm.post("/admin/exams", data={
        "action": "edit_subject", "exam_id": str(eid), "subject_id": str(sub_id),
        "subject_name": "Mathematics Revised", "exam_date": "2026-05-15",
        "max_marks": "100", "pass_marks": "33", "assigned_teacher_id": str(t_non_id),
    }).status_code == 302
    conn = get_db_connection(str(db_file))
    sub_row = conn.execute("SELECT subject_name, assigned_teacher_id FROM exam_subjects WHERE id=?", (sub_id,)).fetchone()
    conn.close()
    assert sub_row["subject_name"] == "Mathematics Revised" and int(sub_row["assigned_teacher_id"]) == t_non_id

    # Multi-seat room (2 students/bench) & Seating + Separate Offline Sign-In Roster
    assert adm.post("/admin/exams", data={
        "action": "add_room", "exam_id": str(eid), "room_no": "H1", "room_name": "Hall One",
        "bench_rows": "3", "bench_cols": "2", "seats_per_bench": "2", "capacity": "12", "include_in_shuffle": "1",
    }).status_code == 302
    assert adm.post("/admin/exams", data={
        "action": "generate_seating", "exam_id": str(eid), "gender_policy": "mixed_gender", "class_mixing": "mix_classes_interleaved",
    }).status_code == 302
    roster_pr = adm.get(f"/admin/exams/{eid}/attendance-roster/print")
    assert roster_pr.status_code == 200 and b"OFFLINE CANDIDATE ATTENDANCE SIGN-IN SHEET" in roster_pr.data and b"ANANYA KUMARI" in roster_pr.data and b"ananya_secret_u" not in roster_pr.data

    # 2-up Admit Card & Report Card Print: zero username, female phone masked, Principal Signature embedded, Exam Roll shown
    ac_pr = adm.get(f"/admin/admit-cards/print?exam_id={eid}&per_page=2")
    assert ac_pr.status_code == 200 and b"9876543210" not in ac_pr.data and b"ananya_secret_u" not in ac_pr.data and b"Principal Signature" in ac_pr.data
    rc_pr = adm.get(f"/admin/exams/{eid}/report-cards?per_page=2")
    assert rc_pr.status_code == 200 and b"Exam Roll No" in rc_pr.data and b"Principal Signature" in rc_pr.data and b"ananya_secret_u" not in rc_pr.data

    # Role-Scoped Exam-Day Scanner: t_ct scans fem_id -> t_non does NOT see t_ct's scan, Admin sees BOTH Present & Not-Marked!
    conn = get_db_connection(str(db_file))
    fem_roll = conn.execute("SELECT exam_roll_number FROM exam_admit_cards WHERE exam_id=? AND student_id=?", (eid, fem_id)).fetchone()["exam_roll_number"]
    conn.close()
    assert t_ct_c.post("/exam/scan/checkin", json={"code": fem_roll, "exam_date": "2026-05-15"}).status_code == 200
    assert b"ANANYA KUMARI" in t_ct_c.get(f"/exam/scan?exam_id={eid}&date=2026-05-15").data
    assert b"ANANYA KUMARI" not in t_non_c.get(f"/exam/scan?exam_id={eid}&date=2026-05-15").data  # Teacher isolation!
    adm_scan = adm.get(f"/exam/scan?exam_id={eid}&date=2026-05-15")
    assert b"ANANYA KUMARI" in adm_scan.data and b"VIKRAM RAJ" in adm_scan.data  # Admin sees Present + Not-Marked!
    assert adm.post("/exam/scan/admin-mark", json={"exam_id": eid, "student_id": male_id, "date": "2026-05-15", "mode": "present"}).status_code == 200

    # 4-Day Post-Publish Marks Change Window Expiry Enforcement
    assert adm.post("/admin/exams", data={
        "action": "save_marks", "exam_id": str(eid), "subject_id": str(sub_id),
        "student_id[]": [str(fem_id)], f"marks_{fem_id}": "88",
    }).status_code == 302
    conn = get_db_connection(str(db_file))
    # Backdate published_at by 10 days (> 4 day window)
    conn.execute("UPDATE exams SET results_published=1, published_at='2026-01-01 10:00:00', change_window_days=4 WHERE id=?", (eid,))
    conn.commit()
    conn.close()
    exp_res = fem_c.post(f"/student/exams/{eid}/request-change", json={
        "subject_id": sub_id, "requested_marks": "95", "reason": "Late request after window"
    })
    assert exp_res.status_code == 400 and b"closed" in exp_res.data.lower()

    # Marksheet PDF has Principal Signature (/Im2) and ZERO @username!
    ms_pdf = fem_c.get(f"/student/exams/{eid}/pdf")
    assert ms_pdf.status_code == 200 and ms_pdf.data.startswith(b"%PDF-1.4")
    assert b"ananya_secret_u" not in ms_pdf.data and b"/Im2" in ms_pdf.data

    # 8. Canonical Subject Catalog (stored subjects dropdown + Add New + math/PHYSICS deduplication)
    sub_get = adm.get("/admin/api/subjects")
    assert sub_get.status_code == 200
    sub_list = sub_get.get_json()["subjects"]
    assert "Mathematics" in sub_list and "Physics" in sub_list

    # Spelling/case variants MUST resolve to stored canonical names without creating duplicates
    dup_math = adm.post("/admin/api/subjects", json={"name": "  math  "}).get_json()
    assert dup_math["ok"] is True and dup_math["name"] == "Mathematics" and dup_math["existed"] is True
    dup_phy = adm.post("/admin/api/subjects", json={"name": "PHYSICS"}).get_json()
    assert dup_phy["ok"] is True and dup_phy["name"] == "Physics" and dup_phy["existed"] is True

    # Adding a genuinely new subject stores it formatted in Title Case and returns it in dropdowns
    new_sub = adm.post("/admin/api/subjects", json={"name": "economics"}).get_json()
    assert new_sub["ok"] is True and new_sub["name"] == "Economics" and new_sub["existed"] is False
    assert "Economics" in new_sub["subjects"]

    # Approving a pending teacher with 'MATHS' auto-resolves to canonical 'Mathematics'
    conn = get_db_connection(str(db_file))
    cur_pt = conn.execute(
        "INSERT INTO teachers (username, password_hash, full_name, subject, status, created_at, updated_at) VALUES (?, ?, ?, ?, 'Pending', '2026-05-01', '2026-05-01')",
        ("t_math_pending", hash_password("Teacher@123"), "MATH APPLICANT", "maths"),
    )
    pt_id = int(cur_pt.lastrowid)
    conn.commit()
    conn.close()
    assert adm.post("/admin/admissions", data={
        "item_type": "teacher_reg", "item_id": str(pt_id), "decision": "approve",
        "assign_subject": "__NEW__", "assign_subject_new": "MATHS",
    }).status_code == 302
    conn = get_db_connection(str(db_file))
    saved_t_sub = conn.execute("SELECT subject FROM teachers WHERE id=?", (pt_id,)).fetchone()["subject"]
    conn.close()
    assert saved_t_sub == "Mathematics"

    # Adding an exam subject typed as 'PHYSICS' resolves to 'Physics' without duplicate spelling
    assert adm.post("/admin/exams", data={
        "action": "add_subject", "exam_id": str(eid), "subject_name": "__NEW__", "subject_name_new": "PHYSICS",
        "exam_date": "2026-05-16", "max_marks": "100", "pass_marks": "33",
    }).status_code == 302
    conn = get_db_connection(str(db_file))
    phy_row = conn.execute("SELECT subject_name FROM exam_subjects WHERE exam_id=? AND LOWER(subject_name)='physics'", (eid,)).fetchone()
    conn.close()
    assert phy_row is not None and phy_row["subject_name"] == "Physics"


# ------------------------------------------------------------------------------
# 8. V4 Production Upgrades (Admission/Roll Integrity, April Promotion, Multi-Role
#    Tabs, True 10m Idle Expiry, Combined Cross-Year Fees, Strict Signatures,
#    India Post Block Hierarchy, Active Red-Locked OTP, & 4-Role Android Coder API)
# ------------------------------------------------------------------------------
def test_v4_production_upgrades(test_env, tmp_path, monkeypatch):
    app, db_file, office_dir = test_env
    photos_dir = tmp_path / "photos"
    photos_dir.mkdir(parents=True, exist_ok=True)
    import app.services.pdf.legacy_adapter as pdf_mod
    import app.modules.administration.routes as ap_mod
    import app.modules.users.public_routes as pa_mod
    import app.modules.teachers.routes as tp_mod
    monkeypatch.setattr(ap_mod, "PHOTOS_DIR", str(photos_dir))
    monkeypatch.setattr(tp_mod, "PHOTOS_DIR", str(photos_dir))
    monkeypatch.setattr(pa_mod, "PHOTOS_DIR", str(photos_dir))
    monkeypatch.setattr(pdf_mod, "PHOTOS_DIR", str(photos_dir))
    from app.database.schema import get_db_connection, set_setting
    from app.core.geo_helper import SUBDIVISION_DETAILS
    from app.services.pdf.legacy_adapter import build_attendance_register_pdf
    from app.core.security import hash_password
    from app.services.domain import promote_students_batch

    # Ensure Test OTP works when enabled (without leaking to clients!)
    monkeypatch.setenv("ALLOW_TEST_OTP", "true")
    monkeypatch.setenv("TEST_OTP_CODE", "123456")

    # 8.1 Simultaneous Multi-Role Sessions in Same Browser + Role-Scoped Logout
    multi = app.test_client()
    # Seed a teacher and student directly first
    conn = get_db_connection(str(db_file))
    cur_t = conn.execute(
        """
        INSERT INTO teachers (username, password_hash, full_name, email, phone, subject,
            can_add_student, can_edit_student, can_update_fees, status, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, 1, 1, 1, 'Active', '2026-05-01', '2026-05-01')
        """,
        ("t_v4", hash_password("Teacher@123"), "RAMESH SIR", "t_v4@example.com", "9876543210", "Physics"),
    )
    t_id = int(cur_t.lastrowid)
    cur_s1 = conn.execute(
        """
        INSERT INTO students (username, password_hash, name, father_name, gender, phone, email,
            school_class, batch, academic_session, admission_number, roll_number, admission_date,
            monthly_fee, status, created_at, updated_at)
        VALUES (?, ?, ?, ?, 'Male', '9111122222', 'zoya@example.com',
            'Class 9', 'Morning', '2026-27', '26101', '1', '2026-04-02',
            1000, 'Active', '2026-04-02', '2026-04-02')
        """,
        ("zoya_v4", hash_password("Student@123"), "ZOYA KHAN", "FATHER Z"),
    )
    s1_id = int(cur_s1.lastrowid)
    cur_s2 = conn.execute(
        """
        INSERT INTO students (username, password_hash, name, father_name, gender, phone, email,
            school_class, batch, academic_session, admission_number, roll_number, admission_date,
            monthly_fee, status, created_at, updated_at)
        VALUES (?, ?, ?, ?, 'Male', '9111133333', 'aarav_v4@example.com',
            'Class 9', 'Morning', '2026-27', '26102', '2', '2026-04-03',
            1000, 'Active', '2026-04-03', '2026-04-03')
        """,
        ("aarav_v4", hash_password("Student@123"), "AARAV KUMAR", "FATHER A"),
    )
    s2_id = int(cur_s2.lastrowid)
    conn.commit()
    conn.close()

    # Sign into ALL 4 roles on the SAME browser client simultaneously!
    assert multi.post("/", data={"role": "admin", "username": "seedadmin", "password": "SeedPass@123"}).status_code == 302
    assert multi.post("/", data={"role": "teacher", "username": "t_v4", "password": "Teacher@123"}).status_code == 302
    assert multi.post("/", data={"role": "student", "username": "zoya_v4", "password": "Student@123"}).status_code == 302
    assert multi.post("/developer/login", data={"username": "seeddev", "password": "DevPass@123"}).status_code == 302

    # All 4 portals respond 200 simultaneously in the same browser!
    assert multi.get("/admin/dashboard").status_code == 200
    assert multi.get("/teacher/dashboard").status_code == 200
    assert multi.get("/student/dashboard").status_code == 200
    assert multi.get("/coder/dashboard").status_code == 200

    # Role-scoped logout logs out ONLY Teacher while Admin & Student stay active!
    assert multi.get("/logout?role=teacher").status_code == 302
    assert multi.get("/teacher/dashboard").status_code == 302
    assert multi.get("/admin/dashboard").status_code == 200
    assert multi.get("/student/dashboard").status_code == 200

    # 8.2 True Wall-Clock 10-Min Idle Expiry & 2-Min Heartbeat
    hb = multi.post("/api/session/heartbeat", json={"role": "admin", "active": True})
    assert hb.status_code == 200 and hb.get_json()["ok"] is True and hb.get_json()["remaining_seconds"] >= 590
    with multi.session_transaction() as sess:
        sess["admin_last_activity"] = time.time() - 700
    expired_r = multi.get("/admin/dashboard")
    assert expired_r.status_code == 302  # Expired after > 10 min wall-clock inactivity!

    # 8.3 Real Multi-Device Takeover Prompt ONLY When Active (<= 10m), NOT When Expired!
    dev_a = app.test_client()
    dev_b = app.test_client()
    assert dev_a.post("/", data={"role": "admin", "username": "seedadmin", "password": "SeedPass@123"}).status_code == 302
    # Device B immediately tries to log in -> MUST trigger takeover modal!
    tk_r = dev_b.post("/", data={"role": "admin", "username": "seedadmin", "password": "SeedPass@123"}, follow_redirects=True)
    assert tk_r.status_code == 200 and b"Account Already Active Elsewhere" in tk_r.data
    # Age Device A's DB active_session_last_seen past 10 minutes -> Device B logs in directly WITHOUT takeover!
    conn = get_db_connection(str(db_file))
    conn.execute("UPDATE admins SET active_session_last_seen = ? WHERE username='seedadmin'", (time.time() - 700,))
    conn.commit()
    conn.close()
    direct_r = dev_b.post("/", data={"role": "admin", "username": "seedadmin", "password": "SeedPass@123"})
    assert direct_r.status_code == 302 and "/admin/dashboard" in (direct_r.headers.get("Location") or "")

    # 8.4 Unique Auto Admission No (Locked for Teacher; Availability Checked for Admin) & Unique Roll No
    t_client = app.test_client()
    assert t_client.post("/", data={"role": "teacher", "username": "t_v4", "password": "Teacher@123"}).status_code == 302
    # Teacher tries to force a custom admission_number='99999' -> backend MUST ignore it & auto-generate unique adm no!
    assert t_client.post("/teacher/students/new", data={
        "name": "MANISH SINGH", "username": "manish_v4", "password": "Student@123",
        "school_class": "Class 9", "batch": "Morning", "admission_number": "99999",
        "address_line": "Main Road", "postal_code": "851111",
    }).status_code == 302
    conn = get_db_connection(str(db_file))
    m_row = dict(conn.execute("SELECT * FROM students WHERE username='manish_v4'").fetchone())
    conn.close()
    assert m_row["admission_number"] != "99999" and m_row["admission_number"] not in ("26101", "26102")
    assert m_row["roll_number"] == "3"  # Next available unique roll in Class 9 / Morning!

    # Teacher updating roll_number to duplicate '1' MUST be rejected; unique '15' succeeds
    dup_roll = t_client.post(f"/teacher/students/{m_row['id']}", data={"action": "update_roll", "roll_number": "1"}, follow_redirects=True)
    assert b"already assigned" in dup_roll.data.lower()
    ok_roll = t_client.post(f"/teacher/students/{m_row['id']}", data={"action": "update_roll", "roll_number": "15"}, follow_redirects=True)
    assert b"updated" in ok_roll.data.lower()

    # Admin live availability API checks admission_number & roll_number
    chk_dup = dev_b.get("/api/student/check-availability?admission_number=26101").get_json()
    assert chk_dup["ok"] is True and chk_dup["admission_available"] is False
    chk_ok = dev_b.get("/api/student/check-availability?admission_number=26999").get_json()
    assert chk_ok["ok"] is True and chk_ok["admission_available"] is True

    # 8.5 April-Only Alphabetical Roll Sorting vs Mid-Session Promotion
    conn = get_db_connection(str(db_file))
    # Promote Zoya (roll 1) & Aarav (roll 2) from Class 9 to Class 10 WITH alphabetical_roll=True (April)
    cnt_p = promote_students_batch(conn, [s1_id, s2_id], "Class 10", "Morning", "2026-27", alphabetical_roll=True)
    assert cnt_p == 2
    r_aarav = conn.execute("SELECT roll_number FROM students WHERE id=?", (s2_id,)).fetchone()["roll_number"]
    r_zoya = conn.execute("SELECT roll_number FROM students WHERE id=?", (s1_id,)).fetchone()["roll_number"]
    assert r_aarav == "1" and r_zoya == "2"  # Alphabetical A -> Z!
    # Mid-session promotion (alphabetical_roll=False) for Manish gets next available roll '3' without reshuffling Aarav/Zoya
    cnt_m = promote_students_batch(conn, [int(m_row["id"])], "Class 10", "Morning", "2026-27", alphabetical_roll=False)
    assert cnt_m == 1
    r_manish = conn.execute("SELECT roll_number FROM students WHERE id=?", (int(m_row["id"]),)).fetchone()["roll_number"]
    assert r_manish == "3"
    conn.close()

    # 8.6 Combined Cross-Year Multi-Month Fee Payment (Dec 2026 + Jan 2027) -> Single Receipt + Zero Disk Files
    comb_r = dev_b.post("/admin/fees", data={
        "action_type": "save",
        "student_id": str(s2_id),
        "fee_year": "2026",
        "amount_mode": "combined",
        "tuition_fee": "2500",
        "bus_fee": "0",
        "payment_mode": "UPI",
        "months[]": ["December 2026", "January 2027"],
    })
    assert comb_r.status_code == 302
    assert list(office_dir.glob("*.pdf")) == []  # ZERO office PDFs written to disk!

    conn = get_db_connection(str(db_file))
    comb_rows = [dict(r) for r in conn.execute("SELECT * FROM fees WHERE student_id=? ORDER BY id ASC", (s2_id,)).fetchall()]
    conn.close()
    assert len(comb_rows) == 2
    assert comb_rows[0]["receipt_no"] == comb_rows[1]["receipt_no"]  # SINGLE receipt linked to BOTH months!
    assert "December 2026" in comb_rows[0]["covered_months"] and "January 2027" in comb_rows[0]["covered_months"]
    assert round(sum(float(r["amount"]) for r in comb_rows), 2) == 2500.0  # Allocated without double counting!
    comb_fee_id = int(comb_rows[0]["id"])

    # 8.7 Strict Signature Routing: Principal Sig ONLY on Admit/Result/ID Card; Collector Sig ONLY on Own Fee Receipts!
    from PIL import Image
    from app.config.settings import PHOTOS_DIR

    sig_img = Image.new("RGB", (120, 40), (15, 70, 140))
    p_sig_buf = io.BytesIO()
    sig_img.save(p_sig_buf, format="PNG")
    p_sig_buf.seek(0)
    # Upload Principal Signature (Admin has NO personal collector signature yet!)
    assert dev_b.post("/admin/profile", data={
        "action": "upload_signature",
        "principal_signature": (p_sig_buf, "principal_sig.png"),
    }, content_type="multipart/form-data").status_code == 302

    # Admin-collected Fee Receipt MUST NOT embed Principal Signature (/Im2 must NOT appear!)
    adm_rcpt_pdf = dev_b.get(f"/admin/fees/receipt/{comb_fee_id}?layout=1up")
    assert adm_rcpt_pdf.status_code == 200 and b"/Im2" not in adm_rcpt_pdf.data
    assert b"December 2026" in adm_rcpt_pdf.data and b"January 2027" in adm_rcpt_pdf.data

    # Combined Student+Office PDF on 1 A4 sheet works on demand
    both_pdf = dev_b.get(f"/admin/fees/receipt/{comb_fee_id}?copy=both")
    assert both_pdf.status_code == 200 and b"STUDENT COPY" in both_pdf.data and b"OFFICE COPY" in both_pdf.data

    # Attendance Register PDF MUST NOT embed Principal Signature (/Im2 must NOT appear!)
    att_pdf = build_attendance_register_pdf(
        "2026-05-01",
        "Class 10",
        "Morning",
        [{"id": s2_id, "roll_number": "1", "name": "AARAV KUMAR", "admission_number": "26102"}],
        {s2_id: "Present"},
    )
    assert att_pdf.startswith(b"%PDF-1.4") and b"/Im2" not in att_pdf

    # Student ID Card (Single & Batch) MUST embed Principal Signature!
    id_single = dev_b.get(f"/admin/students/{s2_id}/id-card")
    assert id_single.status_code == 200 and b"Principal Signature" in id_single.data
    id_batch = dev_b.get("/admin/id-cards/print?scope=all")
    assert id_batch.status_code == 200 and b"Principal Sig" in id_batch.data

    # Teacher uploads their OWN personal Collector Signature & collects a fee -> Receipt MUST embed Teacher's /Im2!
    t_sig_buf = io.BytesIO()
    sig_img.save(t_sig_buf, format="PNG")
    t_sig_buf.seek(0)
    assert t_client.post("/teacher/profile", data={
        "action": "upload_signature",
        "teacher_signature": (t_sig_buf, "teacher_sig.png"),
    }, content_type="multipart/form-data").status_code == 302
    assert t_client.post("/teacher/fees", data={
        "action_type": "save", "student_id": str(s1_id), "fee_year": "2026",
        "amount_mode": "combined", "tuition_fee": "1200", "bus_fee": "0",
        "payment_mode": "Cash", "months[]": ["February 2027"],
    }).status_code == 302
    conn = get_db_connection(str(db_file))
    t_fee = conn.execute("SELECT id FROM fees WHERE student_id=? ORDER BY id DESC LIMIT 1", (s1_id,)).fetchone()
    conn.close()
    t_rcpt_pdf = t_client.get(f"/teacher/fees/receipt/{t_fee['id']}?layout=1up")
    assert t_rcpt_pdf.status_code == 200 and b"/Im2" in t_rcpt_pdf.data

    # 8.8 Authentic Begusarai / Bachhwara / Bhagwanpur India Post Hierarchy (No 'Pali' village as PO)
    teghra_pos = SUBDIVISION_DETAILS["Teghra"]["block_post_offices"]
    assert "Bachhwara" in teghra_pos and "Rani" in teghra_pos["Bachhwara"] and "Godhna" in teghra_pos["Bachhwara"]
    assert "Bhagwanpur" in teghra_pos and "Lakhanpur" in teghra_pos["Bhagwanpur"] and "Palidih" in teghra_pos["Bhagwanpur"]
    all_po_lower = {po.lower() for po in SUBDIVISION_DETAILS["Teghra"]["post_offices"]}
    assert "pali" not in all_po_lower

    # 8.9 Modern Landing Page Login Card, Active OTP Inputs & Guest Exam CTA
    home_html = app.test_client().get("/").data.decode("utf-8", errors="ignore")
    assert "auth-login-card" in home_html
    assert "guest_exam" in home_html or "/mocktest/guest" in home_html
    assert 'id="recOtp"' in home_html and 'id="rstOtp"' in home_html
    # Enable mandatory reg OTP -> verify red-locked submit button renders on registration forms
    set_setting("require_reg_otp", "1", updated_by="Test")
    reg_s_html = app.test_client().get("/register/student").data.decode("utf-8", errors="ignore")
    reg_t_html = app.test_client().get("/register/teacher").data.decode("utf-8", errors="ignore")
    assert "as-btn-otp-locked" in reg_s_html and 'id="asRegOtpInput"' in reg_s_html
    assert "as-btn-otp-locked" in reg_t_html and 'id="asTchrOtpInput"' in reg_t_html

    # 8.10 Removed Android Mobile API v1 (must return 404)
    api_c = app.test_client()
    assert api_c.post("/api/v1/auth/login", json={"role": "coder", "username": "seeddev", "password": "DevPass@123"}).status_code == 404
    assert api_c.get("/api/v1/coder/dashboard").status_code == 404
    return
    c_logs = api_c.get("/api/v1/coder/logs?kind=app&lines=20", headers=coder_hdr).get_json()
    assert c_logs["ok"] is True

    # Mobile Account Recovery & Password Reset (accepts Test OTP when enabled; never leaks code!)
    rec_s = api_c.post("/api/v1/auth/recover-id/search", json={"role": "student", "query": "zoya@example.com"}).get_json()
    assert rec_s["ok"] is True and "123456" not in str(rec_s)
    rec_v = api_c.post("/api/v1/auth/recover-id/verify", json={
        "role": "student", "query": "zoya@example.com", "target": rec_s["data"]["target"], "otp": "123456"
    }).get_json()
    assert rec_v["ok"] is True and rec_v["data"]["username"] == "zoya_v4"

    rst_s = api_c.post("/api/v1/auth/reset-password/search", json={"role": "student", "identifier": "zoya_v4"}).get_json()
    assert rst_s["ok"] is True
    rst_c = api_c.post("/api/v1/auth/reset-password/confirm", json={
        "role": "student", "identifier": "zoya_v4", "target": rst_s["data"]["target"],
        "otp": "123456", "new_password": "NewStudent@2027"
    }).get_json()
    assert rst_c["ok"] is True
    s_relogin = api_c.post("/api/v1/auth/login", json={
        "role": "student", "username": "zoya_v4", "password": "NewStudent@2027", "device_id": "android-stu-1"
    }).get_json()
    assert s_relogin["ok"] is True







# ------------------------------------------------------------------------------
# Online Mock Tests — Canonical CBT Engine, Pre-Seeded Bilingual Papers, Pause/Resume & Results
# ------------------------------------------------------------------------------
def test_online_mock_tests_end_to_end(test_env):
    import time as _time
    app, db_file, _ = test_env
    from app.database.schema import get_db_connection
    from app.core.security import hash_password

    # 1. Verify pre-seeded BSSC bilingual papers exist in dedicated Exam DB `mock_tests`
    from exam_system.database.connection import get_exam_db_connection
    econn = get_exam_db_connection(reuse_request=False)
    seeded = econn.execute("SELECT slug, total_questions, allow_pause, allow_resume FROM mock_tests ORDER BY slug").fetchall()
    econn.close()
    slugs = {r["slug"]: r["total_questions"] for r in seeded}
    conn = get_db_connection()
    assert slugs.get("bssc-steno-2026-shift-1") == 150
    assert slugs.get("bssc-steno-2026-shift-2") == 150
    assert slugs.get("bssc-cgl-set-295-platform") == 150

    # Create a Teacher (with mock test permission) and a Student for role testing
    conn.execute(
        "INSERT INTO teachers (username, password_hash, full_name, subject, status, can_manage_exams, can_manage_mock_tests) VALUES (?, ?, ?, ?, 'Active', 1, 1)",
        ("mockteacher", hash_password("Teach@123"), "Mock Faculty", "Maths"),
    )
    conn.execute(
        "INSERT INTO students (username, password_hash, name, phone, school_class, batch, admission_number, status) VALUES (?, ?, ?, ?, 'Competitive', 'Morning', '00999', 'Active')",
        ("mockstudent", hash_password("Stu@123"), "Aarav Kumar", "9876543210"),
    )
    conn.commit()
    conn.close()

    client = app.test_client()

    # 2. Public catalog is accessible without login
    pub = client.get("/mocktest/public")
    assert pub.status_code == 200
    assert b"BSSC Stenographer 2026" in pub.data

    # 3. Admin logs in, creates questions and a published mock test via canonical API
    r = client.post("/login", data={"role": "admin", "username": "seedadmin", "password": "SeedPass@123"}, follow_redirects=True)
    assert r.status_code == 200

    q1 = client.post(
        "/mocktest/api/questions",
        json={
            "question_type": "single_mcq",
            "question_text_en": "Capital of Bihar?",
            "question_text_hi": "बिहार की राजधानी?",
            "subject": "GK",
            "difficulty": "easy",
            "explanation_en": "Patna is the capital.",
            "options": [
                {"option_key": "A", "option_text_en": "Patna", "is_correct": True},
                {"option_key": "B", "option_text_en": "Gaya", "is_correct": False},
                {"option_key": "C", "option_text_en": "Ara", "is_correct": False},
                {"option_key": "D", "option_text_en": "Siwan", "is_correct": False},
            ],
        },
    ).get_json()
    q2 = client.post(
        "/mocktest/api/questions",
        json={
            "question_type": "single_mcq",
            "question_text_en": "2 + 2 = ?",
            "subject": "Maths",
            "difficulty": "easy",
            "options": [
                {"option_key": "A", "option_text_en": "3", "is_correct": False},
                {"option_key": "B", "option_text_en": "4", "is_correct": True},
                {"option_key": "C", "option_text_en": "5", "is_correct": False},
                {"option_key": "D", "option_text_en": "6", "is_correct": False},
            ],
        },
    ).get_json()
    assert q1["ok"] and q2["ok"]

    t_resp = client.post(
        "/mocktest/api/tests",
        json={
            "title": "Quick GK & Maths Quiz",
            "subject": "General",
            "duration_mins": 15,
            "default_pos_marks": 4,
            "default_neg_marks": 1,
            "negative_marking_enabled": True,
            "allow_pause": True,
            "allow_resume": True,
            "status": "published",
            "question_ids": [q1["data"]["id"], q2["data"]["id"]],
        },
    ).get_json()
    assert t_resp["ok"]
    test_id = t_resp["data"]["id"]

    # 4. Teacher logs in and can access canonical management console
    client.get("/logout")
    r = client.post("/login", data={"role": "teacher", "username": "mockteacher", "password": "Teach@123"}, follow_redirects=True)
    assert r.status_code == 200
    assert client.get("/mocktest/manage").status_code == 200

    # 5. Student starts test, answers Q1, pauses -> timer freezes on server -> resumes -> answers Q2 -> submits
    client.get("/logout")
    r = client.post("/login", data={"role": "student", "username": "mockstudent", "password": "Stu@123"}, follow_redirects=True)
    assert r.status_code == 200

    start = client.post(f"/mocktest/api/tests/{test_id}/start", json={}).get_json()
    assert start["ok"]
    uid = start["data"]["attempt_uid"]
    tab_tok = start["data"]["tab_token"]

    ans1 = client.post(
        f"/mocktest/api/attempts/{uid}/answer",
        json={"question_id": q1["data"]["id"], "selected_options": ["A"], "current_question_index": 0, "tab_token": tab_tok},
    ).get_json()
    assert ans1["ok"] and ans1["data"]["status"] == "answered"

    paused = client.post(
        f"/mocktest/api/attempts/{uid}/pause",
        json={"current_question_index": 1, "current_question_id": q1["data"]["id"], "tab_token": tab_tok},
    ).get_json()
    assert paused["ok"] and paused["data"]["status"] == "paused"
    saved_rem = paused["data"]["remaining_sec"]
    _time.sleep(1.2)

    # Refreshing while paused keeps attempt paused with exact server remaining_sec
    st_paused = client.get(f"/mocktest/api/attempts/{uid}/state").get_json()
    assert st_paused["ok"] and st_paused["data"]["status"] == "paused"
    assert st_paused["data"]["remaining_sec"] == saved_rem
    assert st_paused["data"]["current_question_index"] == 1

    # Resume restores exact server remaining_sec
    resumed = client.post(f"/mocktest/api/attempts/{uid}/resume", json={}).get_json()
    assert resumed["ok"] and resumed["data"]["status"] == "in_progress"
    assert abs(resumed["data"]["remaining_sec"] - saved_rem) <= 1
    new_tok = resumed["data"]["tab_token"]

    ans2 = client.post(
        f"/mocktest/api/attempts/{uid}/answer",
        json={"question_id": q2["data"]["id"], "selected_options": ["B"], "current_question_index": 1, "tab_token": new_tok},
    ).get_json()
    assert ans2["ok"]

    sub = client.post(
        f"/mocktest/api/attempts/{uid}/submit",
        json={"auto_submitted": False, "tab_token": new_tok},
    ).get_json()
    assert sub["ok"] and sub["data"]["total_score"] == 8.0

    # Result page and student dashboard render cleanly
    assert client.get(f"/mocktest/result/{uid}").status_code == 200
    hub = client.get("/mocktest/student")
    assert hub.status_code == 200 and b"Quick GK" in hub.data
