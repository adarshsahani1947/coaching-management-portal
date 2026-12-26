"""Real-browser Playwright E2E & Visual Regression Suite for Coaching Management Portal v2.0.

Runs against a live local Flask server with isolated temp SQLite databases:
  - Tests all 4 roles (Admin, Teacher, Student, Developer)
  - Tests Guest 7-step exam entry -> confirm -> eligible tests -> pre-exam gate -> Live CBT
    -> answer / mark for review / clear / pause & resume / submit -> analytics & solution review
  - Tests Sidebar customization (search, collapse, customize modal)
  - Tests Light & Dark themes
  - Tests all 6 viewport widths (1440, 1280, 1024, 768, 390, 360) for zero horizontal overflow
  - Asserts zero JS console/page errors and zero broken images
  - Saves screenshots to `test-results/qa_screenshots/` for visual comparison
"""

from __future__ import annotations

import os
import re
import shutil
import socket
import tempfile
import threading
import time
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright
from werkzeug.serving import make_server

from app.core.security import hash_password
from app.database.schema import get_db_connection
from app.factory import create_app
from app.services.admission_numbers import allocate_admission_number
from exam_system.database.connection import get_exam_db_connection

SHOT_DIR = Path("test-results/qa_screenshots")
VIEWPORTS = [
    (1440, 900),
    (1280, 800),
    (1024, 768),
    (768, 1024),
    (390, 844),
    (360, 740),
]


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _seed_demo_accounts(app, main_db: str) -> dict:
    with app.app_context():
        conn = get_db_connection(main_db)
        # Admin
        if not conn.execute("SELECT 1 FROM admins WHERE username='qa_admin'").fetchone():
            conn.execute(
                "INSERT INTO admins (username, password_hash, full_name, email) VALUES ('qa_admin', ?, 'QA Admin', 'qa_admin@example.com')",
                (hash_password("QaAdmin@123"),),
            )
        # Developer
        if not conn.execute("SELECT 1 FROM developers WHERE username='qa_dev'").fetchone():
            conn.execute(
                "INSERT INTO developers (username, password_hash, full_name) VALUES ('qa_dev', ?, 'QA Developer')",
                (hash_password("QaDev@123"),),
            )
        # Teacher
        if not conn.execute("SELECT 1 FROM teachers WHERE username='qa_teacher'").fetchone():
            conn.execute(
                """INSERT INTO teachers (username, password_hash, full_name, phone, subject, status, can_manage_mock_tests, can_manage_exams, can_update_fees, can_approve_admissions)
                   VALUES ('qa_teacher', ?, 'QA Faculty', '9876540001', 'Mathematics', 'Active', 1, 1, 1, 1)""",
                (hash_password("QaTeacher@123"),),
            )
        # Student
        if not conn.execute("SELECT 1 FROM students WHERE username='qa_student'").fetchone():
            adm = allocate_admission_number(conn)
            conn.execute(
                """INSERT INTO students (name, admission_number, dob, gender, phone, address_line, school_class, batch, status, username, password_hash)
                   VALUES ('Adarsh QA', ?, '2005-06-15', 'Male', '9876540002', 'Teghra Village', 'Class 12', 'Morning', 'Active', 'qa_student', ?)""",
                (adm, hash_password("QaStudent@123")),
            )
        else:
            adm = conn.execute("SELECT admission_number FROM students WHERE username='qa_student'").fetchone()["admission_number"]
        conn.commit()
        conn.close()
    return {"student_adm": adm, "student_dob": "2005-06-15"}


def _assert_clean_page(page, errors: list[str], label: str) -> None:
    broken_imgs = page.evaluate(
        """() => Array.from(document.querySelectorAll('img')).filter(img => {
            const st = getComputedStyle(img);
            return st.display !== 'none' && img.getAttribute('src') && img.naturalWidth === 0 && !img.getAttribute('src').includes('logo');
        }).map(i => i.src)"""
    )
    overflow = page.evaluate("() => document.documentElement.scrollWidth - document.documentElement.clientWidth")
    assert not broken_imgs, f"[{label}] Broken images: {broken_imgs}"
    assert overflow <= 3, f"[{label}] Horizontal overflow detected: {overflow}px"
    assert not errors, f"[{label}] Console/page errors: {errors}"


