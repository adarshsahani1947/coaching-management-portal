"""
Coaching Management Portal — Extended Non-Destructive Schema Migrations (v1.0.0)
(`app/database/migrations.py`)

Adds extended platform tables, columns, indexes, default feature flags,
retention policies, and versioned DPDP privacy policy without dropping
or altering any existing user data.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from typing import Dict, List, Tuple

from app.config.feature_catalog import FEATURE_FLAG_CATALOG

V2_TABLES_DDL: List[str] = [
    # Schema Migration History Tracking
    """
    CREATE TABLE IF NOT EXISTS schema_migrations (
        version TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        applied_at_utc TEXT NOT NULL,
        checksum TEXT NOT NULL DEFAULT ''
    )
    """,
    # Atomic 5-to-6-digit Admission Number Counter & Permanent Ledger (never reuses numbers)
    """
    CREATE TABLE IF NOT EXISTS admission_counter (
        tenant_id INTEGER PRIMARY KEY,
        last_seq INTEGER NOT NULL DEFAULT 0 CHECK (last_seq BETWEEN 0 AND 999999)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS admission_number_ledger (
        tenant_id INTEGER NOT NULL,
        admission_number TEXT NOT NULL
            CHECK (length(admission_number) BETWEEN 5 AND 6 AND admission_number NOT GLOB '*[^0-9]*' AND admission_number NOT IN ('00000', '000000')),
        state TEXT NOT NULL CHECK (state IN ('reserved', 'assigned', 'released', 'void')),
        pending_registration_id INTEGER,
        student_id INTEGER,
        reserved_at_utc TEXT NOT NULL,
        updated_at_utc TEXT NOT NULL,
        PRIMARY KEY (tenant_id, admission_number)
    )
    """,
    # Persisted User Appearance Preferences (moved out of lazy runtime DDL)
    """
    CREATE TABLE IF NOT EXISTS user_appearance_preferences (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_role TEXT NOT NULL CHECK (user_role IN ('student', 'teacher', 'admin', 'developer')),
        user_id INTEGER NOT NULL,
        theme_mode TEXT NOT NULL DEFAULT 'inherit' CHECK (theme_mode IN ('inherit', 'original', 'light', 'dark')),
        theme_preset TEXT NOT NULL DEFAULT 'inherit',
        spacing_mode TEXT NOT NULL DEFAULT 'inherit' CHECK (spacing_mode IN ('inherit', 'comfortable', 'compact')),
        sidebar_state TEXT NOT NULL DEFAULT 'inherit' CHECK (sidebar_state IN ('inherit', 'expanded', 'collapsed')),
        updated_at_utc TEXT NOT NULL,
        UNIQUE (user_role, user_id)
    )
    """,
    # Customizable Sidebar Navigation Preferences per User
    """
    CREATE TABLE IF NOT EXISTS user_sidebar_preferences (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_role TEXT NOT NULL CHECK (user_role IN ('student', 'teacher', 'admin', 'developer')),
        user_id INTEGER NOT NULL,
        prefs_json TEXT NOT NULL DEFAULT '{}',
        updated_at_utc TEXT NOT NULL,
        UNIQUE (user_role, user_id)
    )
    """,
    # Structured Academic Classes (bilingual + default monthly fee)
    """
    CREATE TABLE IF NOT EXISTS academic_classes (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT UNIQUE COLLATE NOCASE NOT NULL,
        name_hi TEXT DEFAULT '',
        default_monthly_fee REAL NOT NULL DEFAULT 0,
        sort_order INTEGER DEFAULT 0,
        is_active INTEGER NOT NULL DEFAULT 1,
        created_at TEXT DEFAULT ''
    )
    """,
    # Structured Academic Batches (bilingual + timing, room, seat capacity)
    """
    CREATE TABLE IF NOT EXISTS academic_batches (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT UNIQUE COLLATE NOCASE NOT NULL,
        name_hi TEXT DEFAULT '',
        timing_label TEXT DEFAULT '',
        room_label TEXT DEFAULT '',
        seat_capacity INTEGER DEFAULT 0,
        sort_order INTEGER DEFAULT 0,
        is_active INTEGER NOT NULL DEFAULT 1,
        created_at TEXT DEFAULT ''
    )
    """,
    # Institute Expense Ledger (pairs with fees + faculty payouts for Net Surplus)
    """
    CREATE TABLE IF NOT EXISTS institute_expenses (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        expense_date TEXT NOT NULL,
        category TEXT NOT NULL DEFAULT 'General',
        description TEXT DEFAULT '',
        amount REAL NOT NULL DEFAULT 0,
        payment_mode TEXT DEFAULT 'Cash',
        reference_no TEXT DEFAULT '',
        recorded_by TEXT DEFAULT 'Admin',
        created_at TEXT DEFAULT ''
    )
    """,
    # Admission Enquiry / Lead Follow-Up CRM
    """
    CREATE TABLE IF NOT EXISTS admission_enquiries (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        student_name TEXT NOT NULL,
        student_name_hi TEXT DEFAULT '',
        parent_name TEXT DEFAULT '',
        phone TEXT DEFAULT '',
        school_class TEXT DEFAULT '',
        batch TEXT DEFAULT '',
        source TEXT DEFAULT 'Walk-In',
        notes TEXT DEFAULT '',
        follow_up_date TEXT DEFAULT '',
        status TEXT NOT NULL DEFAULT 'New' CHECK (status IN ('New', 'Called', 'Visited', 'Joined', 'Lost')),
        handled_by TEXT DEFAULT '',
        created_at TEXT DEFAULT '',
        updated_at TEXT DEFAULT ''
    )
    """,
    # Class/Batch Scoped Study Notes & Homework Distribution
    """
    CREATE TABLE IF NOT EXISTS study_materials (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        title TEXT NOT NULL,
        title_hi TEXT DEFAULT '',
        description TEXT DEFAULT '',
        school_class TEXT NOT NULL DEFAULT '',
        batch TEXT DEFAULT '',
        subject TEXT DEFAULT 'General',
        material_type TEXT NOT NULL DEFAULT 'Notes',
        file_name TEXT DEFAULT '',
        due_date TEXT DEFAULT '',
        uploaded_by_role TEXT DEFAULT 'admin',
        uploaded_by_id INTEGER DEFAULT 0,
        uploaded_by_name TEXT DEFAULT '',
        created_at TEXT DEFAULT ''
    )
    """,
    # Granular database-backed feature flags
    """
    CREATE TABLE IF NOT EXISTS feature_flags (
        key TEXT PRIMARY KEY,
        title TEXT NOT NULL,
        category TEXT NOT NULL DEFAULT 'General',
        description TEXT NOT NULL DEFAULT '',
        enabled INTEGER NOT NULL DEFAULT 1,
        allowed_roles_json TEXT NOT NULL DEFAULT '["admin"]',
        config_json TEXT NOT NULL DEFAULT '{}',
        updated_by TEXT DEFAULT 'System',
        updated_at TEXT DEFAULT ''
    )
    """,
    # Feature flag audit history
    """
    CREATE TABLE IF NOT EXISTS feature_flag_history (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        flag_key TEXT NOT NULL,
        old_enabled INTEGER,
        new_enabled INTEGER NOT NULL,
        old_config_json TEXT DEFAULT '{}',
        new_config_json TEXT DEFAULT '{}',
        changed_by TEXT NOT NULL,
        changed_role TEXT NOT NULL DEFAULT 'admin',
        changed_at TEXT NOT NULL
    )
    """,
    # Versioned Privacy Policy (DPDP Act 2023 / Rules 2025)
    """
    CREATE TABLE IF NOT EXISTS privacy_policy_versions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        version TEXT UNIQUE NOT NULL,
        title TEXT NOT NULL,
        summary_en TEXT NOT NULL DEFAULT '',
        summary_hi TEXT NOT NULL DEFAULT '',
        full_text_en TEXT NOT NULL DEFAULT '',
        full_text_hi TEXT NOT NULL DEFAULT '',
        effective_date TEXT NOT NULL DEFAULT '',
        is_active INTEGER NOT NULL DEFAULT 0,
        created_at TEXT DEFAULT ''
    )
    """,
    # Purpose-specific Consent Ledger
    """
    CREATE TABLE IF NOT EXISTS consent_records (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_role TEXT NOT NULL,
        user_id INTEGER NOT NULL,
        student_id INTEGER,
        purpose_key TEXT NOT NULL,
        legal_basis TEXT NOT NULL DEFAULT 'consent',
        policy_version TEXT NOT NULL DEFAULT '2.0.0-DPDP',
        status TEXT NOT NULL DEFAULT 'granted',
        guardian_verified INTEGER NOT NULL DEFAULT 0,
        source TEXT NOT NULL DEFAULT 'portal',
        ip_address TEXT DEFAULT '',
        created_at_utc TEXT NOT NULL,
        updated_at_utc TEXT NOT NULL
    )
    """,
    # DSAR: Access, Correction, Erasure, Grievance, Portability
    """
    CREATE TABLE IF NOT EXISTS privacy_requests (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        request_uid TEXT UNIQUE NOT NULL,
        user_role TEXT NOT NULL,
        user_id INTEGER NOT NULL,
        target_student_id INTEGER,
        request_type TEXT NOT NULL,
        subject TEXT NOT NULL DEFAULT '',
        details TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'open',
        resolution_notes TEXT DEFAULT '',
        handled_by TEXT DEFAULT '',
        created_at_utc TEXT NOT NULL,
        updated_at_utc TEXT NOT NULL,
        due_at_utc TEXT DEFAULT ''
    )
    """,
    # CERT-In / DPDP Personal Data Breach Register
    """
    CREATE TABLE IF NOT EXISTS data_breach_incidents (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        incident_uid TEXT UNIQUE NOT NULL,
        severity TEXT NOT NULL DEFAULT 'medium',
        summary TEXT NOT NULL,
        affected_records_est INTEGER NOT NULL DEFAULT 0,
        contained_status TEXT NOT NULL DEFAULT 'investigating',
        cert_in_notified INTEGER NOT NULL DEFAULT 0,
        dpbi_notified INTEGER NOT NULL DEFAULT 0,
        detected_at_utc TEXT NOT NULL,
        reported_by TEXT NOT NULL,
        remediation_notes TEXT DEFAULT '',
        created_at_utc TEXT NOT NULL
    )
    """,
    # Sensitive Identity Document / Aadhaar Reveal Audit
    """
    CREATE TABLE IF NOT EXISTS sensitive_access_audit (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        actor_role TEXT NOT NULL,
        actor_id INTEGER,
        actor_name TEXT NOT NULL,
        target_role TEXT NOT NULL,
        target_id INTEGER NOT NULL,
        field_accessed TEXT NOT NULL,
        reason TEXT DEFAULT '',
        ip_address TEXT DEFAULT '',
        created_at_utc TEXT NOT NULL
    )
    """,
    # TOTP MFA for Administrators & Developers
    """
    CREATE TABLE IF NOT EXISTS user_mfa (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_role TEXT NOT NULL,
        user_id INTEGER NOT NULL,
        secret_enc TEXT NOT NULL,
        pending_secret_enc TEXT DEFAULT '',
        enabled INTEGER NOT NULL DEFAULT 0,
        recovery_hashes_json TEXT NOT NULL DEFAULT '[]',
        enrolled_at_utc TEXT DEFAULT '',
        last_used_at_utc TEXT DEFAULT '',
        UNIQUE(user_role, user_id)
    )
    """,
    # Time-limited Audited Emergency Access Grants (replaces unrestricted MASTER_KEY bypass)
    """
    CREATE TABLE IF NOT EXISTS emergency_access_grants (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        grant_uid TEXT UNIQUE NOT NULL,
        developer_id INTEGER NOT NULL,
        target_role TEXT NOT NULL,
        target_user_id INTEGER NOT NULL,
        reason TEXT NOT NULL,
        mfa_verified INTEGER NOT NULL DEFAULT 0,
        expires_at_ts REAL NOT NULL,
        revoked INTEGER NOT NULL DEFAULT 0,
        created_at_utc TEXT NOT NULL
    )
    """,
    # Configurable Retention Schedules
    """
    CREATE TABLE IF NOT EXISTS retention_policies (
        data_category TEXT PRIMARY KEY,
        retention_days INTEGER NOT NULL,
        legal_basis TEXT NOT NULL DEFAULT '',
        auto_review_enabled INTEGER NOT NULL DEFAULT 1,
        updated_by TEXT DEFAULT 'System',
        updated_at_utc TEXT DEFAULT ''
    )
    """,
    # Centralized Immutable Audit Events
    """
    CREATE TABLE IF NOT EXISTS audit_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        event_type TEXT NOT NULL,
        actor_role TEXT NOT NULL,
        actor_id INTEGER,
        actor_name TEXT DEFAULT '',
        target_type TEXT DEFAULT '',
        target_id TEXT DEFAULT '',
        summary TEXT NOT NULL,
        ip_address TEXT DEFAULT '',
        metadata_json TEXT DEFAULT '{}',
        created_at_utc TEXT NOT NULL
    )
    """,
    # Server-Side Authoritative Web Sessions (Phase 15)
    """
    CREATE TABLE IF NOT EXISTS web_sessions (
        session_id TEXT PRIMARY KEY,
        user_role TEXT NOT NULL,
        user_id INTEGER NOT NULL,
        tenant_id INTEGER NOT NULL DEFAULT 1,
        created_at_ts REAL NOT NULL,
        last_activity_ts REAL NOT NULL,
        expires_at_ts REAL NOT NULL,
        revoked INTEGER NOT NULL DEFAULT 0,
        ip_addr TEXT DEFAULT '',
        user_agent_hash TEXT DEFAULT ''
    )
    """,
    # Multi-Tenant Coaching Centres (Phase 2)
    """
    CREATE TABLE IF NOT EXISTS coaching_centres (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        code TEXT UNIQUE NOT NULL,
        name TEXT NOT NULL,
        full_name TEXT NOT NULL DEFAULT '',
        tagline TEXT DEFAULT '',
        domain TEXT DEFAULT '',
        default_lang TEXT NOT NULL DEFAULT 'en',
        timezone TEXT NOT NULL DEFAULT 'Asia/Kolkata',
        academic_session TEXT NOT NULL DEFAULT '2026-27',
        admission_prefix TEXT NOT NULL DEFAULT 'ASI',
        admission_format TEXT NOT NULL DEFAULT '{prefix}-{year}-{seq:06d}',
        status TEXT NOT NULL DEFAULT 'Active',
        config_json TEXT NOT NULL DEFAULT '{}',
        created_at TEXT DEFAULT CURRENT_TIMESTAMP
    )
    """,
    # Multi-Branch Support per Coaching Centre (Phase 2)
    """
    CREATE TABLE IF NOT EXISTS branches (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        centre_id INTEGER NOT NULL,
        code TEXT NOT NULL,
        name TEXT NOT NULL,
        address TEXT DEFAULT '',
        phone TEXT DEFAULT '',
        is_default INTEGER NOT NULL DEFAULT 0,
        status TEXT NOT NULL DEFAULT 'Active',
        created_at TEXT DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(centre_id, code),
        FOREIGN KEY (centre_id) REFERENCES coaching_centres(id) ON DELETE CASCADE
    )
    """,
    # Atomic Concurrency-Safe Admission Number Sequences (Phase 11)
    """
    CREATE TABLE IF NOT EXISTS admission_sequences (
        tenant_id INTEGER NOT NULL DEFAULT 1,
        branch_code TEXT NOT NULL DEFAULT '',
        academic_year TEXT NOT NULL,
        prefix TEXT NOT NULL,
        last_seq INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (tenant_id, branch_code, academic_year, prefix)
    )
    """,
]

V2_COLUMN_ADDITIONS: List[Tuple[str, str, str]] = [
    ("students", "id_type", "TEXT DEFAULT 'none'"),
    ("students", "national_id_masked", "TEXT DEFAULT ''"),
    ("students", "is_minor", "INTEGER DEFAULT 0"),
    ("students", "guardian_consent_status", "TEXT DEFAULT 'not_required'"),
    ("teachers", "id_type", "TEXT DEFAULT 'none'"),
    ("teachers", "national_id_masked", "TEXT DEFAULT ''"),
    ("pending_registrations", "id_type", "TEXT DEFAULT 'none'"),
    ("pending_registrations", "national_id_masked", "TEXT DEFAULT ''"),
    ("pending_registrations", "is_minor", "INTEGER DEFAULT 0"),
    ("pending_registrations", "guardian_name", "TEXT DEFAULT ''"),
    ("pending_registrations", "guardian_phone", "TEXT DEFAULT ''"),
    ("pending_registrations", "guardian_consent_checked", "INTEGER DEFAULT 0"),
    ("otp_codes", "code_salt", "TEXT DEFAULT ''"),
    ("mock_questions", "passage_text", "TEXT DEFAULT ''"),
    ("mock_questions", "match_pairs_json", "TEXT DEFAULT '[]'"),
    ("mock_questions", "assertion_text", "TEXT DEFAULT ''"),
    ("mock_questions", "reason_text", "TEXT DEFAULT ''"),
    ("mock_questions", "numeric_answer", "TEXT DEFAULT ''"),
    ("mock_questions", "numeric_tolerance", "REAL DEFAULT 0"),
    ("mock_questions", "solution_en", "TEXT DEFAULT ''"),
    ("mock_questions", "solution_hi", "TEXT DEFAULT ''"),
    ("mock_test_answers", "text_answer", "TEXT DEFAULT ''"),
    ("user_mfa", "last_used_step", "INTEGER NOT NULL DEFAULT 0"),
    ("students", "tenant_id", "INTEGER NOT NULL DEFAULT 1"),
    ("students", "branch_id", "INTEGER NOT NULL DEFAULT 1"),
    ("teachers", "tenant_id", "INTEGER NOT NULL DEFAULT 1"),
    ("teachers", "branch_id", "INTEGER NOT NULL DEFAULT 1"),
    ("admins", "tenant_id", "INTEGER NOT NULL DEFAULT 1"),
    ("admins", "branch_id", "INTEGER NOT NULL DEFAULT 1"),
    ("fees", "tenant_id", "INTEGER NOT NULL DEFAULT 1"),
    ("fees", "branch_id", "INTEGER NOT NULL DEFAULT 1"),
    ("attendance", "tenant_id", "INTEGER NOT NULL DEFAULT 1"),
    ("exams", "tenant_id", "INTEGER NOT NULL DEFAULT 1"),
    ("announcements", "tenant_id", "INTEGER NOT NULL DEFAULT 1"),
    ("pending_registrations", "tenant_id", "INTEGER NOT NULL DEFAULT 1"),
    ("pending_registrations", "branch_id", "INTEGER NOT NULL DEFAULT 1"),
    ("students", "legacy_admission_number", "TEXT DEFAULT ''"),
    ("pending_registrations", "legacy_admission_number", "TEXT DEFAULT ''"),
    ("students", "name_hi", "TEXT DEFAULT ''"),
    ("students", "father_name_hi", "TEXT DEFAULT ''"),
    ("students", "mother_name_hi", "TEXT DEFAULT ''"),
    ("students", "address_line_hi", "TEXT DEFAULT ''"),
    ("pending_registrations", "name_hi", "TEXT DEFAULT ''"),
    ("pending_registrations", "father_name_hi", "TEXT DEFAULT ''"),
    ("pending_registrations", "mother_name_hi", "TEXT DEFAULT ''"),
    ("pending_registrations", "address_line_hi", "TEXT DEFAULT ''"),
    ("teachers", "full_name_hi", "TEXT DEFAULT ''"),
    ("teachers", "address_line_hi", "TEXT DEFAULT ''"),
    ("students", "fee_concession_pct", "REAL DEFAULT 0"),
    ("students", "fee_concession_amount", "REAL DEFAULT 0"),
    ("students", "fee_concession_note", "TEXT DEFAULT ''"),
    ("fees", "due_amount", "REAL DEFAULT 0"),
    ("fees", "balance_due", "REAL DEFAULT 0"),
]

V2_INDEXES: List[str] = [
    "CREATE INDEX IF NOT EXISTS idx_ffh_key_time ON feature_flag_history(flag_key, changed_at)",
    "CREATE INDEX IF NOT EXISTS idx_inst_exp_date ON institute_expenses(expense_date, category)",
    "CREATE INDEX IF NOT EXISTS idx_adm_enq_status ON admission_enquiries(status, follow_up_date)",
    "CREATE INDEX IF NOT EXISTS idx_study_mat_cls ON study_materials(school_class, batch, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_consent_user ON consent_records(user_role, user_id, purpose_key)",
    "CREATE INDEX IF NOT EXISTS idx_consent_student ON consent_records(student_id, purpose_key)",
    "CREATE INDEX IF NOT EXISTS idx_privreq_status ON privacy_requests(status, created_at_utc)",
    "CREATE INDEX IF NOT EXISTS idx_privreq_user ON privacy_requests(user_role, user_id)",
    "CREATE INDEX IF NOT EXISTS idx_sens_audit_time ON sensitive_access_audit(created_at_utc)",
    "CREATE INDEX IF NOT EXISTS idx_sens_audit_target ON sensitive_access_audit(target_role, target_id)",
    "CREATE INDEX IF NOT EXISTS idx_audit_events_time ON audit_events(created_at_utc)",
    "CREATE INDEX IF NOT EXISTS idx_audit_events_type ON audit_events(event_type, actor_role)",
    "CREATE INDEX IF NOT EXISTS idx_att_date_status ON attendance(att_date, status)",
    "CREATE INDEX IF NOT EXISTS idx_fees_date_status ON fees(payment_date, status)",
    "CREATE INDEX IF NOT EXISTS idx_ann_active_aud ON announcements(is_active, target_audience)",
    "CREATE INDEX IF NOT EXISTS idx_web_sessions_user ON web_sessions(user_role, user_id, revoked)",
    "CREATE INDEX IF NOT EXISTS idx_web_sessions_exp ON web_sessions(expires_at_ts)",
    "CREATE INDEX IF NOT EXISTS idx_students_tenant ON students(tenant_id, branch_id, status)",
    "CREATE INDEX IF NOT EXISTS idx_teachers_tenant ON teachers(tenant_id, branch_id, status)",
    "CREATE INDEX IF NOT EXISTS idx_fees_tenant ON fees(tenant_id, branch_id, status)",
    "CREATE INDEX IF NOT EXISTS idx_pending_reg_status ON pending_registrations(status, submitted_at)",
    "CREATE INDEX IF NOT EXISTS idx_pending_reg_adm ON pending_registrations(admission_number)",
    "CREATE INDEX IF NOT EXISTS idx_prof_edit_stu_status ON profile_edit_requests(student_id, status)",
    "CREATE INDEX IF NOT EXISTS idx_tchr_edit_t_status ON teacher_edit_requests(teacher_id, status)",
    "CREATE INDEX IF NOT EXISTS idx_otp_lookup ON otp_codes(scope, identifier, consumed, expires_ts)",
    "CREATE INDEX IF NOT EXISTS idx_fees_receipt_no ON fees(receipt_no)",
    "CREATE INDEX IF NOT EXISTS idx_fees_receipt_group ON fees(receipt_group_id)",
    "CREATE INDEX IF NOT EXISTS idx_exams_status_sess ON exams(status, academic_session, tenant_id)",
    "CREATE INDEX IF NOT EXISTS idx_tchr_act_tid ON teacher_activity_log(teacher_id, created_at)",
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_students_adm_unique ON students(LOWER(TRIM(admission_number))) WHERE TRIM(COALESCE(admission_number,'')) != ''",
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_pending_adm5 ON pending_registrations(tenant_id, admission_number) WHERE TRIM(COALESCE(admission_number,'')) != '' AND status = 'Pending'",
]

_ALLOWED_V2_TABLES = {t for t, _, _ in V2_COLUMN_ADDITIONS}


def _existing_cols(cur: sqlite3.Cursor, table_name: str) -> set:
    if table_name not in _ALLOWED_V2_TABLES:
        raise ValueError(f"Table not allowed in migration: {table_name}")
    return {row[1] for row in cur.execute(f"PRAGMA table_info({table_name})").fetchall()}  # nosec B608


def apply_migrations(conn: sqlite3.Connection) -> Dict[str, int]:
    """Idempotently apply all platform tables, columns, indexes, and reference seeds."""
    now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    cur = conn.cursor()
    tables_ensured = 0
    cols_added = 0

    for ddl in V2_TABLES_DDL:
        cur.execute(ddl)
        tables_ensured += 1

    # Safely migrate any legacy parent_student_links consent grants into consent_records before retiring portal
    try:
        has_psl = cur.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='parent_student_links'").fetchone()
        if has_psl:
            legacy_consents = cur.execute(
                "SELECT student_id, verified_by, verified_at, created_at FROM parent_student_links WHERE consent_granted = 1"
            ).fetchall()
            for lc in legacy_consents:
                exists_c = cur.execute(
                    "SELECT 1 FROM consent_records WHERE student_id = ? AND purpose_key = 'minor_educational_processing' AND status = 'granted' LIMIT 1",
                    (int(lc[0]),),
                ).fetchone()
                if not exists_c:
                    cur.execute(
                        """
                        INSERT INTO consent_records
                            (user_role, user_id, student_id, purpose_key, legal_basis, policy_version, status, guardian_verified, source, ip_address, created_at_utc, updated_at_utc)
                        VALUES ('student', ?, ?, 'minor_educational_processing', 'verifiable_parental_consent', '2.0.0-DPDP', 'granted', 1, 'legacy_parent_link_migration', '', ?, ?)
                        """,
                        (int(lc[0]), int(lc[0]), str(lc[2] or lc[3] or now_utc), now_utc),
                    )
    except sqlite3.OperationalError:
        pass

    col_cache: Dict[str, set] = {}
    for table, col, col_def in V2_COLUMN_ADDITIONS:
        if table not in col_cache:
            exists = cur.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
            col_cache[table] = _existing_cols(cur, table) if exists else set()
        if col_cache[table] and col not in col_cache[table]:
            cur.execute(f"ALTER TABLE {table} ADD COLUMN {col} {col_def}")  # nosec B608
            col_cache[table].add(col)
            cols_added += 1

    for idx_sql in V2_INDEXES:
        try:
            cur.execute(idx_sql)
        except sqlite3.OperationalError as exc:
            msg = str(exc).lower()
            if "already exists" not in msg and "no such column" not in msg:
                import logging
                logging.getLogger("as_app_log").warning("Index creation skipped (%s): %s", idx_sql, exc)

    # Idempotently upgrade legacy 5-digit-only CHECK constraints on admission_counter / admission_number_ledger
    # so existing live databases support YYNNN -> YYNNNN rollover (up to 9,999 admissions/year) without data loss.
    ac_row = cur.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='admission_counter'").fetchone()
    if ac_row and ac_row[0] and "99999)" in str(ac_row[0]) and "999999)" not in str(ac_row[0]):
        cur.execute("CREATE TABLE admission_counter_v2 (tenant_id INTEGER PRIMARY KEY, last_seq INTEGER NOT NULL DEFAULT 0 CHECK (last_seq BETWEEN 0 AND 999999))")
        cur.execute("INSERT INTO admission_counter_v2 (tenant_id, last_seq) SELECT tenant_id, last_seq FROM admission_counter")
        cur.execute("DROP TABLE admission_counter")
        cur.execute("ALTER TABLE admission_counter_v2 RENAME TO admission_counter")

    anl_row = cur.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='admission_number_ledger'").fetchone()
    if anl_row and anl_row[0] and "length(admission_number) = 5" in str(anl_row[0]):
        cur.execute(
            """
            CREATE TABLE admission_number_ledger_v2 (
                tenant_id INTEGER NOT NULL,
                admission_number TEXT NOT NULL
                    CHECK (length(admission_number) BETWEEN 5 AND 6 AND admission_number NOT GLOB '*[^0-9]*' AND admission_number NOT IN ('00000', '000000')),
                state TEXT NOT NULL CHECK (state IN ('reserved', 'assigned', 'released', 'void')),
                pending_registration_id INTEGER,
                student_id INTEGER,
                reserved_at_utc TEXT NOT NULL,
                updated_at_utc TEXT NOT NULL,
                PRIMARY KEY (tenant_id, admission_number)
            )
            """
        )
        cur.execute(
            """
            INSERT INTO admission_number_ledger_v2
                (tenant_id, admission_number, state, pending_registration_id, student_id, reserved_at_utc, updated_at_utc)
            SELECT tenant_id, admission_number, state, pending_registration_id, student_id, reserved_at_utc, updated_at_utc
            FROM admission_number_ledger
            """
        )
        cur.execute("DROP TABLE admission_number_ledger")
        cur.execute("ALTER TABLE admission_number_ledger_v2 RENAME TO admission_number_ledger")

    # DB-level 5-to-6-digit YYNNN/YYNNNN TEXT admission number validation triggers
    # Supports up to 999 (YY001-YY999) and auto-expands seamlessly to 9,999/year (YY1000-YY9999)
    for _old_trg in (
        "trg_students_adm5_insert",
        "trg_students_adm5_update",
        "trg_pending_adm5_insert",
        "trg_pending_adm5_update",
    ):
        try:
            cur.execute(f"DROP TRIGGER IF EXISTS {_old_trg}")
        except sqlite3.OperationalError:
            pass

    _ADM_TRIGGER_SQLS = (
        """
        CREATE TRIGGER IF NOT EXISTS trg_students_adm5_insert
        BEFORE INSERT ON students
        WHEN TRIM(COALESCE(NEW.admission_number, '')) <> ''
         AND (length(TRIM(NEW.admission_number)) NOT BETWEEN 5 AND 6
              OR TRIM(NEW.admission_number) GLOB '*[^0-9]*'
              OR TRIM(NEW.admission_number) IN ('00000', '000000'))
        BEGIN
            SELECT RAISE(ABORT, 'admission_number must be 5 or 6 digits (YY001-YY999 or YY1000-YY9999)');
        END;
        """,
        """
        CREATE TRIGGER IF NOT EXISTS trg_students_adm5_update
        BEFORE UPDATE OF admission_number ON students
        WHEN TRIM(COALESCE(NEW.admission_number, '')) <> ''
         AND NEW.admission_number <> OLD.admission_number
         AND (length(TRIM(NEW.admission_number)) NOT BETWEEN 5 AND 6
              OR TRIM(NEW.admission_number) GLOB '*[^0-9]*'
              OR TRIM(NEW.admission_number) IN ('00000', '000000'))
        BEGIN
            SELECT RAISE(ABORT, 'admission_number must be 5 or 6 digits (YY001-YY999 or YY1000-YY9999)');
        END;
        """,
        """
        CREATE TRIGGER IF NOT EXISTS trg_pending_adm5_insert
        BEFORE INSERT ON pending_registrations
        WHEN TRIM(COALESCE(NEW.admission_number, '')) <> ''
         AND (length(TRIM(NEW.admission_number)) NOT BETWEEN 5 AND 6
              OR TRIM(NEW.admission_number) GLOB '*[^0-9]*'
              OR TRIM(NEW.admission_number) IN ('00000', '000000'))
        BEGIN
            SELECT RAISE(ABORT, 'admission_number must be 5 or 6 digits (YY001-YY999 or YY1000-YY9999)');
        END;
        """,
        """
        CREATE TRIGGER IF NOT EXISTS trg_pending_adm5_update
        BEFORE UPDATE OF admission_number ON pending_registrations
        WHEN TRIM(COALESCE(NEW.admission_number, '')) <> ''
         AND NEW.admission_number <> OLD.admission_number
         AND (length(TRIM(NEW.admission_number)) NOT BETWEEN 5 AND 6
              OR TRIM(NEW.admission_number) GLOB '*[^0-9]*'
              OR TRIM(NEW.admission_number) IN ('00000', '000000'))
        BEGIN
            SELECT RAISE(ABORT, 'admission_number must be 5 or 6 digits (YY001-YY999 or YY1000-YY9999)');
        END;
        """,
        """
        CREATE TRIGGER IF NOT EXISTS trg_audit_events_no_update
        BEFORE UPDATE ON audit_events
        BEGIN
            SELECT RAISE(ABORT, 'audit_events is append-only');
        END;
        """,
        """
        CREATE TRIGGER IF NOT EXISTS trg_audit_events_no_delete
        BEFORE DELETE ON audit_events
        BEGIN
            SELECT RAISE(ABORT, 'audit_events is append-only');
        END;
        """,
        """
        CREATE TRIGGER IF NOT EXISTS trg_sensitive_audit_no_update
        BEFORE UPDATE ON sensitive_access_audit
        BEGIN
            SELECT RAISE(ABORT, 'sensitive_access_audit is append-only');
        END;
        """,
        """
        CREATE TRIGGER IF NOT EXISTS trg_sensitive_audit_no_delete
        BEFORE DELETE ON sensitive_access_audit
        BEGIN
            SELECT RAISE(ABORT, 'sensitive_access_audit is append-only');
        END;
        """,
    )
    for t_sql in _ADM_TRIGGER_SQLS:
        try:
            cur.execute(t_sql)
        except sqlite3.OperationalError:
            pass

    # Record current schema migration version idempotently
    cur.execute(
        "INSERT OR IGNORE INTO schema_migrations (version, name, applied_at_utc, checksum) VALUES (?, ?, ?, ?)",
        ("2.0.0", "v2_modernization_5digit_adm_and_cleanup", now_utc, "builtin"),
    )

    # Seed feature flags non-destructively (mirroring legacy institute_settings flags if set)
    legacy_kv = {}
    try:
        for r in cur.execute("SELECT setting_key, setting_value FROM institute_settings").fetchall():
            legacy_kv[str(r[0])] = str(r[1])
    except sqlite3.OperationalError:
        pass

    for f in FEATURE_FLAG_CATALOG:
        enabled = 1 if f["default_enabled"] else 0
        lk = f.get("legacy_key")
        if lk and lk in legacy_kv:
            enabled = 1 if legacy_kv[lk].strip().lower() in ("1", "true", "yes", "on") else 0
        cur.execute(
            """
            INSERT OR IGNORE INTO feature_flags
                (key, title, category, description, enabled, allowed_roles_json, config_json, updated_by, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, '{}', 'System', ?)
            """,
            (
                f["key"],
                f["title"],
                f["category"],
                f["description"],
                enabled,
                json.dumps(f["allowed_roles"]),
                now_utc,
            ),
        )

    # Seed retention policies
    retention_defaults = [
        ("security_logs", 365, "CERT-In 2022 Directions / DPDP Rules 2025 minimum 1-year log retention"),
        ("optional_aadhaar", 365, "Data minimization; purge optional Aadhaar promptly when no longer required"),
        ("academic_records", 1825, "Enrollment plus 5 academic years for transcripts and verification"),
        ("financial_receipts", 2555, "Statutory accounting / tax audit retention (7 years)"),
        ("ai_chat_history", 0, "Ephemeral client-side only; not stored server-side by default"),
    ]
    for cat, days, basis in retention_defaults:
        cur.execute(
            """
            INSERT OR IGNORE INTO retention_policies
                (data_category, retention_days, legal_basis, auto_review_enabled, updated_by, updated_at_utc)
            VALUES (?, ?, ?, 1, 'System', ?)
            """,
            (cat, days, basis, now_utc),
        )

    # Seed active v1.0.0-DPDP privacy policy version
    cur.execute(
        """
        INSERT OR IGNORE INTO privacy_policy_versions
            (version, title, summary_en, summary_hi, full_text_en, full_text_hi, effective_date, is_active, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)
        """,
        (
            "2.0.0-DPDP",
            "Coaching Portal Privacy Notice & Data Protection Policy (v2.0)",
            "Explains what personal data we collect, why we process it, optional Aadhaar handling, under-18 guardian safeguards, and your DPDP Act 2023 rights (access, correction, erasure, grievance redressal).",
            "यह गोपनीयता सूचना बताती है कि हम कौन-सा व्यक्तिगत डेटा एकत्र करते हैं, उसका उपयोग क्यों किया जाता है, आधार की वैकल्पिकता, नाबालिग छात्रों हेतु अभिभावक सहमति, और DPDP अधिनियम 2023 के तहत आपके अधिकार।",
            (
                "AS Institute collects only necessary academic, attendance, fee, and examination data to deliver coaching services. "
                "Aadhaar is strictly optional for admission and account registration; alternative valid IDs are accepted. "
                "Any voluntarily retained Aadhaar number is encrypted at rest, masked in displays, and audited on access. "
                "For learners under 18 years of age, verifiable guardian linkage and parental consent workflows apply. "
                "Data principals may exercise rights of access (including PDF export), correction, consent withdrawal, erasure "
                "(subject to statutory financial/academic retention), and grievance redressal through the Privacy Center."
            ),
            (
                "AS संस्थान केवल आवश्यक शैक्षणिक, उपस्थिति, शुल्क एवं परीक्षा संबंधी डेटा एकत्र करता है। "
                "प्रवेश और पंजीकरण के लिए आधार पूरी तरह वैकल्पिक है; अन्य वैध पहचान पत्र स्वीकार्य हैं। "
                "18 वर्ष से कम आयु के छात्रों हेतु अभिभावक सत्यापन एवं सहमति प्रक्रिया लागू है। "
                "आप गोपनीयता केंद्र से अपने डेटा का PDF निर्यात, सुधार, सहमति वापसी, विलोपन और शिकायत दर्ज कर सकते हैं।"
            ),
            "2026-12-24",
            now_utc,
        ),
    )

    # Seed default Coaching Centre (id=1, MAIN) and Branch (id=1, HQ) non-destructively
    cur.execute(
        """
        INSERT OR IGNORE INTO coaching_centres
            (id, code, name, full_name, tagline, domain, default_lang, timezone, academic_session, admission_prefix, admission_format, status, config_json, created_at)
        VALUES (1, 'MAIN', 'Main Campus', 'Primary Coaching Centre', '', '', 'en', 'Asia/Kolkata', '2026-27', 'ASI', '{prefix}-{year}-{seq:06d}', 'Active', '{}', ?)
        """,
        (now_utc,),
    )
    cur.execute(
        """
        INSERT OR IGNORE INTO branches
            (id, centre_id, code, name, address, phone, is_default, status, created_at)
        VALUES (1, 1, 'HQ', 'Headquarters Branch', '', '', 1, 'Active', ?)
        """,
        (now_utc,),
    )

    return {"tables_ensured": tables_ensured, "cols_added": cols_added}
