"""
Coaching Management Portal — Declarative SQLite Schema & Auto-Migration Engine (`core/database.py`)
Key guarantees:
  1. Standardized global address columns in logical order across `admins`, `teachers`,
     `students`, `pending_registrations`, `profile_edit_requests`, and `teacher_edit_requests`:
       address_line, post_office, police_station, city_block, district, state, country, postal_code
     (Zero `panchayat` columns in fresh DBs; safe auto-migration from legacy DBs).
  2. Strict ONE-TIME initial Admin seeding tracked in `system_meta` (`initial_admin_seeded='1'`).
     Once seeded, restarts/reloads NEVER re-read, re-seed, or overwrite Admin credentials.
  3. Idempotent, non-destructive schema synchronization for safe PythonAnywhere upgrades.
  4. Transaction-safe online SQLite ZIP backup using `sqlite3.Connection.backup()`.
"""

from __future__ import annotations

import io
from contextlib import contextmanager
import os
import re
import sqlite3
import tempfile
import zipfile
from typing import Any, Dict, List, Optional, Tuple
from werkzeug.security import generate_password_hash

from app.config.settings import (
    STORAGE_DIR,
    get_bootstrap_credentials,
    get_default_academic_session,
    get_default_module_flags,
    get_institute_config,
    now_in_timezone,
)

DEFAULT_DB_PATH = os.path.join(STORAGE_DIR, "as_institute.sqlite3")

_IDENT_RE = re.compile(r"^[a-z_][a-z0-9_]*$")
_SAFE_COL_DEF_RE = re.compile(r"^[A-Za-z0-9_(),{}\[\]\s'.:-]+$")

ADDRESS_COLUMNS: List[Tuple[str, str]] = [
    ("address_line", "TEXT DEFAULT ''"),
    ("post_office", "TEXT DEFAULT ''"),
    ("police_station", "TEXT DEFAULT ''"),
    ("city_block", "TEXT DEFAULT ''"),
    ("subdivision", "TEXT DEFAULT ''"),
    ("district", "TEXT DEFAULT ''"),
    ("state", "TEXT DEFAULT ''"),
    ("country", "TEXT DEFAULT 'India'"),
    ("postal_code", "TEXT DEFAULT ''"),
]


def get_db_path() -> str:
    """Resolve active SQLite database path dynamically (honoring `AS_DB_PATH` / `INSTITUTE_DB_PATH`)."""
    env_path = (os.environ.get("AS_DB_PATH") or os.environ.get("INSTITUTE_DB_PATH") or "").strip()
    return env_path if env_path else DEFAULT_DB_PATH


from app.database.connection import open_sqlite_connection


def get_db_connection(db_path: Optional[str] = None, timeout: float = 30.0, *, reuse_request: bool = True) -> Any:
    """Return a SQLite connection with Row factory, busy_timeout, synchronous=NORMAL, and FK enforcement."""
    target = db_path or get_db_path()
    # Reuse a single request-scoped connection when using the active default DB path
    should_reuse = bool(reuse_request and db_path is None)
    return open_sqlite_connection(target, timeout=timeout, reuse_request=should_reuse)


@contextmanager
def db_transaction(db_path: Optional[str] = None, immediate: bool = False):
    """Context manager guaranteeing atomic SQLite commit/rollback and clean close on an isolated connection."""
    conn = open_sqlite_connection(db_path or get_db_path(), reuse_request=False)
    try:
        if immediate:
            real_conn = getattr(conn, "_conn", conn)
            real_conn.isolation_level = None
            real_conn.execute("BEGIN IMMEDIATE")
        yield conn
        conn.commit()
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        raise
    finally:
        if hasattr(conn, "real_close"):
            conn.real_close()
        else:
            conn.close()