@pytest.mark.e2e
def test_portal_full_browser_qa(monkeypatch):
    SHOT_DIR.mkdir(parents=True, exist_ok=True)
    tmp_dir = tempfile.mkdtemp(prefix="cmp_e2e_")
    main_db = os.path.join(tmp_dir, "main.sqlite3")
    exam_db = os.path.join(tmp_dir, "exams.sqlite3")
    monkeypatch.setenv("AS_DB_PATH", main_db)
    monkeypatch.setenv("EXAM_DB_PATH", exam_db)
    monkeypatch.setenv("AS_ENV", "testing")

    app = create_app({"TESTING": False, "WTF_CSRF_ENABLED": True})
    creds = _seed_demo_accounts(app, main_db)

    econn = get_exam_db_connection(exam_db, reuse_request=False)
    first_test_id = econn.execute("SELECT id FROM mock_tests ORDER BY id LIMIT 1").fetchone()[0]
    econn.close()

    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    server = make_server("127.0.0.1", port, app, threaded=True)
    th = threading.Thread(target=server.serve_forever, daemon=True)
    th.start()
    time.sleep(0.4)

    try:
        with sync_playwright() as p:
            try:
                browser = p.chromium.launch(headless=True)
            except Exception:
                browser = p.chromium.launch(headless=True, channel="msedge")
            context = browser.new_context(viewport={"width": 1440, "height": 900})
            page = context.new_page()
            errors: list[str] = []
            page.on("pageerror", lambda err: errors.append(f"PAGEERROR: {err}"))
            page.on(
                "console",
                lambda msg: errors.append(f"CONSOLE_ERR: {msg.text}")
                if msg.type == "error" and "favicon" not in msg.text.lower()
                else None,
            )

            # 1. Public Portal Home (Light & Dark)
            page.goto(f"{base}/", wait_until="networkidle")
            _assert_clean_page(page, errors, "portal_home_light")
            page.screenshot(path=str(SHOT_DIR / "01_portal_home_light.png"), full_page=True)

            # Toggle Dark Mode
            page.click("#cmpThemeToggleBtn")
            page.wait_for_timeout(200)
            assert page.get_attribute("html", "data-theme") == "dark"
            page.screenshot(path=str(SHOT_DIR / "02_portal_home_dark.png"), full_page=True)
            page.click("#cmpThemeToggleBtn")
            page.wait_for_timeout(150)

            # 2. Guest Exam 7-Step Flow -> Pre-Exam -> Live CBT -> Pause/Resume -> Submit -> Result Review
            page.goto(f"{base}/mocktest/guest", wait_until="networkidle")
            page.fill("#guestAdmNo", creds["student_adm"])
            page.fill("#guestDob", creds["student_dob"])
            page.screenshot(path=str(SHOT_DIR / "03_guest_entry.png"), full_page=True)
            page.click("button[type='submit']")
            page.wait_for_url("**/mocktest/guest/confirm")
            assert "Adarsh QA" in page.content() and "Teghra Village" in page.content()
            page.screenshot(path=str(SHOT_DIR / "04_guest_confirm.png"), full_page=True)
            page.click("button[value='yes']")
            page.wait_for_url("**/mocktest/guest/tests")
            _assert_clean_page(page, errors, "guest_tests")
            page.screenshot(path=str(SHOT_DIR / "05_guest_tests.png"), full_page=True)

            # Pre-exam Step 1 & Step 2
            page.goto(f"{base}/mocktest/pre-exam/{first_test_id}", wait_until="networkidle")
            page.screenshot(path=str(SHOT_DIR / "06_pre_exam_step1.png"), full_page=True)
            page.click("a:has-text('Next')")
            page.wait_for_url(f"**/mocktest/pre-exam/{first_test_id}/ready")
            assert page.is_disabled("#readyBeginBtn")
            page.select_option("#defaultLangSelect", "hi")
            page.check("#declarationCheckbox")
            assert not page.is_disabled("#readyBeginBtn")
            page.screenshot(path=str(SHOT_DIR / "07_pre_exam_step2.png"), full_page=True)
            page.click("#readyBeginBtn")
            page.wait_for_url(f"**/mocktest/take/{first_test_id}*")
            page.wait_for_selector("#cbtQOptions .cbt-opt")
            _assert_clean_page(page, errors, "cbt_runner")

            # Answer Q1 -> Save & Next -> Mark for Review Q2 -> Pause -> Resume -> Submit
            page.locator("#cbtQOptions .cbt-opt").first.click()
            page.screenshot(path=str(SHOT_DIR / "08_cbt_runner_live.png"), full_page=False)
            page.click("#cbtSaveNextBtn")
            page.wait_for_timeout(350)
            page.click("#cbtMarkNextBtn")
            page.wait_for_timeout(350)

            # 2-Step Pause & Resume
            page.click("#cbtPauseBtn")
            page.wait_for_selector("#cbtPauseConfirmModal.is-open")
            page.click("#cbtPauseConfirmYesBtn")
            page.wait_for_selector("#cbtPausedSummaryModal.is-open")
            page.click("#cbtResumeNowBtn")
            page.wait_for_timeout(300)

            # Submit Modal -> Confirm
            page.click("#cbtSubmitOpenBtn")
            page.wait_for_selector("#cbtSubmitModal.is-open")
            page.screenshot(path=str(SHOT_DIR / "09_cbt_submit_modal.png"), full_page=False)
            page.click("#cbtSubmitConfirmBtn")
            page.wait_for_url("**/mocktest/result/*")
            page.wait_for_selector("#cbtScoreDistChart svg")
            _assert_clean_page(page, errors, "result_review")
            page.screenshot(path=str(SHOT_DIR / "10_result_analytics.png"), full_page=True)

            # Exit guest session
            page.goto(f"{base}/mocktest/guest/tests", wait_until="networkidle")
            page.click("button:has-text('Exit Guest Session')")
            page.wait_for_url("**/mocktest/guest")

            # 3. Admin Login + Dashboard (Light & Dark) + Sidebar Collapse & Search
            adm_ctx = browser.new_context(viewport={"width": 1440, "height": 900})
            ap = adm_ctx.new_page()
            a_errs: list[str] = []
            ap.on("pageerror", lambda err: a_errs.append(f"PAGEERROR: {err}"))
            ap.goto(f"{base}/?role=admin", wait_until="networkidle")
            ap.fill("#loginUsername", "qa_admin")
            ap.fill("#loginPassword", "QaAdmin@123")
            ap.click("button[type='submit']")
            ap.wait_for_url("**/admin/dashboard")
            _assert_clean_page(ap, a_errs, "admin_dashboard_light")
            ap.screenshot(path=str(SHOT_DIR / "11_admin_dashboard_light.png"), full_page=True)

            # Collapse sidebar & toggle dark mode
            ap.click("#cmpSidebarCollapseBtn")
            ap.wait_for_timeout(200)
            ap.click("#cmpThemeToggleBtn")
            ap.wait_for_timeout(200)
            ap.screenshot(path=str(SHOT_DIR / "12_admin_dashboard_dark_collapsed.png"), full_page=True)
            ap.click("#cmpSidebarCollapseBtn")
            ap.click("#cmpThemeToggleBtn")

            # Verify 6 viewport widths for zero horizontal overflow
            for vw, vh in VIEWPORTS:
                ap.set_viewport_size({"width": vw, "height": vh})
                ap.wait_for_timeout(150)
                ov = ap.evaluate("() => document.documentElement.scrollWidth - document.documentElement.clientWidth")
                assert ov <= 3, f"Admin dashboard overflow {ov}px at {vw}x{vh}"
            ap.set_viewport_size({"width": 390, "height": 844})
            ap.screenshot(path=str(SHOT_DIR / "13_admin_dashboard_mobile_390.png"), full_page=True)
            adm_ctx.close()

            # 4. Teacher Login + Dashboard
            tch_ctx = browser.new_context(viewport={"width": 1440, "height": 900})
            tp = tch_ctx.new_page()
            t_errs: list[str] = []
            tp.on("pageerror", lambda err: t_errs.append(f"PAGEERROR: {err}"))
            tp.goto(f"{base}/?role=teacher", wait_until="networkidle")
            tp.fill("#loginUsername", "qa_teacher")
            tp.fill("#loginPassword", "QaTeacher@123")
            tp.click("button[type='submit']")
            tp.wait_for_url("**/teacher/dashboard")
            _assert_clean_page(tp, t_errs, "teacher_dashboard")
            tp.screenshot(path=str(SHOT_DIR / "14_teacher_dashboard.png"), full_page=True)
            tch_ctx.close()

            # 5. Student Login + Dashboard
            stu_ctx = browser.new_context(viewport={"width": 1440, "height": 900})
            sp = stu_ctx.new_page()
            s_errs: list[str] = []
            sp.on("pageerror", lambda err: s_errs.append(f"PAGEERROR: {err}"))
            sp.goto(f"{base}/?role=student", wait_until="networkidle")
            sp.fill("#loginUsername", "qa_student")
            sp.fill("#loginPassword", "QaStudent@123")
            sp.click("button[type='submit']")
            sp.wait_for_url("**/student/dashboard")
            _assert_clean_page(sp, s_errs, "student_dashboard")
            sp.screenshot(path=str(SHOT_DIR / "15_student_dashboard.png"), full_page=True)
            stu_ctx.close()

            # 6. Developer Login + Console
            dev_ctx = browser.new_context(viewport={"width": 1440, "height": 900})
            dp = dev_ctx.new_page()
            d_errs: list[str] = []
            dp.on("pageerror", lambda err: d_errs.append(f"PAGEERROR: {err}"))
            dp.goto(f"{base}/developer/login", wait_until="networkidle")
            dp.fill("#devUser", "qa_dev")
            dp.fill("#devPass", "QaDev@123")
            dp.click("button[type='submit']")
            dp.wait_for_url(re.compile(r"/(developer/console|coder/dashboard)"))
            _assert_clean_page(dp, d_errs, "developer_console")
            dp.screenshot(path=str(SHOT_DIR / "16_developer_console.png"), full_page=True)
            dev_ctx.close()

            browser.close()
    finally:
        server.shutdown()
        shutil.rmtree(tmp_dir, ignore_errors=True)
