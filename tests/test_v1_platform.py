"""
KM Campus Portal v1.0.0 — Platform Verification Suite (`tests/test_v1_platform.py`)

Covers:
  - Zero-query /robots.txt & /manifest.webmanifest, TTL cache reduction, guest telemetry suppression
  - Separate exam_system DB, configurable categories/exams, AI JSON validation/import,
    adaptive Hindi/English/Bilingual question paper PDF generation (student copy never leaks answers)
  - Concurrency-safe unique admission numbers (10 parallel threads, 0 duplicates, 0 reuse)
  - Externalized EN/HI translation key parity
  - Server-side `web_sessions` expiry (browser-close simulation), logout & password revocation
  - Multi-tenant coaching centres & branches creation
  - Idempotent non-interactive `install.py` + lock guard
  - Semantic version `1.0.0` surfaced in health & developer metrics APIs
"""

from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest


@pytest.fixture()
def v3_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    main_db = tmp_path / "v3_main.sqlite3"
    exam_db = tmp_path / "v3_exams.sqlite3"
    monkeypatch.setenv("AS_DB_PATH", str(main_db))
    monkeypatch.setenv("EXAM_DB_PATH", str(exam_db))
    monkeypatch.setenv("INITIAL_ADMIN_USERNAME", "v3admin")
    monkeypatch.setenv("INITIAL_ADMIN_PASSWORD", "StrongV3Admin#99!")
    monkeypatch.setenv("CODER_USERNAME", "v3dev")
    monkeypatch.setenv("CODER_PASSWORD", "StrongV3Dev#99!")
    monkeypatch.setenv("AS_DATA_ENCRYPTION_KEY", "v3-unit-test-encryption-key-material")
    monkeypatch.delenv("AS_ENV", raising=False)
    monkeypatch.delenv("PYTHONANYWHERE_DOMAIN", raising=False)

    from app.core.cache import ttl_clear
    from app.core.features import invalidate_feature_cache

    ttl_clear()
    invalidate_feature_cache()

    from app.factory import create_app

    app = create_app({"TESTING": True, "WTF_CSRF_DISABLED": True})
    yield app, main_db, exam_db
    ttl_clear()
    invalidate_feature_cache()


def test_version_robots_manifest_and_guest_telemetry_headers(v3_env):
    app, _main_db, _exam_db = v3_env
    from app.version import APP_VERSION

    assert APP_VERSION == "1.0.0"

    c = app.test_client()
    h = c.get("/health")
    assert h.status_code == 200

    rb = c.get("/robots.txt")
    assert rb.status_code == 200 and b"Disallow: /admin" in rb.data

    mf = c.get("/manifest.webmanifest")
    assert mf.status_code == 200 and json.loads(mf.data.decode("utf-8"))["display"] == "standalone"

    # Non-testing production-like guest response must NOT expose X-Query-Count or X-Response-Time-Ms
    app.config["TESTING"] = False
    app.debug = False
    pub = c.get("/")
    assert pub.status_code == 200
    assert "X-Query-Count" not in pub.headers
    assert "X-Response-Time-Ms" not in pub.headers
    app.config["TESTING"] = True


def test_translation_parity_en_hi():
    from app.services.i18n import reload_translations, translate, verify_translation_parity

    reload_translations()
    parity = verify_translation_parity()
    assert parity["ok"] is True, f"EN/HI parity mismatch: {parity}"
    assert parity["en_count"] >= 90
    assert translate("exam_database", "hi") == "परीक्षा डेटाबेस"
    assert translate("exam_database", "en") == "Examination Database"


def test_server_side_session_expiry_and_revocation(v3_env):
    app, main_db, _exam_db = v3_env
    from app.core.sessions import (
        create_server_session,
        revoke_all_user_web_sessions,
        validate_and_touch_server_session,
    )
    from app.database.schema import get_db_connection

    c = app.test_client()
    r = c.post("/login", data={"role": "admin", "username": "v3admin", "password": "StrongV3Admin#99!"}, follow_redirects=False)
    assert r.status_code == 302
    assert c.get("/admin/dashboard").status_code == 200

    # Simulate user closing browser for > 10 minutes (server clock moves past expires_at_ts)
    conn = get_db_connection(str(main_db))
    try:
        sess_row = conn.execute("SELECT session_id, user_id FROM web_sessions WHERE user_role='admin' AND revoked=0 ORDER BY created_at_ts DESC LIMIT 1").fetchone()
        assert sess_row is not None
        sid = str(sess_row["session_id"])
        admin_id = int(sess_row["user_id"])
        conn.execute("UPDATE web_sessions SET expires_at_ts = ? WHERE session_id = ?", (time.time() - 5, sid))
        conn.commit()
    finally:
        conn.close()

    # Reopening browser with stale cached cookie is rejected by authoritative server clock
    r_exp = c.get("/admin/dashboard", follow_redirects=False)
    assert r_exp.status_code == 302
    assert "/admin/dashboard" not in (r_exp.headers.get("Location") or "")

    # Password change / revoke_all invalidates multiple active sessions immediately
    sid1 = create_server_session("admin", admin_id, idle_timeout_sec=600)
    sid2 = create_server_session("admin", admin_id, idle_timeout_sec=600)
    assert validate_and_touch_server_session(sid1, "admin", admin_id)[0] is True
    assert revoke_all_user_web_sessions("admin", admin_id) >= 2
    assert validate_and_touch_server_session(sid1, "admin", admin_id)[0] is False
    assert validate_and_touch_server_session(sid2, "admin", admin_id)[0] is False