def build_schema_tables() -> Dict[str, Dict[str, Any]]:
    default_session = get_default_academic_session()
    return {
        "system_meta": {
            "columns": [
                ("meta_key", "TEXT PRIMARY KEY"),
                ("meta_value", "TEXT NOT NULL DEFAULT ''"),
                ("updated_at", "TEXT DEFAULT ''"),
            ],
            "constraints": [],
        },
        "institute_settings": {
            "columns": [
                ("id", "INTEGER PRIMARY KEY AUTOINCREMENT"),
                ("setting_key", "TEXT UNIQUE NOT NULL"),
                ("setting_value", "TEXT NOT NULL DEFAULT ''"),
                ("updated_by", "TEXT DEFAULT ''"),
                ("updated_at", "TEXT DEFAULT ''"),
            ],
            "constraints": [],
        },
        "admins": {
            "columns": [
                ("id", "INTEGER PRIMARY KEY AUTOINCREMENT"),
                ("username", "TEXT UNIQUE NOT NULL"),
                ("password_hash", "TEXT NOT NULL"),
                ("full_name", "TEXT NOT NULL DEFAULT 'Institute Administrator'"),
                ("email", "TEXT DEFAULT ''"),
                ("phone", "TEXT DEFAULT ''"),
                ("dob", "TEXT DEFAULT ''"),
                *ADDRESS_COLUMNS,
                ("status", "TEXT NOT NULL DEFAULT 'Active'"),
                ("must_change_password", "INTEGER NOT NULL DEFAULT 0"),
                ("admin_role", "TEXT NOT NULL DEFAULT 'super_admin'"),
                ("permissions_csv", "TEXT DEFAULT ''"),
                ("centre_id", "INTEGER NOT NULL DEFAULT 0"),
                ("profile_completed", "INTEGER NOT NULL DEFAULT 1"),
                ("photo", "TEXT DEFAULT ''"),
                ("signature_path", "TEXT DEFAULT ''"),
                ("active_session_token", "TEXT DEFAULT ''"),
                ("active_session_last_seen", "REAL NOT NULL DEFAULT 0"),
                ("created_at", "TEXT DEFAULT CURRENT_TIMESTAMP"),
                ("updated_at", "TEXT DEFAULT ''"),
            ],
            "constraints": [],
        },
        "developers": {
            "columns": [
                ("id", "INTEGER PRIMARY KEY AUTOINCREMENT"),
                ("username", "TEXT UNIQUE NOT NULL"),
                ("password_hash", "TEXT NOT NULL"),
                ("full_name", "TEXT DEFAULT 'System Developer'"),
                ("email", "TEXT DEFAULT ''"),
                ("phone", "TEXT DEFAULT ''"),
                ("status", "TEXT NOT NULL DEFAULT 'Active'"),
                ("must_change_password", "INTEGER NOT NULL DEFAULT 0"),
                ("active_session_token", "TEXT DEFAULT ''"),
                ("active_session_last_seen", "REAL NOT NULL DEFAULT 0"),
                ("last_login", "TEXT DEFAULT ''"),
                ("created_at", "TEXT DEFAULT CURRENT_TIMESTAMP"),
                ("updated_at", "TEXT DEFAULT ''"),
            ],
            "constraints": [],
        },
        "teachers": {
            "columns": [
                ("id", "INTEGER PRIMARY KEY AUTOINCREMENT"),
                ("username", "TEXT UNIQUE NOT NULL"),
                ("password_hash", "TEXT NOT NULL"),
                ("full_name", "TEXT NOT NULL"),
                ("father_name", "TEXT DEFAULT ''"),
                ("dob", "TEXT DEFAULT ''"),
                ("gender", "TEXT DEFAULT ''"),
                ("phone", "TEXT DEFAULT ''"),
                ("email", "TEXT DEFAULT ''"),
                ("national_id", "TEXT DEFAULT ''"),
                ("subject", "TEXT DEFAULT 'General'"),
                ("qualification", "TEXT DEFAULT ''"),
                ("classes_assigned", "TEXT DEFAULT ''"),
                ("batches_assigned", "TEXT DEFAULT ''"),
                ("joining_date", "TEXT DEFAULT ''"),
                ("salary_amount", "REAL DEFAULT 0"),
                *ADDRESS_COLUMNS,
                ("photo", "TEXT DEFAULT ''"),
                ("id_doc", "TEXT DEFAULT ''"),
                ("signature_path", "TEXT DEFAULT ''"),
                ("status", "TEXT NOT NULL DEFAULT 'Pending'"),
                ("must_change_password", "INTEGER NOT NULL DEFAULT 0"),
                ("approved_by", "TEXT DEFAULT ''"),
                ("approved_at", "TEXT DEFAULT ''"),
                ("leaving_reason", "TEXT DEFAULT ''"),
                ("profile_completed", "INTEGER NOT NULL DEFAULT 0"),
                ("can_add_student", "INTEGER NOT NULL DEFAULT 1"),
                ("can_edit_student", "INTEGER NOT NULL DEFAULT 1"),
                ("can_approve_admissions", "INTEGER NOT NULL DEFAULT 1"),
                ("can_update_fees", "INTEGER NOT NULL DEFAULT 1"),
                ("can_manage_exams", "INTEGER NOT NULL DEFAULT 1"),
                ("can_manage_mock_tests", "INTEGER NOT NULL DEFAULT 1"),
                ("can_post_notices", "INTEGER NOT NULL DEFAULT 1"),
                ("active_session_token", "TEXT DEFAULT ''"),
                ("active_session_last_seen", "REAL NOT NULL DEFAULT 0"),
                ("created_at", "TEXT DEFAULT CURRENT_TIMESTAMP"),
                ("updated_at", "TEXT DEFAULT ''"),
            ],
            "constraints": [],
        },
        "students": {
            "columns": [
                ("id", "INTEGER PRIMARY KEY AUTOINCREMENT"),
                ("username", "TEXT UNIQUE NOT NULL"),
                ("password_hash", "TEXT NOT NULL"),
                ("email", "TEXT DEFAULT ''"),
                ("name", "TEXT NOT NULL"),
                ("father_name", "TEXT DEFAULT ''"),
                ("mother_name", "TEXT DEFAULT ''"),
                ("dob", "TEXT DEFAULT ''"),
                ("gender", "TEXT DEFAULT ''"),
                ("phone", "TEXT DEFAULT ''"),
                ("emergency_phone", "TEXT DEFAULT ''"),
                ("national_id", "TEXT DEFAULT ''"),
                ("roll_number", "TEXT DEFAULT ''"),
                ("admission_number", "TEXT DEFAULT ''"),
                ("academic_session", f"TEXT DEFAULT '{default_session}'"),
                ("batch", "TEXT DEFAULT ''"),
                ("school_class", "TEXT DEFAULT ''"),
                ("stream", "TEXT DEFAULT ''"),
                ("enrolled_subjects", "TEXT DEFAULT ''"),
                ("monthly_fee", "REAL DEFAULT 0"),
                ("admission_date", "TEXT DEFAULT ''"),
                *ADDRESS_COLUMNS,
                ("photo", "TEXT DEFAULT ''"),
                ("id_doc", "TEXT DEFAULT ''"),
                ("status", "TEXT DEFAULT 'Active'"),
                ("must_change_password", "INTEGER NOT NULL DEFAULT 0"),
                ("deactivated_at", "TEXT DEFAULT ''"),
                ("leaving_reason", "TEXT DEFAULT ''"),
                ("approved_by_name", "TEXT DEFAULT ''"),
                ("approved_by_role", "TEXT DEFAULT ''"),
                ("registered_by_teacher", "TEXT DEFAULT ''"),
                ("registered_by_teacher_id", "INTEGER"),
                ("bus_route_id", "INTEGER"),
                ("bus_stop", "TEXT DEFAULT ''"),
                ("bus_monthly_fee", "REAL DEFAULT 0"),
                ("active_session_token", "TEXT DEFAULT ''"),
                ("active_session_last_seen", "REAL NOT NULL DEFAULT 0"),
                ("created_at", "TEXT DEFAULT CURRENT_TIMESTAMP"),
                ("updated_at", "TEXT DEFAULT ''"),
            ],
            "constraints": [],
        },
        "pending_registrations": {
            "columns": [
                ("id", "INTEGER PRIMARY KEY AUTOINCREMENT"),
                ("name", "TEXT NOT NULL"),
                ("father_name", "TEXT DEFAULT ''"),
                ("mother_name", "TEXT DEFAULT ''"),
                ("email", "TEXT DEFAULT ''"),
                ("phone", "TEXT DEFAULT ''"),
                ("emergency_phone", "TEXT DEFAULT ''"),
                ("username", "TEXT NOT NULL"),
                ("password_hash", "TEXT NOT NULL"),
                ("dob", "TEXT DEFAULT ''"),
                ("gender", "TEXT DEFAULT ''"),
                ("roll_number", "TEXT DEFAULT ''"),
                ("admission_number", "TEXT DEFAULT ''"),
                ("academic_session", f"TEXT DEFAULT '{default_session}'"),
                ("batch", "TEXT DEFAULT ''"),
                ("school_class", "TEXT DEFAULT ''"),
                ("stream", "TEXT DEFAULT ''"),
                ("admission_date", "TEXT DEFAULT ''"),
                *ADDRESS_COLUMNS,
                ("national_id", "TEXT DEFAULT ''"),
                ("photo", "TEXT DEFAULT ''"),
                ("id_doc", "TEXT DEFAULT ''"),
                ("status", "TEXT DEFAULT 'Pending'"),
                ("submitted_at", "TEXT DEFAULT ''"),
                ("approved_by_role", "TEXT DEFAULT ''"),
                ("approved_by_name", "TEXT DEFAULT ''"),
                ("approved_at", "TEXT DEFAULT ''"),
            ],
            "constraints": [],
        },
        "profile_edit_requests": {
            "columns": [
                ("id", "INTEGER PRIMARY KEY AUTOINCREMENT"),
                ("student_id", "INTEGER NOT NULL"),
                ("name", "TEXT DEFAULT ''"),
                ("name_hi", "TEXT DEFAULT ''"),
                ("father_name", "TEXT DEFAULT ''"),
                ("mother_name", "TEXT DEFAULT ''"),
                ("dob", "TEXT DEFAULT ''"),
                ("gender", "TEXT DEFAULT ''"),
                ("phone", "TEXT DEFAULT ''"),
                ("emergency_phone", "TEXT DEFAULT ''"),
                ("email", "TEXT DEFAULT ''"),
                ("national_id", "TEXT DEFAULT ''"),
                ("school_class", "TEXT DEFAULT ''"),
                ("batch", "TEXT DEFAULT ''"),
                ("stream", "TEXT DEFAULT ''"),
                *ADDRESS_COLUMNS,
                ("photo", "TEXT DEFAULT ''"),
                ("id_doc", "TEXT DEFAULT ''"),
                ("proof_doc", "TEXT DEFAULT ''"),
                ("status", "TEXT DEFAULT 'Pending'"),
                ("requested_at", "TEXT DEFAULT ''"),
                ("approved_by_role", "TEXT DEFAULT ''"),
                ("approved_by_name", "TEXT DEFAULT ''"),
                ("approved_at", "TEXT DEFAULT ''"),
            ],
            "constraints": [
                "FOREIGN KEY (student_id) REFERENCES students (id) ON DELETE CASCADE",
            ],
        },
        "teacher_edit_requests": {
            "columns": [
                ("id", "INTEGER PRIMARY KEY AUTOINCREMENT"),
                ("teacher_id", "INTEGER NOT NULL"),
                ("full_name", "TEXT DEFAULT ''"),
                ("father_name", "TEXT DEFAULT ''"),
                ("dob", "TEXT DEFAULT ''"),
                ("gender", "TEXT DEFAULT ''"),
                ("phone", "TEXT DEFAULT ''"),
                ("email", "TEXT DEFAULT ''"),
                ("national_id", "TEXT DEFAULT ''"),
                ("subject", "TEXT DEFAULT ''"),
                ("qualification", "TEXT DEFAULT ''"),
                *ADDRESS_COLUMNS,
                ("photo", "TEXT DEFAULT ''"),
                ("id_doc", "TEXT DEFAULT ''"),
                ("proof_doc", "TEXT DEFAULT ''"),
                ("status", "TEXT DEFAULT 'Pending'"),
                ("requested_at", "TEXT DEFAULT ''"),
                ("reviewed_by", "TEXT DEFAULT ''"),
                ("reviewed_at", "TEXT DEFAULT ''"),
            ],
            "constraints": [
                "FOREIGN KEY (teacher_id) REFERENCES teachers (id) ON DELETE CASCADE",
            ],
        },
        "fees": {
            "columns": [
                ("id", "INTEGER PRIMARY KEY AUTOINCREMENT"),
                ("student_id", "INTEGER NOT NULL"),
                ("month_year", "TEXT NOT NULL"),
                ("amount", "REAL NOT NULL"),
                ("tuition_fee", "REAL DEFAULT 0"),
                ("bus_fee", "REAL DEFAULT 0"),
                ("status", "TEXT DEFAULT 'Paid'"),
                ("payment_date", "TEXT DEFAULT ''"),
                ("receipt_no", "TEXT DEFAULT ''"),
                ("receipt_group_id", "TEXT DEFAULT ''"),
                ("covered_months", "TEXT DEFAULT ''"),
                ("combined_total", "REAL DEFAULT 0"),
                ("is_lumpsum", "INTEGER DEFAULT 0"),
                ("verify_token", "TEXT DEFAULT ''"),
                ("office_pdf_path", "TEXT DEFAULT ''"),
                ("payment_mode", "TEXT DEFAULT 'Cash'"),
                ("notes", "TEXT DEFAULT ''"),
                ("updated_by", "TEXT DEFAULT ''"),
                ("updated_by_role", "TEXT DEFAULT ''"),
                ("collected_by_role", "TEXT DEFAULT ''"),
                ("collected_by_id", "INTEGER DEFAULT 0"),
                ("updated_at", "TEXT DEFAULT ''"),
                ("created_at", "TEXT DEFAULT CURRENT_TIMESTAMP"),
            ],
            "constraints": [
                "FOREIGN KEY (student_id) REFERENCES students (id) ON DELETE CASCADE",
            ],
        },
        "teacher_payments": {
            "columns": [
                ("id", "INTEGER PRIMARY KEY AUTOINCREMENT"),
                ("teacher_id", "INTEGER NOT NULL"),
                ("payment_period", "TEXT NOT NULL"),
                ("amount", "REAL NOT NULL DEFAULT 0"),
                ("payment_date", "TEXT DEFAULT ''"),
                ("payment_mode", "TEXT DEFAULT 'Bank Transfer'"),
                ("reference_no", "TEXT DEFAULT ''"),
                ("status", "TEXT NOT NULL DEFAULT 'Paid'"),
                ("notes", "TEXT DEFAULT ''"),
                ("paid_by", "TEXT DEFAULT ''"),
                ("created_at", "TEXT DEFAULT ''"),
                ("updated_at", "TEXT DEFAULT ''"),
            ],
            "constraints": [
                "FOREIGN KEY (teacher_id) REFERENCES teachers (id) ON DELETE CASCADE",
            ],
        },
        "attendance": {
            "columns": [
                ("id", "INTEGER PRIMARY KEY AUTOINCREMENT"),
                ("student_id", "INTEGER NOT NULL"),
                ("att_date", "TEXT NOT NULL"),
                ("status", "TEXT NOT NULL DEFAULT 'Present'"),
                ("batch", "TEXT DEFAULT ''"),
                ("remark", "TEXT DEFAULT ''"),
                ("marked_by_teacher", "TEXT DEFAULT ''"),
                ("marked_by_teacher_id", "INTEGER"),
                ("created_at", "TEXT DEFAULT ''"),
                ("updated_at", "TEXT DEFAULT ''"),
            ],
            "constraints": [
                "UNIQUE(student_id, att_date)",
                "FOREIGN KEY (student_id) REFERENCES students (id) ON DELETE CASCADE",
            ],
        },
        "teacher_attendance": {
            "columns": [
                ("id", "INTEGER PRIMARY KEY AUTOINCREMENT"),
                ("teacher_id", "INTEGER NOT NULL"),
                ("att_date", "TEXT NOT NULL"),
                ("status", "TEXT NOT NULL DEFAULT 'Present'"),
                ("check_in_time", "TEXT DEFAULT ''"),
                ("remarks", "TEXT DEFAULT ''"),
                ("marked_by", "TEXT DEFAULT ''"),
                ("created_at", "TEXT DEFAULT ''"),
                ("updated_at", "TEXT DEFAULT ''"),
            ],
            "constraints": [
                "UNIQUE(teacher_id, att_date)",
                "FOREIGN KEY (teacher_id) REFERENCES teachers (id) ON DELETE CASCADE",
            ],
        },
        "exams": {
            "columns": [
                ("id", "INTEGER PRIMARY KEY AUTOINCREMENT"),
                ("name", "TEXT NOT NULL"),
                ("exam_type", "TEXT NOT NULL DEFAULT 'Term'"),
                ("academic_session", f"TEXT NOT NULL DEFAULT '{default_session}'"),
                ("exam_date", "TEXT DEFAULT ''"),
                ("exam_end_date", "TEXT DEFAULT ''"),
                ("target_class", "TEXT DEFAULT ''"),
                ("target_classes", "TEXT DEFAULT ''"),
                ("target_batch", "TEXT DEFAULT ''"),
                ("seating_mode", "TEXT DEFAULT ''"),
                ("roll_order", "TEXT DEFAULT 'col_line_serial'"),
                ("gender_policy", "TEXT DEFAULT 'mixed_gender'"),
                ("shuffle_seed", "TEXT DEFAULT ''"),
                ("seating_locked", "INTEGER NOT NULL DEFAULT 0"),
                ("default_max_marks", "REAL NOT NULL DEFAULT 100"),
                ("pass_percentage", "REAL NOT NULL DEFAULT 33.0"),
                ("status", "TEXT NOT NULL DEFAULT 'Active'"),
                ("admit_cards_released", "INTEGER NOT NULL DEFAULT 0"),
                ("admit_released_at", "TEXT DEFAULT ''"),
                ("results_published", "INTEGER NOT NULL DEFAULT 0"),
                ("change_window_days", "INTEGER NOT NULL DEFAULT 4"),
                ("created_by", "TEXT DEFAULT ''"),
                ("created_at", "TEXT NOT NULL DEFAULT ''"),
                ("closed_at", "TEXT DEFAULT ''"),
                ("published_at", "TEXT DEFAULT ''"),
            ],
            "constraints": [],
        },
        "exam_subjects": {
            "columns": [
                ("id", "INTEGER PRIMARY KEY AUTOINCREMENT"),
                ("exam_id", "INTEGER NOT NULL"),
                ("subject_name", "TEXT NOT NULL"),
                ("target_class", "TEXT NOT NULL DEFAULT ''"),
                ("target_stream", "TEXT NOT NULL DEFAULT ''"),
                ("is_optional", "INTEGER NOT NULL DEFAULT 0"),
                ("exam_date", "TEXT DEFAULT ''"),
                ("start_time", "TEXT DEFAULT ''"),
                ("end_time", "TEXT DEFAULT ''"),
                ("room_no", "TEXT DEFAULT ''"),
                ("max_marks", "REAL NOT NULL DEFAULT 100"),
                ("pass_marks", "REAL NOT NULL DEFAULT 33"),
                ("assigned_teacher_id", "INTEGER"),
                ("sort_order", "INTEGER NOT NULL DEFAULT 0"),
            ],
            "constraints": [
                "UNIQUE(exam_id, subject_name, target_class, target_stream)",
                "FOREIGN KEY (exam_id) REFERENCES exams (id) ON DELETE CASCADE",
            ],
        },
        "student_exam_subjects": {
            "columns": [
                ("id", "INTEGER PRIMARY KEY AUTOINCREMENT"),
                ("exam_id", "INTEGER NOT NULL"),
                ("student_id", "INTEGER NOT NULL"),
                ("subject_id", "INTEGER NOT NULL"),
                ("mode", "TEXT NOT NULL DEFAULT 'include'"),
                ("updated_by", "TEXT DEFAULT ''"),
                ("updated_at", "TEXT NOT NULL DEFAULT ''"),
            ],
            "constraints": [
                "UNIQUE(exam_id, student_id, subject_id)",
                "FOREIGN KEY (exam_id) REFERENCES exams (id) ON DELETE CASCADE",
                "FOREIGN KEY (student_id) REFERENCES students (id) ON DELETE CASCADE",
                "FOREIGN KEY (subject_id) REFERENCES exam_subjects (id) ON DELETE CASCADE",
            ],
        },
        "teacher_subject_assignments": {
            "columns": [
                ("id", "INTEGER PRIMARY KEY AUTOINCREMENT"),
                ("exam_id", "INTEGER NOT NULL"),
                ("teacher_id", "INTEGER NOT NULL"),
                ("subject_id", "INTEGER NOT NULL"),
                ("assigned_by", "TEXT DEFAULT ''"),
                ("assigned_at", "TEXT NOT NULL DEFAULT ''"),
            ],
            "constraints": [
                "UNIQUE(exam_id, teacher_id, subject_id)",
                "FOREIGN KEY (exam_id) REFERENCES exams (id) ON DELETE CASCADE",
                "FOREIGN KEY (teacher_id) REFERENCES teachers (id) ON DELETE CASCADE",
                "FOREIGN KEY (subject_id) REFERENCES exam_subjects (id) ON DELETE CASCADE",
            ],
        },
        "class_teacher_assignments": {
            "columns": [
                ("id", "INTEGER PRIMARY KEY AUTOINCREMENT"),
                ("teacher_id", "INTEGER NOT NULL"),
                ("school_class", "TEXT NOT NULL"),
                ("batch", "TEXT NOT NULL DEFAULT ''"),
                ("assigned_by", "TEXT DEFAULT ''"),
                ("assigned_at", "TEXT NOT NULL DEFAULT ''"),
            ],
            "constraints": [
                "UNIQUE(teacher_id, school_class, batch)",
                "FOREIGN KEY (teacher_id) REFERENCES teachers (id) ON DELETE CASCADE",
            ],
        },
        "exam_admit_cards": {
            "columns": [
                ("id", "INTEGER PRIMARY KEY AUTOINCREMENT"),
                ("exam_id", "INTEGER NOT NULL"),
                ("student_id", "INTEGER NOT NULL"),
                ("exam_roll_number", "TEXT UNIQUE NOT NULL"),
                ("verify_token", "TEXT UNIQUE NOT NULL"),
                ("seat_no", "TEXT DEFAULT ''"),
                ("room_no", "TEXT DEFAULT ''"),
                ("room_id", "INTEGER"),
                ("seat_index", "INTEGER DEFAULT 0"),
                ("bench_row", "INTEGER DEFAULT 0"),
                ("bench_col", "INTEGER DEFAULT 0"),
                ("gender_snapshot", "TEXT DEFAULT ''"),
                ("class_snapshot", "TEXT DEFAULT ''"),
                ("issued_by", "TEXT DEFAULT ''"),
                ("issued_at", "TEXT DEFAULT ''"),
            ],
            "constraints": [
                "UNIQUE(exam_id, student_id)",
                "FOREIGN KEY (exam_id) REFERENCES exams (id) ON DELETE CASCADE",
                "FOREIGN KEY (student_id) REFERENCES students (id) ON DELETE CASCADE",
            ],
        },
        "exam_attendance": {
            "columns": [
                ("id", "INTEGER PRIMARY KEY AUTOINCREMENT"),
                ("exam_id", "INTEGER NOT NULL"),
                ("student_id", "INTEGER NOT NULL"),
                ("exam_date", "TEXT NOT NULL"),
                ("subject_name", "TEXT DEFAULT ''"),
                ("admit_code", "TEXT DEFAULT ''"),
                ("status", "TEXT NOT NULL DEFAULT 'Present'"),
                ("room_no", "TEXT DEFAULT ''"),
                ("scanned_by_role", "TEXT DEFAULT ''"),
                ("scanned_by_name", "TEXT DEFAULT ''"),
                ("scanned_by_teacher_id", "INTEGER"),
                ("scanned_at", "TEXT DEFAULT ''"),
            ],
            "constraints": [
                "UNIQUE(exam_id, student_id, exam_date)",
                "FOREIGN KEY (exam_id) REFERENCES exams (id) ON DELETE CASCADE",
                "FOREIGN KEY (student_id) REFERENCES students (id) ON DELETE CASCADE",
            ],
        },
        "student_marks": {
            "columns": [
                ("id", "INTEGER PRIMARY KEY AUTOINCREMENT"),
                ("exam_id", "INTEGER NOT NULL"),
                ("student_id", "INTEGER NOT NULL"),
                ("subject_id", "INTEGER NOT NULL"),
                ("recorded_class", "TEXT DEFAULT ''"),
                ("marks_obtained", "REAL"),
                ("is_absent", "INTEGER NOT NULL DEFAULT 0"),
                ("is_absent_override", "INTEGER NOT NULL DEFAULT 0"),
                ("override_reason", "TEXT DEFAULT ''"),
                ("remarks", "TEXT DEFAULT ''"),
                ("entered_by_teacher_id", "INTEGER"),
                ("updated_by_role", "TEXT DEFAULT ''"),
                ("updated_by_name", "TEXT DEFAULT ''"),
                ("created_at", "TEXT DEFAULT ''"),
                ("updated_at", "TEXT NOT NULL DEFAULT ''"),
            ],
            "constraints": [
                "UNIQUE(exam_id, student_id, subject_id)",
                "FOREIGN KEY (exam_id) REFERENCES exams (id) ON DELETE CASCADE",
                "FOREIGN KEY (student_id) REFERENCES students (id) ON DELETE CASCADE",
                "FOREIGN KEY (subject_id) REFERENCES exam_subjects (id) ON DELETE CASCADE",
            ],
        },
        "marks_audit_log": {
            "columns": [
                ("id", "INTEGER PRIMARY KEY AUTOINCREMENT"),
                ("exam_id", "INTEGER NOT NULL"),
                ("student_id", "INTEGER NOT NULL"),
                ("subject_id", "INTEGER NOT NULL"),
                ("old_marks", "TEXT DEFAULT ''"),
                ("new_marks", "TEXT DEFAULT ''"),
                ("action", "TEXT NOT NULL"),
                ("is_absent_override", "INTEGER NOT NULL DEFAULT 0"),
                ("override_reason", "TEXT DEFAULT ''"),
                ("changed_by_role", "TEXT NOT NULL"),
                ("changed_by_name", "TEXT NOT NULL"),
                ("changed_at", "TEXT NOT NULL"),
            ],
            "constraints": [],
        },
        "exam_rooms": {
            "columns": [
                ("id", "INTEGER PRIMARY KEY AUTOINCREMENT"),
                ("exam_id", "INTEGER NOT NULL"),
                ("room_no", "TEXT NOT NULL"),
                ("room_name", "TEXT DEFAULT ''"),
                ("capacity", "INTEGER NOT NULL DEFAULT 30"),
                ("bench_rows", "INTEGER NOT NULL DEFAULT 6"),
                ("bench_cols", "INTEGER NOT NULL DEFAULT 5"),
                ("seats_per_bench", "INTEGER NOT NULL DEFAULT 2"),
                ("include_in_shuffle", "INTEGER NOT NULL DEFAULT 1"),
                ("gender_rule", "TEXT NOT NULL DEFAULT 'mixed'"),
                ("sort_order", "INTEGER NOT NULL DEFAULT 0"),
                ("created_at", "TEXT DEFAULT ''"),
            ],
            "constraints": [
                "UNIQUE(exam_id, room_no)",
                "FOREIGN KEY (exam_id) REFERENCES exams (id) ON DELETE CASCADE",
            ],
        },
        "exam_timetable": {
            "columns": [
                ("id", "INTEGER PRIMARY KEY AUTOINCREMENT"),
                ("exam_id", "INTEGER NOT NULL"),
                ("school_class", "TEXT NOT NULL"),
                ("subject_name", "TEXT NOT NULL"),
                ("exam_date", "TEXT DEFAULT ''"),
                ("start_time", "TEXT DEFAULT ''"),
                ("end_time", "TEXT DEFAULT ''"),
                ("max_marks", "REAL NOT NULL DEFAULT 100"),
                ("pass_marks", "REAL NOT NULL DEFAULT 33"),
                ("assigned_teacher_id", "INTEGER"),
                ("sort_order", "INTEGER NOT NULL DEFAULT 0"),
            ],
            "constraints": [
                "UNIQUE(exam_id, school_class, subject_name)",
                "FOREIGN KEY (exam_id) REFERENCES exams (id) ON DELETE CASCADE",
            ],
        },
        "marks_change_requests": {
            "columns": [
                ("id", "INTEGER PRIMARY KEY AUTOINCREMENT"),
                ("exam_id", "INTEGER NOT NULL"),
                ("student_id", "INTEGER NOT NULL"),
                ("subject_id", "INTEGER NOT NULL"),
                ("current_marks", "TEXT DEFAULT ''"),
                ("requested_marks", "TEXT DEFAULT ''"),
                ("reason", "TEXT NOT NULL"),
                ("class_teacher_id", "INTEGER"),
                ("subject_teacher_id", "INTEGER"),
                ("status", "TEXT NOT NULL DEFAULT 'Pending'"),
                ("class_teacher_note", "TEXT DEFAULT ''"),
                ("subject_teacher_note", "TEXT DEFAULT ''"),
                ("admin_note", "TEXT DEFAULT ''"),
                ("resolved_by", "TEXT DEFAULT ''"),
                ("resolved_at", "TEXT DEFAULT ''"),
                ("created_at", "TEXT NOT NULL DEFAULT ''"),
            ],
            "constraints": [
                "FOREIGN KEY (exam_id) REFERENCES exams (id) ON DELETE CASCADE",
                "FOREIGN KEY (student_id) REFERENCES students (id) ON DELETE CASCADE",
                "FOREIGN KEY (subject_id) REFERENCES exam_subjects (id) ON DELETE CASCADE",
            ],
        },
        "bus_routes": {
            "columns": [
                ("id", "INTEGER PRIMARY KEY AUTOINCREMENT"),
                ("route_name", "TEXT NOT NULL"),
                ("bus_number", "TEXT DEFAULT ''"),
                ("driver_name", "TEXT DEFAULT ''"),
                ("driver_phone", "TEXT DEFAULT ''"),
                ("helper_name", "TEXT DEFAULT ''"),
                ("stops", "TEXT DEFAULT ''"),
                ("morning_time", "TEXT DEFAULT ''"),
                ("afternoon_time", "TEXT DEFAULT ''"),
                ("monthly_fee", "REAL DEFAULT 0"),
                ("status", "TEXT DEFAULT 'Active'"),
                ("created_at", "TEXT DEFAULT ''"),
            ],
            "constraints": [],
        },
        "announcements": {
            "columns": [
                ("id", "INTEGER PRIMARY KEY AUTOINCREMENT"),
                ("title", "TEXT NOT NULL"),
                ("message", "TEXT NOT NULL"),
                ("target_audience", "TEXT NOT NULL DEFAULT 'all'"),
                ("publish_web", "INTEGER NOT NULL DEFAULT 1"),
                ("created_by_role", "TEXT NOT NULL DEFAULT 'admin'"),
                ("created_by_name", "TEXT NOT NULL DEFAULT 'Admin'"),
                ("is_active", "INTEGER NOT NULL DEFAULT 1"),
                ("created_at", "TEXT NOT NULL"),
            ],
            "constraints": [],
        },
        "otp_codes": {
            "columns": [
                ("id", "INTEGER PRIMARY KEY AUTOINCREMENT"),
                ("scope", "TEXT NOT NULL"),
                ("identifier", "TEXT NOT NULL"),
                ("code_hash", "TEXT NOT NULL"),
                ("channel", "TEXT DEFAULT 'test'"),
                ("expires_ts", "REAL NOT NULL"),
                ("attempts", "INTEGER NOT NULL DEFAULT 0"),
                ("consumed", "INTEGER NOT NULL DEFAULT 0"),
                ("created_at", "TEXT NOT NULL"),
            ],
            "constraints": [],
        },
        "class_migration_log": {
            "columns": [
                ("id", "INTEGER PRIMARY KEY AUTOINCREMENT"),
                ("student_id", "INTEGER NOT NULL"),
                ("from_class", "TEXT NOT NULL"),
                ("to_class", "TEXT NOT NULL"),
                ("from_batch", "TEXT DEFAULT ''"),
                ("to_batch", "TEXT DEFAULT ''"),
                ("from_session", "TEXT DEFAULT ''"),
                ("academic_session", "TEXT DEFAULT ''"),
                ("migrated_by_role", "TEXT NOT NULL"),
                ("migrated_by_name", "TEXT NOT NULL"),
                ("migrated_at", "TEXT NOT NULL"),
            ],
            "constraints": [],
        },
        "teacher_activity_log": {
            "columns": [
                ("id", "INTEGER PRIMARY KEY AUTOINCREMENT"),
                ("teacher_id", "INTEGER"),
                ("action_type", "TEXT NOT NULL"),
                ("detail", "TEXT NOT NULL"),
                ("created_at", "TEXT NOT NULL"),
            ],
            "constraints": [],
        },
        "user_drafts": {
            "columns": [
                ("id", "INTEGER PRIMARY KEY AUTOINCREMENT"),
                ("role", "TEXT NOT NULL"),
                ("user_id", "INTEGER NOT NULL"),
                ("page_key", "TEXT NOT NULL"),
                ("payload_json", "TEXT NOT NULL DEFAULT '{}'"),
                ("updated_at", "TEXT NOT NULL"),
            ],
            "constraints": [
                "UNIQUE(role, user_id, page_key)",
            ],
        },
        "auth_rate_limits": {
            "columns": [
                ("id", "INTEGER PRIMARY KEY AUTOINCREMENT"),
                ("scope_key", "TEXT UNIQUE NOT NULL"),
                ("attempts", "INTEGER NOT NULL DEFAULT 0"),
                ("first_attempt_ts", "REAL NOT NULL DEFAULT 0"),
                ("locked_until_ts", "REAL NOT NULL DEFAULT 0"),
                ("updated_at", "TEXT DEFAULT ''"),
            ],
            "constraints": [],
        },
        "account_deletion_requests": {
            "columns": [
                ("id", "INTEGER PRIMARY KEY AUTOINCREMENT"),
                ("user_role", "TEXT NOT NULL DEFAULT 'student'"),
                ("identifier", "TEXT NOT NULL"),
                ("email", "TEXT DEFAULT ''"),
                ("reason", "TEXT DEFAULT ''"),
                ("status", "TEXT NOT NULL DEFAULT 'Pending'"),
                ("requested_at", "TEXT NOT NULL"),
            ],
            "constraints": [],
        },
        "subjects_catalog": {
            "columns": [
                ("id", "INTEGER PRIMARY KEY AUTOINCREMENT"),
                ("name", "TEXT NOT NULL"),
                ("canonical_key", "TEXT UNIQUE NOT NULL"),
                ("created_by", "TEXT DEFAULT 'System'"),
                ("created_at", "TEXT DEFAULT ''"),
            ],
            "constraints": [],
        },
        "mock_tests": {
            "columns": [
                ("id", "INTEGER PRIMARY KEY AUTOINCREMENT"),
                ("slug", "TEXT UNIQUE NOT NULL"),
                ("title", "TEXT NOT NULL"),
                ("description", "TEXT DEFAULT ''"),
                ("instructions", "TEXT DEFAULT ''"),
                ("test_type", "TEXT NOT NULL DEFAULT 'full_length'"),
                ("subject", "TEXT DEFAULT 'General'"),
                ("topics_json", "TEXT NOT NULL DEFAULT '[]'"),
                ("total_questions", "INTEGER NOT NULL DEFAULT 0"),
                ("total_marks", "REAL NOT NULL DEFAULT 0"),
                ("duration_sec", "INTEGER NOT NULL DEFAULT 3600"),
                ("starts_at_utc", "TEXT DEFAULT ''"),
                ("ends_at_utc", "TEXT DEFAULT ''"),
                ("max_attempts", "INTEGER NOT NULL DEFAULT 0"),
                ("passing_marks", "REAL NOT NULL DEFAULT 0"),
                ("negative_marking_enabled", "INTEGER NOT NULL DEFAULT 1"),
                ("default_pos_marks", "REAL NOT NULL DEFAULT 4.0"),
                ("default_neg_marks", "REAL NOT NULL DEFAULT 1.0"),
                ("randomize_questions", "INTEGER NOT NULL DEFAULT 0"),
                ("randomize_options", "INTEGER NOT NULL DEFAULT 0"),
                ("has_sections", "INTEGER NOT NULL DEFAULT 0"),
                ("per_question_time_limit_sec", "INTEGER NOT NULL DEFAULT 0"),
                ("allow_pause", "INTEGER NOT NULL DEFAULT 1"),
                ("allow_resume", "INTEGER NOT NULL DEFAULT 1"),
                ("result_visibility", "TEXT NOT NULL DEFAULT 'immediate'"),
                ("explanation_visibility", "TEXT NOT NULL DEFAULT 'immediate'"),
                ("auto_submit_on_timeout", "INTEGER NOT NULL DEFAULT 1"),
                ("status", "TEXT NOT NULL DEFAULT 'draft'"),
                ("version", "INTEGER NOT NULL DEFAULT 1"),
                ("created_by_role", "TEXT NOT NULL DEFAULT 'admin'"),
                ("created_by_id", "INTEGER NOT NULL DEFAULT 0"),
                ("created_by_name", "TEXT DEFAULT 'Admin'"),
                ("created_at_utc", "TEXT NOT NULL DEFAULT ''"),
                ("updated_at_utc", "TEXT NOT NULL DEFAULT ''"),
            ],
            "constraints": [],
        },
        "mock_test_sections": {
            "columns": [
                ("id", "INTEGER PRIMARY KEY AUTOINCREMENT"),
                ("test_id", "INTEGER NOT NULL"),
                ("name", "TEXT NOT NULL"),
                ("subject", "TEXT DEFAULT ''"),
                ("section_order", "INTEGER NOT NULL DEFAULT 1"),
                ("duration_sec", "INTEGER NOT NULL DEFAULT 0"),
                ("pos_marks", "REAL NOT NULL DEFAULT 4.0"),
                ("neg_marks", "REAL NOT NULL DEFAULT 1.0"),
                ("question_count", "INTEGER NOT NULL DEFAULT 0"),
            ],
            "constraints": [
                "FOREIGN KEY (test_id) REFERENCES mock_tests (id) ON DELETE CASCADE",
            ],
        },
        "mock_questions": {
            "columns": [
                ("id", "INTEGER PRIMARY KEY AUTOINCREMENT"),
                ("question_type", "TEXT NOT NULL DEFAULT 'single_mcq'"),
                ("question_text_en", "TEXT NOT NULL DEFAULT ''"),
                ("question_text_hi", "TEXT NOT NULL DEFAULT ''"),
                ("explanation_en", "TEXT NOT NULL DEFAULT ''"),
                ("explanation_hi", "TEXT NOT NULL DEFAULT ''"),
                ("subject", "TEXT NOT NULL DEFAULT 'General'"),
                ("topic", "TEXT NOT NULL DEFAULT ''"),
                ("chapter", "TEXT NOT NULL DEFAULT ''"),
                ("difficulty", "TEXT NOT NULL DEFAULT 'medium'"),
                ("pos_marks", "REAL NOT NULL DEFAULT 4.0"),
                ("neg_marks", "REAL NOT NULL DEFAULT 1.0"),
                ("image_url", "TEXT NOT NULL DEFAULT ''"),
                ("math_enabled", "INTEGER NOT NULL DEFAULT 0"),
                ("status", "TEXT NOT NULL DEFAULT 'published'"),
                ("created_by_role", "TEXT NOT NULL DEFAULT 'admin'"),
                ("created_by_id", "INTEGER NOT NULL DEFAULT 0"),
                ("created_at_utc", "TEXT NOT NULL DEFAULT ''"),
                ("updated_at_utc", "TEXT NOT NULL DEFAULT ''"),
            ],
            "constraints": [],
        },
        "mock_question_options": {
            "columns": [
                ("id", "INTEGER PRIMARY KEY AUTOINCREMENT"),
                ("question_id", "INTEGER NOT NULL"),
                ("option_key", "TEXT NOT NULL"),
                ("option_text_en", "TEXT NOT NULL DEFAULT ''"),
                ("option_text_hi", "TEXT NOT NULL DEFAULT ''"),
                ("image_url", "TEXT NOT NULL DEFAULT ''"),
                ("is_correct", "INTEGER NOT NULL DEFAULT 0"),
                ("display_order", "INTEGER NOT NULL DEFAULT 1"),
            ],
            "constraints": [
                "FOREIGN KEY (question_id) REFERENCES mock_questions (id) ON DELETE CASCADE",
                "UNIQUE (question_id, option_key)",
            ],
        },
        "mock_question_tags": {
            "columns": [
                ("id", "INTEGER PRIMARY KEY AUTOINCREMENT"),
                ("question_id", "INTEGER NOT NULL"),
                ("tag_name", "TEXT NOT NULL"),
            ],
            "constraints": [
                "FOREIGN KEY (question_id) REFERENCES mock_questions (id) ON DELETE CASCADE",
                "UNIQUE (question_id, tag_name)",
            ],
        },
        "mock_test_questions": {
            "columns": [
                ("id", "INTEGER PRIMARY KEY AUTOINCREMENT"),
                ("test_id", "INTEGER NOT NULL"),
                ("section_id", "INTEGER"),
                ("question_id", "INTEGER NOT NULL"),
                ("question_order", "INTEGER NOT NULL DEFAULT 1"),
                ("pos_marks_override", "REAL"),
                ("neg_marks_override", "REAL"),
                ("time_limit_sec_override", "INTEGER"),
            ],
            "constraints": [
                "FOREIGN KEY (test_id) REFERENCES mock_tests (id) ON DELETE CASCADE",
                "FOREIGN KEY (section_id) REFERENCES mock_test_sections (id) ON DELETE SET NULL",
                "FOREIGN KEY (question_id) REFERENCES mock_questions (id) ON DELETE RESTRICT",
                "UNIQUE (test_id, question_id)",
            ],
        },
        "mock_test_attempts": {
            "columns": [
                ("id", "INTEGER PRIMARY KEY AUTOINCREMENT"),
                ("attempt_uid", "TEXT UNIQUE NOT NULL"),
                ("test_id", "INTEGER NOT NULL"),
                ("attempt_number", "INTEGER NOT NULL DEFAULT 1"),
                ("user_role", "TEXT NOT NULL DEFAULT 'student'"),
                ("user_id", "INTEGER NOT NULL"),
                ("user_name", "TEXT NOT NULL DEFAULT ''"),
                ("status", "TEXT NOT NULL DEFAULT 'in_progress'"),
                ("active_tab_token", "TEXT NOT NULL DEFAULT ''"),
                ("is_practice_incorrect", "INTEGER NOT NULL DEFAULT 0"),
                ("source_attempt_id", "INTEGER"),
                ("test_snapshot_json", "TEXT NOT NULL DEFAULT '{}'"),
                ("question_order_json", "TEXT NOT NULL DEFAULT '[]'"),
                ("option_orders_json", "TEXT NOT NULL DEFAULT '{}'"),
                ("current_question_index", "INTEGER NOT NULL DEFAULT 0"),
                ("current_section_index", "INTEGER NOT NULL DEFAULT 0"),
                ("section_remaining_json", "TEXT NOT NULL DEFAULT '{}'"),
                ("started_at_utc", "TEXT NOT NULL DEFAULT ''"),
                ("last_resumed_at_utc", "TEXT NOT NULL DEFAULT ''"),
                ("paused_at_utc", "TEXT NOT NULL DEFAULT ''"),
                ("submitted_at_utc", "TEXT NOT NULL DEFAULT ''"),
                ("server_deadline_utc", "TEXT NOT NULL DEFAULT ''"),
                ("total_paused_sec", "INTEGER NOT NULL DEFAULT 0"),
                ("remaining_sec_at_pause", "INTEGER NOT NULL DEFAULT 0"),
                ("elapsed_sec", "INTEGER NOT NULL DEFAULT 0"),
                ("created_at_utc", "TEXT NOT NULL DEFAULT ''"),
                ("updated_at_utc", "TEXT NOT NULL DEFAULT ''"),
            ],
            "constraints": [
                "FOREIGN KEY (test_id) REFERENCES mock_tests (id) ON DELETE CASCADE",
            ],
        },
        "mock_test_answers": {
            "columns": [
                ("id", "INTEGER PRIMARY KEY AUTOINCREMENT"),
                ("attempt_id", "INTEGER NOT NULL"),
                ("question_id", "INTEGER NOT NULL"),
                ("selected_options_json", "TEXT NOT NULL DEFAULT '[]'"),
                ("status", "TEXT NOT NULL DEFAULT 'not_visited'"),
                ("is_marked_for_review", "INTEGER NOT NULL DEFAULT 0"),
                ("is_visited", "INTEGER NOT NULL DEFAULT 0"),
                ("is_correct", "INTEGER"),
                ("marks_awarded", "REAL NOT NULL DEFAULT 0"),
                ("answered_at_utc", "TEXT NOT NULL DEFAULT ''"),
                ("updated_at_utc", "TEXT NOT NULL DEFAULT ''"),
            ],
            "constraints": [
                "FOREIGN KEY (attempt_id) REFERENCES mock_test_attempts (id) ON DELETE CASCADE",
                "UNIQUE (attempt_id, question_id)",
            ],
        },
        "mock_test_question_visits": {
            "columns": [
                ("id", "INTEGER PRIMARY KEY AUTOINCREMENT"),
                ("attempt_id", "INTEGER NOT NULL"),
                ("question_id", "INTEGER NOT NULL"),
                ("first_opened_at_utc", "TEXT NOT NULL DEFAULT ''"),
                ("last_opened_at_utc", "TEXT NOT NULL DEFAULT ''"),
                ("total_time_sec", "INTEGER NOT NULL DEFAULT 0"),
                ("visit_count", "INTEGER NOT NULL DEFAULT 0"),
                ("time_before_first_answer_sec", "INTEGER"),
                ("is_time_expired", "INTEGER NOT NULL DEFAULT 0"),
                ("updated_at_utc", "TEXT NOT NULL DEFAULT ''"),
            ],
            "constraints": [
                "FOREIGN KEY (attempt_id) REFERENCES mock_test_attempts (id) ON DELETE CASCADE",
                "UNIQUE (attempt_id, question_id)",
            ],
        },
        "mock_test_events": {
            "columns": [
                ("id", "INTEGER PRIMARY KEY AUTOINCREMENT"),
                ("attempt_id", "INTEGER NOT NULL"),
                ("event_type", "TEXT NOT NULL"),
                ("question_id", "INTEGER"),
                ("payload_json", "TEXT NOT NULL DEFAULT '{}'"),
                ("created_at_utc", "TEXT NOT NULL DEFAULT ''"),
            ],
            "constraints": [
                "FOREIGN KEY (attempt_id) REFERENCES mock_test_attempts (id) ON DELETE CASCADE",
            ],
        },
        "mock_test_results": {
            "columns": [
                ("id", "INTEGER PRIMARY KEY AUTOINCREMENT"),
                ("attempt_id", "INTEGER UNIQUE NOT NULL"),
                ("test_id", "INTEGER NOT NULL"),
                ("user_role", "TEXT NOT NULL DEFAULT 'student'"),
                ("user_id", "INTEGER NOT NULL"),
                ("total_score", "REAL NOT NULL DEFAULT 0"),
                ("max_marks", "REAL NOT NULL DEFAULT 0"),
                ("percentage", "REAL NOT NULL DEFAULT 0"),
                ("passed", "INTEGER NOT NULL DEFAULT 0"),
                ("correct_count", "INTEGER NOT NULL DEFAULT 0"),
                ("incorrect_count", "INTEGER NOT NULL DEFAULT 0"),
                ("unattempted_count", "INTEGER NOT NULL DEFAULT 0"),
                ("accuracy_pct", "REAL NOT NULL DEFAULT 0"),
                ("positive_marks_total", "REAL NOT NULL DEFAULT 0"),
                ("negative_marks_total", "REAL NOT NULL DEFAULT 0"),
                ("time_taken_sec", "INTEGER NOT NULL DEFAULT 0"),
                ("avg_time_per_question_sec", "REAL NOT NULL DEFAULT 0"),
                ("subject_breakdown_json", "TEXT NOT NULL DEFAULT '{}'"),
                ("topic_breakdown_json", "TEXT NOT NULL DEFAULT '{}'"),
                ("difficulty_breakdown_json", "TEXT NOT NULL DEFAULT '{}'"),
                ("section_breakdown_json", "TEXT NOT NULL DEFAULT '{}'"),
                ("computed_at_utc", "TEXT NOT NULL DEFAULT ''"),
            ],
            "constraints": [
                "FOREIGN KEY (attempt_id) REFERENCES mock_test_attempts (id) ON DELETE CASCADE",
                "FOREIGN KEY (test_id) REFERENCES mock_tests (id) ON DELETE CASCADE",
            ],
        },
        "background_jobs": {
            "columns": [
                ("id", "INTEGER PRIMARY KEY AUTOINCREMENT"),
                ("job_uid", "TEXT UNIQUE NOT NULL"),
                ("job_type", "TEXT NOT NULL"),
                ("payload_json", "TEXT NOT NULL DEFAULT '{}'"),
                ("status", "TEXT NOT NULL DEFAULT 'queued'"),
                ("progress_pct", "INTEGER NOT NULL DEFAULT 0"),
                ("result_json", "TEXT DEFAULT ''"),
                ("error_message", "TEXT DEFAULT ''"),
                ("actor_role", "TEXT DEFAULT ''"),
                ("actor_name", "TEXT DEFAULT ''"),
                ("created_at_utc", "TEXT NOT NULL DEFAULT ''"),
                ("updated_at_utc", "TEXT NOT NULL DEFAULT ''"),
            ],
            "constraints": [],
        },
        "fee_ledger_adjustments": {
            "columns": [
                ("id", "INTEGER PRIMARY KEY AUTOINCREMENT"),
                ("original_fee_id", "INTEGER NOT NULL"),
                ("student_id", "INTEGER NOT NULL"),
                ("adjustment_ref", "TEXT UNIQUE NOT NULL"),
                ("adjustment_type", "TEXT NOT NULL DEFAULT 'reversal'"),
                ("amount_delta", "REAL NOT NULL"),
                ("reason", "TEXT NOT NULL DEFAULT ''"),
                ("actor_id", "INTEGER NOT NULL DEFAULT 0"),
                ("actor_name", "TEXT NOT NULL DEFAULT ''"),
                ("created_at", "TEXT NOT NULL DEFAULT ''"),
            ],
            "constraints": [
                "FOREIGN KEY (original_fee_id) REFERENCES fees (id) ON DELETE RESTRICT",
                "FOREIGN KEY (student_id) REFERENCES students (id) ON DELETE CASCADE",
            ],
        },
        "cash_register_locks": {
            "columns": [
                ("id", "INTEGER PRIMARY KEY AUTOINCREMENT"),
                ("register_date", "TEXT UNIQUE NOT NULL"),
                ("expected_cash", "REAL NOT NULL DEFAULT 0"),
                ("declared_cash", "REAL NOT NULL DEFAULT 0"),
                ("variance", "REAL NOT NULL DEFAULT 0"),
                ("notes", "TEXT DEFAULT ''"),
                ("locked_by_id", "INTEGER NOT NULL DEFAULT 0"),
                ("locked_by_name", "TEXT DEFAULT ''"),
                ("locked_at", "TEXT NOT NULL DEFAULT ''"),
            ],
            "constraints": [],
        },
        "payment_webhook_events": {
            "columns": [
                ("id", "INTEGER PRIMARY KEY AUTOINCREMENT"),
                ("event_id", "TEXT UNIQUE NOT NULL"),
                ("provider", "TEXT DEFAULT 'upi'"),
                ("status", "TEXT DEFAULT 'captured'"),
                ("amount", "REAL NOT NULL DEFAULT 0"),
                ("reference_no", "TEXT DEFAULT ''"),
                ("received_at", "TEXT NOT NULL DEFAULT ''"),
            ],
            "constraints": [],
        },
        "homework_assignments": {
            "columns": [
                ("id", "INTEGER PRIMARY KEY AUTOINCREMENT"),
                ("title", "TEXT NOT NULL"),
                ("description", "TEXT DEFAULT ''"),
                ("subject", "TEXT NOT NULL DEFAULT 'General'"),
                ("school_class", "TEXT NOT NULL"),
                ("batch", "TEXT DEFAULT ''"),
                ("due_date", "TEXT NOT NULL DEFAULT ''"),
                ("attachment_file", "TEXT DEFAULT ''"),
                ("teacher_id", "INTEGER NOT NULL DEFAULT 0"),
                ("teacher_name", "TEXT DEFAULT ''"),
                ("created_at", "TEXT NOT NULL DEFAULT ''"),
            ],
            "constraints": [],
        },
        "homework_submissions": {
            "columns": [
                ("id", "INTEGER PRIMARY KEY AUTOINCREMENT"),
                ("assignment_id", "INTEGER NOT NULL"),
                ("student_id", "INTEGER NOT NULL"),
                ("submission_file", "TEXT DEFAULT ''"),
                ("remarks", "TEXT DEFAULT ''"),
                ("status", "TEXT NOT NULL DEFAULT 'Submitted'"),
                ("grade_note", "TEXT DEFAULT ''"),
                ("submitted_at", "TEXT NOT NULL DEFAULT ''"),
                ("reviewed_at", "TEXT DEFAULT ''"),
            ],
            "constraints": [
                "UNIQUE(assignment_id, student_id)",
                "FOREIGN KEY (assignment_id) REFERENCES homework_assignments (id) ON DELETE CASCADE",
                "FOREIGN KEY (student_id) REFERENCES students (id) ON DELETE CASCADE",
            ],
        },
        "student_doubts": {
            "columns": [
                ("id", "INTEGER PRIMARY KEY AUTOINCREMENT"),
                ("student_id", "INTEGER NOT NULL"),
                ("school_class", "TEXT NOT NULL DEFAULT ''"),
                ("batch", "TEXT DEFAULT ''"),
                ("subject", "TEXT NOT NULL DEFAULT 'General'"),
                ("question_text", "TEXT NOT NULL"),
                ("reply_text", "TEXT DEFAULT ''"),
                ("replied_by_role", "TEXT DEFAULT ''"),
                ("replied_by_name", "TEXT DEFAULT ''"),
                ("status", "TEXT NOT NULL DEFAULT 'Open'"),
                ("created_at", "TEXT NOT NULL DEFAULT ''"),
                ("replied_at", "TEXT DEFAULT ''"),
            ],
            "constraints": [
                "FOREIGN KEY (student_id) REFERENCES students (id) ON DELETE CASCADE",
            ],
        },
        "student_leave_requests": {
            "columns": [
                ("id", "INTEGER PRIMARY KEY AUTOINCREMENT"),
                ("student_id", "INTEGER NOT NULL"),
                ("from_date", "TEXT NOT NULL"),
                ("to_date", "TEXT NOT NULL"),
                ("reason", "TEXT NOT NULL"),
                ("status", "TEXT NOT NULL DEFAULT 'Pending'"),
                ("reviewed_by", "TEXT DEFAULT ''"),
                ("reviewed_at", "TEXT DEFAULT ''"),
                ("created_at", "TEXT NOT NULL DEFAULT ''"),
            ],
            "constraints": [
                "FOREIGN KEY (student_id) REFERENCES students (id) ON DELETE CASCADE",
            ],
        },
        "substitute_teacher_assignments": {
            "columns": [
                ("id", "INTEGER PRIMARY KEY AUTOINCREMENT"),
                ("school_class", "TEXT NOT NULL"),
                ("batch", "TEXT DEFAULT ''"),
                ("original_teacher_id", "INTEGER NOT NULL DEFAULT 0"),
                ("substitute_teacher_id", "INTEGER NOT NULL"),
                ("sub_date", "TEXT NOT NULL"),
                ("reason", "TEXT DEFAULT ''"),
                ("created_by", "TEXT DEFAULT ''"),
                ("created_at", "TEXT NOT NULL DEFAULT ''"),
            ],
            "constraints": [],
        },
        "class_timetable": {
            "columns": [
                ("id", "INTEGER PRIMARY KEY AUTOINCREMENT"),
                ("school_class", "TEXT NOT NULL"),
                ("batch", "TEXT DEFAULT ''"),
                ("day_of_week", "TEXT NOT NULL"),
                ("start_time", "TEXT NOT NULL"),
                ("end_time", "TEXT NOT NULL"),
                ("subject", "TEXT NOT NULL"),
                ("teacher_name", "TEXT DEFAULT ''"),
                ("room_name", "TEXT DEFAULT ''"),
                ("updated_at", "TEXT DEFAULT ''"),
            ],
            "constraints": [],
        },
    }


