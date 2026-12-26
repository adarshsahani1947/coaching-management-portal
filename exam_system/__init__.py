"""
AS Institute Separate Examination Management System (`exam_system/`).

Uses an independent logical database (`EXAM_DB_PATH`, default `storage/as_exams.sqlite3`)
with zero cross-database foreign keys. Only initialized when mock tests are enabled.
"""

from __future__ import annotations

__all__ = ["database", "services", "imports", "exports"]
