"""
Coaching Management Portal — Dynamic Security, Authorization, IDOR,
API Token & 4-Role Concurrent Session Isolation Tests
(`tests/test_security_idor_concurrency.py`)

Note: Uses 4 independent WSGI `test_client()` cookie jars (NOT headless
Chromium, as localhost browser access is blocked in this sandbox).
"""

from __future__ import annotations

import pytest
from app.factory import create_app


@pytest.fixture()
def sec_app(tmp_path, monkeypatch):
    db_file = tmp_path / "test_sec_audit.sqlite3"
    monkeypatch.setenv("AS_DB_PATH", str(db_file))
    application = create_app({"TESTING": True, "WTF_CSRF_ENABLED": True})
    yield application


def test_four_role_simultaneous_session_isolation(sec_app):
    """4 independent client contexts (Student, Teacher, Admin, Developer) stay isolated concurrently."""
    c_student = sec_app.test_client()
    c_teacher = sec_app.test_client()
    c_admin = sec_app.test_client()
    c_dev = sec_app.test_client()

    with c_student.session_transaction() as s:
        s.update({"role": "student", "student_id": 101, "last_active_ts": 9999999999.0})
    with c_teacher.session_transaction() as s:
        s.update({"role": "teacher", "teacher_id": 202, "last_active_ts": 9999999999.0})
    with c_admin.session_transaction() as s:
        s.update({"role": "admin", "admin_id": 1, "last_active_ts": 9999999999.0})
    with c_dev.session_transaction() as s:
        s.update({"role": "developer", "dev_id": 1, "last_active_ts": 9999999999.0})

    # Verify /api/session-status returns each client's EXACT role without bleed
    assert c_student.get("/api/session-status").get_json()["role"] == "student"
    assert c_teacher.get("/api/session-status").get_json()["role"] == "teacher"
    assert c_admin.get("/api/session-status").get_json()["role"] == "admin"
    assert c_dev.get("/api/session-status").get_json()["role"] == "developer"

    # Cross-role access MUST be denied/redirected
    assert c_student.get("/admin/appearance", follow_redirects=False).status_code in (301, 302, 403)
    assert c_teacher.get("/admin/appearance", follow_redirects=False).status_code in (301, 302, 403)
    assert c_student.get("/developer/console", follow_redirects=False).status_code in (301, 302, 403)
    assert c_teacher.get("/developer/console", follow_redirects=False).status_code in (301, 302, 403)
    assert c_admin.get("/developer/console", follow_redirects=False).status_code in (301, 302, 403)

    # Authorized roles reach their endpoints cleanly
    assert c_admin.get("/admin/appearance").status_code == 200
    assert c_dev.get("/admin/appearance").status_code == 200

    # Revoking student's session MUST NOT affect teacher, admin, or developer
    c_student.get("/logout")
    assert c_student.get("/api/session-status").get_json()["authenticated"] is False
    assert c_teacher.get("/api/session-status").get_json()["role"] == "teacher"
    assert c_admin.get("/api/session-status").get_json()["role"] == "admin"
    assert c_dev.get("/api/session-status").get_json()["role"] == "developer"


def test_api_v1_rejects_missing_and_invalid_tokens(sec_app):
    client = sec_app.test_client()
    for ep in (
        "/api/v1/student/dashboard",
        "/api/v1/teacher/dashboard",
        "/api/v1/admin/dashboard",
        "/api/v1/auth/me",
    ):
        assert client.get(ep).status_code in (401, 403, 404), f"Unexpected access allowed on {ep}"
        assert client.get(ep, headers={"Authorization": "Bearer totally-invalid-token"}).status_code in (401, 403, 404)
        assert client.get(ep, headers={"Authorization": "Basic abc"}).status_code in (401, 403, 404)


def test_dark_mode_contrast_fix_sec_049_served(sec_app):
    client = sec_app.test_client()
    resp = client.get("/static/css/themes/dark.css")
    assert resp.status_code == 200
    css = resp.get_data(as_text=True)
    assert "SEC-049" in css
    assert 'input[type="hidden"]' in css
    assert ".as-swatch-card" in css
    assert ".as-btn-outline" in css


def test_unauthenticated_cannot_mutate_appearance(sec_app):
    client = sec_app.test_client()
    r = client.post("/admin/appearance", data={"theme_mode": "dark"}, follow_redirects=False)
    assert r.status_code in (301, 302, 400, 401, 403)