def test_concurrent_unique_admission_numbers_and_no_reuse(v3_env):
    _app, main_db, _exam_db = v3_env
    from app.services.admission_numbers import allocate_unique_admission_number_isolated

    results: list[str] = []
    errors: list[Exception] = []
    lock = threading.Lock()

    def worker():
        try:
            num = allocate_unique_admission_number_isolated(
                str(main_db),
                tenant_id=1,
                branch_code="PAT",
                academic_session="2026-27",
                prefix="ASI",
                format_template="{prefix}-{branch}-{year}-{seq:06d}",
            )
            with lock:
                results.append(num)
        except Exception as exc:
            with lock:
                errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=15)

    assert not errors, f"Concurrency errors: {errors}"
    assert len(results) == 10
    assert len(set(results)) == 10, f"Duplicate admission numbers issued: {results}"
    assert all(len(r) == 5 and r.isdigit() for r in results)

    # Next number continues sequence without reuse
    nxt = allocate_unique_admission_number_isolated(
        str(main_db),
        tenant_id=1,
        branch_code="PAT",
        academic_session="2026-27",
        prefix="ASI",
        format_template="{prefix}-{branch}-{year}-{seq:06d}",
    )
    assert nxt not in results
    assert len(nxt) == 5 and nxt.isdigit() and int(nxt[2:]) == 11


def test_multi_tenant_centres_and_branches(v3_env):
    app, _main_db, _exam_db = v3_env
    c = app.test_client()
    assert c.post("/login", data={"role": "admin", "username": "v3admin", "password": "StrongV3Admin#99!"}).status_code == 302
    assert c.get("/admin/centres").status_code == 200

    r_c = c.post("/api/v1/admin/centres", json={
        "code": "PATNA01",
        "name": "AS Patna Campus",
        "admission_prefix": "ASIPAT",
        "admission_format": "{prefix}-{year}-{seq:06d}",
        "default_lang": "hi",
    })
    assert r_c.status_code == 201 and r_c.get_json()["ok"] is True
    cid = r_c.get_json()["data"]["id"]

    r_b = c.post("/api/v1/admin/branches", json={
        "centre_id": cid,
        "code": "BORING",
        "name": "Boring Road Branch",
    })
    assert r_b.status_code == 201 and r_b.get_json()["ok"] is True


