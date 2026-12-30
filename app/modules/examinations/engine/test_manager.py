"""
Mock Test Management (`core/mocktest_engine/test_manager.py`)
Supports full-length, subject-wise, chapter-wise, topic-wise, and practice tests;
sections & section timers; scheduling, publishing, archiving, duplicating;
and categorized student test catalogs.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Tuple

from exam_system.database.connection import (
    exam_db_transaction as db_transaction,
    get_exam_db_connection as get_db_connection,
)
from app.modules.examinations.engine import (
    VALID_EXPLANATION_VISIBILITY,
    VALID_RESULT_VISIBILITY,
    VALID_TEST_STATUSES,
    VALID_TEST_TYPES,
    VALID_UI_MODES,
    can_manage_resource,
    parse_utc_iso,
    safe_json_loads,
    slugify_title,
    utc_now,
    utc_now_iso,
)
from app.modules.examinations.engine.question_bank import hydrate_questions_media, insert_question_in_conn


def list_categories(*, include_counts: bool = True, only_active: bool = True) -> List[Dict[str, Any]]:
    """Return exam categories from `exam_categories` with live published test counts."""
    conn = get_db_connection()
    try:
        where = "WHERE c.is_active = 1" if only_active else ""
        if include_counts:
            rows = conn.execute(
                f"""
                SELECT c.*,
                    (SELECT COUNT(*) FROM mock_tests mt WHERE mt.category_id = c.id AND mt.status IN ('published', 'scheduled')) AS published_count,
                    (SELECT COUNT(*) FROM mock_tests mt WHERE mt.category_id = c.id) AS total_count
                FROM exam_categories c
                {where}
                ORDER BY
                    CASE c.code
                        WHEN 'BSSC' THEN 1
                        WHEN 'BPSC' THEN 2
                        WHEN 'CSBC' THEN 3
                        WHEN 'BPSSC' THEN 4
                        WHEN 'SSC' THEN 5
                        WHEN 'RAILWAY' THEN 6
                        WHEN 'BANKING' THEN 7
                        WHEN 'SCHOOL' THEN 8
                        WHEN 'STATE_EXAMS' THEN 9
                        ELSE 20
                    END,
                    c.name_en COLLATE NOCASE ASC
                """
            ).fetchall()
        else:
            rows = conn.execute(
                f"SELECT * FROM exam_categories c {where} ORDER BY c.name_en COLLATE NOCASE ASC"
            ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def create_category(name_en: str, *, name_hi: str = "", code: str = "", description: str = "") -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    clean_en = " ".join(str(name_en or "").strip().split())[:80]
    if len(clean_en) < 2:
        return None, "Category name must be at least 2 characters."
    clean_code = (
        "".join(ch for ch in (code or clean_en).upper().replace(" ", "_") if ch.isalnum() or ch == "_")[:32]
        or "CUSTOM_CAT"
    )
    now = utc_now_iso()
    with db_transaction() as conn:
        existing = conn.execute(
            "SELECT * FROM exam_categories WHERE UPPER(code) = ? OR LOWER(name_en) = LOWER(?) LIMIT 1",
            (clean_code, clean_en),
        ).fetchone()
        if existing:
            if int(existing["is_active"] or 0) == 0:
                conn.execute("UPDATE exam_categories SET is_active = 1 WHERE id = ?", (int(existing["id"]),))
            return dict(existing), None
        cur = conn.execute(
            """
            INSERT INTO exam_categories (tenant_id, code, name_en, name_hi, description, is_active, created_at_utc)
            VALUES (1, ?, ?, ?, ?, 1, ?)
            """,
            (clean_code, clean_en, str(name_hi or "").strip()[:80], str(description or "").strip()[:240], now),
        )
        row = conn.execute("SELECT * FROM exam_categories WHERE id = ?", (int(cur.lastrowid),)).fetchone()
        return (dict(row) if row else None), None


def _resolve_category_id(conn: Any, data: Dict[str, Any], title: str, subject: str) -> Optional[int]:
    raw_cid = data.get("category_id")
    if raw_cid not in (None, "", 0, "0"):
        try:
            row = conn.execute("SELECT id FROM exam_categories WHERE id = ?", (int(raw_cid),)).fetchone()
            if row:
                return int(row["id"])
        except Exception:
            pass
    raw_code = str(data.get("category_code") or data.get("exam_category") or data.get("category") or "").strip()
    if raw_code:
        row = conn.execute(
            "SELECT id FROM exam_categories WHERE UPPER(code) = UPPER(?) OR LOWER(name_en) = LOWER(?) OR LOWER(name_en) LIKE LOWER(?) LIMIT 1",
            (raw_code, raw_code, f"%{raw_code}%"),
        ).fetchone()
        if row:
            return int(row["id"])
    from exam_system.database.migrations import _infer_category_code
    inferred = _infer_category_code(title, subject)
    row = conn.execute("SELECT id FROM exam_categories WHERE UPPER(code) = ? LIMIT 1", (inferred,)).fetchone()
    if row:
        return int(row["id"])
    fallback = conn.execute("SELECT id FROM exam_categories WHERE is_active = 1 ORDER BY id ASC LIMIT 1").fetchone()
    return int(fallback["id"]) if fallback else None


def _recalculate_test_totals(conn: Any, test_id: int) -> Tuple[int, float]:
    rows = conn.execute(
        """
        SELECT COALESCE(mtq.pos_marks_override, mq.pos_marks, mt.default_pos_marks) AS pm
        FROM mock_test_questions mtq
        JOIN mock_questions mq ON mq.id = mtq.question_id
        JOIN mock_tests mt ON mt.id = mtq.test_id
        WHERE mtq.test_id = ?
        """,
        (int(test_id),),
    ).fetchall()
    total_q = len(rows)
    total_m = round(sum(float(r["pm"] or 0.0) for r in rows), 2)
    conn.execute(
        "UPDATE mock_tests SET total_questions = ?, total_marks = ?, updated_at_utc = ? WHERE id = ?",
        (total_q, total_m, utc_now_iso(), int(test_id)),
    )
    # Update direct section question counts
    conn.execute(
        """
        UPDATE mock_test_sections
        SET question_count = (
            SELECT COUNT(*) FROM mock_test_questions mtq
            WHERE mtq.section_id = mock_test_sections.id
        )
        WHERE test_id = ?
        """,
        (int(test_id),),
    )
    # Roll up child sub-section question counts into parent sections
    conn.execute(
        """
        UPDATE mock_test_sections
        SET question_count = question_count + (
            SELECT COALESCE(SUM(c.question_count), 0)
            FROM mock_test_sections c
            WHERE c.test_id = mock_test_sections.test_id
              AND c.parent_section_id = mock_test_sections.id
        )
        WHERE test_id = ? AND parent_section_id IS NULL
        """,
        (int(test_id),),
    )
    return total_q, total_m


def _serialize_syllabus_json(val: Any) -> str:
    if val is None or val == "":
        return ""
    if isinstance(val, str):
        return val.strip()[:20000]
    try:
        return json.dumps(val, ensure_ascii=False)[:20000]
    except Exception:
        return ""


def _insert_nested_sections_in_conn(
    conn: Any,
    test_id: int,
    raw_sections: List[Any],
    default_pos: float,
    default_neg: float,
) -> Tuple[Dict[str, int], Dict[Tuple[str, str], int]]:
    """Insert parent sections and child sub-sections in two passes.

    Returns `(parent_map_by_lower_name, sub_map_by_lower_parent_and_sub_name)`.
    """
    parent_map: Dict[str, int] = {}
    sub_map: Dict[Tuple[str, str], int] = {}
    pending_children: List[Tuple[str, Dict[str, Any], int]] = []

    order_counter = 0
    for s_idx, sec in enumerate(raw_sections or [], start=1):
        if not isinstance(sec, dict):
            continue
        s_name = str(sec.get("name") or sec.get("title") or f"Section {s_idx}").strip()[:120]
        if not s_name:
            continue
        parent_name = str(sec.get("parent_section_name") or "").strip()[:120]
        explicit_parent_id = sec.get("parent_section_id")
        if parent_name:
            pending_children.append((parent_name, sec, s_idx))
            continue
        order_counter += 1
        s_dur = max(0, int(sec.get("duration_sec") or 0))
        if s_dur <= 0 and sec.get("duration_mins"):
            s_dur = max(0, int(sec.get("duration_mins") or 0) * 60)
        is_bi = 1 if (sec.get("is_bilingual") is None or bool(sec.get("is_bilingual"))) else 0
        s_cur = conn.execute(
            """
            INSERT INTO mock_test_sections (
                test_id, name, subject, section_order, duration_sec, pos_marks, neg_marks,
                question_count, parent_section_id, part_label, is_bilingual
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?)
            """,
            (
                int(test_id),
                s_name,
                str(sec.get("subject") or s_name).strip()[:100],
                int(sec.get("section_order") or order_counter),
                s_dur,
                float(sec.get("pos_marks") if sec.get("pos_marks") is not None else default_pos),
                float(sec.get("neg_marks") if sec.get("neg_marks") is not None else default_neg),
                int(explicit_parent_id) if str(explicit_parent_id or "").isdigit() else None,
                str(sec.get("part_label") or "").strip()[:40],
                is_bi,
            ),
        )
        sid = int(s_cur.lastrowid)
        parent_map[s_name.lower()] = sid
        parent_map[str(s_idx)] = sid
        # Handle inline nested `sub_sections`
        for sub_idx, sub in enumerate(sec.get("sub_sections") or sec.get("subsections") or [], start=1):
            if isinstance(sub, dict):
                pending_children.append((s_name, sub, sub_idx))

    for p_name, sub, sub_idx in pending_children:
        sub_name = str(sub.get("name") or sub.get("title") or f"Sub-Section {sub_idx}").strip()[:120]
        if not sub_name:
            continue
        p_id = parent_map.get(p_name.lower())
        if p_id is None:
            order_counter += 1
            p_cur = conn.execute(
                """
                INSERT INTO mock_test_sections (
                    test_id, name, subject, section_order, duration_sec, pos_marks, neg_marks,
                    question_count, parent_section_id, part_label, is_bilingual
                ) VALUES (?, ?, ?, ?, 0, ?, ?, 0, NULL, '', 1)
                """,
                (int(test_id), p_name, p_name[:100], order_counter, default_pos, default_neg),
            )
            p_id = int(p_cur.lastrowid)
            parent_map[p_name.lower()] = p_id
        s_dur = max(0, int(sub.get("duration_sec") or 0))
        if s_dur <= 0 and sub.get("duration_mins"):
            s_dur = max(0, int(sub.get("duration_mins") or 0) * 60)
        is_bi = 1 if (sub.get("is_bilingual") is None or bool(sub.get("is_bilingual"))) else 0
        c_cur = conn.execute(
            """
            INSERT INTO mock_test_sections (
                test_id, name, subject, section_order, duration_sec, pos_marks, neg_marks,
                question_count, parent_section_id, part_label, is_bilingual
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?)
            """,
            (
                int(test_id),
                sub_name,
                str(sub.get("subject") or sub_name).strip()[:100],
                int(sub.get("section_order") or sub_idx),
                s_dur,
                float(sub.get("pos_marks") if sub.get("pos_marks") is not None else default_pos),
                float(sub.get("neg_marks") if sub.get("neg_marks") is not None else default_neg),
                p_id,
                str(sub.get("part_label") or "").strip()[:40],
                is_bi,
            ),
        )
        sub_map[(p_name.lower(), sub_name.lower())] = int(c_cur.lastrowid)

    return parent_map, sub_map


def create_test(
    data: Dict[str, Any],
    actor_role: str,
    actor_id: int,
    actor_name: str = "Admin",
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    title = " ".join(str(data.get("title") or "").strip().split())[:180]
    if len(title) < 3:
        return None, "Test title must be at least 3 characters."

    test_type = str(data.get("test_type") or "full_length").strip().lower()
    if test_type not in VALID_TEST_TYPES:
        test_type = "full_length"

    duration_sec = int(data.get("duration_sec") or 0)
    if duration_sec <= 0:
        duration_mins = int(data.get("duration_mins") or 60)
        duration_sec = max(60, min(86400, duration_mins * 60))

    default_pos = max(0.0, min(100.0, float(data.get("default_pos_marks") if data.get("default_pos_marks") is not None else 4.0)))
    default_neg = max(0.0, min(100.0, float(data.get("default_neg_marks") if data.get("default_neg_marks") is not None else 1.0)))
    neg_enabled = 1 if bool(data.get("negative_marking_enabled", True)) else 0
    if not neg_enabled:
        default_neg = 0.0

    per_q_limit = max(0, min(3600, int(data.get("per_question_time_limit_sec") or 0)))
    max_attempts = max(0, min(1000, int(data.get("max_attempts") or 0)))
    passing_marks = max(0.0, float(data.get("passing_marks") or 0.0))

    res_vis = str(data.get("result_visibility") or "immediate").strip().lower()
    if res_vis not in VALID_RESULT_VISIBILITY:
        res_vis = "immediate"
    exp_vis = str(data.get("explanation_visibility") or "immediate").strip().lower()
    if exp_vis not in VALID_EXPLANATION_VISIBILITY:
        exp_vis = "immediate"
    status = str(data.get("status") or "draft").strip().lower()
    if status not in VALID_TEST_STATUSES:
        status = "draft"

    topics = data.get("topics") or []
    if isinstance(topics, str):
        topics = [t.strip() for t in topics.split(",") if t.strip()]

    default_lang = str(data.get("default_lang") or "en").strip().lower()
    if default_lang not in ("en", "hi"):
        default_lang = "en"
    allow_guest = 1 if bool(data.get("allow_guest", True)) else 0
    strict_section_order = 1 if bool(data.get("strict_section_order", False)) else 0
    ui_mode = str(data.get("ui_mode") or "standard").strip().lower()
    if ui_mode not in VALID_UI_MODES:
        ui_mode = "standard"
    syllabus_json = _serialize_syllabus_json(
        data.get("syllabus_json") if data.get("syllabus_json") not in (None, "") else data.get("syllabus")
    )

    now = utc_now_iso()
    slug = slugify_title(title)

    with db_transaction() as conn:
        category_id = _resolve_category_id(conn, data, title, str(data.get("subject") or "General"))
        cur = conn.execute(
            """
            INSERT INTO mock_tests (
                category_id, slug, title, description, instructions, instructions_hi, test_type, subject, topics_json,
                default_lang, allow_guest,
                total_questions, total_marks, duration_sec, starts_at_utc, ends_at_utc,
                max_attempts, passing_marks, negative_marking_enabled,
                default_pos_marks, default_neg_marks,
                randomize_questions, randomize_options, has_sections,
                per_question_time_limit_sec, allow_pause, allow_resume,
                result_visibility, explanation_visibility, auto_submit_on_timeout,
                status, version, created_by_role, created_by_id, created_by_name,
                strict_section_order, ui_mode, syllabus_json,
                created_at_utc, updated_at_utc
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                category_id,
                slug,
                title,
                str(data.get("description") or "").strip()[:1000],
                str(data.get("instructions") or "").strip()[:4000],
                str(data.get("instructions_hi") or "").strip()[:4000],
                test_type,
                str(data.get("subject") or "General").strip()[:100] or "General",
                json.dumps(topics, ensure_ascii=False),
                default_lang,
                allow_guest,
                0,
                0.0,
                duration_sec,
                str(data.get("starts_at_utc") or "").strip()[:40],
                str(data.get("ends_at_utc") or "").strip()[:40],
                max_attempts,
                passing_marks,
                neg_enabled,
                default_pos,
                default_neg,
                1 if bool(data.get("randomize_questions", False)) else 0,
                1 if bool(data.get("randomize_options", False)) else 0,
                1 if bool(data.get("has_sections") or data.get("sections")) else 0,
                per_q_limit,
                1 if bool(data.get("allow_pause", True)) else 0,
                1 if bool(data.get("allow_resume", True)) else 0,
                res_vis,
                exp_vis,
                1 if bool(data.get("auto_submit_on_timeout", True)) else 0,
                status,
                1,
                actor_role,
                int(actor_id),
                str(actor_name or actor_role)[:120],
                strict_section_order,
                ui_mode,
                syllabus_json,
                now,
                now,
            ),
        )
        test_id = int(cur.lastrowid)

        # Optional sections (supports nested sub_sections / parent_section_name)
        parent_map, sub_map = _insert_nested_sections_in_conn(
            conn, test_id, data.get("sections") or [], default_pos, default_neg
        )

        # Optional question attachments
        raw_qids = data.get("question_ids") or []
        for q_idx, item in enumerate(raw_qids, start=1):
            if isinstance(item, dict):
                qid = int(item["question_id"])
                s_name = str(item.get("section_name") or "").strip().lower()
                sub_name = str(item.get("sub_section_name") or "").strip().lower()
                sec_ref = (
                    item.get("section_id")
                    or (sub_map.get((s_name, sub_name)) if s_name and sub_name else None)
                    or parent_map.get(s_name)
                )
                pm_ov = item.get("pos_marks_override")
                nm_ov = item.get("neg_marks_override")
                tl_ov = item.get("time_limit_sec_override")
            else:
                qid = int(item)
                sec_ref = None
                pm_ov = None
                nm_ov = None
                tl_ov = None
            conn.execute(
                """
                INSERT OR IGNORE INTO mock_test_questions (
                    test_id, section_id, question_id, question_order,
                    pos_marks_override, neg_marks_override, time_limit_sec_override
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (test_id, sec_ref, qid, q_idx, pm_ov, nm_ov, tl_ov),
            )

        _recalculate_test_totals(conn, test_id)

    return get_test(test_id, include_questions=True, include_answers=True), None


def get_test(
    test_id: int,
    *,
    include_questions: bool = False,
    include_answers: bool = False,
) -> Optional[Dict[str, Any]]:
    conn = get_db_connection()
    try:
        row = conn.execute(
            """
            SELECT mt.*, ec.code AS category_code, ec.name_en AS category_name, ec.name_hi AS category_name_hi
            FROM mock_tests mt
            LEFT JOIN exam_categories ec ON ec.id = mt.category_id
            WHERE mt.id = ?
            """,
            (int(test_id),),
        ).fetchone()
        if not row:
            return None
        test = dict(row)
        test["topics"] = safe_json_loads(test.get("topics_json"), [])
        test["sections"] = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM mock_test_sections WHERE test_id = ? ORDER BY section_order ASC, id ASC",
                (int(test_id),),
            ).fetchall()
        ]
        if include_questions:
            mtq_rows = conn.execute(
                "SELECT * FROM mock_test_questions WHERE test_id = ? ORDER BY question_order ASC, id ASC",
                (int(test_id),),
            ).fetchall()
            qids = [int(r["question_id"]) for r in mtq_rows]
            q_by_id: Dict[int, Dict[str, Any]] = {}
            if qids:
                ph = ",".join("?" for _ in qids)
                for qr in conn.execute(f"SELECT * FROM mock_questions WHERE id IN ({ph})", qids).fetchall():
                    qd = dict(qr)
                    qd["options"] = []
                    qd["tags"] = []
                    q_by_id[int(qd["id"])] = qd
                for orow in conn.execute(
                    f"SELECT * FROM mock_question_options WHERE question_id IN ({ph}) ORDER BY display_order ASC, id ASC",
                    qids,
                ).fetchall():
                    od = dict(orow)
                    q_parent = q_by_id.get(int(od["question_id"]))
                    if q_parent is not None:
                        q_parent["options"].append(od)
                for trow in conn.execute(
                    f"SELECT question_id, tag_name FROM mock_question_tags WHERE question_id IN ({ph}) ORDER BY tag_name ASC",
                    qids,
                ).fetchall():
                    q_parent = q_by_id.get(int(trow["question_id"]))
                    if q_parent is not None:
                        q_parent["tags"].append(str(trow["tag_name"]))
                hydrate_questions_media(conn, q_by_id, include_solution_figures=include_answers)
                if not include_answers:
                    for qd in q_by_id.values():
                        qd.pop("explanation_en", None)
                        qd.pop("explanation_hi", None)
                        for od in qd["options"]:
                            od.pop("is_correct", None)
                else:
                    for qd in q_by_id.values():
                        qd["correct_options"] = [od["option_key"] for od in qd["options"] if int(od.get("is_correct") or 0) == 1]

            qs = []
            for r in mtq_rows:
                q = q_by_id.get(int(r["question_id"]))
                if not q:
                    continue
                q = dict(q)
                q["test_question_id"] = int(r["id"])
                q["section_id"] = r["section_id"]
                q["question_order"] = int(r["question_order"])
                q["effective_pos_marks"] = float(
                    r["pos_marks_override"]
                    if r["pos_marks_override"] is not None
                    else (test["default_pos_marks"] if test.get("default_pos_marks") is not None else (q["pos_marks"] if q["pos_marks"] is not None else 4.0))
                )
                q["effective_neg_marks"] = (
                    0.0
                    if not int(test.get("negative_marking_enabled") or 0)
                    else float(
                        r["neg_marks_override"]
                        if r["neg_marks_override"] is not None
                        else (test["default_neg_marks"] if test.get("default_neg_marks") is not None else (q["neg_marks"] if q["neg_marks"] is not None else 1.0))
                    )
                )
                q["effective_time_limit_sec"] = int(
                    r["time_limit_sec_override"]
                    if r["time_limit_sec_override"] is not None
                    else (test.get("per_question_time_limit_sec") or 0)
                )
                qs.append(q)
            test["questions"] = qs
        return test
    finally:
        conn.close()


def update_test(
    test_id: int,
    data: Dict[str, Any],
    actor_role: str,
    actor_id: int,
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Update a mock test and increment its version. Historical attempts keep their own immutable snapshots."""
    existing = get_test(test_id)
    if not existing:
        return None, "Mock test not found."
    if not can_manage_resource(actor_role, actor_id, existing["created_by_role"], existing["created_by_id"]):
        return None, "You do not have permission to edit this mock test."

    title = " ".join(str(data.get("title") if "title" in data else existing["title"]).strip().split())[:180]
    if len(title) < 3:
        return None, "Test title must be at least 3 characters."

    duration_sec = int(data.get("duration_sec") or existing["duration_sec"])
    if "duration_mins" in data and data["duration_mins"] is not None:
        duration_sec = max(60, min(86400, int(data["duration_mins"]) * 60))

    neg_enabled = 1 if bool(data.get("negative_marking_enabled") if "negative_marking_enabled" in data else existing["negative_marking_enabled"]) else 0
    default_pos = max(0.0, float(data.get("default_pos_marks") if "default_pos_marks" in data else existing["default_pos_marks"]))
    default_neg = 0.0 if not neg_enabled else max(0.0, float(data.get("default_neg_marks") if "default_neg_marks" in data else existing["default_neg_marks"]))

    topics = data.get("topics") if "topics" in data else existing["topics"]
    if isinstance(topics, str):
        topics = [t.strip() for t in topics.split(",") if t.strip()]

    default_lang = str(data.get("default_lang") or existing.get("default_lang") or "en").strip().lower()
    if default_lang not in ("en", "hi"):
        default_lang = "en"
    allow_guest = 1 if bool(data.get("allow_guest") if "allow_guest" in data else existing.get("allow_guest", 1)) else 0
    strict_section_order = 1 if bool(
        data.get("strict_section_order") if "strict_section_order" in data else existing.get("strict_section_order", 0)
    ) else 0
    ui_mode = str(data.get("ui_mode") or existing.get("ui_mode") or "standard").strip().lower()
    if ui_mode not in VALID_UI_MODES:
        ui_mode = "standard"
    if "syllabus_json" in data or "syllabus" in data:
        syllabus_json = _serialize_syllabus_json(
            data.get("syllabus_json") if "syllabus_json" in data else data.get("syllabus")
        )
    else:
        syllabus_json = str(existing.get("syllabus_json") or "")

    now = utc_now_iso()
    new_version = int(existing.get("version") or 1) + 1

    with db_transaction() as conn:
        cat_id = (
            _resolve_category_id(conn, data, title, str(data.get("subject") or existing["subject"]))
            if ("category_id" in data or "category_code" in data or "exam_category" in data)
            else existing.get("category_id")
        )
        conn.execute(
            """
            UPDATE mock_tests SET
                category_id = ?, title = ?, description = ?, instructions = ?, instructions_hi = ?,
                test_type = ?, subject = ?, default_lang = ?, allow_guest = ?,
                topics_json = ?, duration_sec = ?, starts_at_utc = ?, ends_at_utc = ?,
                max_attempts = ?, passing_marks = ?, negative_marking_enabled = ?,
                default_pos_marks = ?, default_neg_marks = ?,
                randomize_questions = ?, randomize_options = ?, has_sections = ?,
                per_question_time_limit_sec = ?, allow_pause = ?, allow_resume = ?,
                result_visibility = ?, explanation_visibility = ?, auto_submit_on_timeout = ?,
                strict_section_order = ?, ui_mode = ?, syllabus_json = ?,
                status = ?, version = ?, updated_at_utc = ?
            WHERE id = ?
            """,
            (
                cat_id,
                title,
                str(data.get("description") if "description" in data else existing["description"]).strip()[:1000],
                str(data.get("instructions") if "instructions" in data else existing["instructions"]).strip()[:4000],
                str(data.get("instructions_hi") if "instructions_hi" in data else existing.get("instructions_hi", "")).strip()[:4000],
                str(data.get("test_type") or existing["test_type"]).strip().lower(),
                str(data.get("subject") or existing["subject"]).strip()[:100],
                default_lang,
                allow_guest,
                json.dumps(topics, ensure_ascii=False),
                duration_sec,
                str(data.get("starts_at_utc") if "starts_at_utc" in data else existing["starts_at_utc"]).strip()[:40],
                str(data.get("ends_at_utc") if "ends_at_utc" in data else existing["ends_at_utc"]).strip()[:40],
                max(0, int(data.get("max_attempts") if "max_attempts" in data else existing["max_attempts"])),
                max(0.0, float(data.get("passing_marks") if "passing_marks" in data else existing["passing_marks"])),
                neg_enabled,
                default_pos,
                default_neg,
                1 if bool(data.get("randomize_questions") if "randomize_questions" in data else existing["randomize_questions"]) else 0,
                1 if bool(data.get("randomize_options") if "randomize_options" in data else existing["randomize_options"]) else 0,
                1 if bool(data.get("has_sections") if "has_sections" in data else existing["has_sections"]) else 0,
                max(0, int(data.get("per_question_time_limit_sec") if "per_question_time_limit_sec" in data else existing["per_question_time_limit_sec"])),
                1 if bool(data.get("allow_pause") if "allow_pause" in data else existing["allow_pause"]) else 0,
                1 if bool(data.get("allow_resume") if "allow_resume" in data else existing["allow_resume"]) else 0,
                str(data.get("result_visibility") or existing["result_visibility"]).strip().lower(),
                str(data.get("explanation_visibility") or existing["explanation_visibility"]).strip().lower(),
                1 if bool(data.get("auto_submit_on_timeout") if "auto_submit_on_timeout" in data else existing["auto_submit_on_timeout"]) else 0,
                strict_section_order,
                ui_mode,
                syllabus_json,
                str(data.get("status") or existing["status"]).strip().lower(),
                new_version,
                now,
                int(test_id),
            ),
        )
        if "question_ids" in data and data["question_ids"] is not None:
            conn.execute("DELETE FROM mock_test_questions WHERE test_id = ?", (int(test_id),))
            for q_idx, item in enumerate(data["question_ids"], start=1):
                if isinstance(item, dict):
                    qid = int(item["question_id"])
                    sec_ref = item.get("section_id")
                    pm_ov = item.get("pos_marks_override")
                    nm_ov = item.get("neg_marks_override")
                    tl_ov = item.get("time_limit_sec_override")
                else:
                    qid = int(item)
                    sec_ref = None
                    pm_ov = None
                    nm_ov = None
                    tl_ov = None
                conn.execute(
                    """
                    INSERT OR IGNORE INTO mock_test_questions (
                        test_id, section_id, question_id, question_order,
                        pos_marks_override, neg_marks_override, time_limit_sec_override
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (int(test_id), sec_ref, qid, q_idx, pm_ov, nm_ov, tl_ov),
                )
        _recalculate_test_totals(conn, int(test_id))

    return get_test(test_id, include_questions=True, include_answers=True), None


def attach_questions_to_test(
    test_id: int,
    question_ids: List[Any],
    actor_role: str,
    actor_id: int,
    replace: bool = False,
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Attach (or replace) questions on an existing mock test with positive ID validation and version bump."""
    existing = get_test(test_id)
    if not existing:
        return None, "Mock test not found."
    if not can_manage_resource(actor_role, actor_id, existing["created_by_role"], existing["created_by_id"]):
        return None, "Permission denied."

    clean_items: List[Dict[str, Any]] = []
    for item in (question_ids or []):
        if isinstance(item, dict):
            raw_qid = item.get("question_id")
            if str(raw_qid or "").isdigit() and int(raw_qid) > 0:
                clean_items.append({
                    "question_id": int(raw_qid),
                    "section_id": item.get("section_id"),
                    "pos_marks_override": item.get("pos_marks_override"),
                    "neg_marks_override": item.get("neg_marks_override"),
                    "time_limit_sec_override": item.get("time_limit_sec_override"),
                })
        elif str(item or "").isdigit() and int(item) > 0:
            clean_items.append({
                "question_id": int(item),
                "section_id": None,
                "pos_marks_override": None,
                "neg_marks_override": None,
                "time_limit_sec_override": None,
            })

    if not replace and not clean_items:
        return get_test(test_id, include_questions=True, include_answers=True), None

    with db_transaction() as conn:
        if replace:
            conn.execute("DELETE FROM mock_test_questions WHERE test_id = ?", (int(test_id),))
            start_order = 1
        else:
            row = conn.execute(
                "SELECT COALESCE(MAX(question_order), 0) AS mx FROM mock_test_questions WHERE test_id = ?",
                (int(test_id),),
            ).fetchone()
            start_order = int(row["mx"] or 0) + 1
        for offset, item in enumerate(clean_items):
            conn.execute(
                """
                INSERT OR IGNORE INTO mock_test_questions (
                    test_id, section_id, question_id, question_order,
                    pos_marks_override, neg_marks_override, time_limit_sec_override
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(test_id),
                    item["section_id"],
                    item["question_id"],
                    start_order + offset,
                    item["pos_marks_override"],
                    item["neg_marks_override"],
                    item["time_limit_sec_override"],
                ),
            )
        _recalculate_test_totals(conn, int(test_id))
        conn.execute(
            "UPDATE mock_tests SET version = COALESCE(version, 1) + 1, updated_at_utc = ? WHERE id = ?",
            (utc_now_iso(), int(test_id)),
        )
    return get_test(test_id, include_questions=True, include_answers=True), None


def set_test_status(test_id: int, new_status: str, actor_role: str, actor_id: int) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    if new_status not in VALID_TEST_STATUSES:
        return None, f"Invalid status '{new_status}'."
    existing = get_test(test_id)
    if not existing:
        return None, "Mock test not found."
    if not can_manage_resource(actor_role, actor_id, existing["created_by_role"], existing["created_by_id"]):
        return None, "Permission denied."
    if new_status == "published" and int(existing.get("total_questions") or 0) < 1:
        return None, "Cannot publish a mock test with zero questions."
    with db_transaction() as conn:
        conn.execute(
            "UPDATE mock_tests SET status = ?, updated_at_utc = ? WHERE id = ?",
            (new_status, utc_now_iso(), int(test_id)),
        )
    return get_test(test_id), None


def duplicate_test(test_id: int, actor_role: str, actor_id: int, actor_name: str = "Admin") -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    src = get_test(test_id, include_questions=True, include_answers=True)
    if not src:
        return None, "Mock test not found."
    if not can_manage_resource(actor_role, actor_id, src.get("created_by_role", "admin"), src.get("created_by_id")):
        return None, "Permission denied: you can only duplicate your own mock tests."
    sec_by_id = {int(s["id"]): s for s in (src.get("sections") or []) if s.get("id")}
    dup_sections = []
    for s in (src.get("sections") or []):
        parent_nm = ""
        if s.get("parent_section_id") and int(s["parent_section_id"]) in sec_by_id:
            parent_nm = str(sec_by_id[int(s["parent_section_id"])].get("name") or "")
        dup_sections.append({
            "name": s["name"],
            "subject": s["subject"],
            "section_order": s["section_order"],
            "duration_sec": s["duration_sec"],
            "pos_marks": s["pos_marks"],
            "neg_marks": s["neg_marks"],
            "part_label": s.get("part_label", ""),
            "is_bilingual": bool(1 if s.get("is_bilingual") is None else s["is_bilingual"]),
            "parent_section_name": parent_nm,
        })
    payload = {
        "category_id": src.get("category_id"),
        "title": f"{src['title']} (Copy)",
        "description": src["description"],
        "instructions": src["instructions"],
        "instructions_hi": src.get("instructions_hi", ""),
        "default_lang": src.get("default_lang", "en"),
        "allow_guest": bool(1 if src.get("allow_guest") is None else src["allow_guest"]),
        "strict_section_order": bool(src.get("strict_section_order", 0)),
        "ui_mode": src.get("ui_mode", "standard"),
        "syllabus_json": src.get("syllabus_json", ""),
        "test_type": src["test_type"],
        "subject": src["subject"],
        "topics": src["topics"],
        "duration_sec": src["duration_sec"],
        "max_attempts": src["max_attempts"],
        "passing_marks": src["passing_marks"],
        "negative_marking_enabled": bool(src["negative_marking_enabled"]),
        "default_pos_marks": src["default_pos_marks"],
        "default_neg_marks": src["default_neg_marks"],
        "randomize_questions": bool(src["randomize_questions"]),
        "randomize_options": bool(src["randomize_options"]),
        "has_sections": bool(src["has_sections"]),
        "per_question_time_limit_sec": src["per_question_time_limit_sec"],
        "allow_pause": bool(src["allow_pause"]),
        "allow_resume": bool(src["allow_resume"]),
        "result_visibility": src["result_visibility"],
        "explanation_visibility": src["explanation_visibility"],
        "auto_submit_on_timeout": bool(src["auto_submit_on_timeout"]),
        "status": "draft",
        "sections": dup_sections,
        "question_ids": [
            {
                "question_id": q["id"],
                "pos_marks_override": q.get("effective_pos_marks"),
                "neg_marks_override": q.get("effective_neg_marks"),
                "time_limit_sec_override": q.get("effective_time_limit_sec") or None,
            }
            for q in src.get("questions") or []
        ],
    }
    return create_test(payload, actor_role, actor_id, actor_name)


def list_tests_for_manager(actor_role: str, actor_id: int, status: str = "") -> List[Dict[str, Any]]:
    conn = get_db_connection()
    try:
        where = ["1=1"]
        params: List[Any] = []
        if actor_role == "teacher":
            where.append("created_by_role = 'teacher' AND created_by_id = ?")
            params.append(int(actor_id))
        if status and status in VALID_TEST_STATUSES:
            where.append("status = ?")
            params.append(status)
        rows = conn.execute(
            f"""
            SELECT mt.*,
                ec.code AS category_code, ec.name_en AS category_name, ec.name_hi AS category_name_hi,
                (SELECT COUNT(*) FROM mock_test_attempts a WHERE a.test_id = mt.id AND a.status IN ('submitted','auto_submitted')) AS completed_attempts,
                (SELECT COUNT(*) FROM mock_test_attempts a WHERE a.test_id = mt.id AND a.status IN ('in_progress','paused')) AS active_attempts
            FROM mock_tests mt
            LEFT JOIN exam_categories ec ON ec.id = mt.category_id
            WHERE {' AND '.join(where)}
            ORDER BY mt.id DESC
            """,
            params,
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def list_tests_for_student(user_role: str, user_id: int) -> Dict[str, Any]:
    """Return categorized student mock test catalog with per-test attempt status & action CTA."""
    now = utc_now()
    conn = get_db_connection()
    try:
        test_rows = conn.execute(
            """
            SELECT mt.*,
                   COALESCE(ec.code, 'CUSTOM') AS category_code,
                   COALESCE(ec.name_en, 'General / Custom') AS category_name,
                   COALESCE(ec.name_hi, '') AS category_name_hi
            FROM mock_tests mt
            LEFT JOIN exam_categories ec ON ec.id = mt.category_id
            WHERE mt.status IN ('published', 'scheduled')
            ORDER BY mt.id DESC
            """
        ).fetchall()
        att_rows = conn.execute(
            """
            SELECT a.id, a.attempt_uid, a.test_id, a.attempt_number, a.status,
                   a.started_at_utc, a.paused_at_utc, a.submitted_at_utc,
                   a.remaining_sec_at_pause, a.current_question_index,
                   a.is_practice_incorrect,
                   mt.title AS test_title,
                   r.total_score, r.max_marks, r.percentage, r.accuracy_pct, r.passed
            FROM mock_test_attempts a
            LEFT JOIN mock_tests mt ON mt.id = a.test_id
            LEFT JOIN mock_test_results r ON r.attempt_id = a.id
            WHERE a.user_role = ? AND a.user_id = ?
            ORDER BY a.id DESC
            """,
            (user_role, int(user_id)),
        ).fetchall()

        done_test_ids = sorted({
            int(r["test_id"]) for r in att_rows
            if r["status"] in ("submitted", "auto_submitted") and int(r["is_practice_incorrect"] or 0) == 0
        })
        peer_scores_by_test: Dict[int, List[float]] = {}
        if done_test_ids:
            ph = ",".join("?" for _ in done_test_ids)
            sc_rows = conn.execute(
                f"""
                SELECT r.test_id, r.total_score
                FROM mock_test_results r
                JOIN mock_test_attempts a ON a.id = r.attempt_id
                WHERE r.test_id IN ({ph}) AND a.is_practice_incorrect = 0
                """,
                done_test_ids,
            ).fetchall()
            for sr in sc_rows:
                peer_scores_by_test.setdefault(int(sr["test_id"]), []).append(float(sr["total_score"] or 0.0))
    finally:
        conn.close()

    from datetime import datetime as _dt

    def _fmt_short_date(iso_str: str) -> str:
        dt = parse_utc_iso(iso_str)
        if not dt:
            raw = str(iso_str or "")[:10]
            try:
                dt = _dt.strptime(raw, "%Y-%m-%d")
            except Exception:
                return raw
        return f"{dt.day} {dt.strftime('%b %Y')}"

    attempts_by_test: Dict[int, List[Dict[str, Any]]] = {}
    all_attempts: List[Dict[str, Any]] = []
    for r in att_rows:
        d = dict(r)
        all_attempts.append(d)
        attempts_by_test.setdefault(int(d["test_id"]), []).append(d)

    available: List[Dict[str, Any]] = []
    upcoming: List[Dict[str, Any]] = []
    active: List[Dict[str, Any]] = []
    resumable: List[Dict[str, Any]] = []
    completed: List[Dict[str, Any]] = []
    practice: List[Dict[str, Any]] = []

    for tr in test_rows:
        t = dict(tr)
        tid = int(t["id"])
        t["topics"] = safe_json_loads(t.get("topics_json"), [])
        starts = parse_utc_iso(t.get("starts_at_utc"))
        ends = parse_utc_iso(t.get("ends_at_utc"))
        res_vis = str(t.get("result_visibility") or "immediate").lower()
        res_released = bool(t.get("results_released_at_utc"))
        results_visible = (
            res_vis in ("immediate", "after_submit")
            or (res_vis == "after_end_date" and bool(ends and now >= ends))
            or (res_vis == "manual" and res_released)
        )
        t["results_visible"] = results_visible

        t_atts = attempts_by_test.get(tid, [])
        if not results_visible:
            # Strip unreleased scores from student dashboard payload!
            sanitized_atts = []
            for a in t_atts:
                ac = dict(a)
                for k in ("total_score", "max_marks", "percentage", "accuracy_pct", "passed"):
                    ac[k] = None
                ac["result_hidden"] = True
                sanitized_atts.append(ac)
            t_atts = sanitized_atts
            for a in all_attempts:
                if int(a["test_id"]) == tid:
                    for k in ("total_score", "max_marks", "percentage", "accuracy_pct", "passed"):
                        a[k] = None
                    a["result_hidden"] = True

        done_atts = [
            a for a in t_atts
            if a["status"] in ("submitted", "auto_submitted") and int(a.get("is_practice_incorrect") or 0) == 0
        ]
        open_att = next((a for a in t_atts if a["status"] in ("in_progress", "paused")), None)
        max_att = int(t.get("max_attempts") or 0)
        can_reattempt = (max_att == 0) or (len(done_atts) < max_att)

        t["attempts_used"] = len(done_atts)
        t["open_attempt"] = open_att
        latest_done = done_atts[0] if done_atts else None
        t["latest_completed_attempt"] = latest_done
        t["can_reattempt"] = can_reattempt

        total_m = max(1.0, float(t.get("total_marks") or 1.0))
        raw_cut = float(t.get("passing_marks") or 0.0)
        cut_m = round(raw_cut, 2) if raw_cut > 0 else round(total_m * 0.40, 2)
        t["cutoff_marks"] = cut_m
        t["cutoff_pct"] = max(0.0, min(100.0, round((cut_m / total_m) * 100.0, 1)))
        if latest_done:
            t["attempted_date_label"] = _fmt_short_date(str(latest_done.get("submitted_at_utc") or latest_done.get("started_at_utc") or ""))
            if results_visible and latest_done.get("total_score") is not None:
                my_sc = float(latest_done["total_score"])
                all_sc = peer_scores_by_test.get(tid, [my_sc])
                t["latest_rank"] = 1 + sum(1 for sc in all_sc if sc > my_sc)
                t["total_candidates"] = max(1, len(all_sc))
                t["score_pct"] = max(0.0, min(100.0, round((my_sc / max(1.0, float(latest_done.get("max_marks") or total_m))) * 100.0, 1)))
            else:
                t["latest_rank"] = None
                t["total_candidates"] = len(peer_scores_by_test.get(tid, [])) or None
                t["score_pct"] = 0.0
        else:
            t["attempted_date_label"] = ""
            t["latest_rank"] = None
            t["total_candidates"] = None
            t["score_pct"] = 0.0

        if open_att:
            t["cta"] = "resume"
            t["attempt_status"] = "paused" if open_att["status"] == "paused" else "in_progress"
            resumable.append(t)
        elif done_atts and not can_reattempt:
            t["cta"] = "view_result"
            t["attempt_status"] = "completed"
        elif done_atts:
            t["cta"] = "reattempt"
            t["attempt_status"] = "completed"
        else:
            t["cta"] = "start"
            t["attempt_status"] = "not_started"

        if done_atts:
            completed.append(t)

        if t["status"] == "scheduled" or (starts and now < starts):
            t["schedule_state"] = "upcoming"
            upcoming.append(t)
        elif ends and now > ends:
            t["schedule_state"] = "ended"
        else:
            t["schedule_state"] = "live"
            available.append(t)
            if t["test_type"] == "practice":
                practice.append(t)
            else:
                active.append(t)

    cat_counts: Dict[str, Dict[str, Any]] = {}
    try:
        for ec in list_categories(include_counts=False, only_active=True):
            cc = str(ec.get("code") or "").strip().upper()
            if cc and cc not in cat_counts:
                cat_counts[cc] = {
                    "code": cc,
                    "name_en": str(ec.get("name_en") or cc),
                    "name_hi": str(ec.get("name_hi") or ""),
                    "count": 0,
                }
    except Exception:
        pass
    for t in available:
        cc = str(t.get("category_code") or "CUSTOM")
        if cc not in cat_counts:
            cat_counts[cc] = {
                "code": cc,
                "name_en": str(t.get("category_name") or "General / Custom"),
                "name_hi": str(t.get("category_name_hi") or ""),
                "count": 0,
            }
        cat_counts[cc]["count"] += 1
    cat_order = {"BSSC": 1, "BPSC": 2, "CSBC": 3, "BPSSC": 4, "SSC": 5, "RAILWAY": 6, "BANKING": 7, "SCHOOL": 8, "STATE_EXAMS": 9, "CUSTOM": 99}
    categories_summary = sorted(cat_counts.values(), key=lambda x: (cat_order.get(x["code"], 50), x["name_en"].lower()))

    return {
        "available": available,
        "categories": categories_summary,
        "upcoming": upcoming,
        "active": active,
        "resumable": resumable,
        "completed": completed,
        "practice": practice,
        "previous_attempts": all_attempts[:30],
    }


class _SeedRollbackError(Exception):
    """Internal rollback sentinel for single-transaction atomic test seeding."""


def _has_table(conn: Any, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ? LIMIT 1",
        (table_name,),
    ).fetchone()
    return row is not None


def seed_test_from_preview(
    config: Dict[str, Any],
    questions: List[Dict[str, Any]],
    actor_role: str,
    actor_id: int,
    *,
    actor_name: str = "Admin",
    source_filename: str = "",
    existing_question_ids: Optional[List[int]] = None,
    allow_empty_questions: bool = False,
) -> Tuple[Optional[Dict[str, Any]], Optional[str], Dict[str, Any]]:
    """Atomically seed a mock test, sections, questions, media, and import batch inside ONE transaction.

    If ANY validation or DB insert fails, the entire transaction rolls back leaving ZERO orphan rows.
    """
    from app.modules.examinations.engine.importers import normalize_staged_question

    empty_summary: Dict[str, Any] = {
        "imported_count": 0,
        "failed_count": 0,
        "created_ids": [],
        "ai_explanation_count": 0,
        "table_count": 0,
        "passage_count": 0,
        "errors": [],
    }
    cfg = dict(config or {})
    title = " ".join(str(cfg.get("title") or "").strip().split())[:180]
    if len(title) < 3:
        return None, "Test title must be at least 3 characters.", empty_summary

    q_list = list(questions or [])
    manual_ids = [int(x) for x in (existing_question_ids or []) if str(x).isdigit() and int(x) > 0]
    if not allow_empty_questions and not q_list and not manual_ids:
        return None, "At least one question is required to seed a mock test.", empty_summary

    test_type = str(cfg.get("test_type") or "full_length").strip().lower()
    if test_type not in VALID_TEST_TYPES:
        test_type = "full_length"

    try:
        if cfg.get("duration_sec") not in (None, ""):
            parsed_dur_sec = int(float(cfg.get("duration_sec")))
            if parsed_dur_sec <= 0:
                return None, "Duration must be greater than 0.", empty_summary
            duration_sec = max(60, min(86400, parsed_dur_sec))
        elif cfg.get("duration_mins") not in (None, ""):
            parsed_dur_mins = int(float(cfg.get("duration_mins")))
            if parsed_dur_mins <= 0:
                return None, "Duration (minutes) must be greater than 0.", empty_summary
            duration_sec = max(60, min(86400, parsed_dur_mins * 60))
        else:
            duration_sec = 3600

        raw_pos = cfg.get("default_pos_marks") if cfg.get("default_pos_marks") not in (None, "") else cfg.get("pos_marks")
        raw_neg = cfg.get("default_neg_marks") if cfg.get("default_neg_marks") not in (None, "") else cfg.get("neg_marks")
        if raw_pos not in (None, ""):
            parsed_pos = float(raw_pos)
            if parsed_pos <= 0:
                return None, "Positive marks must be greater than 0.", empty_summary
            default_pos = min(100.0, parsed_pos)
        else:
            default_pos = 4.0

        if raw_neg not in (None, ""):
            parsed_neg = float(raw_neg)
            if parsed_neg < 0:
                return None, "Negative marks cannot be negative.", empty_summary
            default_neg = min(100.0, parsed_neg)
        else:
            default_neg = 1.0
    except (ValueError, TypeError):
        return None, "Invalid numeric value in test configuration.", empty_summary

    neg_enabled = 1 if bool(cfg.get("negative_marking_enabled", True)) else 0
    if not neg_enabled:
        default_neg = 0.0

    per_q_limit = max(0, min(3600, int(cfg.get("per_question_time_limit_sec") or 0)))
    max_attempts = max(0, min(1000, int(cfg.get("max_attempts") or 0)))
    passing_marks = max(0.0, float(cfg.get("passing_marks") or 0.0))

    res_vis = str(cfg.get("result_visibility") or "immediate").strip().lower()
    if res_vis not in VALID_RESULT_VISIBILITY:
        res_vis = "immediate"
    exp_vis = str(cfg.get("explanation_visibility") or "immediate").strip().lower()
    if exp_vis not in VALID_EXPLANATION_VISIBILITY:
        exp_vis = "immediate"
    status = str(cfg.get("status") or "draft").strip().lower()
    if status not in VALID_TEST_STATUSES:
        status = "draft"
    if status == "published" and (len(q_list) + len(manual_ids)) == 0:
        status = "draft"

    default_lang = str(cfg.get("default_lang") or "en").strip().lower()
    if default_lang not in ("en", "hi"):
        default_lang = "en"
    allow_guest = 1 if bool(cfg.get("allow_guest", True)) else 0
    strict_section_order = 1 if bool(cfg.get("strict_section_order", False)) else 0
    ui_mode = str(cfg.get("ui_mode") or "standard").strip().lower()
    if ui_mode not in VALID_UI_MODES:
        ui_mode = "standard"
    syllabus_json = _serialize_syllabus_json(
        cfg.get("syllabus_json") if cfg.get("syllabus_json") not in (None, "") else cfg.get("syllabus")
    )

    topics = cfg.get("topics") or []
    if isinstance(topics, str):
        topics = [t.strip() for t in topics.split(",") if t.strip()]

    now = utc_now_iso()
    slug = slugify_title(title)
    created_ids: List[int] = []
    ai_explanation_count = 0
    table_count = 0
    passage_count = 0
    test_id = 0

    try:
        with db_transaction(immediate=True) as conn:
            # Optional inline category creation inside the SAME transaction
            new_cat_name = " ".join(str(cfg.get("new_category_name") or "").strip().split())[:80]
            if len(new_cat_name) >= 2:
                clean_code = (
                    "".join(ch for ch in new_cat_name.upper().replace(" ", "_") if ch.isalnum() or ch == "_")[:32]
                    or "CUSTOM_CAT"
                )
                ex_cat = conn.execute(
                    "SELECT id, is_active FROM exam_categories WHERE UPPER(code) = ? OR LOWER(name_en) = LOWER(?) LIMIT 1",
                    (clean_code, new_cat_name),
                ).fetchone()
                if ex_cat:
                    if int(ex_cat["is_active"] or 0) == 0:
                        conn.execute("UPDATE exam_categories SET is_active = 1 WHERE id = ?", (int(ex_cat["id"]),))
                    cfg["category_id"] = int(ex_cat["id"])
                else:
                    ccur = conn.execute(
                        """
                        INSERT INTO exam_categories (tenant_id, code, name_en, name_hi, description, is_active, created_at_utc)
                        VALUES (1, ?, ?, '', '', 1, ?)
                        """,
                        (clean_code, new_cat_name, now),
                    )
                    cfg["category_id"] = int(ccur.lastrowid)

            category_id = _resolve_category_id(conn, cfg, title, str(cfg.get("subject") or "General"))
            cur = conn.execute(
                """
                INSERT INTO mock_tests (
                    category_id, slug, title, description, instructions, instructions_hi, test_type, subject, topics_json,
                    default_lang, allow_guest,
                    total_questions, total_marks, duration_sec, starts_at_utc, ends_at_utc,
                    max_attempts, passing_marks, negative_marking_enabled,
                    default_pos_marks, default_neg_marks,
                    randomize_questions, randomize_options, has_sections,
                    per_question_time_limit_sec, allow_pause, allow_resume,
                    result_visibility, explanation_visibility, auto_submit_on_timeout,
                    status, version, created_by_role, created_by_id, created_by_name,
                    strict_section_order, ui_mode, syllabus_json,
                    created_at_utc, updated_at_utc
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    category_id,
                    slug,
                    title,
                    str(cfg.get("description") or cfg.get("subtitle") or "").strip()[:1000],
                    str(cfg.get("instructions") or "").strip()[:4000],
                    str(cfg.get("instructions_hi") or "").strip()[:4000],
                    test_type,
                    str(cfg.get("subject") or "General").strip()[:100] or "General",
                    json.dumps(topics, ensure_ascii=False),
                    default_lang,
                    allow_guest,
                    0,
                    0.0,
                    duration_sec,
                    str(cfg.get("starts_at_utc") or "").strip()[:40],
                    str(cfg.get("ends_at_utc") or "").strip()[:40],
                    max_attempts,
                    passing_marks,
                    neg_enabled,
                    default_pos,
                    default_neg,
                    1 if bool(cfg.get("randomize_questions", False)) else 0,
                    1 if bool(cfg.get("randomize_options", False)) else 0,
                    1 if bool(cfg.get("has_sections") or cfg.get("sections")) else 0,
                    per_q_limit,
                    1 if bool(cfg.get("allow_pause", True)) else 0,
                    1 if bool(cfg.get("allow_resume", True)) else 0,
                    res_vis,
                    exp_vis,
                    1 if bool(cfg.get("auto_submit_on_timeout", True)) else 0,
                    status,
                    1,
                    actor_role,
                    int(actor_id),
                    str(actor_name or actor_role)[:120],
                    strict_section_order,
                    ui_mode,
                    syllabus_json,
                    now,
                    now,
                ),
            )
            test_id = int(cur.lastrowid)

            # Build normalized question payloads and ensure any missing section/sub-section exists
            normalized_qs: List[Dict[str, Any]] = []
            for idx, raw_q in enumerate(q_list, start=1):
                if not isinstance(raw_q, dict):
                    raise _SeedRollbackError(f"Question #{idx}: Invalid question object.")
                normalized_qs.append(normalize_staged_question(raw_q, default_pos=default_pos, default_neg=default_neg))

            raw_sections = list(cfg.get("sections") or [])
            parent_map, sub_map = _insert_nested_sections_in_conn(
                conn, test_id, raw_sections, default_pos, default_neg
            )

            # Auto-create any sections/sub-sections referenced on staged questions not already in config.sections
            next_order = len(parent_map) + 1
            for nq in normalized_qs:
                sn = str(nq.get("section_name") or "").strip()[:120]
                subn = str(nq.get("sub_section_name") or "").strip()[:120]
                if sn and sn.lower() not in parent_map:
                    sc = conn.execute(
                        """
                        INSERT INTO mock_test_sections (
                            test_id, name, subject, section_order, duration_sec, pos_marks, neg_marks,
                            question_count, parent_section_id, part_label, is_bilingual
                        ) VALUES (?, ?, ?, ?, 0, ?, ?, 0, NULL, '', 1)
                        """,
                        (test_id, sn, sn[:100], next_order, default_pos, default_neg),
                    )
                    parent_map[sn.lower()] = int(sc.lastrowid)
                    next_order += 1
                if sn and subn and (sn.lower(), subn.lower()) not in sub_map:
                    cc = conn.execute(
                        """
                        INSERT INTO mock_test_sections (
                            test_id, name, subject, section_order, duration_sec, pos_marks, neg_marks,
                            question_count, parent_section_id, part_label, is_bilingual
                        ) VALUES (?, ?, ?, ?, 0, ?, ?, 0, ?, '', 1)
                        """,
                        (test_id, subn, subn[:100], len(sub_map) + 1, default_pos, default_neg, parent_map[sn.lower()]),
                    )
                    sub_map[(sn.lower(), subn.lower())] = int(cc.lastrowid)

            if parent_map or sub_map:
                conn.execute("UPDATE mock_tests SET has_sections = 1 WHERE id = ?", (test_id,))

            # Attach existing manual question IDs first
            q_order_counter = 0
            seen_qids: set[int] = set()
            for mqid in manual_ids:
                if mqid in seen_qids:
                    continue
                exists_q = conn.execute("SELECT 1 FROM mock_questions WHERE id = ? LIMIT 1", (mqid,)).fetchone()
                if not exists_q:
                    continue
                q_order_counter += 1
                seen_qids.add(mqid)
                conn.execute(
                    """
                    INSERT OR IGNORE INTO mock_test_questions (
                        test_id, section_id, question_id, question_order
                    ) VALUES (?, NULL, ?, ?)
                    """,
                    (test_id, mqid, q_order_counter),
                )

            # Insert staged questions atomically
            for idx, nq in enumerate(normalized_qs, start=1):
                qid, q_err = insert_question_in_conn(conn, nq, actor_role, actor_id, now_iso=now)
                if q_err or not qid:
                    raise _SeedRollbackError(f"Question #{idx}: {q_err or 'Validation failed.'}")
                created_ids.append(qid)
                if nq.get("table_en_json") or nq.get("table_hi_json"):
                    table_count += 1
                if nq.get("passage_text"):
                    passage_count += 1
                tag_lc = {str(t).lower() for t in (nq.get("tags") or [])}
                if (
                    "ai generated" in tag_lc
                    or "[ai generated]" in str(nq.get("explanation_en") or "").lower()
                    or "[ai generated]" in str(nq.get("explanation_hi") or "").lower()
                ):
                    ai_explanation_count += 1

                sn_lc = str(nq.get("section_name") or "").strip().lower()
                sub_lc = str(nq.get("sub_section_name") or "").strip().lower()
                sec_id = (
                    (sub_map.get((sn_lc, sub_lc)) if sn_lc and sub_lc else None)
                    or (parent_map.get(sn_lc) if sn_lc else None)
                )
                pm_ov = nq["pos_marks"] if abs(float(nq.get("pos_marks", default_pos)) - default_pos) > 1e-6 else None
                nm_ov = nq["neg_marks"] if abs(float(nq.get("neg_marks", default_neg)) - default_neg) > 1e-6 else None
                q_order_counter += 1
                conn.execute(
                    """
                    INSERT OR IGNORE INTO mock_test_questions (
                        test_id, section_id, question_id, question_order,
                        pos_marks_override, neg_marks_override
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (test_id, sec_id, qid, q_order_counter, pm_ov, nm_ov),
                )

            _recalculate_test_totals(conn, test_id)

            if source_filename or created_ids:
                conn.execute(
                    """
                    INSERT INTO exam_import_batches (
                        tenant_id, exam_id, source_filename, language, question_count,
                        warnings_json, imported_by, created_at_utc
                    ) VALUES (1, ?, ?, 'both', ?, '[]', ?, ?)
                    """,
                    (
                        test_id,
                        str(source_filename or "staged_preview.json")[:140],
                        len(created_ids),
                        f"{actor_role}:{actor_id}",
                        now,
                    ),
                )
    except _SeedRollbackError as exc:
        empty_summary["failed_count"] = 1
        empty_summary["errors"] = [{"row": 0, "error": str(exc)}]
        return None, str(exc), empty_summary
    except Exception as exc:
        empty_summary["failed_count"] = 1
        empty_summary["errors"] = [{"row": 0, "error": str(exc)}]
        return None, f"Failed to seed mock test: {exc}", empty_summary

    summary = {
        "imported_count": len(created_ids),
        "failed_count": 0,
        "created_ids": created_ids,
        "ai_explanation_count": ai_explanation_count,
        "table_count": table_count,
        "passage_count": passage_count,
        "errors": [],
    }
    return get_test(test_id, include_questions=True, include_answers=True), None, summary


def remove_question_from_test(
    test_id: int,
    question_id: int,
    actor_role: str,
    actor_id: int,
    *,
    delete_if_orphan: bool = False,
) -> Tuple[Optional[Dict[str, Any]], Optional[str], int]:
    """Detach a question from a mock test, re-sequence question_order, recalculate totals, and optionally purge orphan."""
    existing = get_test(test_id, include_questions=False, include_answers=False)
    if not existing:
        return None, "Mock test not found.", 404
    if not can_manage_resource(actor_role, actor_id, existing["created_by_role"], existing["created_by_id"]):
        return None, "You do not have permission to modify this mock test.", 403

    orphan_deleted = False
    with db_transaction(immediate=True) as conn:
        link = conn.execute(
            "SELECT id FROM mock_test_questions WHERE test_id = ? AND question_id = ?",
            (int(test_id), int(question_id)),
        ).fetchone()
        if not link:
            return None, "Question is not attached to this mock test.", 404

        q_cnt = int(
            conn.execute(
                "SELECT COUNT(*) FROM mock_test_questions WHERE test_id = ?",
                (int(test_id),),
            ).fetchone()[0]
        )
        if str(existing.get("status") or "").lower() == "published" and q_cnt <= 1:
            return (
                None,
                "Cannot remove the last remaining question from a published test. Unpublish or delete the test instead.",
                400,
            )

        conn.execute(
            "DELETE FROM mock_test_questions WHERE test_id = ? AND question_id = ?",
            (int(test_id), int(question_id)),
        )
        if _has_table(conn, "mock_test_bookmarks"):
            conn.execute(
                "DELETE FROM mock_test_bookmarks WHERE test_id = ? AND question_id = ?",
                (int(test_id), int(question_id)),
            )

        # Re-sequence question_order 1..N
        rem_rows = conn.execute(
            "SELECT id FROM mock_test_questions WHERE test_id = ? ORDER BY question_order ASC, id ASC",
            (int(test_id),),
        ).fetchall()
        for new_order, r in enumerate(rem_rows, start=1):
            conn.execute("UPDATE mock_test_questions SET question_order = ? WHERE id = ?", (new_order, int(r["id"])))

        total_q, total_m = _recalculate_test_totals(conn, int(test_id))
        conn.execute(
            "UPDATE mock_tests SET version = COALESCE(version, 1) + 1, updated_at_utc = ? WHERE id = ?",
            (utc_now_iso(), int(test_id)),
        )

        if delete_if_orphan:
            qrow = conn.execute(
                "SELECT id, created_by_role, created_by_id FROM mock_questions WHERE id = ?",
                (int(question_id),),
            ).fetchone()
            if qrow and can_manage_resource(actor_role, actor_id, qrow["created_by_role"], int(qrow["created_by_id"] or 0)):
                other_links = int(
                    conn.execute(
                        "SELECT COUNT(*) FROM mock_test_questions WHERE question_id = ?",
                        (int(question_id),),
                    ).fetchone()[0]
                )
                other_answers = int(
                    conn.execute(
                        """
                        SELECT COUNT(*)
                        FROM mock_test_answers a
                        JOIN mock_test_attempts att ON att.id = a.attempt_id
                        WHERE a.question_id = ? AND att.test_id != ?
                        """,
                        (int(question_id), int(test_id)),
                    ).fetchone()[0]
                )
                if other_links == 0 and other_answers == 0:
                    conn.execute("DELETE FROM mock_questions WHERE id = ?", (int(question_id),))
                    orphan_deleted = True

    return {
        "ok": True,
        "test_id": int(test_id),
        "question_id": int(question_id),
        "total_questions": total_q,
        "total_marks": total_m,
        "orphan_deleted": orphan_deleted,
    }, None, 200


def delete_test(
    test_id: int,
    actor_role: str,
    actor_id: int,
    *,
    purge_orphan_questions: bool = True,
) -> Tuple[Optional[Dict[str, Any]], Optional[str], int]:
    """Admin-only FK-safe hard deletion of a mock test and all dependent rows (preserving exam_meta.seed_loaded_*)."""
    if str(actor_role or "").strip().lower() != "admin":
        return None, "Only Administrators can permanently delete mock tests.", 403

    tid = int(test_id)
    counts: Dict[str, int] = {
        "bookmarks": 0,
        "portal_error_reports": 0,
        "question_reports": 0,
        "import_batches": 0,
        "results": 0,
        "answers": 0,
        "visits": 0,
        "events": 0,
        "attempts": 0,
        "test_questions": 0,
        "sections": 0,
        "orphan_questions": 0,
    }

    with db_transaction(immediate=True) as conn:
        test_row = conn.execute("SELECT id, title, slug FROM mock_tests WHERE id = ?", (tid,)).fetchone()
        if not test_row:
            return None, "Mock test not found.", 404

        attempt_ids = [
            int(r[0]) for r in conn.execute("SELECT id FROM mock_test_attempts WHERE test_id = ?", (tid,)).fetchall()
        ]
        linked_qids = [
            int(r[0]) for r in conn.execute("SELECT question_id FROM mock_test_questions WHERE test_id = ?", (tid,)).fetchall()
        ]

        # 1. Bookmarks, error reports, question reports, import batches
        if _has_table(conn, "mock_test_bookmarks"):
            if attempt_ids:
                ph = ",".join("?" for _ in attempt_ids)
                cur = conn.execute(
                    f"DELETE FROM mock_test_bookmarks WHERE test_id = ? OR attempt_id IN ({ph})",  # nosec B608
                    [tid, *attempt_ids],
                )
            else:
                cur = conn.execute("DELETE FROM mock_test_bookmarks WHERE test_id = ?", (tid,))
            counts["bookmarks"] = int(cur.rowcount or 0)

        if _has_table(conn, "portal_error_reports"):
            cur = conn.execute("DELETE FROM portal_error_reports WHERE test_id = ?", (tid,))
            counts["portal_error_reports"] = int(cur.rowcount or 0)

        if _has_table(conn, "question_reports"):
            if attempt_ids:
                ph = ",".join("?" for _ in attempt_ids)
                cur = conn.execute(
                    f"DELETE FROM question_reports WHERE test_id = ? OR attempt_id IN ({ph})",  # nosec B608
                    [tid, *attempt_ids],
                )
            else:
                cur = conn.execute("DELETE FROM question_reports WHERE test_id = ?", (tid,))
            counts["question_reports"] = int(cur.rowcount or 0)

        if _has_table(conn, "exam_import_batches"):
            cur = conn.execute("DELETE FROM exam_import_batches WHERE exam_id = ?", (tid,))
            counts["import_batches"] = int(cur.rowcount or 0)

        # 2. Results and attempt child tables BEFORE attempts & test (clears RESTRICT FKs)
        if attempt_ids:
            ph = ",".join("?" for _ in attempt_ids)
            cur = conn.execute(
                f"DELETE FROM mock_test_results WHERE test_id = ? OR attempt_id IN ({ph})",  # nosec B608
                [tid, *attempt_ids],
            )
            counts["results"] = int(cur.rowcount or 0)
            counts["answers"] = int(
                conn.execute(f"DELETE FROM mock_test_answers WHERE attempt_id IN ({ph})", attempt_ids).rowcount or 0  # nosec B608
            )
            counts["visits"] = int(
                conn.execute(f"DELETE FROM mock_test_question_visits WHERE attempt_id IN ({ph})", attempt_ids).rowcount or 0  # nosec B608
            )
            counts["events"] = int(
                conn.execute(f"DELETE FROM mock_test_events WHERE attempt_id IN ({ph})", attempt_ids).rowcount or 0  # nosec B608
            )
            conn.execute(
                f"UPDATE mock_test_attempts SET source_attempt_id = NULL WHERE source_attempt_id IN ({ph})",  # nosec B608
                attempt_ids,
            )
        else:
            cur = conn.execute("DELETE FROM mock_test_results WHERE test_id = ?", (tid,))
            counts["results"] = int(cur.rowcount or 0)

        # 3. Attempts BEFORE mock_tests
        counts["attempts"] = int(conn.execute("DELETE FROM mock_test_attempts WHERE test_id = ?", (tid,)).rowcount or 0)

        # 4. Test-question links BEFORE sections, test & orphan questions
        counts["test_questions"] = int(
            conn.execute("DELETE FROM mock_test_questions WHERE test_id = ?", (tid,)).rowcount or 0
        )

        # 5. Sections BEFORE test (null parent_section_id first for safety)
        sec_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(mock_test_sections)").fetchall()}
        if "parent_section_id" in sec_cols:
            conn.execute("UPDATE mock_test_sections SET parent_section_id = NULL WHERE test_id = ?", (tid,))
        counts["sections"] = int(conn.execute("DELETE FROM mock_test_sections WHERE test_id = ?", (tid,)).rowcount or 0)

        # 6. Delete the mock_tests row itself (NEVER touch exam_meta.seed_loaded_*)
        conn.execute("DELETE FROM mock_tests WHERE id = ?", (tid,))

        # 7. Purge truly orphan questions (zero links in mock_test_questions and zero rows in mock_test_answers)
        if purge_orphan_questions and linked_qids:
            for qid in dict.fromkeys(linked_qids):
                ref_link = conn.execute(
                    "SELECT 1 FROM mock_test_questions WHERE question_id = ? LIMIT 1", (qid,)
                ).fetchone()
                if ref_link:
                    continue
                ref_ans = conn.execute(
                    "SELECT 1 FROM mock_test_answers WHERE question_id = ? LIMIT 1", (qid,)
                ).fetchone()
                if ref_ans:
                    continue
                conn.execute("DELETE FROM mock_questions WHERE id = ?", (qid,))
                counts["orphan_questions"] += 1

    return {
        "ok": True,
        "deleted_test_id": tid,
        "deleted_title": str(test_row["title"]),
        "counts": counts,
    }, None, 200


def get_test_syllabus(test_id: int) -> Optional[Dict[str, Any]]:
    """Return structured syllabus metadata combining `syllabus_json` with live nested sections, subjects & topics."""
    conn = get_db_connection()
    try:
        trow = conn.execute(
            """
            SELECT mt.*, COALESCE(ec.code, 'CUSTOM') AS category_code,
                   COALESCE(ec.name_en, 'General / Custom') AS category_name
            FROM mock_tests mt
            LEFT JOIN exam_categories ec ON ec.id = mt.category_id
            WHERE mt.id = ?
            """,
            (int(test_id),),
        ).fetchone()
        if not trow:
            return None
        t = dict(trow)
        sec_rows = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM mock_test_sections WHERE test_id = ? ORDER BY section_order ASC, id ASC",
                (int(test_id),),
            ).fetchall()
        ]
        q_rows = [
            dict(r)
            for r in conn.execute(
                """
                SELECT mtq.section_id, mq.subject, mq.topic, mq.chapter
                FROM mock_test_questions mtq
                JOIN mock_questions mq ON mq.id = mtq.question_id
                WHERE mtq.test_id = ?
                ORDER BY mtq.question_order ASC, mtq.id ASC
                """,
                (int(test_id),),
            ).fetchall()
        ]
    finally:
        conn.close()

    syllabus_raw = safe_json_loads(t.get("syllabus_json"), None)
    topics_set: List[str] = []
    seen_topics: set[str] = set()

    def _add_topic(val: str) -> None:
        clean = str(val or "").strip()
        if clean and clean.lower() not in seen_topics:
            seen_topics.add(clean.lower())
            topics_set.append(clean)

    for tp in safe_json_loads(t.get("topics_json"), []) or []:
        _add_topic(str(tp))
    if isinstance(syllabus_raw, dict):
        for tp in syllabus_raw.get("topics") or []:
            _add_topic(str(tp))
    elif isinstance(syllabus_raw, list):
        for item in syllabus_raw:
            if isinstance(item, str):
                _add_topic(item)
            elif isinstance(item, dict) and item.get("topic"):
                _add_topic(str(item["topic"]))

    subj_map: Dict[str, Dict[str, Any]] = {}
    sec_meta: Dict[int, Dict[str, Any]] = {}
    for q in q_rows:
        subj = str(q.get("subject") or "General").strip() or "General"
        s_entry = subj_map.setdefault(subj, {"name": subj, "question_count": 0, "_topics": []})
        s_entry["question_count"] += 1
        for tf in (q.get("topic"), q.get("chapter")):
            tv = str(tf or "").strip()
            if tv:
                _add_topic(tv)
                if tv not in s_entry["_topics"]:
                    s_entry["_topics"].append(tv)
        sid = q.get("section_id")
        if sid is not None:
            sm = sec_meta.setdefault(int(sid), {"subjects": [], "topics": [], "count": 0})
            sm["count"] += 1
            if subj not in sm["subjects"]:
                sm["subjects"].append(subj)
            for tf in (q.get("topic"), q.get("chapter")):
                tv = str(tf or "").strip()
                if tv and tv not in sm["topics"]:
                    sm["topics"].append(tv)

    # Build nested section tree
    sec_nodes: Dict[int, Dict[str, Any]] = {}
    for s in sec_rows:
        sid = int(s["id"])
        sm = sec_meta.get(sid, {"subjects": [], "topics": [], "count": 0})
        dur_s = int(s.get("duration_sec") or 0)
        sec_nodes[sid] = {
            "id": sid,
            "name": str(s.get("name") or ""),
            "title": str(s.get("name") or ""),
            "part_label": str(s.get("part_label") or ""),
            "parent_section_id": int(s["parent_section_id"]) if s.get("parent_section_id") is not None else None,
            "subject": str(s.get("subject") or ""),
            "duration_sec": dur_s,
            "duration_mins": round(dur_s / 60.0, 1) if dur_s > 0 else 0,
            "pos_marks": float(s["pos_marks"]) if s.get("pos_marks") is not None else float(t.get("default_pos_marks") or 4.0),
            "neg_marks": float(s["neg_marks"]) if s.get("neg_marks") is not None else float(t.get("default_neg_marks") or 1.0),
            "is_bilingual": bool(1 if s.get("is_bilingual") is None else int(s["is_bilingual"])),
            "question_count": int(s.get("question_count") or sm["count"]),
            "subjects": sm["subjects"],
            "topics": sm["topics"],
            "sub_sections": [],
        }

    top_sections: List[Dict[str, Any]] = []
    for node in sec_nodes.values():
        pid = node["parent_section_id"]
        if pid is not None and pid in sec_nodes:
            sec_nodes[pid]["sub_sections"].append(node)
        else:
            top_sections.append(node)

    subjects = sorted(
        [{"name": v["name"], "question_count": v["question_count"], "topics": v["_topics"]} for v in subj_map.values()],
        key=lambda x: (-x["question_count"], x["name"].lower()),
    )

    dur_sec = int(t.get("duration_sec") or 3600)
    return {
        "ok": True,
        "test_id": int(t["id"]),
        "title": str(t.get("title") or ""),
        "description": str(t.get("description") or ""),
        "status": str(t.get("status") or "draft"),
        "created_by_role": str(t.get("created_by_role") or "admin"),
        "created_by_id": int(t.get("created_by_id") or 0),
        "category_code": str(t.get("category_code") or "CUSTOM"),
        "category_name": str(t.get("category_name") or "General / Custom"),
        "test_type": str(t.get("test_type") or "full_length"),
        "ui_mode": str(t.get("ui_mode") or "standard"),
        "strict_section_order": bool(t.get("strict_section_order") or 0),
        "duration_sec": dur_sec,
        "duration_mins": max(1, round(dur_sec / 60)),
        "total_questions": int(t.get("total_questions") or len(q_rows)),
        "total_marks": float(t.get("total_marks") or 0.0),
        "pos_marks": float(t.get("default_pos_marks") or 4.0),
        "neg_marks": float(t.get("default_neg_marks") or 1.0) if int(t.get("negative_marking_enabled") or 0) else 0.0,
        "passing_marks": float(t.get("passing_marks") or 0.0),
        "sections": top_sections,
        "subjects": subjects,
        "topics": topics_set,
        "syllabus": syllabus_raw,
    }