SCHEMA_TABLES = build_schema_tables()
_ALLOWED_TABLES = set(SCHEMA_TABLES.keys())

SCHEMA_INDEXES: List[Tuple[str, str, str, bool]] = [
    ("idx_exam_subjects_exam", "exam_subjects", "exam_id", False),
    ("idx_tsa_exam_teacher", "teacher_subject_assignments", "exam_id, teacher_id", False),
    ("idx_cta_teacher", "class_teacher_assignments", "teacher_id", False),
    ("idx_marks_exam_student", "student_marks", "exam_id, student_id", False),
    ("idx_marks_audit_exam", "marks_audit_log", "exam_id, student_id", False),
    ("idx_migration_student", "class_migration_log", "student_id", False),
    ("idx_teacher_payments_teacher", "teacher_payments", "teacher_id, payment_period", False),
    ("idx_students_class_batch_roll", "students", "school_class, batch, roll_number", False),
    ("idx_students_admission_no", "students", "admission_number", False),
    ("idx_students_name_status", "students", "name, status", False),
    ("idx_attendance_date_batch", "attendance", "att_date, batch, status", False),
    ("idx_fees_student_period", "fees", "student_id, month_year", False),
    ("idx_fees_status_period", "fees", "status, month_year, payment_date", False),
    ("idx_fees_receipt_no", "fees", "receipt_no", False),
    ("idx_fees_verify_token", "fees", "verify_token", False),
    ("idx_teacher_att_date", "teacher_attendance", "att_date, teacher_id", False),
    ("idx_admit_exam_roll", "exam_admit_cards", "exam_roll_number", True),
    ("idx_admit_verify_token", "exam_admit_cards", "verify_token", True),
    ("idx_exam_att_date", "exam_attendance", "exam_id, exam_date", False),
    ("idx_students_bus_route", "students", "bus_route_id", False),
    ("idx_exam_rooms_exam", "exam_rooms", "exam_id", False),
    ("idx_exam_timetable_exam", "exam_timetable", "exam_id, school_class", False),
    ("idx_marks_change_req_exam", "marks_change_requests", "exam_id, status", False),
    ("idx_marks_change_req_student", "marks_change_requests", "student_id", False),
    ("idx_marks_change_req_teachers", "marks_change_requests", "class_teacher_id, subject_teacher_id, status", False),
    ("idx_students_phone", "students", "phone", False),
    ("idx_students_status_class", "students", "status, school_class, batch", False),
    ("idx_subjects_catalog_key", "subjects_catalog", "canonical_key", True),
    ("idx_bg_jobs_status", "background_jobs", "status, id", False),
    ("idx_fee_adj_orig", "fee_ledger_adjustments", "original_fee_id, student_id", False),
    ("idx_hw_class_batch", "homework_assignments", "school_class, batch, due_date", False),
    ("idx_doubts_subject_status", "student_doubts", "school_class, subject, status", False),
    ("idx_leave_student_status", "student_leave_requests", "student_id, status", False),
    ("idx_timetable_class_day", "class_timetable", "school_class, batch, day_of_week", False),
    ("idx_mt_slug", "mock_tests", "slug", True),
    ("idx_mt_status_sched", "mock_tests", "status, starts_at_utc, ends_at_utc", False),
    ("idx_mt_sections_test", "mock_test_sections", "test_id, section_order", False),
    ("idx_mq_subject_topic_diff", "mock_questions", "subject, topic, difficulty, status", False),
    ("idx_mq_options_qid", "mock_question_options", "question_id, display_order", False),
    ("idx_mq_tags_name", "mock_question_tags", "tag_name", False),
    ("idx_mtq_test_order", "mock_test_questions", "test_id, question_order", False),
    ("idx_mta_uid", "mock_test_attempts", "attempt_uid", True),
    ("idx_mta_user_test_status", "mock_test_attempts", "user_role, user_id, test_id, status", False),
    ("idx_mta_test_status", "mock_test_attempts", "test_id, status", False),
    ("idx_mtans_attempt_q", "mock_test_answers", "attempt_id, question_id", True),
    ("idx_mtvis_attempt_q", "mock_test_question_visits", "attempt_id, question_id", True),
    ("idx_mtev_attempt_time", "mock_test_events", "attempt_id, created_at_utc", False),
    ("idx_mtres_user_time", "mock_test_results", "user_role, user_id, computed_at_utc", False),
    ("idx_mtres_test_score", "mock_test_results", "test_id, total_score", False),
]