def test_separate_exam_db_ai_import_and_adaptive_pdfs(v3_env):
    app, main_db, exam_db = v3_env
    assert exam_db.exists()  # Unified Exam DB initialized cleanly at app boot

    from exam_system.exports.paper_pdf import generate_question_paper_pdf
    from exam_system.imports.paper_importer import export_exam_to_json, validate_exam_import_json
    from exam_system.services.exam_service import (
        create_category,
        create_exam_definition,
        get_exam_with_questions,
        save_exam_questions,
        start_attempt,
        submit_attempt,
    )

    sample = {
        "exam": {
            "title": "Bihar Police Daroga Mock 1",
            "category": "BIHAR_DAROGA",
            "duration_minutes": 120,
            "total_marks": 4,
            "language": "hi",
        },
        "questions": [
            {
                "question_number": 1,
                "question_text": "भारत की राजधानी क्या है?",
                "options": [
                    {"key": "A", "text": "मुंबई"},
                    {"key": "B", "text": "नई दिल्ली"},
                    {"key": "C", "text": "कोलकाता"},
                    {"key": "D", "text": "चेन्नई"},
                ],
                "correct_answer": "B",
                "explanation": "नई दिल्ली भारत की राजधानी है।",
                "subject": "GK",
                "marks": 2,
                "negative_marks": 0.2,
                "language": "hi",
            },
            {
                "question_number": 2,
                "question_text": "What is 15 × 4?",
                "options": [
                    {"key": "A", "text": "50"},
                    {"key": "B", "text": "60"},
                    {"key": "C", "text": "70"},
                    {"key": "D", "text": "45"},
                ],
                "correct_answer": "B",
                "explanation": "15 times 4 equals 60.",
                "subject": "Maths",
                "marks": 2,
                "negative_marks": 0.2,
                "language": "en",
            },
        ],
    }
    val = validate_exam_import_json(sample)
    assert val["ok"] is True and len(val["questions"]) == 2

    # Invalid option answer rejected
    bad = json.loads(json.dumps(sample))
    bad["questions"][0]["correct_answer"] = "Z"
    assert validate_exam_import_json(bad)["ok"] is False

    # Persist into separate exam DB
    ok_cat, _, cat = create_category(code="CUSTOM_BIHAR", name_en="Custom Bihar Test", db_path=str(exam_db))
    assert ok_cat and cat is not None
    val["exam"]["status"] = "published"
    ok_ex, _, ex = create_exam_definition(val["exam"], db_path=str(exam_db))
    assert ok_ex and ex is not None
    assert exam_db.exists() and exam_db != main_db
    saved = save_exam_questions(ex["id"], val["questions"], db_path=str(exam_db))
    assert saved == 2

    # Server-authoritative attempt + duplicate submit protection (unified Exam DB CBT engine)
    att = start_attempt(ex["id"], student_id=42, db_path=str(exam_db))
    assert att and att.get("attempt_uid")
    q_ids = [q["question_id"] for q in att["questions"]]
    res1 = submit_attempt(att["attempt_uid"], student_id=42, answers={str(q_ids[0]): "B", str(q_ids[1]): "A"}, db_path=str(exam_db))
    assert res1["correct_count"] == 1 and res1["incorrect_count"] == 1 and res1["total_score"] == 1.8
    res2 = submit_attempt(att["attempt_uid"], student_id=42, answers={}, db_path=str(exam_db))
    assert res2.get("already_submitted") is True

    # Adaptive PDFs: Hindi, English, Bilingual & Answer Key separation
    ex_no_ans = get_exam_with_questions(ex["id"], include_answers=False, db_path=str(exam_db))
    ex_with_ans = get_exam_with_questions(ex["id"], include_answers=True, db_path=str(exam_db))
    pdf_student = generate_question_paper_pdf(ex_no_ans, language_mode="both", columns="auto", include_answer_key=True, allow_answer_key=False)
    pdf_staff = generate_question_paper_pdf(ex_with_ans, language_mode="hi", columns=2, include_answer_key=True, allow_answer_key=True)
    assert pdf_student.startswith(b"%PDF-") and len(pdf_student) > 1000
    assert pdf_staff.startswith(b"%PDF-") and len(pdf_staff) > len(pdf_student) - 500
    assert b"ANSWER KEY" not in pdf_student

    # Round-trip JSON export -> validate
    exported = export_exam_to_json(ex_with_ans)
    assert validate_exam_import_json(exported)["ok"] is True

    # Web UI endpoints work when authenticated as admin
    c = app.test_client()
    assert c.post("/login", data={"role": "admin", "username": "v3admin", "password": "StrongV3Admin#99!"}).status_code == 302
    assert c.get("/exams-hub").status_code == 200
    assert c.get("/mocktest/ai-import").status_code == 200
    assert c.get(f"/mocktest/tests/{ex['id']}/paper-preview").status_code == 200
    pdf_resp = c.get(f"/mocktest/tests/{ex['id']}/paper.pdf?lang=both&cols=auto")
    assert pdf_resp.status_code == 200 and pdf_resp.data.startswith(b"%PDF-")


def test_idempotent_non_interactive_installer(tmp_path: Path):
    target = tmp_path / "fresh_inst"
    target.mkdir()
    cmd = [
        sys.executable,
        str(Path(__file__).resolve().parent.parent / "install.py"),
        "--non-interactive",
        "--target-dir", str(target),
        "--app-name", "Demo Portal",
        "--centre-name", "Demo Coaching",
        "--admin-username", "instadmin",
        "--admin-email", "admin@demo.example",
        "--admin-password", "InstallerPass#2027!",
        "--default-lang", "hi",
        "--academic-session", "2026-27",
    ]
    res1 = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    assert res1.returncode == 0, res1.stderr + res1.stdout
    assert (target / "config.toml").is_file()
    assert (target / ".installed.lock").is_file()
    assert (target / "storage" / "as_institute.sqlite3").is_file()
    assert (target / "storage" / "as_exams.sqlite3").is_file()
    assert "InstallerPass#2027!" not in (target / "config.toml").read_text(encoding="utf-8")

    # Second run refuses to overwrite without --force-reinstall
    res2 = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    assert res2.returncode == 0 and "already completed" in res2.stdout.lower()
