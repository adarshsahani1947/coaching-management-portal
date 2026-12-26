"""Pytest configuration ensuring the project root is on sys.path and isolating rate limits & exam DB."""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

ROOT_DIR = str(Path(__file__).resolve().parent.parent)
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)


@pytest.fixture(scope="session")
def _seeded_exam_db_template():
    """Seed one template Exam DB per session so isolated tests copy instead of re-seeding 450 Qs."""
    tmp = tempfile.mkdtemp(prefix="cmp_exam_tpl_")
    tpl_path = os.path.join(tmp, "as_exams.sqlite3")
    from exam_system.database.migrations import init_exam_db

    init_exam_db(tpl_path, force=True, seed_defaults=True)
    yield tpl_path
    shutil.rmtree(tmp, ignore_errors=True)


@pytest.fixture(autouse=True)
def _isolate_rate_buckets_and_exam_db(tmp_path, monkeypatch, _seeded_exam_db_template):
    """Prevent cross-test rate-bucket exhaustion and isolate every test's Exam DB cleanly."""
    from app.core.security import _RATE_BUCKETS

    _RATE_BUCKETS.clear()
    if "EXAM_DB_PATH" not in os.environ:
        target = str(tmp_path / "as_exams_isolated.sqlite3")
        shutil.copy2(_seeded_exam_db_template, target)
        monkeypatch.setenv("EXAM_DB_PATH", target)
    yield
    _RATE_BUCKETS.clear()