def _validate_identifier(name: str, label: str) -> str:
    if not _IDENT_RE.match(name):
        raise ValueError(f"Invalid {label}: {name}")
    return name


def _validate_col_type(col_type: str) -> str:
    cleaned = col_type.strip()
    if not cleaned or not _SAFE_COL_DEF_RE.match(cleaned) or ";" in cleaned:
        raise ValueError(f"Invalid column definition: {col_type}")
    return cleaned


def _alter_safe_col_def(col_def: str) -> str:
    cleaned = _validate_col_type(col_def)
    cleaned = re.sub(r"\bPRIMARY\s+KEY\b", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\bAUTOINCREMENT\b", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\bUNIQUE\b", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\bDEFAULT\s+CURRENT_TIMESTAMP\b", "DEFAULT ''", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if re.search(r"\bNOT\s+NULL\b", cleaned, flags=re.IGNORECASE) and not re.search(r"\bDEFAULT\b", cleaned, flags=re.IGNORECASE):
        cleaned += " DEFAULT 0" if cleaned.upper().startswith(("INTEGER", "REAL")) else " DEFAULT ''"
    return cleaned or "TEXT DEFAULT ''"


def _table_exists(cur: sqlite3.Cursor, table_name: str) -> bool:
    row = cur.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table_name,)).fetchone()
    return bool(row)


