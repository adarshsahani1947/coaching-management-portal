"""Shared pytest fixtures using isolated temporary SQLite databases and media folders."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Callable, Dict

import pytest

PNG_BYTES = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0"
    b"\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
)
PDF_BYTES = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"


@pytest.fixture()
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Dict[str, Path]:
    """Point all SQLite DBs, media dirs, and secrets to a disposable tmp_path."""
    main_db = tmp_path / "test_institute.sqlite3"
    exam_db = tmp_path / "test_exams.sqlite3"
    photos_dir = tmp_path / "private_photos"
    docs_dir = tmp_path / "private_docs"
    legacy_dir = tmp_path / "legacy_photos"
    exam_media_dir = tmp_path / "exam_media"
    uploads_dir = tmp_path / "uploads"
    for d in (photos_dir, docs_dir, legacy_dir, exam_media_dir, uploads_dir):
        d.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("AS_ENV", "testing")
    monkeypatch.setenv("AS_DB_PATH", str(main_db))
    monkeypatch.setenv("EXAM_DB_PATH", str(exam_db))
    monkeypatch.setenv("FLASK_SECRET_KEY", "test-flask-secret-key-0123456789abcdef0123456789abcdef")
    monkeypatch.setenv("AS_DATA_ENCRYPTION_KEY", "test-data-enc-key-0123456789abcdef0123456789abcdef")
    monkeypatch.setenv("EXAM_MEDIA_DIR", str(exam_media_dir))

    import app.config.settings as settings_mod
    import app.modules.users.auth_and_public_routes as pub_mod
    import app.modules.students.student_routes as stu_mod
    import app.modules.teachers.teacher_routes as tch_mod
    import app.modules.administration.admin_routes as adm_mod

    monkeypatch.setattr(settings_mod, "PHOTOS_DIR", str(photos_dir))
    monkeypatch.setattr(settings_mod, "PRIVATE_DOCS_DIR", str(docs_dir))
    monkeypatch.setattr(settings_mod, "LEGACY_PHOTOS_DIR", str(legacy_dir))
    monkeypatch.setattr(settings_mod, "EXAM_MEDIA_DIR", str(exam_media_dir))
    monkeypatch.setattr(settings_mod, "UPLOAD_DIR", str(uploads_dir))
    for mod in (pub_mod, stu_mod, tch_mod, adm_mod):
        if hasattr(mod, "PHOTOS_DIR"):
            monkeypatch.setattr(mod, "PHOTOS_DIR", str(photos_dir))
        if hasattr(mod, "PRIVATE_DOCS_DIR"):
            monkeypatch.setattr(mod, "PRIVATE_DOCS_DIR", str(docs_dir))
        if hasattr(mod, "LEGACY_PHOTOS_DIR"):
            monkeypatch.setattr(mod, "LEGACY_PHOTOS_DIR", str(legacy_dir))
        if hasattr(mod, "EXAM_MEDIA_DIR"):
            monkeypatch.setattr(mod, "EXAM_MEDIA_DIR", str(exam_media_dir))

    # Reset rate buckets and in-memory TTL/feature/config caches between tests
    import app.core.security as sec_mod
    import app.core.cache as cache_mod
    import app.core.features as feat_mod
    if hasattr(sec_mod, "_RATE_BUCKETS"):
        sec_mod._RATE_BUCKETS.clear()
    if hasattr(cache_mod, "ttl_clear"):
        cache_mod.ttl_clear()
    if hasattr(feat_mod, "invalidate_feature_cache"):
        feat_mod.invalidate_feature_cache()
    if hasattr(settings_mod, "_CFG_CACHE"):
        monkeypatch.setattr(settings_mod, "_CFG_CACHE", None)
    if hasattr(settings_mod, "_CFG_MTIME"):
        monkeypatch.setattr(settings_mod, "_CFG_MTIME", None)

    return {
        "root": tmp_path,
        "main_db": main_db,
        "exam_db": exam_db,
        "photos_dir": photos_dir,
        "docs_dir": docs_dir,
        "legacy_dir": legacy_dir,
        "exam_media_dir": exam_media_dir,
        "uploads_dir": uploads_dir,
    }


@pytest.fixture()
def app(isolated_env: Dict[str, Path]) -> Any:
    """Create a fresh Flask app wired to disposable SQLite databases with seeded roles."""
    from app.core.security import hash_password
    from app.database.schema import get_db_connection
    from app.factory import create_app

    flask_app = create_app(
        test_config={
            "TESTING": True,
            "SESSION_COOKIE_SECURE": False,
        }
    )

    # Seed standard accounts across all roles
    pw_admin = hash_password("AdminPass!2026")
    pw_user = hash_password("UserPass!2026")
    pw_dev = hash_password("DevPass!2026")
    conn = get_db_connection()
    try:
        conn.execute("DELETE FROM admins")
        conn.execute(
            """
            INSERT INTO admins (username, password_hash, full_name, email, phone, profile_completed, created_at)
            VALUES ('testadmin', ?, 'Test Principal', 'admin@test.edu', '9999999999', 1, '2026-01-01 00:00:00')
            """,
            (pw_admin,),
        )
        conn.execute("DELETE FROM developers")
        conn.execute(
            """
            INSERT INTO developers (username, password_hash, full_name, email, created_at)
            VALUES ('testdev', ?, 'Test Developer', 'dev@test.edu', '2026-01-01 00:00:00')
            """,
            (pw_dev,),
        )
        # Seed photos and docs
        (isolated_env["photos_dir"] / "stu1_photo.png").write_bytes(PNG_BYTES)
        (isolated_env["docs_dir"] / "stu1_doc.pdf").write_bytes(PDF_BYTES)
        (isolated_env["photos_dir"] / "stu2_photo.png").write_bytes(PNG_BYTES)
        (isolated_env["docs_dir"] / "stu2_doc.pdf").write_bytes(PDF_BYTES)
        (isolated_env["photos_dir"] / "tch1_photo.png").write_bytes(PNG_BYTES)
        (isolated_env["docs_dir"] / "tch1_doc.pdf").write_bytes(PDF_BYTES)
        (isolated_env["docs_dir"] / "pend1_doc.pdf").write_bytes(PDF_BYTES)

        conn.execute(
            """
            INSERT INTO students (
                username, password_hash, name, father_name, mother_name, dob, gender,
                phone, email, school_class, batch, admission_number, roll_number,
                monthly_fee, photo, id_doc, status, created_at
            ) VALUES (
                'stu1', ?, 'AMIT KUMAR', 'RAMESH KUMAR', 'SITA DEVI', '2010-05-12', 'Male',
                '9111111111', 'stu1@test.edu', 'Class 10', 'Morning', '26001', '1',
                1500.0, 'stu1_photo.png', 'stu1_doc.pdf', 'Active', '2026-01-01 00:00:00'
            )
            """,
            (pw_user,),
        )
        conn.execute(
            """
            INSERT INTO students (
                username, password_hash, name, father_name, mother_name, dob, gender,
                phone, email, school_class, batch, admission_number, roll_number,
                monthly_fee, photo, id_doc, status, created_at
            ) VALUES (
                'stu2', ?, 'PRIYA SHARMA', 'SURESH SHARMA', 'GITA DEVI', '2010-08-19', 'Female',
                '9222222222', 'stu2@test.edu', 'Class 9', 'Evening', '26002', '2',
                1200.0, 'stu2_photo.png', 'stu2_doc.pdf', 'Active', '2026-01-01 00:00:00'
            )
            """,
            (pw_user,),
        )
        conn.execute(
            """
            INSERT INTO pending_registrations (
                username, password_hash, name, father_name, mother_name, dob, gender,
                phone, email, school_class, batch, admission_number, photo, id_doc,
                status, submitted_at
            ) VALUES (
                'pend1', ?, 'PENDING STUDENT', 'FATHER ONE', 'MOTHER ONE', '2011-01-01', 'Male',
                '9333333333', 'pend1@test.edu', 'Class 10', 'Morning', '26099', '', 'pend1_doc.pdf',
                'Pending', '2026-01-02 00:00:00'
            )
            """,
            (pw_user,),
        )
        conn.execute(
            """
            INSERT INTO teachers (
                username, password_hash, full_name, subject, qualification,
                phone, email, photo, id_doc, status, created_at
            ) VALUES (
                'tch1', ?, 'ANITA SINGH', 'Mathematics', 'M.Sc',
                '9444444444', 'tch1@test.edu', 'tch1_photo.png', 'tch1_doc.pdf', 'Active', '2026-01-01 00:00:00'
            )
            """,
            (pw_user,),
        )
        conn.execute(
            """
            INSERT INTO teachers (
                username, password_hash, full_name, subject, qualification,
                phone, email, photo, id_doc, status, created_at
            ) VALUES (
                'tch_pend', ?, 'PENDING TEACHER', 'Physics', 'M.Sc',
                '9555555555', 'tchpend@test.edu', '', '', 'Pending', '2026-01-01 00:00:00'
            )
            """,
            (pw_user,),
        )
        # Assign tch1 as Class Teacher for Class 10 / Morning ONLY
        tch1_id = conn.execute("SELECT id FROM teachers WHERE username='tch1'").fetchone()["id"]
        conn.execute(
            "INSERT INTO class_teacher_assignments (teacher_id, school_class, batch, assigned_at) VALUES (?, 'Class 10', 'Morning', '2026-01-01 00:00:00')",
            (tch1_id,),
        )
        conn.commit()
    finally:
        conn.close()

    return flask_app


@pytest.fixture()
def client(app: Any) -> Any:
    return app.test_client()


@pytest.fixture()
def get_csrf() -> Callable[[str], str]:
    def _extract(html_text: str) -> str:
        m = re.search(r'name="csrf_token"\s+value="([^"]+)"', html_text)
        assert m, "CSRF token not found in rendered HTML"
        return m.group(1)

    return _extract


@pytest.fixture()
def login_as(app: Any, get_csrf: Callable[[str], str]) -> Callable[..., Any]:
    def _login(role: str, username: str, password: str) -> Any:
        c = app.test_client()
        if role == "developer":
            page = c.get("/developer/login")
            csrf = get_csrf(page.get_data(as_text=True))
            resp = c.post(
                "/developer/login",
                data={"csrf_token": csrf, "username": username, "password": password},
                follow_redirects=False,
            )
        else:
            page = c.get("/")
            csrf = get_csrf(page.get_data(as_text=True))
            resp = c.post(
                "/login",
                data={"csrf_token": csrf, "role": role, "username": username, "password": password},
                follow_redirects=False,
            )
        assert resp.status_code in (302, 303), f"Login failed for {role}/{username}: HTTP {resp.status_code}"
        return c

    return _login
