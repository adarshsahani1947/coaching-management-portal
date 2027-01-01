"""Phase 5 Verification Tests — Fast Testing Hash, Schema Fast-Path, Gunicorn & PythonAnywhere Packaging."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent


def test_wsgi_entrypoint_exposes_flask_app(isolated_env: dict[str, Path]) -> None:
    import wsgi

    assert callable(wsgi.application)
    assert hasattr(wsgi.application, "test_client")


def test_gunicorn_sqlite_safe_defaults(monkeypatch: Any) -> None:
    monkeypatch.delenv("GUNICORN_WORKERS", raising=False)
    monkeypatch.delenv("GUNICORN_THREADS", raising=False)
    spec = importlib.util.spec_from_file_location("gunicorn_conf_test", ROOT / "gunicorn.conf.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.workers == 1
    assert mod.worker_class == "gthread"
    assert mod.threads == 4


def test_password_hash_method_env_switch(monkeypatch: Any) -> None:
    from app.core.security import get_password_hash_method

    monkeypatch.setenv("AS_ENV", "testing")
    assert get_password_hash_method() == "pbkdf2:sha256:10000"
    monkeypatch.setenv("AS_ENV", "production")
    assert get_password_hash_method() == "pbkdf2:sha256"


def test_schema_migrations_fast_path_version_gate(app: Any, isolated_env: dict[str, Path]) -> None:
    from app.database.schema import CURRENT_SCHEMA_VERSION, get_db_connection, sync_schema

    conn = get_db_connection()
    try:
        row = conn.execute(
            "SELECT version FROM schema_migrations WHERE version = ?",
            (CURRENT_SCHEMA_VERSION,),
        ).fetchone()
        assert row is not None
    finally:
        conn.close()

    # Fast path returns empty dict cleanly
    assert sync_schema() == {}
    # Force path still succeeds idempotently
    res_forced = sync_schema(force=True)
    assert isinstance(res_forced, dict)


def test_pythonanywhere_artifacts_present() -> None:
    setup_sh = ROOT / "scripts" / "pythonanywhere_setup.sh"
    guide_md = ROOT / "docs" / "PYTHONANYWHERE_DEPLOY.md"
    assert setup_sh.is_file()
    assert guide_md.is_file()
    assert "wsgi" in setup_sh.read_text(encoding="utf-8")
    assert "/static/" in guide_md.read_text(encoding="utf-8")
    assert "wsgi.py" in guide_md.read_text(encoding="utf-8")