def _table_columns(cur: sqlite3.Cursor, table_name: str) -> set:
    return {row["name"] for row in cur.execute(f"PRAGMA table_info({table_name})").fetchall()}


def _add_missing_columns(cur: sqlite3.Cursor, table_name: str, col_defs: Dict[str, str]) -> List[str]:
    if table_name not in _ALLOWED_TABLES:
        raise ValueError(f"Unknown table: {table_name}")
    existing = _table_columns(cur, table_name)
    added: List[str] = []
    for col_name, col_type in col_defs.items():
        _validate_identifier(col_name, "column")
        if col_name not in existing:
            cur.execute(f"ALTER TABLE {table_name} ADD COLUMN {col_name} {_alter_safe_col_def(col_type)}")
            added.append(col_name)
    return added


def _run_legacy_migrations(cur: sqlite3.Cursor, now_str: str) -> None:
    """
    Idempotent, non-destructive upgrade path for existing PythonAnywhere databases:
      - Copies legacy `admin` rows into `admins` if `admins` is empty.
      - Backfills `post_office` from legacy `post` / `panchayat` columns without losing data.
      - Backfills `address_line` from `village`, `city_block` from `block`, `postal_code` from `pincode`.
      - Backfills `national_id` from `aadhaar` and `id_doc` from `aadhaar_doc`.
      - Copies legacy `exam_marks_audit_log` rows into `marks_audit_log` if empty.
      - Backfills `exam_admit_cards.exam_roll_number` / `verify_token` if upgrading old admit rows.
    """
    # 1. Legacy `admin` -> `admins`
    if _table_exists(cur, "admin"):
        existing_admins = cur.execute("SELECT COUNT(*) FROM admins").fetchone()[0]
        if existing_admins == 0:
            legacy_cols = _table_columns(cur, "admin")
            rows = cur.execute("SELECT * FROM admin ORDER BY id ASC").fetchall()
            for r in rows:
                rd = dict(r)
                po = (rd.get("post") or rd.get("panchayat") or "") if ("post" in legacy_cols or "panchayat" in legacy_cols) else ""
                cur.execute(
                    """
                    INSERT OR IGNORE INTO admins (
                        username, password_hash, full_name, email, phone, dob,
                        address_line, post_office, police_station, city_block, district, state, country, postal_code,
                        profile_completed, active_session_token, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        rd.get("username") or "admin",
                        rd.get("password_hash") or "",
                        rd.get("full_name") or "Institute Administrator",
                        rd.get("email") or "",
                        rd.get("phone") or "",
                        rd.get("dob") or "",
                        rd.get("address_line") or rd.get("village") or "",
                        rd.get("post_office") or po,
                        rd.get("police_station") or "",
                        rd.get("city_block") or rd.get("block") or "",
                        rd.get("district") or "",
                        rd.get("state") or "",
                        rd.get("country") or "India",
                        rd.get("postal_code") or rd.get("pincode") or "",
                        int(rd.get("profile_completed") or 1),
                        rd.get("active_session_token") or "",
                        rd.get("created_at") or now_str,
                        rd.get("updated_at") or now_str,
                    ),
                )
            if rows:
                cur.execute(
                    "INSERT OR REPLACE INTO system_meta (meta_key, meta_value, updated_at) VALUES ('initial_admin_seeded', '1', ?)",
                    (now_str,),
                )

    # 2. Address column backfill across all tables with legacy columns
    addr_tables = (
        "admins",
        "teachers",
        "students",
        "pending_registrations",
        "profile_edit_requests",
        "teacher_edit_requests",
    )
    for tbl in addr_tables:
        if not _table_exists(cur, tbl):
            continue
        cols = _table_columns(cur, tbl)
        if "village" in cols and "address_line" in cols:
            cur.execute(f"UPDATE {tbl} SET address_line = village WHERE TRIM(COALESCE(address_line, '')) = '' AND TRIM(COALESCE(village, '')) != ''")
        if "post" in cols and "post_office" in cols:
            cur.execute(f"UPDATE {tbl} SET post_office = post WHERE TRIM(COALESCE(post_office, '')) = '' AND TRIM(COALESCE(post, '')) != ''")
        if "panchayat" in cols and "post_office" in cols:
            cur.execute(f"UPDATE {tbl} SET post_office = panchayat WHERE TRIM(COALESCE(post_office, '')) = '' AND TRIM(COALESCE(panchayat, '')) != ''")
        if "block" in cols and "city_block" in cols:
            cur.execute(f"UPDATE {tbl} SET city_block = block WHERE TRIM(COALESCE(city_block, '')) = '' AND TRIM(COALESCE(block, '')) != ''")
        if "pincode" in cols and "postal_code" in cols:
            cur.execute(f"UPDATE {tbl} SET postal_code = pincode WHERE TRIM(COALESCE(postal_code, '')) = '' AND TRIM(COALESCE(pincode, '')) != ''")
        if "aadhaar" in cols and "national_id" in cols:
            cur.execute(f"UPDATE {tbl} SET national_id = aadhaar WHERE TRIM(COALESCE(national_id, '')) = '' AND TRIM(COALESCE(aadhaar, '')) != ''")
        if "aadhaar_doc" in cols and "id_doc" in cols:
            cur.execute(f"UPDATE {tbl} SET id_doc = aadhaar_doc WHERE TRIM(COALESCE(id_doc, '')) = '' AND TRIM(COALESCE(aadhaar_doc, '')) != ''")

    # 3. Legacy `exam_marks_audit_log` -> `marks_audit_log`
    if _table_exists(cur, "exam_marks_audit_log"):
        if cur.execute("SELECT COUNT(*) FROM marks_audit_log").fetchone()[0] == 0:
            old_rows = cur.execute("SELECT * FROM exam_marks_audit_log ORDER BY id ASC").fetchall()
            for r in old_rows:
                cur.execute(
                    """
                    INSERT INTO marks_audit_log (
                        exam_id, student_id, subject_id, old_marks, new_marks,
                        action, is_absent_override, override_reason, changed_by_role, changed_by_name, changed_at
                    ) VALUES (?, ?, ?, ?, ?, ?, 0, '', ?, ?, ?)
                    """,
                    (
                        r["exam_id"], r["student_id"], r["subject_id"],
                        r["old_marks"], r["new_marks"], r["action"],
                        r["changed_by_role"], r["changed_by_name"], r["changed_at"],
                    ),
                )


CURRENT_SCHEMA_VERSION = "2.1.0"


def _is_schema_current(cur: sqlite3.Cursor) -> bool:
    """Fast-path check to skip redundant DDL/backfills once CURRENT_SCHEMA_VERSION is applied."""
    try:
        row = cur.execute(
            "SELECT 1 FROM schema_migrations WHERE version = ? LIMIT 1",
            (CURRENT_SCHEMA_VERSION,),
        ).fetchone()
        if not row:
            return False
        tbls = {
            str(r[0])
            for r in cur.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
        }
        required = {"admins", "students", "teachers", "feature_flags", "institute_settings", "system_meta"}
        return required.issubset(tbls)
    except sqlite3.OperationalError:
        return False


def sync_schema(
    conn: Optional[sqlite3.Connection] = None,
    db_path: Optional[str] = None,
    *,
    force: bool = False,
) -> Dict[str, List[str]]:
    """Create missing tables, add missing columns, run legacy backfills, and ensure indexes."""
    owns = conn is None
    active = conn or get_db_connection(db_path=db_path)
    added_by_table: Dict[str, List[str]] = {}
    now_str = now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")
    try:
        cur = active.cursor()
        if not force and _is_schema_current(cur):
            return added_by_table

        for table_name, spec in SCHEMA_TABLES.items():
            _validate_identifier(table_name, "table")
            col_lines = [f"{c} {_validate_col_type(d)}" for c, d in spec["columns"]]
            ddl = ",\n    ".join(col_lines + list(spec.get("constraints") or []))
            cur.execute(f"CREATE TABLE IF NOT EXISTS {table_name} (\n    {ddl}\n)")
            col_map = {c: d for c, d in spec["columns"] if c not in ("id", "meta_key")}
            added = _add_missing_columns(cur, table_name, col_map)
            if added:
                added_by_table[table_name] = added

        _run_legacy_migrations(cur, now_str)

        for idx_name, tbl_name, col_expr, is_unique in SCHEMA_INDEXES:
            _validate_identifier(idx_name, "index")
            _validate_identifier(tbl_name, "table")
            uniq = "UNIQUE " if is_unique else ""
            try:
                cur.execute(f"CREATE {uniq}INDEX IF NOT EXISTS {idx_name} ON {tbl_name}({col_expr})")
            except sqlite3.OperationalError:
                pass

        from app.database.migrations import apply_migrations
        apply_migrations(active)

        cur.execute(
            "INSERT OR REPLACE INTO schema_migrations (version, name, applied_at_utc, checksum) VALUES (?, ?, ?, ?)",
            (CURRENT_SCHEMA_VERSION, "sync_schema_v2_1_fast_gate", now_str, "builtin"),
        )

        if owns:
            active.commit()
    finally:
        if owns:
            active.close()
    return added_by_table


def get_system_meta(conn: sqlite3.Connection, key: str, default: str = "") -> str:
    row = conn.execute("SELECT meta_value FROM system_meta WHERE meta_key = ?", (key,)).fetchone()
    return str(row["meta_value"]) if row else default


def set_system_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    now_str = now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")
    conn.execute(
        "INSERT OR REPLACE INTO system_meta (meta_key, meta_value, updated_at) VALUES (?, ?, ?)",
        (key, str(value), now_str),
    )


def init_db(db_path: Optional[str] = None) -> None:
    """
    Initialize SQLite schema, seed default module settings non-destructively,
    and perform STRICT ONE-TIME initial Admin & Developer bootstrap ONLY on a
    brand-new database (`system_meta.initial_admin_seeded != '1'` AND 0 rows).
    """
    target = db_path or get_db_path()
    conn = get_db_connection(db_path=target)
    try:
        cur = conn.cursor()
        now_str = now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")
        sync_schema(conn=conn, db_path=target)

        # Seed default module toggles and settings non-destructively (INSERT OR IGNORE)
        cfg = get_institute_config()
        mod_defaults = get_default_module_flags()
        default_settings: List[Tuple[str, str]] = [
            (k, "1" if v else "0") for k, v in mod_defaults.items()
        ] + [
            ("student_registration_open", "1" if cfg.get("ADMISSION_OPEN", True) else "0"),
            ("teacher_registration_open", "1" if cfg.get("TEACHER_REGISTRATION_OPEN", True) else "0"),
            ("principal_signature_path", ""),
            ("receipt_layout", cfg.get("CANDIDATE_RECEIPT_LAYOUT", "2up")),
            ("auto_archive_office_copy", "1" if cfg.get("AUTO_ARCHIVE_OFFICE_COPY", True) else "0"),
            ("otp_channel_mode", "email"),
            ("maintenance_mode", "0"),
            ("maintenance_message", ""),
            ("require_reg_otp", "0"),
        ]
        for s_key, s_val in default_settings:
            cur.execute(
                "INSERT OR IGNORE INTO institute_settings (setting_key, setting_value, updated_by, updated_at) VALUES (?, ?, 'System', ?)",
                (s_key, s_val, now_str),
            )

        # Seed canonical subjects catalog non-destructively from config defaults & existing DB subjects
        seed_subjects: List[str] = list(cfg.get("SUBJECT_OPTIONS_LIST") or [])
        for src_sql in (
            "SELECT DISTINCT subject AS s FROM teachers WHERE TRIM(COALESCE(subject,'')) <> ''",
            "SELECT DISTINCT subject_name AS s FROM exam_subjects WHERE TRIM(COALESCE(subject_name,'')) <> ''",
        ):
            try:
                for sr in cur.execute(src_sql).fetchall():
                    raw_s = str(sr["s"] or "").strip()
                    if raw_s:
                        seed_subjects.append(raw_s)
            except sqlite3.OperationalError:
                pass
        for raw_sub in seed_subjects:
            clean_sub = " ".join(str(raw_sub).strip().split())
            if not clean_sub:
                continue
            ckey = clean_sub.lower()
            cur.execute(
                "INSERT OR IGNORE INTO subjects_catalog (name, canonical_key, created_by, created_at) VALUES (?, ?, 'System', ?)",
                (clean_sub, ckey, now_str),
            )

        # STRICT ONE-TIME INITIAL ADMIN SEEDING
        from app.core.security import get_password_hash_method

        pw_method = get_password_hash_method()
        seeded_flag = get_system_meta(conn, "initial_admin_seeded", "0")
        admin_count = int(cur.execute("SELECT COUNT(*) FROM admins").fetchone()[0])
        if seeded_flag != "1" and admin_count == 0:
            creds = get_bootstrap_credentials()
            pw_hash = generate_password_hash(creds["admin_password"], method=pw_method, salt_length=16)
            cur.execute(
                """
                INSERT INTO admins (username, password_hash, full_name, email, country, profile_completed, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, 1, ?, ?)
                """,
                (
                    creds["admin_username"],
                    pw_hash,
                    creds["admin_name"],
                    creds["admin_email"],
                    cfg.get("DEFAULT_COUNTRY", "India"),
                    now_str,
                    now_str,
                ),
            )
            set_system_meta(conn, "initial_admin_seeded", "1")
        elif seeded_flag != "1" and admin_count > 0:
            # Existing DB already has admins — mark seeded so bootstrap NEVER overwrites
            set_system_meta(conn, "initial_admin_seeded", "1")

        # STRICT ONE-TIME INITIAL DEVELOPER SEEDING
        dev_seeded = get_system_meta(conn, "initial_coder_seeded", "0")
        dev_count = int(cur.execute("SELECT COUNT(*) FROM developers").fetchone()[0])
        if dev_seeded != "1" and dev_count == 0:
            creds = get_bootstrap_credentials()
            dev_hash = generate_password_hash(creds["coder_password"], method=pw_method, salt_length=16)
            cur.execute(
                """
                INSERT INTO developers (username, password_hash, full_name, email, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    creds["coder_username"],
                    dev_hash,
                    creds["coder_name"],
                    creds["coder_email"],
                    now_str,
                    now_str,
                ),
            )
            set_system_meta(conn, "initial_coder_seeded", "1")
        elif dev_seeded != "1" and dev_count > 0:
            set_system_meta(conn, "initial_coder_seeded", "1")

        # Online CBT mock tests & question bank live exclusively in the dedicated
        # examination database (`storage/as_exams.sqlite3`), seeded by `exam_system.database.migrations.init_exam_db()`.
        conn.commit()
    finally:
        conn.close()


