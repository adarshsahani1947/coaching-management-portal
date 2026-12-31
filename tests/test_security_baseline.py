"""Phase 0 baseline security tests: CSRF, open redirects, path traversal, magic bytes, and IDOR isolation."""

from __future__ import annotations

from typing import Any, Callable

from tests.conftest import PDF_BYTES, PNG_BYTES


def test_csrf_enforced_on_post(client: Any) -> None:
    resp = client.post(
        "/login",
        data={"role": "admin", "username": "testadmin", "password": "AdminPass!2026"},
        follow_redirects=False,
    )
    assert resp.status_code in (302, 400)
    with client.session_transaction() as sess:
        assert not sess.get("admin_id")


def test_open_redirect_rejected(client: Any) -> None:
    from app.core.security import is_safe_redirect

    assert is_safe_redirect("/admin/dashboard") is True
    assert is_safe_redirect("https://evil.example/phish") is False
    assert is_safe_redirect("//evil.example/phish") is False
    assert is_safe_redirect("javascript:alert(1)") is False

    resp = client.get("/lang/hi?next=https://evil.example/phish", follow_redirects=False)
    assert resp.status_code == 302
    assert "evil.example" not in resp.headers.get("Location", "")


def test_path_traversal_rejected(login_as: Callable[..., Any]) -> None:
    c = login_as("admin", "testadmin", "AdminPass!2026")
    for bad in ("../../etc/passwd", "..%2F..%2Fetc%2Fpasswd", "../secrets.cfg"):
        r1 = c.get(f"/media/{bad}")
        assert r1.status_code in (400, 403, 404)
        r2 = c.get(f"/exam-media/{bad}")
        assert r2.status_code in (400, 403, 404)


def test_file_magic_bytes_validation() -> None:
    from app.core.security import validate_file_magic_bytes

    assert validate_file_magic_bytes(PNG_BYTES, ".png") is True
    assert validate_file_magic_bytes(PDF_BYTES, ".pdf") is True
    assert validate_file_magic_bytes(b"#!/bin/sh\nrm -rf /\n", ".png") is False
    assert validate_file_magic_bytes(b"<script>alert(1)</script>", ".pdf") is False


def test_student_media_idor_isolation(login_as: Callable[..., Any]) -> None:
    stu1 = login_as("student", "stu1", "UserPass!2026")
    assert stu1.get("/media/stu1_photo.png").status_code == 200
    assert stu1.get("/media/stu1_doc.pdf").status_code == 200
    assert stu1.get("/media/stu2_doc.pdf").status_code == 403
    assert stu1.get("/media/stu2_photo.png").status_code == 403
