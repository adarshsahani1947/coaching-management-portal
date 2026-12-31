"""Unified Schema, Migrations & Seed Loader for the Dedicated Examination Database (`storage/as_exams.sqlite3`).

Consolidates ALL Online CBT Tests, Reusable Question Bank, Categories, AI Paper Import,
Printable Papers, Guest Examination Sessions, Attempts, Answers & Results into ONE
authoritative engine stored exclusively in the dedicated Exam DB.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from app.config.settings import STORAGE_DIR
from app.database.connection import open_sqlite_connection
from exam_system.database.connection import get_exam_db_path

logger = logging.getLogger("as_app_log")

EXAM_SCHEMA_DDL: List[str] = [
    """
    CREATE TABLE IF NOT EXISTS schema_migrations (
        version TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        applied_at_utc TEXT NOT NULL,
        checksum TEXT NOT NULL DEFAULT ''
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS exam_meta (
        meta_key TEXT PRIMARY KEY,
        meta_value TEXT NOT NULL DEFAULT '',
        updated_at_utc TEXT NOT NULL DEFAULT ''
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS exam_categories (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        tenant_id INTEGER NOT NULL DEFAULT 1,
        code TEXT NOT NULL,
        name_en TEXT NOT NULL,
        name_hi TEXT DEFAULT '',
        description TEXT DEFAULT '',
        is_active INTEGER NOT NULL DEFAULT 1,
        created_at_utc TEXT NOT NULL,
        UNIQUE(tenant_id, code)
    )
    """,
    # Canonical Unified CBT Tests Table
    """
    CREATE TABLE IF NOT EXISTS mock_tests (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        tenant_id INTEGER NOT NULL DEFAULT 1,
        category_id INTEGER,
        slug TEXT UNIQUE NOT NULL,
        title TEXT NOT NULL,
        description TEXT DEFAULT '',
        instructions TEXT DEFAULT '',
        instructions_hi TEXT DEFAULT '',
        test_type TEXT NOT NULL DEFAULT 'full_length',
        subject TEXT DEFAULT 'General',
        topics_json TEXT NOT NULL DEFAULT '[]',
        default_lang TEXT NOT NULL DEFAULT 'en',
        allow_guest INTEGER NOT NULL DEFAULT 1,
        eligible_classes_json TEXT NOT NULL DEFAULT '[]',
        eligible_batches_json TEXT NOT NULL DEFAULT '[]',
        total_questions INTEGER NOT NULL DEFAULT 0,
        total_marks REAL NOT NULL DEFAULT 0,
        duration_sec INTEGER NOT NULL DEFAULT 3600,
        starts_at_utc TEXT DEFAULT '',
        ends_at_utc TEXT DEFAULT '',
        max_attempts INTEGER NOT NULL DEFAULT 0,
        passing_marks REAL NOT NULL DEFAULT 0,
        negative_marking_enabled INTEGER NOT NULL DEFAULT 1,
        default_pos_marks REAL NOT NULL DEFAULT 4.0,
        default_neg_marks REAL NOT NULL DEFAULT 1.0,
        randomize_questions INTEGER NOT NULL DEFAULT 0,
        randomize_options INTEGER NOT NULL DEFAULT 0,
        has_sections INTEGER NOT NULL DEFAULT 0,
        per_question_time_limit_sec INTEGER NOT NULL DEFAULT 0,
        allow_pause INTEGER NOT NULL DEFAULT 1,
        allow_resume INTEGER NOT NULL DEFAULT 1,
        result_visibility TEXT NOT NULL DEFAULT 'immediate',
        explanation_visibility TEXT NOT NULL DEFAULT 'immediate',
        results_released_at_utc TEXT DEFAULT '',
        auto_submit_on_timeout INTEGER NOT NULL DEFAULT 1,
        status TEXT NOT NULL DEFAULT 'draft',
        archived_at_utc TEXT DEFAULT '',
        version INTEGER NOT NULL DEFAULT 1,
        created_by_role TEXT NOT NULL DEFAULT 'admin',
        created_by_id INTEGER,
        created_by_name TEXT DEFAULT 'Admin',
        strict_section_order INTEGER NOT NULL DEFAULT 0,
        ui_mode TEXT NOT NULL DEFAULT 'standard',
        syllabus_json TEXT NOT NULL DEFAULT '',
        created_at_utc TEXT NOT NULL,
        updated_at_utc TEXT NOT NULL,
        FOREIGN KEY (category_id) REFERENCES exam_categories(id) ON DELETE SET NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS mock_test_sections (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        test_id INTEGER NOT NULL,
        name TEXT NOT NULL,
        subject TEXT DEFAULT '',
        section_order INTEGER NOT NULL DEFAULT 1,
        duration_sec INTEGER NOT NULL DEFAULT 0,
        pos_marks REAL,
        neg_marks REAL,
        question_count INTEGER NOT NULL DEFAULT 0,
        parent_section_id INTEGER DEFAULT NULL,
        part_label TEXT NOT NULL DEFAULT '',
        is_bilingual INTEGER NOT NULL DEFAULT 1,
        FOREIGN KEY (test_id) REFERENCES mock_tests(id) ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS mock_questions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        tenant_id INTEGER NOT NULL DEFAULT 1,
        question_type TEXT NOT NULL DEFAULT 'single_mcq',
        question_text_en TEXT DEFAULT '',
        question_text_hi TEXT DEFAULT '',
        direction_text_en TEXT NOT NULL DEFAULT '',
        direction_text_hi TEXT NOT NULL DEFAULT '',
        explanation_en TEXT DEFAULT '',
        explanation_hi TEXT DEFAULT '',
        solution_en TEXT DEFAULT '',
        solution_hi TEXT DEFAULT '',
        subject TEXT NOT NULL DEFAULT 'General',
        topic TEXT DEFAULT '',
        chapter TEXT DEFAULT '',
        difficulty TEXT NOT NULL DEFAULT 'medium',
        pos_marks REAL,
        neg_marks REAL,
        image_url TEXT DEFAULT '',
        solution_image_url TEXT DEFAULT '',
        table_en_json TEXT DEFAULT '',
        table_hi_json TEXT DEFAULT '',
        passage_text TEXT DEFAULT '',
        passage_text_hi TEXT NOT NULL DEFAULT '',
        match_pairs_json TEXT DEFAULT '[]',
        assertion_text TEXT DEFAULT '',
        reason_text TEXT DEFAULT '',
        numeric_answer TEXT DEFAULT '',
        numeric_tolerance REAL DEFAULT 0,
        math_enabled INTEGER NOT NULL DEFAULT 0,
        status TEXT NOT NULL DEFAULT 'published',
        created_by_role TEXT NOT NULL DEFAULT 'admin',
        created_by_id INTEGER,
        created_at_utc TEXT NOT NULL,
        updated_at_utc TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS mock_question_options (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        question_id INTEGER NOT NULL,
        option_key TEXT NOT NULL,
        option_text_en TEXT DEFAULT '',
        option_text_hi TEXT DEFAULT '',
        image_url TEXT DEFAULT '',
        is_correct INTEGER NOT NULL DEFAULT 0,
        display_order INTEGER NOT NULL DEFAULT 1,
        UNIQUE(question_id, option_key),
        FOREIGN KEY (question_id) REFERENCES mock_questions(id) ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS mock_question_tags (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        question_id INTEGER NOT NULL,
        tag_name TEXT NOT NULL,
        UNIQUE(question_id, tag_name),
        FOREIGN KEY (question_id) REFERENCES mock_questions(id) ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS mock_question_tables (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        question_id INTEGER NOT NULL,
        lang TEXT NOT NULL DEFAULT 'en',
        title TEXT DEFAULT '',
        headers_json TEXT NOT NULL DEFAULT '[]',
        display_order INTEGER NOT NULL DEFAULT 1,
        created_at_utc TEXT NOT NULL DEFAULT '',
        FOREIGN KEY (question_id) REFERENCES mock_questions(id) ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS mock_question_table_rows (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        table_id INTEGER NOT NULL,
        row_index INTEGER NOT NULL DEFAULT 0,
        cells_json TEXT NOT NULL DEFAULT '[]',
        FOREIGN KEY (table_id) REFERENCES mock_question_tables(id) ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS mock_question_figures (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        question_id INTEGER NOT NULL,
        figure_role TEXT NOT NULL DEFAULT 'question',
        option_key TEXT DEFAULT '',
        caption_en TEXT DEFAULT '',
        caption_hi TEXT DEFAULT '',
        mime_type TEXT DEFAULT '',
        image_url TEXT NOT NULL DEFAULT '',
        display_order INTEGER NOT NULL DEFAULT 1,
        created_at_utc TEXT NOT NULL DEFAULT '',
        FOREIGN KEY (question_id) REFERENCES mock_questions(id) ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS mock_test_questions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        test_id INTEGER NOT NULL,
        section_id INTEGER,
        question_id INTEGER NOT NULL,
        question_order INTEGER NOT NULL DEFAULT 1,
        pos_marks_override REAL,
        neg_marks_override REAL,
        time_limit_sec_override INTEGER,
        UNIQUE(test_id, question_id),
        FOREIGN KEY (test_id) REFERENCES mock_tests(id) ON DELETE CASCADE,
        FOREIGN KEY (section_id) REFERENCES mock_test_sections(id) ON DELETE SET NULL,
        FOREIGN KEY (question_id) REFERENCES mock_questions(id) ON DELETE RESTRICT
    )
    """,
    # Isolated Guest Examination Sessions (NEVER grants full student portal login!)
    """
    CREATE TABLE IF NOT EXISTS guest_exam_sessions (
        session_uid TEXT PRIMARY KEY,
        tenant_id INTEGER NOT NULL DEFAULT 1,
        student_id INTEGER NOT NULL,
        admission_number TEXT NOT NULL,
        candidate_name TEXT NOT NULL,
        candidate_village TEXT DEFAULT '',
        school_class TEXT DEFAULT '',
        batch TEXT DEFAULT '',
        ip_addr TEXT DEFAULT '',
        user_agent_hash TEXT DEFAULT '',
        created_at_ts REAL NOT NULL,
        expires_at_ts REAL NOT NULL,
        last_activity_ts REAL NOT NULL,
        revoked INTEGER NOT NULL DEFAULT 0
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS mock_test_attempts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        tenant_id INTEGER NOT NULL DEFAULT 1,
        attempt_uid TEXT UNIQUE NOT NULL,
        test_id INTEGER NOT NULL,
        attempt_number INTEGER NOT NULL DEFAULT 1,
        user_role TEXT NOT NULL,
        user_id INTEGER NOT NULL,
        user_name TEXT DEFAULT '',
        candidate_name TEXT DEFAULT '',
        candidate_admission_no TEXT DEFAULT '',
        selected_lang TEXT NOT NULL DEFAULT 'en',
        is_guest_access INTEGER NOT NULL DEFAULT 0,
        guest_session_uid TEXT DEFAULT '',
        status TEXT NOT NULL DEFAULT 'in_progress',
        active_tab_token TEXT DEFAULT '',
        is_practice_incorrect INTEGER NOT NULL DEFAULT 0,
        source_attempt_id INTEGER,
        test_snapshot_json TEXT NOT NULL,
        question_order_json TEXT NOT NULL,
        option_orders_json TEXT NOT NULL,
        current_question_index INTEGER NOT NULL DEFAULT 0,
        current_section_index INTEGER NOT NULL DEFAULT 0,
        section_remaining_json TEXT NOT NULL DEFAULT '{}',
        submitted_sections_json TEXT NOT NULL DEFAULT '[]',
        active_section_id INTEGER DEFAULT NULL,
        section_started_at_utc TEXT DEFAULT NULL,
        started_at_utc TEXT NOT NULL,
        last_resumed_at_utc TEXT NOT NULL,
        paused_at_utc TEXT DEFAULT NULL,
        submitted_at_utc TEXT DEFAULT '',
        server_deadline_utc TEXT NOT NULL,
        total_paused_sec INTEGER NOT NULL DEFAULT 0,
        remaining_sec_at_pause INTEGER,
        elapsed_sec INTEGER NOT NULL DEFAULT 0,
        created_at_utc TEXT NOT NULL,
        updated_at_utc TEXT NOT NULL,
        FOREIGN KEY (test_id) REFERENCES mock_tests(id) ON DELETE RESTRICT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS mock_test_answers (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        attempt_id INTEGER NOT NULL,
        question_id INTEGER NOT NULL,
        selected_options_json TEXT NOT NULL DEFAULT '[]',
        text_answer TEXT DEFAULT '',
        status TEXT NOT NULL DEFAULT 'not_visited',
        is_marked_for_review INTEGER NOT NULL DEFAULT 0,
        is_visited INTEGER NOT NULL DEFAULT 0,
        is_correct INTEGER,
        marks_awarded REAL NOT NULL DEFAULT 0,
        answered_at_utc TEXT DEFAULT '',
        updated_at_utc TEXT NOT NULL,
        UNIQUE(attempt_id, question_id),
        FOREIGN KEY (attempt_id) REFERENCES mock_test_attempts(id) ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS mock_test_question_visits (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        attempt_id INTEGER NOT NULL,
        question_id INTEGER NOT NULL,
        first_opened_at_utc TEXT NOT NULL,
        last_opened_at_utc TEXT NOT NULL,
        total_time_sec INTEGER NOT NULL DEFAULT 0,
        visit_count INTEGER NOT NULL DEFAULT 1,
        time_before_first_answer_sec INTEGER,
        is_time_expired INTEGER NOT NULL DEFAULT 0,
        updated_at_utc TEXT NOT NULL DEFAULT '',
        UNIQUE(attempt_id, question_id),
        FOREIGN KEY (attempt_id) REFERENCES mock_test_attempts(id) ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS mock_test_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        attempt_id INTEGER NOT NULL,
        event_type TEXT NOT NULL,
        question_id INTEGER,
        payload_json TEXT DEFAULT '{}',
        created_at_utc TEXT NOT NULL,
        FOREIGN KEY (attempt_id) REFERENCES mock_test_attempts(id) ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS mock_test_results (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        tenant_id INTEGER NOT NULL DEFAULT 1,
        attempt_id INTEGER UNIQUE NOT NULL,
        test_id INTEGER NOT NULL,
        user_role TEXT NOT NULL,
        user_id INTEGER NOT NULL,
        total_questions INTEGER NOT NULL DEFAULT 0,
        attempted_count INTEGER NOT NULL DEFAULT 0,
        correct_count INTEGER NOT NULL DEFAULT 0,
        incorrect_count INTEGER NOT NULL DEFAULT 0,
        unattempted_count INTEGER NOT NULL DEFAULT 0,
        total_score REAL NOT NULL DEFAULT 0,
        max_marks REAL NOT NULL DEFAULT 0,
        percentage REAL NOT NULL DEFAULT 0,
        passed INTEGER NOT NULL DEFAULT 0,
        accuracy_pct REAL NOT NULL DEFAULT 0,
        positive_marks_total REAL NOT NULL DEFAULT 0,
        negative_marks_total REAL NOT NULL DEFAULT 0,
        time_taken_sec INTEGER NOT NULL DEFAULT 0,
        avg_time_per_question_sec REAL NOT NULL DEFAULT 0,
        subject_breakdown_json TEXT DEFAULT '{}',
        topic_breakdown_json TEXT DEFAULT '{}',
        difficulty_breakdown_json TEXT DEFAULT '{}',
        section_breakdown_json TEXT DEFAULT '{}',
        computed_at_utc TEXT NOT NULL,
        FOREIGN KEY (attempt_id) REFERENCES mock_test_attempts(id) ON DELETE CASCADE,
        FOREIGN KEY (test_id) REFERENCES mock_tests(id) ON DELETE RESTRICT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS question_reports (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        attempt_id INTEGER,
        test_id INTEGER,
        question_id INTEGER NOT NULL,
        reporter_role TEXT NOT NULL,
        reporter_id INTEGER,
        reporter_name TEXT NOT NULL DEFAULT '',
        error_category TEXT NOT NULL DEFAULT 'question_error',
        route_path TEXT NOT NULL DEFAULT '',
        reason TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'open',
        resolution_note TEXT NOT NULL DEFAULT '',
        resolved_by_role TEXT NOT NULL DEFAULT '',
        resolved_by_id INTEGER DEFAULT NULL,
        resolved_by_name TEXT NOT NULL DEFAULT '',
        created_at_utc TEXT NOT NULL,
        updated_at_utc TEXT NOT NULL DEFAULT ''
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS exam_import_batches (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        tenant_id INTEGER NOT NULL DEFAULT 1,
        exam_id INTEGER,
        source_filename TEXT DEFAULT '',
        language TEXT DEFAULT 'both',
        question_count INTEGER NOT NULL DEFAULT 0,
        warnings_json TEXT DEFAULT '[]',
        imported_by TEXT DEFAULT 'admin',
        created_at_utc TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS mock_test_bookmarks (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_role TEXT NOT NULL,
        user_id INTEGER NOT NULL DEFAULT 0,
        guest_session_id INTEGER DEFAULT NULL,
        guest_session_uid TEXT NOT NULL DEFAULT '',
        test_id INTEGER NOT NULL,
        question_id INTEGER NOT NULL,
        attempt_id INTEGER DEFAULT NULL,
        created_at_utc TEXT NOT NULL,
        UNIQUE(user_role, user_id, test_id, question_id),
        FOREIGN KEY (test_id) REFERENCES mock_tests(id) ON DELETE CASCADE,
        FOREIGN KEY (question_id) REFERENCES mock_questions(id) ON DELETE CASCADE,
        FOREIGN KEY (attempt_id) REFERENCES mock_test_attempts(id) ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS portal_error_reports (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        source TEXT NOT NULL DEFAULT 'route',
        route_path TEXT NOT NULL DEFAULT '',
        http_method TEXT NOT NULL DEFAULT 'GET',
        status_code INTEGER NOT NULL DEFAULT 500,
        error_type TEXT NOT NULL DEFAULT '',
        message TEXT NOT NULL DEFAULT '',
        details TEXT NOT NULL DEFAULT '',
        reporter_role TEXT NOT NULL DEFAULT '',
        reporter_id INTEGER NOT NULL DEFAULT 0,
        reporter_name TEXT NOT NULL DEFAULT '',
        test_id INTEGER DEFAULT NULL,
        question_id INTEGER DEFAULT NULL,
        status TEXT NOT NULL DEFAULT 'open',
        resolution_note TEXT NOT NULL DEFAULT '',
        resolved_by_role TEXT NOT NULL DEFAULT '',
        resolved_by_id INTEGER DEFAULT NULL,
        resolved_by_name TEXT NOT NULL DEFAULT '',
        created_at_utc TEXT NOT NULL,
        updated_at_utc TEXT NOT NULL DEFAULT ''
    )
    """,
]

EXAM_INDEXES = [
    "CREATE INDEX IF NOT EXISTS idx_mt_status_sched ON mock_tests(status, starts_at_utc, ends_at_utc)",
    "CREATE INDEX IF NOT EXISTS idx_mt_tenant_cat ON mock_tests(tenant_id, category_id, status)",
    "CREATE INDEX IF NOT EXISTS idx_mt_sections_test ON mock_test_sections(test_id, section_order)",
    "CREATE INDEX IF NOT EXISTS idx_mt_sections_parent ON mock_test_sections(test_id, parent_section_id, section_order)",
    "CREATE INDEX IF NOT EXISTS idx_mq_subject_topic_diff ON mock_questions(subject, topic, difficulty, status)",
    "CREATE INDEX IF NOT EXISTS idx_mq_options_qid ON mock_question_options(question_id, display_order)",
    "CREATE INDEX IF NOT EXISTS idx_mq_tags_name ON mock_question_tags(tag_name)",
    "CREATE INDEX IF NOT EXISTS idx_mq_tables_qid ON mock_question_tables(question_id, lang, display_order)",
    "CREATE INDEX IF NOT EXISTS idx_mq_trows_tid ON mock_question_table_rows(table_id, row_index)",
    "CREATE INDEX IF NOT EXISTS idx_mq_figs_qid ON mock_question_figures(question_id, figure_role, display_order)",
    "CREATE INDEX IF NOT EXISTS idx_mtq_test_order ON mock_test_questions(test_id, question_order)",
    "CREATE INDEX IF NOT EXISTS idx_mta_user_test_status ON mock_test_attempts(user_role, user_id, test_id, status)",
    "CREATE INDEX IF NOT EXISTS idx_mta_test_status ON mock_test_attempts(test_id, status)",
    "CREATE INDEX IF NOT EXISTS idx_mta_guest_status ON mock_test_attempts(is_guest_access, status, paused_at_utc)",
    "CREATE INDEX IF NOT EXISTS idx_mtev_attempt_time ON mock_test_events(attempt_id, created_at_utc)",
    "CREATE INDEX IF NOT EXISTS idx_mtres_user_time ON mock_test_results(user_role, user_id, computed_at_utc)",
    "CREATE INDEX IF NOT EXISTS idx_mtres_test_score ON mock_test_results(test_id, total_score)",
    "CREATE INDEX IF NOT EXISTS idx_guest_exam_exp ON guest_exam_sessions(expires_at_ts, revoked)",
    "CREATE INDEX IF NOT EXISTS idx_qreports_status ON question_reports(status, created_at_utc)",
    "CREATE INDEX IF NOT EXISTS idx_qreports_test_status ON question_reports(test_id, status, created_at_utc)",
    "CREATE INDEX IF NOT EXISTS idx_mtb_user_test ON mock_test_bookmarks(user_role, user_id, test_id)",
    "CREATE INDEX IF NOT EXISTS idx_mtb_attempt ON mock_test_bookmarks(attempt_id)",
    "CREATE INDEX IF NOT EXISTS idx_mtb_guest_uid ON mock_test_bookmarks(guest_session_uid)",
    "CREATE INDEX IF NOT EXISTS idx_per_status_time ON portal_error_reports(status, created_at_utc)",
    "CREATE INDEX IF NOT EXISTS idx_per_test_status ON portal_error_reports(test_id, status)",
    "CREATE INDEX IF NOT EXISTS idx_per_source_status ON portal_error_reports(source, status)",
]

DEFAULT_CATEGORIES = [
    ("BSSC", "BSSC", "बिहार कर्मचारी चयन आयोग", "BSSC CGL, Inter Level & Staff Selection exams"),
    ("BPSC", "BPSC", "बिहार लोक सेवा आयोग", "BPSC Prelims, TRE & Combined Competitive exams"),
    ("CSBC", "CSBC (Bihar Police)", "बिहार पुलिस सिपाही (CSBC)", "CSBC Bihar Police Constable, Fireman & Prohibition"),
    ("BPSSC", "BPSSC / Bihar Daroga (SI)", "बिहार दरोगा / अवर सेवा आयोग", "BPSSC Sub-Inspector & Enforcement SI exams"),
    ("SSC", "SSC", "कर्मचारी चयन आयोग", "SSC CGL, CHSL, MTS, GD Constable"),
    ("RAILWAY", "Railway (RRB)", "रेलवे भर्ती बोर्ड", "RRB NTPC, Group D, ALP, Technician"),
    ("BANKING", "Banking", "बैंकिंग परीक्षाएँ", "IBPS PO/Clerk, SBI, RBI Assistant"),
    ("SCHOOL", "Class 9–12 / Board", "कक्षा 9–12 / बोर्ड परीक्षा", "BSEB, CBSE & Foundation Coaching Tests"),
    ("STATE_EXAMS", "Other State Exams", "अन्य राज्य स्तरीय परीक्षाएँ", "Configurable state-level examinations"),
    ("CUSTOM", "General / Custom", "सामान्य / कस्टम परीक्षा", "Institute-defined custom mock tests"),
]


def _infer_category_code(title: str, subject: str = "") -> str:
    blob = f"{title or ''} {subject or ''}".upper()
    if "BPSSC" in blob or "DAROGA" in blob or "SUB-INSPECTOR" in blob or " SUB INSPECTOR" in blob or "SI PRELIMS" in blob:
        return "BPSSC"
    if "BSSC" in blob:
        return "BSSC"
    if "BPSC" in blob:
        return "BPSC"
    if "CSBC" in blob or "BIHAR POLICE" in blob or "CONSTABLE" in blob:
        return "CSBC"
    if "RAILWAY" in blob or "RRB" in blob or "NTPC" in blob or "GROUP D" in blob:
        return "RAILWAY"
    if "BANK" in blob or "IBPS" in blob or "SBI " in blob or "RBI " in blob:
        return "BANKING"
    if "SSC" in blob:
        return "SSC"
    if re.search(r"\bCLASS\s*(9|10|11|12)\b|\bBOARD\b|\bMATRIC\b|\bINTERMEDIATE\b", blob):
        return "SCHOOL"
    return "CUSTOM"


def _sync_single_question_relational_media(conn: Any, qid: int, t_en_json: str, t_hi_json: str, q_img: str, sol_img: str, now_iso: str) -> None:
    """Persist table rows & figures for a question into normalized Exam DB tables."""
    for lang_code, raw_json in (("en", t_en_json), ("hi", t_hi_json)):
        s = str(raw_json or "").strip()
        if not s:
            continue
        try:
            parsed = json.loads(s)
        except Exception:
            continue
        if isinstance(parsed, list):
            rows = [r for r in parsed if isinstance(r, list)]
            headers = ["List I", "List II"] if rows and len(rows[0]) == 2 else [f"Column {i + 1}" for i in range(len(rows[0]) if rows else 2)]
        elif isinstance(parsed, dict):
            headers = list(parsed.get("headers") or [])
            rows = [r for r in (parsed.get("rows") or []) if isinstance(r, list)]
        else:
            continue
        if not rows:
            continue
        exists_t = conn.execute(
            "SELECT 1 FROM mock_question_tables WHERE question_id = ? AND lang = ? LIMIT 1",
            (int(qid), lang_code),
        ).fetchone()
        if not exists_t:
            tcur = conn.execute(
                """
                INSERT INTO mock_question_tables (question_id, lang, title, headers_json, display_order, created_at_utc)
                VALUES (?, ?, '', ?, 1, ?)
                """,
                (int(qid), lang_code, json.dumps([str(h) for h in headers], ensure_ascii=False), now_iso),
            )
            tid = int(tcur.lastrowid)
            for r_idx, row_cells in enumerate(rows):
                conn.execute(
                    "INSERT INTO mock_question_table_rows (table_id, row_index, cells_json) VALUES (?, ?, ?)",
                    (tid, r_idx, json.dumps([str(c) for c in row_cells], ensure_ascii=False)),
                )

    from exam_system.services.media_storage import mime_type_for_url, save_exam_media_if_inline

    for role_lbl, img_val in (("question", q_img), ("solution", sol_img)):
        u = save_exam_media_if_inline(img_val)
        if not u:
            continue
        exists_f = conn.execute(
            "SELECT 1 FROM mock_question_figures WHERE question_id = ? AND figure_role = ? AND image_url = ? LIMIT 1",
            (int(qid), role_lbl, u),
        ).fetchone()
        if not exists_f:
            mime = mime_type_for_url(u)
            conn.execute(
                """
                INSERT INTO mock_question_figures (
                    question_id, figure_role, option_key, caption_en, caption_hi, mime_type, image_url, display_order, created_at_utc
                ) VALUES (?, ?, '', '', '', ?, ?, 1, ?)
                """,
                (int(qid), role_lbl, mime, u, now_iso),
            )


def _backfill_exam_db_relational_data(conn: Any, now_utc: str) -> None:
    """Idempotently normalize legacy JSON tables/figures into relational tables and categorize uncategorized tests."""
    # 1. Normalize existing category code BIHAR_POLICE -> keep CSBC label crisp
    try:
        csbc_row = conn.execute("SELECT id FROM exam_categories WHERE code = 'CSBC' LIMIT 1").fetchone()
        bp_row = conn.execute("SELECT id FROM exam_categories WHERE code = 'BIHAR_POLICE' LIMIT 1").fetchone()
        if csbc_row and bp_row:
            conn.execute("UPDATE mock_tests SET category_id = ? WHERE category_id = ?", (int(csbc_row[0]), int(bp_row[0])))
            conn.execute("UPDATE exam_categories SET is_active = 0 WHERE id = ?", (int(bp_row[0]),))
    except Exception:
        pass

    # 2. Backfill uncategorized mock_tests using title/subject keyword inference
    cat_by_code = {
        str(r[1]).upper(): int(r[0])
        for r in conn.execute("SELECT id, code FROM exam_categories WHERE is_active = 1").fetchall()
    }
    for tr in conn.execute("SELECT id, title, subject FROM mock_tests WHERE category_id IS NULL").fetchall():
        code = _infer_category_code(str(tr[1] or ""), str(tr[2] or ""))
        cid = cat_by_code.get(code) or cat_by_code.get("CUSTOM")
        if cid:
            conn.execute("UPDATE mock_tests SET category_id = ? WHERE id = ?", (cid, int(tr[0])))

    # 3. Backfill mock_question_tables + mock_question_table_rows + mock_question_figures
    q_rows = conn.execute(
        """
        SELECT id, table_en_json, table_hi_json, image_url, solution_image_url
        FROM mock_questions
        WHERE TRIM(COALESCE(table_en_json,'')) <> ''
           OR TRIM(COALESCE(table_hi_json,'')) <> ''
           OR TRIM(COALESCE(image_url,'')) <> ''
           OR TRIM(COALESCE(solution_image_url,'')) <> ''
        """
    ).fetchall()
    for qr in q_rows:
        _sync_single_question_relational_media(
            conn,
            int(qr[0]),
            str(qr[1] or ""),
            str(qr[2] or ""),
            str(qr[3] or ""),
            str(qr[4] or ""),
            now_utc,
        )

    # 4. Backfill option figures into mock_question_figures (extracting any inline media to files)
    from exam_system.services.media_storage import mime_type_for_url, save_exam_media_if_inline

    opt_imgs = conn.execute(
        "SELECT question_id, option_key, image_url, display_order FROM mock_question_options WHERE TRIM(COALESCE(image_url,'')) <> ''"
    ).fetchall()
    for oi in opt_imgs:
        u = save_exam_media_if_inline(oi[2])
        if not u:
            continue
        ex = conn.execute(
            "SELECT 1 FROM mock_question_figures WHERE question_id = ? AND figure_role = 'option' AND option_key = ? LIMIT 1",
            (int(oi[0]), str(oi[1] or "")),
        ).fetchone()
        if not ex:
            mime = mime_type_for_url(u)
            conn.execute(
                """
                INSERT INTO mock_question_figures (
                    question_id, figure_role, option_key, caption_en, caption_hi, mime_type, image_url, display_order, created_at_utc
                ) VALUES (?, 'option', ?, '', '', ?, ?, ?, ?)
                """,
                (int(oi[0]), str(oi[1] or ""), mime, u, int(oi[3] or 1), now_utc),
            )

_INITIALIZED_PATHS: set[str] = set()


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _slugify(title: str, fallback: str) -> str:
    clean = re.sub(r"[^a-z0-9]+", "-", (title or fallback).lower()).strip("-")
    return clean[:80] or fallback


def _load_seed_mock_payloads() -> List[Dict[str, Any]]:
    seed_dir = os.path.join(STORAGE_DIR, "seed_mock_tests")
    payloads: List[Dict[str, Any]] = []
    if not os.path.isdir(seed_dir):
        return payloads
    for fname in sorted(os.listdir(seed_dir)):
        if not fname.lower().endswith(".json"):
            continue
        fpath = os.path.join(seed_dir, fname)
        try:
            with open(fpath, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and data.get("share_token") and data.get("title") and data.get("questions"):
                data["_source_file"] = fname
                payloads.append(data)
        except Exception as exc:
            logger.warning("Failed to parse mock test seed file %s: %s", fname, exc)
    return payloads


def _seed_papers_into_exam_db(conn: Any) -> int:
    """Seed built-in bilingual competitive mock test JSON payloads with savepoints & full media parity."""
    seeded_count = 0
    now_iso = _utc_now_iso()
    for p in _load_seed_mock_payloads():
        token = str(p.get("share_token") or "").strip()
        if not token:
            continue
        flag_key = f"seed_loaded_{token}"
        if conn.execute("SELECT 1 FROM exam_meta WHERE meta_key = ?", (flag_key,)).fetchone():
            continue
        if conn.execute("SELECT 1 FROM mock_tests WHERE slug = ?", (token,)).fetchone():
            conn.execute(
                "INSERT OR REPLACE INTO exam_meta (meta_key, meta_value, updated_at_utc) VALUES (?, '1', ?)",
                (flag_key, now_iso),
            )
            continue

        title = str(p.get("title") or "Mock Test").strip()
        qs = list(p.get("questions") or [])
        images = p.get("images") if isinstance(p.get("images"), dict) else {}
        duration_mins = max(1, int(p.get("duration_mins") or 60))
        pos_m = float(p.get("pos_marks") if p.get("pos_marks") is not None else 4.0)
        neg_m = float(p.get("neg_marks") if p.get("neg_marks") is not None else 1.0)
        default_lang = str(p.get("default_lang") or "en").strip().lower()
        if default_lang not in ("en", "hi"):
            default_lang = "en"
        cat_hint = str(p.get("exam_category") or "BSSC").strip().upper()
        cat_row = conn.execute(
            "SELECT id FROM exam_categories WHERE UPPER(code) = ? OR UPPER(name_en) LIKE ? LIMIT 1",
            (cat_hint, f"%{cat_hint}%"),
        ).fetchone()
        cat_id = int(cat_row[0]) if cat_row else None

        sp_name = f"sp_{re.sub(r'[^a-zA-Z0-9_]', '_', token)[:32]}"
        try:
            conn.execute(f"SAVEPOINT {sp_name}")
            cur = conn.execute(
                """
                INSERT INTO mock_tests (
                    tenant_id, category_id, slug, title, description, instructions, test_type, subject,
                    default_lang, allow_guest, total_questions, total_marks, duration_sec,
                    negative_marking_enabled, default_pos_marks, default_neg_marks,
                    has_sections, allow_pause, allow_resume, result_visibility,
                    explanation_visibility, auto_submit_on_timeout, status, version,
                    created_by_role, created_by_name, created_at_utc, updated_at_utc
                ) VALUES (1, ?, ?, ?, ?, ?, 'full_length', ?, ?, 1, ?, ?, ?, 1, ?, ?, 1, 1, 1, 'immediate', 'immediate', 1, 'published', 1, 'admin', 'System', ?, ?)
                """,
                (
                    cat_id,
                    token,
                    title,
                    str(p.get("subtitle") or ""),
                    "Read all instructions carefully before starting. Select your preferred language (English/Hindi). Timer is controlled by the server.",
                    str(p.get("exam_category") or "Competitive"),
                    default_lang,
                    len(qs),
                    round(len(qs) * pos_m, 2),
                    duration_mins * 60,
                    pos_m,
                    neg_m,
                    now_iso,
                    now_iso,
                ),
            )
            test_id = int(cur.lastrowid)

            sec_map: Dict[str, int] = {}
            sec_counts: Dict[int, int] = {}
            for q_idx, q in enumerate(qs, start=1):
                if not isinstance(q, dict):
                    continue
                sec_name = str(q.get("sec") or "General").strip() or "General"
                if sec_name not in sec_map:
                    sc = conn.execute(
                        """
                        INSERT INTO mock_test_sections (test_id, name, subject, section_order, duration_sec, pos_marks, neg_marks, question_count)
                        VALUES (?, ?, ?, ?, 0, ?, ?, 0)
                        """,
                        (test_id, sec_name, sec_name, len(sec_map) + 1, pos_m, neg_m),
                    )
                    sec_map[sec_name] = int(sc.lastrowid)
                sid = sec_map[sec_name]
                sec_counts[sid] = sec_counts.get(sid, 0) + 1

                img_key = str(q.get("img") or "").strip()
                q_img = str(images.get(img_key) or img_key) if img_key else ""
                sol_img_key = str(q.get("sol_img") or "").strip()
                sol_img = str(images.get(sol_img_key) or sol_img_key) if sol_img_key else ""

                t_en = q.get("table_en")
                t_hi = q.get("table_hi")
                t_en_json = json.dumps(t_en, ensure_ascii=False) if t_en else ""
                t_hi_json = json.dumps(t_hi, ensure_ascii=False) if t_hi else ""

                exp_raw = str(q.get("exp") or "").strip()
                exp_en = str(q.get("exp_en") or "").strip()
                exp_hi = str(q.get("exp_hi") or "").strip()
                if exp_raw and not exp_en and not exp_hi:
                    # Detect Devanagari script to route explanation into the right language column
                    if any("\u0900" <= ch <= "\u097f" for ch in exp_raw):
                        exp_hi = exp_raw
                    else:
                        exp_en = exp_raw

                from exam_system.services.media_storage import save_exam_media_if_inline

                q_img = save_exam_media_if_inline(q_img)
                sol_img = save_exam_media_if_inline(sol_img)
                qc = conn.execute(
                    """
                    INSERT INTO mock_questions (
                        tenant_id, question_type, question_text_en, question_text_hi,
                        explanation_en, explanation_hi, subject, topic, chapter, difficulty,
                        pos_marks, neg_marks, image_url, solution_image_url,
                        table_en_json, table_hi_json, math_enabled, status,
                        created_by_role, created_at_utc, updated_at_utc
                    ) VALUES (1, 'single_mcq', ?, ?, ?, ?, ?, '', '', 'medium', NULL, NULL, ?, ?, ?, ?, 0, 'published', 'admin', ?, ?)
                    """,
                    (
                        str(q.get("en") or "").strip(),
                        str(q.get("hi") or "").strip(),
                        exp_en,
                        exp_hi,
                        sec_name,
                        q_img,
                        sol_img,
                        t_en_json,
                        t_hi_json,
                        now_iso,
                        now_iso,
                    ),
                )
                qid = int(qc.lastrowid)

                opts_en = q.get("opts_en") or []
                opts_hi = q.get("opts_hi") or []
                opts_img = q.get("opts_img") or []
                raw_ans = str(q.get("ans") or "").strip().upper()
                ans_key = raw_ans if raw_ans in ("A", "B", "C", "D", "E") else ""
                opt_count = max(len(opts_en), len(opts_hi), 4)
                for oi in range(opt_count):
                    ok = chr(65 + oi)
                    o_en = str(opts_en[oi] if oi < len(opts_en) else "").strip()
                    o_hi = str(opts_hi[oi] if oi < len(opts_hi) else "").strip()
                    o_img_k = str(opts_img[oi] if oi < len(opts_img) and opts_img[oi] else "").strip()
                    o_img = save_exam_media_if_inline(str(images.get(o_img_k) or o_img_k)) if o_img_k else ""
                    is_c = 1 if ok == ans_key else 0
                    conn.execute(
                        """
                        INSERT INTO mock_question_options (
                            question_id, option_key, option_text_en, option_text_hi,
                            image_url, is_correct, display_order
                        ) VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (qid, ok, o_en, o_hi, o_img, is_c, oi + 1),
                    )
                conn.execute(
                    """
                    INSERT INTO mock_test_questions (test_id, section_id, question_id, question_order)
                    VALUES (?, ?, ?, ?)
                    """,
                    (test_id, sid, qid, q_idx),
                )

            for sid, cnt in sec_counts.items():
                conn.execute("UPDATE mock_test_sections SET question_count = ? WHERE id = ?", (cnt, sid))

            conn.execute(
                "INSERT INTO exam_import_batches (tenant_id, exam_id, source_filename, language, question_count, warnings_json, imported_by, created_at_utc) VALUES (1, ?, ?, 'both', ?, '[]', 'seed', ?)",
                (test_id, str(p.get("_source_file") or f"{token}.json"), len(qs), now_iso),
            )
            conn.execute(
                "INSERT OR REPLACE INTO exam_meta (meta_key, meta_value, updated_at_utc) VALUES (?, '1', ?)",
                (flag_key, now_iso),
            )
            conn.execute(f"RELEASE SAVEPOINT {sp_name}")
            seeded_count += 1
        except Exception as exc:
            try:
                conn.execute(f"ROLLBACK TO SAVEPOINT {sp_name}")
                conn.execute(f"RELEASE SAVEPOINT {sp_name}")
            except Exception:
                pass
            logger.exception("Failed seeding mock test %s into exam DB: %s", token, exc)
    return seeded_count


_ADDITIVE_COLUMN_MIGRATIONS: Dict[str, List[Tuple[str, str]]] = {
    "mock_test_question_visits": [
        ("updated_at_utc", "TEXT NOT NULL DEFAULT ''"),
    ],
    "mock_tests": [
        ("strict_section_order", "INTEGER NOT NULL DEFAULT 0"),
        ("ui_mode", "TEXT NOT NULL DEFAULT 'standard'"),
        ("syllabus_json", "TEXT NOT NULL DEFAULT ''"),
    ],
    "mock_test_sections": [
        ("parent_section_id", "INTEGER DEFAULT NULL"),
        ("part_label", "TEXT NOT NULL DEFAULT ''"),
        ("is_bilingual", "INTEGER NOT NULL DEFAULT 1"),
    ],
    "mock_questions": [
        ("direction_text_en", "TEXT NOT NULL DEFAULT ''"),
        ("direction_text_hi", "TEXT NOT NULL DEFAULT ''"),
        ("passage_text_hi", "TEXT NOT NULL DEFAULT ''"),
    ],
    "mock_test_attempts": [
        ("submitted_sections_json", "TEXT NOT NULL DEFAULT '[]'"),
        ("active_section_id", "INTEGER DEFAULT NULL"),
        ("section_started_at_utc", "TEXT DEFAULT NULL"),
        ("paused_at_utc", "TEXT DEFAULT NULL"),
    ],
    "question_reports": [
        ("reporter_name", "TEXT NOT NULL DEFAULT ''"),
        ("error_category", "TEXT NOT NULL DEFAULT 'question_error'"),
        ("route_path", "TEXT NOT NULL DEFAULT ''"),
        ("resolution_note", "TEXT NOT NULL DEFAULT ''"),
        ("resolved_by_role", "TEXT NOT NULL DEFAULT ''"),
        ("resolved_by_id", "INTEGER DEFAULT NULL"),
        ("resolved_by_name", "TEXT NOT NULL DEFAULT ''"),
        ("updated_at_utc", "TEXT NOT NULL DEFAULT ''"),
    ],
}


def _ensure_table_columns(conn: Any, table_name: str, columns: List[Tuple[str, str]]) -> None:
    """Idempotently add missing columns to an existing Exam DB table."""
    existing = {
        str(r[1])
        for r in conn.execute(f"PRAGMA table_info({table_name})").fetchall()  # nosec B608
    }
    if not existing:
        return
    for col_name, col_def in columns:
        if col_name not in existing:
            conn.execute(
                f"ALTER TABLE {table_name} ADD COLUMN {col_name} {col_def}"  # nosec B608
            )


def _parse_iso_utc(raw: Optional[str]) -> Optional[datetime]:
    """Parse an ISO-8601 UTC timestamp string into a timezone-aware UTC datetime."""
    s = str(raw or "").strip()
    if not s:
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M"):
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            return dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def _table_exists(conn: Any, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ? LIMIT 1",
        (table_name,),
    ).fetchone()
    return row is not None


def purge_expired_guest_paused_attempts_conn(
    conn: Any,
    max_age_days: int = 7,
    now_utc: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Hard-delete unfinished guest attempts (and ALL child rows) paused/inactive >= max_age_days.

    Strictly preserves submitted/auto_submitted guest attempts and all authenticated non-guest student attempts.
    """
    if not _table_exists(conn, "mock_test_attempts"):
        return {"purged_attempts": 0, "attempt_ids": [], "attempt_uids": []}

    now = now_utc or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    else:
        now = now.astimezone(timezone.utc)
    cutoff = now - timedelta(days=max(0, int(max_age_days)))

    rows = conn.execute(
        """
        SELECT id, attempt_uid, status, paused_at_utc, updated_at_utc,
               last_resumed_at_utc, started_at_utc, created_at_utc
        FROM mock_test_attempts
        WHERE status IN ('paused', 'in_progress')
          AND (
              COALESCE(is_guest_access, 0) = 1
              OR TRIM(COALESCE(guest_session_uid, '')) <> ''
              OR LOWER(COALESCE(user_role, '')) = 'guest'
          )
        """
    ).fetchall()

    expired_ids: List[int] = []
    expired_uids: List[str] = []
    for row in rows:
        status = str(row["status"] or "").strip().lower()
        if status == "paused":
            ts_fields = ("paused_at_utc", "updated_at_utc", "last_resumed_at_utc", "started_at_utc", "created_at_utc")
        else:
            # For active in_progress rows, ignore any legacy stale paused_at_utc value
            ts_fields = ("updated_at_utc", "last_resumed_at_utc", "started_at_utc", "created_at_utc")
        ref_dt: Optional[datetime] = None
        for field in ts_fields:
            ref_dt = _parse_iso_utc(row[field])
            if ref_dt is not None:
                break
        if ref_dt is not None and ref_dt <= cutoff:
            expired_ids.append(int(row["id"]))
            expired_uids.append(str(row["attempt_uid"] or ""))

    if expired_ids:
        has_bookmarks = _table_exists(conn, "mock_test_bookmarks")
        has_qreports = _table_exists(conn, "question_reports")
        chunk_size = 400
        for idx in range(0, len(expired_ids), chunk_size):
            chunk = expired_ids[idx : idx + chunk_size]
            ph = ",".join("?" for _ in chunk)
            conn.execute(f"DELETE FROM mock_test_answers WHERE attempt_id IN ({ph})", chunk)  # nosec B608
            conn.execute(f"DELETE FROM mock_test_question_visits WHERE attempt_id IN ({ph})", chunk)  # nosec B608
            conn.execute(f"DELETE FROM mock_test_events WHERE attempt_id IN ({ph})", chunk)  # nosec B608
            conn.execute(f"DELETE FROM mock_test_results WHERE attempt_id IN ({ph})", chunk)  # nosec B608
            if has_bookmarks:
                conn.execute(f"DELETE FROM mock_test_bookmarks WHERE attempt_id IN ({ph})", chunk)  # nosec B608
            if has_qreports:
                conn.execute(f"UPDATE question_reports SET attempt_id = NULL WHERE attempt_id IN ({ph})", chunk)  # nosec B608
            conn.execute(f"UPDATE mock_test_attempts SET source_attempt_id = NULL WHERE source_attempt_id IN ({ph})", chunk)  # nosec B608
            conn.execute(f"DELETE FROM mock_test_attempts WHERE id IN ({ph})", chunk)  # nosec B608

    return {
        "purged_attempts": len(expired_ids),
        "attempt_ids": expired_ids,
        "attempt_uids": expired_uids,
    }


def init_exam_db(db_path: Optional[str] = None, *, force: bool = False, seed_defaults: bool = True) -> dict[str, Any]:
    """Idempotently initialize the unified dedicated Examination Database."""
    target = os.path.abspath(db_path or get_exam_db_path())
    if target in _INITIALIZED_PATHS and not force and os.path.isfile(target):
        return {"skipped": True, "path": target}

    conn = open_sqlite_connection(target, reuse_request=False)
    now_utc = _utc_now_iso()
    try:
        for ddl in EXAM_SCHEMA_DDL:
            conn.execute(ddl)
        # Idempotent additive column upgrades MUST run BEFORE creating indexes on new columns
        for table_name, cols in _ADDITIVE_COLUMN_MIGRATIONS.items():
            _ensure_table_columns(conn, table_name, cols)
        for idx in EXAM_INDEXES:
            try:
                conn.execute(idx)
            except sqlite3.OperationalError as exc:
                if "already exists" not in str(exc).lower():
                    logger.warning("Exam DB index warning (%s): %s", idx, exc)

        for code, en, hi, desc in DEFAULT_CATEGORIES:
            conn.execute(
                """
                INSERT OR IGNORE INTO exam_categories (tenant_id, code, name_en, name_hi, description, is_active, created_at_utc)
                VALUES (1, ?, ?, ?, ?, 1, ?)
                """,
                (code, en, hi, desc, now_utc),
            )

        conn.execute(
            "INSERT OR IGNORE INTO schema_migrations (version, name, applied_at_utc, checksum) VALUES (?, ?, ?, ?)",
            ("2.0.0", "unified_cbt_question_bank_and_guest_exams", now_utc, "builtin"),
        )
        seeded = _seed_papers_into_exam_db(conn) if seed_defaults else 0
        _backfill_exam_db_relational_data(conn, now_utc)
        conn.execute(
            "INSERT OR IGNORE INTO schema_migrations (version, name, applied_at_utc, checksum) VALUES (?, ?, ?, ?)",
            ("2.1.0", "relational_question_tables_figures_and_categories", now_utc, "builtin"),
        )
        conn.execute(
            "INSERT OR IGNORE INTO schema_migrations (version, name, applied_at_utc, checksum) VALUES (?, ?, ?, ?)",
            ("2.2.0", "cbt_sections_bookmarks_error_reports_and_guest_purge", now_utc, "builtin"),
        )
        purge_info = purge_expired_guest_paused_attempts_conn(conn, max_age_days=7)
        conn.commit()
        _INITIALIZED_PATHS.add(target)
        return {
            "skipped": False,
            "path": target,
            "tables": len(EXAM_SCHEMA_DDL),
            "seeded_papers": seeded,
            "purged_guest_attempts": purge_info["purged_attempts"],
        }
    finally:
        if hasattr(conn, "real_close"):
            conn.real_close()
        else:
            conn.close()


def ensure_exam_db_ready(
    db_path: Optional[str] = None,
    *,
    force: bool = False,
    seed_defaults: bool = True,
) -> dict[str, Any]:
    """Ensure the Exam DB is initialized and purge any expired (>=7d) unfinished guest attempts."""
    res = init_exam_db(db_path, force=force, seed_defaults=seed_defaults)
    if res.get("skipped"):
        target = os.path.abspath(db_path or get_exam_db_path())
        conn = open_sqlite_connection(target, reuse_request=False)
        try:
            conn.execute("BEGIN IMMEDIATE")
            purge_info = purge_expired_guest_paused_attempts_conn(conn, max_age_days=7)
            conn.commit()
            res["purged_guest_attempts"] = purge_info["purged_attempts"]
        except Exception as exc:
            try:
                conn.rollback()
            except Exception:
                pass
            logger.debug("ensure_exam_db_ready guest purge skipped: %s", exc)
            res["purged_guest_attempts"] = 0
        finally:
            if hasattr(conn, "real_close"):
                conn.real_close()
            else:
                conn.close()
    return res

