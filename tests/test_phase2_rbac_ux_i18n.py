"""Phase 2 Verification Tests — RBAC, Feature Flags, UX Fixes, Setup Wizard, Transport, Payouts & i18n."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Callable


def _create_sub_admin(username: str, password: str, admin_role: str) -> None:
    from app.core.security import hash_password
    from app.database.schema import get_db_connection

    conn = get_db_connection()
    try:
        conn.execute(
            """
            INSERT INTO admins (username, password_hash, full_name, email, phone, admin_role, profile_completed, created_at)
            VALUES (?, ?, ?, ?, '9000000001', ?, 1, '2026-01-01 00:00:00')
            """,
            (username, hash_password(password), f"SubAdmin {admin_role}", f"{username}@test.edu", admin_role),
        )
        conn.commit()
    finally:
        conn.close()


def test_sub_admin_rbac_fee_collector(app: Any, login_as: Callable[..., Any], get_csrf: Callable[[str], str]) -> None:
    _create_sub_admin("feecol", "FeePass!2026", "fee_collector")
    c = login_as("admin", "feecol", "FeePass!2026")
    fees_resp = c.get("/admin/fees")
    assert fees_resp.status_code == 200
    csrf = get_csrf(fees_resp.get_data(as_text=True))
    assert c.get("/admin/finance/defaulters").status_code == 200
    # Denied routes redirect to /admin/dashboard with flash error
    for path in ("/admin/modules", "/admin/exams", "/admin/setup", "/admin/activity-log", "/admin/control-center", "/admin/privacy"):
        r = c.get(path, follow_redirects=False)
        assert r.status_code in (302, 403), f"{path} should be blocked for fee_collector, got {r.status_code}"
    # API denied returns 403 JSON (with valid CSRF header)
    r_api = c.post("/api/v1/admin/features/ai_assistant", json={"enabled": False}, headers={"X-CSRF-Token": csrf})
    assert r_api.status_code == 403


def test_sub_admin_rbac_academic_coordinator(app: Any, login_as: Callable[..., Any]) -> None:
    _create_sub_admin("acadcoord", "AcadPass!2026", "academic_coordinator")
    c = login_as("admin", "acadcoord", "AcadPass!2026")
    assert c.get("/admin/exams").status_code == 200
    for path in ("/admin/fees", "/admin/modules", "/admin/activity-log"):
        r = c.get(path, follow_redirects=False)
        assert r.status_code in (302, 403), f"{path} should be blocked for academic_coordinator, got {r.status_code}"


def test_super_admin_accesses_all_guarded_routes(app: Any, login_as: Callable[..., Any]) -> None:
    from app.database.schema import set_setting

    set_setting("module_transport", "1", updated_by="testadmin")
    c = login_as("admin", "testadmin", "AdminPass!2026")
    for path in ("/admin/dashboard", "/admin/fees", "/admin/exams", "/admin/modules", "/admin/setup", "/admin/activity-log", "/admin/control-center", "/admin/privacy", "/admin/transport", "/admin/faculty-payouts"):
        assert c.get(path).status_code == 200, f"super_admin blocked from {path}"


def test_module_and_feature_guards_including_multi_centre(app: Any, login_as: Callable[..., Any]) -> None:
    from app.core.features import set_feature_flag
    from app.database.schema import set_setting

    c = login_as("admin", "testadmin", "AdminPass!2026")
    # multi_centre_switching defaults to disabled
    assert c.get("/admin/centres", follow_redirects=False).status_code in (302, 403)
    assert c.get("/api/v1/admin/centres").status_code == 403
    dash_html = c.get("/admin/dashboard").get_data(as_text=True)
    assert "/admin/centres" not in dash_html
    assert "<h1>Admin Dashboard</h1>" in dash_html

    # Turning multi_centre_switching on enables /admin/centres
    set_feature_flag("multi_centre_switching", True, changed_by="testadmin", changed_role="admin")
    assert c.get("/admin/centres").status_code == 200

    # Disabling module_fees blocks defaulters & cash register
    set_setting("module_fees", "0", updated_by="testadmin")
    assert c.get("/admin/finance/defaulters", follow_redirects=False).status_code in (302, 403)
    assert c.get("/admin/finance/cash-register", follow_redirects=False).status_code in (302, 403)

    # Disabling both practice_tests and live_examinations blocks /mocktest/student
    set_feature_flag("practice_tests", False, changed_by="testadmin", changed_role="admin")
    set_feature_flag("live_examinations", False, changed_by="testadmin", changed_role="admin")
    stu = login_as("student", "stu1", "UserPass!2026")
    assert stu.get("/mocktest/student", follow_redirects=False).status_code in (302, 403)


def test_faculty_hub_mock_test_perm_and_approve_teacher(app: Any, login_as: Callable[..., Any], get_csrf: Callable[[str], str]) -> None:
    from app.database.schema import get_db_connection

    c = login_as("admin", "testadmin", "AdminPass!2026")
    html = c.get("/admin/faculty?show_all=1").get_data(as_text=True)
    assert "Manage Online CBT" in html
    assert "approve_teacher" in html
    csrf = get_csrf(html)

    conn = get_db_connection()
    try:
        pend_tid = conn.execute("SELECT id FROM teachers WHERE username='tch_pend'").fetchone()["id"]
    finally:
        conn.close()

    # Approve pending teacher preserving show_all=1 redirect
    r = c.post(
        "/admin/faculty",
        data={"csrf_token": csrf, "action": "approve_teacher", "teacher_id": pend_tid, "return_show_all": "1"},
        follow_redirects=False,
    )
    assert r.status_code == 302
    assert "show_all=1" in r.headers["Location"]

    # Toggle can_manage_mock_tests on
    r2 = c.post(
        "/admin/faculty",
        data={"csrf_token": csrf, "action": "save_permissions", "teacher_id": pend_tid, "can_manage_mock_tests": "1", "return_show_all": "1"},
        follow_redirects=False,
    )
    assert r2.status_code == 302
    assert "show_all=1" in r2.headers["Location"]

    conn = get_db_connection()
    try:
        row = conn.execute("SELECT status, can_manage_mock_tests FROM teachers WHERE id=?", (pend_tid,)).fetchone()
        assert row["status"] == "Active"
        assert int(row["can_manage_mock_tests"]) == 1
    finally:
        conn.close()


def test_setup_wizard_preserves_appearance_and_updates_centre(app: Any, login_as: Callable[..., Any], get_csrf: Callable[[str], str]) -> None:
    from app.database.schema import get_db_connection
    from app.modules.administration.theme_appearance_service import get_institute_appearance, save_institute_appearance

    # Save custom appearance settings before running Setup Wizard
    save_institute_appearance(
        {
            "theme_mode": "light",
            "theme_preset": "emerald",
            "theme_font": "poppins",
            "theme_spacing": "compact",
            "theme_radius": "10",
            "theme_allow_user_override": "0",
        },
        updated_by="testadmin",
    )

    c = login_as("admin", "testadmin", "AdminPass!2026")
    html = c.get("/admin/setup").get_data(as_text=True)
    # All 8 presets present (no bogus ocean/sunset)
    for preset in ("indigo", "sky", "emerald", "teal", "violet", "slate", "amber", "rose"):
        assert f'value="{preset}"' in html
    assert 'value="ocean"' not in html
    assert 'value="sunset"' not in html

    csrf = get_csrf(html)
    r = c.post(
        "/admin/setup",
        data={
            "csrf_token": csrf,
            "admin_username": "testadmin",
            "admin_full_name": "Test Principal",
            "institute_name": "Apex QA",
            "institute_full_name": "Apex QA Coaching",
            "institute_tagline": "Excellence Daily",
            "theme_mode": "light",
            "theme_preset": "emerald",
            "modules_submitted": "1",
            "module_fees": "1",
            "module_exams": "1",
            "module_attendance": "1",
            "module_admissions": "1",
        },
        follow_redirects=False,
    )
    assert r.status_code == 302

    eff = get_institute_appearance()
    assert eff["theme_font"] == "poppins"
    assert eff["theme_spacing"] == "compact"
    assert eff["theme_radius"] == "10"
    assert eff["theme_allow_user_override"] == "0"

    conn = get_db_connection()
    try:
        centre = conn.execute("SELECT name, full_name, tagline FROM coaching_centres WHERE id=1").fetchone()
        if centre:
            assert centre["name"] == "Apex QA"
            assert centre["full_name"] == "Apex QA Coaching"
            assert centre["tagline"] == "Excellence Daily"
    finally:
        conn.close()


def test_transport_crud_and_payouts_undo(app: Any, login_as: Callable[..., Any], get_csrf: Callable[[str], str]) -> None:
    from app.database.schema import get_db_connection, set_setting

    set_setting("module_transport", "1", updated_by="testadmin")
    c = login_as("admin", "testadmin", "AdminPass!2026")
    html = c.get("/admin/transport").get_data(as_text=True)
    csrf = get_csrf(html)

    c.post("/admin/transport", data={"csrf_token": csrf, "action": "add_route", "route_name": "North Loop", "bus_number": "BR-01-A", "monthly_fee": "600"})
    conn = get_db_connection()
    try:
        rid = conn.execute("SELECT id FROM bus_routes WHERE route_name='North Loop'").fetchone()["id"]
        sid = conn.execute("SELECT id FROM students WHERE username='stu1'").fetchone()["id"]
    finally:
        conn.close()

    c.post("/admin/transport", data={"csrf_token": csrf, "action": "edit_route", "route_id": rid, "route_name": "North Express", "bus_number": "BR-01-B", "monthly_fee": "700"})
    c.post("/admin/transport", data={"csrf_token": csrf, "action": "assign_student", "student_id": sid, "route_id": rid, "bus_stop": "Main Gate"})
    tr_html = c.get("/admin/transport").get_data(as_text=True)
    assert "North Express" in tr_html

    c.post("/admin/transport", data={"csrf_token": csrf, "action": "delete_route", "route_id": rid})
    conn = get_db_connection()
    try:
        assert conn.execute("SELECT id FROM bus_routes WHERE id=?", (rid,)).fetchone() is None
        assert conn.execute("SELECT bus_route_id FROM students WHERE id=?", (sid,)).fetchone()["bus_route_id"] is None
    finally:
        conn.close()

    # Payouts: default period + undo/delete
    pay_html = c.get("/admin/faculty-payouts").get_data(as_text=True)
    assert "Reference No" in pay_html
    assert "April 2026" not in pay_html
    conn = get_db_connection()
    try:
        tid = conn.execute("SELECT id FROM teachers WHERE username='tch1'").fetchone()["id"]
    finally:
        conn.close()
    c.post("/admin/faculty-payouts", data={"csrf_token": csrf, "action": "add_payout", "teacher_id": tid, "payment_period": "May 2026", "amount": "5000", "reference_no": "UTR123"})
    conn = get_db_connection()
    try:
        pid = conn.execute("SELECT id FROM teacher_payments WHERE reference_no='UTR123'").fetchone()["id"]
    finally:
        conn.close()
    c.post("/admin/faculty-payouts", data={"csrf_token": csrf, "action": "delete_payout", "payout_id": pid})
    conn = get_db_connection()
    try:
        assert conn.execute("SELECT id FROM teacher_payments WHERE id=?", (pid,)).fetchone() is None
    finally:
        conn.close()


def test_registration_otp_hidden_when_off_and_confirm_pw_mismatch(client: Any, get_csrf: Callable[[str], str]) -> None:
    from app.database.schema import set_setting

    set_setting("require_reg_otp", "0", updated_by="test")
    stu_html = client.get("/register/student").get_data(as_text=True)
    assert "asRegSendOtpBtn" not in stu_html
    assert 'name="confirm_password"' in stu_html

    csrf = get_csrf(stu_html)
    r = client.post(
        "/register/student",
        data={
            "csrf_token": csrf,
            "name": "Mismatch Student",
            "username": "mismatch_stu",
            "password": "Password123",
            "confirm_password": "Password999",
            "phone": "9876543210",
            "school_class": "Class 10",
            "batch": "Morning",
        },
    )
    assert r.status_code == 400
    assert "do not match" in r.get_data(as_text=True).lower()

    tch_html = client.get("/register/teacher").get_data(as_text=True)
    assert "asTchrSendOtpBtn" not in tch_html
    assert 'name="confirm_password"' in tch_html


def test_i18n_hybrid_gating_no_duplicates_and_json_parity(client: Any) -> None:
    # EN mode must NOT load i18n_hi.js
    en_html = client.get("/lang/en", follow_redirects=True).get_data(as_text=True)
    assert "i18n_hi.js" not in en_html

    # HI mode MUST load i18n_hi.js
    hi_html = client.get("/lang/hi", follow_redirects=True).get_data(as_text=True)
    assert "i18n_hi.js" in hi_html

    # Zero duplicate dictionary keys in i18n_hi.js
    js_lines = Path("app/static/js/core/i18n_hi.js").read_text(encoding="utf-8").splitlines()
    seen = set()
    dups = []
    for ln in js_lines:
        m = re.match(r"^\s*'([^']+)'\s*:", ln)
        if m:
            k = m.group(1)
            if k in seen:
                dups.append(k)
            seen.add(k)
    assert dups == [], f"Duplicate keys found in i18n_hi.js: {dups}"

    # 100% key parity between en.json and hi.json
    en = json.loads(Path("app/translations/en.json").read_text(encoding="utf-8"))
    hi = json.loads(Path("app/translations/hi.json").read_text(encoding="utf-8"))
    assert set(en.keys()) == set(hi.keys())