def get_setting(key: str, default: str = "", conn: Optional[sqlite3.Connection] = None) -> str:
    owns = conn is None
    c = conn or get_db_connection()
    try:
        row = c.execute("SELECT setting_value FROM institute_settings WHERE setting_key = ?", (key,)).fetchone()
        return str(row["setting_value"]) if row and row["setting_value"] is not None else str(default)
    except Exception:
        return str(default)
    finally:
        if owns:
            c.close()


def set_setting(key: str, value: str, updated_by: str = "Admin", conn: Optional[sqlite3.Connection] = None) -> None:
    owns = conn is None
    c = conn or get_db_connection()
    now_str = now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")
    try:
        c.execute(
            """
            INSERT INTO institute_settings (setting_key, setting_value, updated_by, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(setting_key) DO UPDATE SET
                setting_value = excluded.setting_value,
                updated_by = excluded.updated_by,
                updated_at = excluded.updated_at
            """,
            (str(key), str(value), str(updated_by or "Admin"), now_str),
        )
        if owns:
            c.commit()
    finally:
        if owns:
            c.close()
    try:
        from app.core.cache import ttl_invalidate
        ttl_invalidate(prefix="settings:", )
        ttl_invalidate(prefix="modules:")
        ttl_invalidate(prefix="ctx:")
    except Exception:
        pass


