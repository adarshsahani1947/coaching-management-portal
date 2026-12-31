"""Phase 0 baseline tests: app startup, public routes, and auth/session lifecycles across all roles."""

from __future__ import annotations

from typing import Any, Callable


def test_public_routes_smoke(client: Any) -> None:
    for path in ("/", "/?lang=hi", "/health", "/mocktest/public", "/manifest.json"):
        resp = client.get(path)
        assert resp.status_code == 200, f"GET {path} returned {resp.status_code}"


def test_admin_auth_lifecycle(login_as: Callable[..., Any]) -> None:
    c = login_as("admin", "testadmin", "AdminPass!2026")
    assert c.get("/admin/dashboard").status_code == 200
    assert c.get("/admin/profile").status_code == 200
    c.get("/logout", follow_redirects=True)
    r = c.get("/admin/dashboard", follow_redirects=False)
    assert r.status_code == 302


def test_teacher_auth_lifecycle(login_as: Callable[..., Any]) -> None:
    c = login_as("teacher", "tch1", "UserPass!2026")
    assert c.get("/teacher/dashboard").status_code == 200
    assert c.get("/teacher/profile").status_code == 200
    c.get("/logout", follow_redirects=True)
    assert c.get("/teacher/dashboard", follow_redirects=False).status_code == 302


def test_teacher_pending_lifecycle(login_as: Callable[..., Any]) -> None:
    c = login_as("teacher", "tch_pend", "UserPass!2026")
    # Pending teacher must NOT gain active teacher session or reach /teacher/dashboard
    with c.session_transaction() as sess:
        assert not sess.get("teacher_id")
    resp = c.get("/teacher/dashboard", follow_redirects=False)
    assert resp.status_code == 302


def test_student_auth_lifecycle(login_as: Callable[..., Any]) -> None:
    c = login_as("student", "stu1", "UserPass!2026")
    assert c.get("/student/dashboard").status_code == 200
    assert c.get("/student/profile").status_code == 200
    c.get("/logout", follow_redirects=True)
    assert c.get("/student/dashboard", follow_redirects=False).status_code == 302


def test_pending_student_login_sets_pending_reg_id(login_as: Callable[..., Any]) -> None:
    c = login_as("student", "pend1", "UserPass!2026")
    with c.session_transaction() as sess:
        assert sess.get("pending_reg_id") is not None
        assert not sess.get("student_id")


def test_developer_auth_lifecycle(login_as: Callable[..., Any]) -> None:
    c = login_as("developer", "testdev", "DevPass!2026")
    assert c.get("/developer/console").status_code == 200
    c.get("/logout", follow_redirects=True)
    assert c.get("/developer/console", follow_redirects=False).status_code == 302