def get_module_flags(conn: Optional[sqlite3.Connection] = None) -> Dict[str, bool]:
    """Return active module flags (SQLite persisted, TTL-cached when `conn is None`)."""
    cache_key = f"modules:{get_db_path()}"
    if conn is None:
        try:
            from app.core.cache import ttl_get
            cached = ttl_get(cache_key)
            if cached is not None:
                return dict(cached)
        except Exception:
            pass
    flags = get_default_module_flags()
    owns = conn is None
    try:
        c = conn or get_db_connection()
        try:
            rows = c.execute("SELECT setting_key, setting_value FROM institute_settings WHERE setting_key LIKE 'module_%'").fetchall()
            for r in rows:
                k = str(r["setting_key"])
                if k in flags:
                    flags[k] = str(r["setting_value"] or "").strip().lower() in ("1", "true", "yes", "on")
        finally:
            if owns:
                c.close()
    except Exception:
        pass
    if conn is None:
        try:
            from app.core.cache import ttl_set
            ttl_set(cache_key, dict(flags), ttl_sec=30.0)
        except Exception:
            pass
    return flags


def get_all_settings(conn: Optional[sqlite3.Connection] = None) -> Dict[str, Any]:
    """Return all institute settings merged with active module flags (TTL-cached when `conn is None`)."""
    cache_key = f"settings:{get_db_path()}"
    if conn is None:
        try:
            from app.core.cache import ttl_get
            cached = ttl_get(cache_key)
            if cached is not None:
                return dict(cached)
        except Exception:
            pass
    cfg = get_institute_config()
    out: Dict[str, Any] = dict(get_module_flags(conn=conn))
    out["student_registration_open"] = bool(cfg.get("ADMISSION_OPEN", True))
    out["teacher_registration_open"] = bool(cfg.get("TEACHER_REGISTRATION_OPEN", True))
    out["receipt_layout"] = cfg.get("CANDIDATE_RECEIPT_LAYOUT", "2up")
    out["auto_archive_office_copy"] = bool(cfg.get("AUTO_ARCHIVE_OFFICE_COPY", True))
    out["otp_channel_mode"] = "email"
    out["maintenance_mode"] = False
    out["maintenance_message"] = ""
    out["require_reg_otp"] = False
    owns = conn is None
    try:
        c = conn or get_db_connection()
        try:
            for r in c.execute("SELECT setting_key, setting_value FROM institute_settings").fetchall():
                k = str(r["setting_key"])
                v = str(r["setting_value"] or "").strip()
                if k.startswith("module_") or k in (
                    "student_registration_open",
                    "teacher_registration_open",
                    "auto_archive_office_copy",
                    "maintenance_mode",
                    "require_reg_otp",
                ):
                    out[k] = v.lower() in ("1", "true", "yes", "on")
                elif k:
                    if k == "otp_channel_mode" and v.lower() not in ("email", "sms", "both"):
                        out[k] = "email"
                    else:
                        out[k] = v
        finally:
            if owns:
                c.close()
    except Exception:
        pass
    if conn is None:
        try:
            from app.core.cache import ttl_set
            ttl_set(cache_key, dict(out), ttl_sec=30.0)
        except Exception:
            pass
    return out


def create_online_backup_zip(db_path: Optional[str] = None) -> Tuple[bytes, str]:
    """
    Create a transaction-safe hot SQLite backup ZIP archive containing BOTH
    `as_institute.sqlite3` and `as_exams.sqlite3` (verified with PRAGMA integrity_check).
    """
    target = db_path or get_db_path()
    if not os.path.isfile(target):
        raise FileNotFoundError("Database file has not been initialized yet.")

    from exam_system.database.connection import get_exam_db_path
    exam_target = get_exam_db_path()

    stamp = now_in_timezone().strftime("%Y%m%d_%H%M%S")
    fd, tmp_db = tempfile.mkstemp(suffix=".sqlite3")
    os.close(fd)
    tmp_exam = ""
    try:
        src = sqlite3.connect(target, timeout=30.0)
        dst = sqlite3.connect(tmp_db)
        try:
            src.backup(dst)
            chk = dst.execute("PRAGMA integrity_check;").fetchall()
            if not (len(chk) == 1 and str(chk[0][0]).lower() == "ok"):
                raise RuntimeError(f"Main DB backup integrity check failed: {chk}")
        finally:
            dst.close()
            src.close()

        if exam_target and os.path.isfile(exam_target):
            efd, tmp_exam = tempfile.mkstemp(suffix=".sqlite3")
            os.close(efd)
            esrc = sqlite3.connect(exam_target, timeout=30.0)
            edst = sqlite3.connect(tmp_exam)
            try:
                esrc.backup(edst)
                echk = edst.execute("PRAGMA integrity_check;").fetchall()
                if not (len(echk) == 1 and str(echk[0][0]).lower() == "ok"):
                    raise RuntimeError(f"Exam DB backup integrity check failed: {echk}")
            finally:
                edst.close()
                esrc.close()

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.write(tmp_db, arcname=f"as_institute_{stamp}.sqlite3")
            if tmp_exam and os.path.isfile(tmp_exam):
                zf.write(tmp_exam, arcname=f"as_exams_{stamp}.sqlite3")
            cfg_path = os.path.join(os.path.dirname(STORAGE_DIR), "config", "institute.cfg")
            if os.path.isfile(cfg_path):
                zf.write(cfg_path, arcname="institute.cfg")
        return buf.getvalue(), f"as_institute_backup_{stamp}.zip"
    finally:
        for p in (tmp_db, tmp_exam):
            if p:
                try:
                    os.remove(p)
                except OSError:
                    pass
