"""
Question Bank Management (`core/mocktest_engine/question_bank.py`)
Supports single-correct and multiple-correct MCQs, 4+ options, Hindi/English bilingual text,
math expressions, images, tags, subject/topic/chapter/difficulty metadata, CRUD, duplication,
and delete safeguards.
"""

from __future__ import annotations

import sqlite3
from typing import Any, Dict, List, Optional, Tuple

from exam_system.database.connection import (
    exam_db_transaction as db_transaction,
    get_exam_db_connection as get_db_connection,
)
from app.modules.examinations.engine import (
    VALID_DIFFICULTIES,
    VALID_QUESTION_TYPES,
    can_manage_resource,
    utc_now_iso,
)


def _normalize_options(raw_options: List[Dict[str, Any]], q_type: str) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    min_opts = 0 if q_type in ("numerical", "fill_blank") else (2 if q_type == "true_false" else 4)
    if min_opts == 0 and not raw_options:
        return [], None
    if not isinstance(raw_options, list) or len(raw_options) < min_opts:
        return [], f"At least {min_opts} answer options are required for {q_type}."
    normalized: List[Dict[str, Any]] = []
    seen_keys = set()
    correct_count = 0
    for idx, opt in enumerate(raw_options, start=1):
        if not isinstance(opt, dict):
            continue
        key = str(opt.get("option_key") or chr(64 + idx)).strip().upper()[:8]
        if not key or key in seen_keys:
            key = chr(64 + idx) if idx <= 26 else f"OPT{idx}"
        seen_keys.add(key)
        text_en = str(opt.get("option_text_en") or opt.get("text_en") or opt.get("text") or "").strip()
        text_hi = str(opt.get("option_text_hi") or opt.get("text_hi") or "").strip()
        # Do NOT truncate base64 data URIs!
        img = str(opt.get("image_url") or "").strip()
        if not text_en and not text_hi and not img:
            return [], f"Option {key} cannot be empty."
        is_corr = 1 if bool(opt.get("is_correct")) else 0
        correct_count += is_corr
        normalized.append({
            "option_key": key,
            "option_text_en": text_en,
            "option_text_hi": text_hi,
            "image_url": img,
            "is_correct": is_corr,
            "display_order": idx,
        })
    if len(normalized) < min_opts:
        return [], f"At least {min_opts} valid answer options are required."
    if min_opts > 0 and correct_count == 0:
        return [], "At least one option must be marked as correct."
    if q_type in ("single_mcq", "true_false", "match_following") and correct_count > 1:
        return [], "Single-correct question must have exactly one correct option."
    return normalized, None


def create_question(data: Dict[str, Any], actor_role: str, actor_id: int) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    q_type = str(data.get("question_type") or "single_mcq").strip().lower()
    if q_type not in VALID_QUESTION_TYPES:
        return None, f"Invalid question_type '{q_type}'. Must be 'single_mcq' or 'multi_mcq'."
    text_en = str(data.get("question_text_en") or data.get("question_text") or "").strip()
    text_hi = str(data.get("question_text_hi") or "").strip()
    if not text_en and not text_hi:
        return None, "Question text (English or Hindi) is required."

    options, opt_err = _normalize_options(data.get("options") or [], q_type)
    if opt_err:
        return None, opt_err

    subject = str(data.get("subject") or "General").strip()[:100] or "General"
    topic = str(data.get("topic") or "").strip()[:120]
    chapter = str(data.get("chapter") or "").strip()[:120]
    difficulty = str(data.get("difficulty") or "medium").strip().lower()
    if difficulty not in VALID_DIFFICULTIES:
        difficulty = "medium"
    pos_marks = max(0.0, min(100.0, float(data.get("pos_marks") if data.get("pos_marks") is not None else 4.0)))
    neg_marks = max(0.0, min(100.0, float(data.get("neg_marks") if data.get("neg_marks") is not None else 1.0)))
    explanation_en = str(data.get("explanation_en") or data.get("explanation") or "").strip()
    explanation_hi = str(data.get("explanation_hi") or "").strip()
    image_url = str(data.get("image_url") or "").strip()
    solution_image_url = str(data.get("solution_image_url") or "").strip()
    passage_text = str(data.get("passage_text") or "").strip()
    table_en_json = str(data.get("table_en_json") or "").strip()
    table_hi_json = str(data.get("table_hi_json") or "").strip()
    assertion_text = str(data.get("assertion_text") or "").strip()
    reason_text = str(data.get("reason_text") or "").strip()
    match_pairs_json = str(data.get("match_pairs_json") or "").strip()
    numeric_answer = str(data.get("numeric_answer") or "").strip()
    numeric_tolerance = float(data.get("numeric_tolerance") or 0.0)
    math_enabled = 1 if bool(data.get("math_enabled")) else 0
    status = str(data.get("status") or "published").strip().lower()
    if status not in ("draft", "published", "archived"):
        status = "published"
    tags = [str(t).strip()[:60] for t in (data.get("tags") or []) if str(t).strip()]

    now = utc_now_iso()
    with db_transaction() as conn:
        cur = conn.execute(
            """
            INSERT INTO mock_questions (
                question_type, question_text_en, question_text_hi,
                explanation_en, explanation_hi, subject, topic, chapter,
                difficulty, pos_marks, neg_marks, image_url, solution_image_url,
                passage_text, table_en_json, table_hi_json, assertion_text,
                reason_text, match_pairs_json, numeric_answer, numeric_tolerance,
                math_enabled, status, created_by_role, created_by_id,
                created_at_utc, updated_at_utc
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                q_type, text_en, text_hi, explanation_en, explanation_hi,
                subject, topic, chapter, difficulty, pos_marks, neg_marks,
                image_url, solution_image_url, passage_text, table_en_json,
                table_hi_json, assertion_text, reason_text, match_pairs_json,
                numeric_answer, numeric_tolerance, math_enabled, status,
                actor_role, int(actor_id), now, now,
            ),
        )
        qid = int(cur.lastrowid)
        for opt in options:
            conn.execute(
                """
                INSERT INTO mock_question_options (
                    question_id, option_key, option_text_en, option_text_hi,
                    image_url, is_correct, display_order
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    qid, opt["option_key"], opt["option_text_en"], opt["option_text_hi"],
                    opt["image_url"], opt["is_correct"], opt["display_order"],
                ),
            )
        for tag in sorted(set(tags)):
            conn.execute(
                "INSERT OR IGNORE INTO mock_question_tags (question_id, tag_name) VALUES (?, ?)",
                (qid, tag),
            )
    return get_question(qid, include_answers=True), None


def get_question(question_id: int, include_answers: bool = False) -> Optional[Dict[str, Any]]:
    conn = get_db_connection()
    try:
        row = conn.execute("SELECT * FROM mock_questions WHERE id = ?", (int(question_id),)).fetchone()
        if not row:
            return None
        q = dict(row)
        opts = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM mock_question_options WHERE question_id = ? ORDER BY display_order ASC, id ASC",
                (int(question_id),),
            ).fetchall()
        ]
        tags = [
            str(r["tag_name"])
            for r in conn.execute(
                "SELECT tag_name FROM mock_question_tags WHERE question_id = ? ORDER BY tag_name ASC",
                (int(question_id),),
            ).fetchall()
        ]
        if not include_answers:
            q.pop("explanation_en", None)
            q.pop("explanation_hi", None)
            for o in opts:
                o.pop("is_correct", None)
        else:
            q["correct_options"] = [o["option_key"] for o in opts if int(o.get("is_correct") or 0) == 1]
        q["options"] = opts
        q["tags"] = tags
        return q
    finally:
        conn.close()


def update_question(question_id: int, data: Dict[str, Any], actor_role: str, actor_id: int) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    existing = get_question(question_id, include_answers=True)
    if not existing:
        return None, "Question not found."
    if not can_manage_resource(actor_role, actor_id, existing["created_by_role"], existing["created_by_id"]):
        return None, "You do not have permission to edit this question."

    q_type = str(data.get("question_type") or existing["question_type"]).strip().lower()
    if q_type not in VALID_QUESTION_TYPES:
        return None, f"Invalid question_type '{q_type}'."
    text_en = str(data.get("question_text_en") if "question_text_en" in data else existing["question_text_en"]).strip()
    text_hi = str(data.get("question_text_hi") if "question_text_hi" in data else existing["question_text_hi"]).strip()
    if not text_en and not text_hi:
        return None, "Question text (English or Hindi) is required."

    options = None
    if "options" in data and data["options"] is not None:
        options, opt_err = _normalize_options(data["options"], q_type)
        if opt_err:
            return None, opt_err

    now = utc_now_iso()
    with db_transaction() as conn:
        conn.execute(
            """
            UPDATE mock_questions SET
                question_type = ?, question_text_en = ?, question_text_hi = ?,
                explanation_en = ?, explanation_hi = ?, subject = ?, topic = ?,
                chapter = ?, difficulty = ?, pos_marks = ?, neg_marks = ?,
                image_url = ?, solution_image_url = ?, passage_text = ?,
                table_en_json = ?, table_hi_json = ?, assertion_text = ?,
                reason_text = ?, match_pairs_json = ?, numeric_answer = ?,
                numeric_tolerance = ?, math_enabled = ?, status = ?, updated_at_utc = ?
            WHERE id = ?
            """,
            (
                q_type,
                text_en,
                text_hi,
                str(data.get("explanation_en") if "explanation_en" in data else existing["explanation_en"]).strip(),
                str(data.get("explanation_hi") if "explanation_hi" in data else existing["explanation_hi"]).strip(),
                str(data.get("subject") or existing["subject"]).strip()[:100],
                str(data.get("topic") if "topic" in data else existing["topic"]).strip()[:120],
                str(data.get("chapter") if "chapter" in data else existing["chapter"]).strip()[:120],
                str(data.get("difficulty") or existing["difficulty"]).strip().lower(),
                max(0.0, min(100.0, float(data.get("pos_marks") if data.get("pos_marks") is not None else existing["pos_marks"]))),
                max(0.0, min(100.0, float(data.get("neg_marks") if data.get("neg_marks") is not None else existing["neg_marks"]))),
                str(data.get("image_url") if "image_url" in data else existing["image_url"]).strip(),
                str(data.get("solution_image_url") if "solution_image_url" in data else existing.get("solution_image_url", "")).strip(),
                str(data.get("passage_text") if "passage_text" in data else existing.get("passage_text", "")).strip(),
                str(data.get("table_en_json") if "table_en_json" in data else existing.get("table_en_json", "")).strip(),
                str(data.get("table_hi_json") if "table_hi_json" in data else existing.get("table_hi_json", "")).strip(),
                str(data.get("assertion_text") if "assertion_text" in data else existing.get("assertion_text", "")).strip(),
                str(data.get("reason_text") if "reason_text" in data else existing.get("reason_text", "")).strip(),
                str(data.get("match_pairs_json") if "match_pairs_json" in data else existing.get("match_pairs_json", "")).strip(),
                str(data.get("numeric_answer") if "numeric_answer" in data else existing.get("numeric_answer", "")).strip(),
                float(data.get("numeric_tolerance") if "numeric_tolerance" in data else (existing.get("numeric_tolerance") or 0.0)),
                1 if bool(data.get("math_enabled") if "math_enabled" in data else existing["math_enabled"]) else 0,
                str(data.get("status") or existing["status"]).strip().lower(),
                now,
                int(question_id),
            ),
        )
        if options is not None:
            conn.execute("DELETE FROM mock_question_options WHERE question_id = ?", (int(question_id),))
            for opt in options:
                conn.execute(
                    """
                    INSERT INTO mock_question_options (
                        question_id, option_key, option_text_en, option_text_hi,
                        image_url, is_correct, display_order
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        int(question_id), opt["option_key"], opt["option_text_en"], opt["option_text_hi"],
                        opt["image_url"], opt["is_correct"], opt["display_order"],
                    ),
                )
        if "tags" in data and data["tags"] is not None:
            conn.execute("DELETE FROM mock_question_tags WHERE question_id = ?", (int(question_id),))
            for tag in sorted({str(t).strip()[:60] for t in data["tags"] if str(t).strip()}):
                conn.execute(
                    "INSERT OR IGNORE INTO mock_question_tags (question_id, tag_name) VALUES (?, ?)",
                    (int(question_id), tag),
                )
    return get_question(question_id, include_answers=True), None


def delete_question(question_id: int, actor_role: str, actor_id: int, force_archive: bool = True) -> Tuple[bool, str]:
    """Delete a question with safeguard: if attached to any mock test, archive instead of breaking tests."""
    existing = get_question(question_id, include_answers=True)
    if not existing:
        return False, "Question not found."
    if not can_manage_resource(actor_role, actor_id, existing["created_by_role"], existing["created_by_id"]):
        return False, "You do not have permission to delete this question."

    with db_transaction() as conn:
        ref_count = int(
            conn.execute("SELECT COUNT(*) FROM mock_test_questions WHERE question_id = ?", (int(question_id),)).fetchone()[0]
        )
        if ref_count > 0:
            if force_archive:
                conn.execute(
                    "UPDATE mock_questions SET status = 'archived', updated_at_utc = ? WHERE id = ?",
                    (utc_now_iso(), int(question_id)),
                )
                return True, f"Question is used in {ref_count} test(s) and was archived safely instead of hard-deleted."
            return False, f"Cannot delete: question is linked to {ref_count} test(s)."
        conn.execute("DELETE FROM mock_questions WHERE id = ?", (int(question_id),))
    return True, "Question deleted."


def duplicate_question(question_id: int, actor_role: str, actor_id: int) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    existing = get_question(question_id, include_answers=True)
    if not existing:
        return None, "Question not found."
    payload = {
        "question_type": existing["question_type"],
        "question_text_en": (existing["question_text_en"] + " (Copy)").strip() if existing["question_text_en"] else "",
        "question_text_hi": existing["question_text_hi"],
        "explanation_en": existing["explanation_en"],
        "explanation_hi": existing["explanation_hi"],
        "subject": existing["subject"],
        "topic": existing["topic"],
        "chapter": existing["chapter"],
        "difficulty": existing["difficulty"],
        "pos_marks": existing["pos_marks"],
        "neg_marks": existing["neg_marks"],
        "image_url": existing["image_url"],
        "solution_image_url": existing.get("solution_image_url", ""),
        "passage_text": existing.get("passage_text", ""),
        "table_en_json": existing.get("table_en_json", ""),
        "table_hi_json": existing.get("table_hi_json", ""),
        "assertion_text": existing.get("assertion_text", ""),
        "reason_text": existing.get("reason_text", ""),
        "match_pairs_json": existing.get("match_pairs_json", ""),
        "numeric_answer": existing.get("numeric_answer", ""),
        "numeric_tolerance": existing.get("numeric_tolerance", 0.0),
        "math_enabled": bool(existing["math_enabled"]),
        "status": "draft",
        "options": existing["options"],
        "tags": existing["tags"],
    }
    return create_question(payload, actor_role, actor_id)


def list_questions(
    *,
    subject: str = "",
    topic: str = "",
    chapter: str = "",
    difficulty: str = "",
    status: str = "",
    tag: str = "",
    search: str = "",
    owner_role: str = "",
    owner_id: Optional[int] = None,
    page: int = 1,
    per_page: int = 20,
    include_answers: bool = False,
) -> Dict[str, Any]:
    page = max(1, int(page or 1))
    per_page = max(1, min(100, int(per_page or 20)))
    where: List[str] = ["1=1"]
    params: List[Any] = []
    if subject:
        where.append("LOWER(q.subject) = LOWER(?)")
        params.append(subject.strip())
    if topic:
        where.append("LOWER(q.topic) LIKE LOWER(?)")
        params.append(f"%{topic.strip()}%")
    if chapter:
        where.append("LOWER(q.chapter) LIKE LOWER(?)")
        params.append(f"%{chapter.strip()}%")
    if difficulty and difficulty.lower() in VALID_DIFFICULTIES:
        where.append("LOWER(q.difficulty) = ?")
        params.append(difficulty.lower())
    if status:
        where.append("LOWER(q.status) = LOWER(?)")
        params.append(status.strip())
    else:
        where.append("q.status != 'archived'")
    if owner_role and owner_id is not None:
        where.append("q.created_by_role = ? AND q.created_by_id = ?")
        params.extend([owner_role, int(owner_id)])
    if tag:
        where.append("EXISTS (SELECT 1 FROM mock_question_tags t WHERE t.question_id = q.id AND LOWER(t.tag_name) = LOWER(?))")
        params.append(tag.strip())
    if search:
        where.append("(q.question_text_en LIKE ? OR q.question_text_hi LIKE ? OR q.subject LIKE ? OR q.topic LIKE ?)")
        like = f"%{search.strip()}%"
        params.extend([like, like, like, like])

    where_sql = " AND ".join(where)
    conn = get_db_connection()
    try:
        total = int(conn.execute(f"SELECT COUNT(*) FROM mock_questions q WHERE {where_sql}", params).fetchone()[0])
        offset = (page - 1) * per_page
        rows = conn.execute(
            f"SELECT q.id FROM mock_questions q WHERE {where_sql} ORDER BY q.id DESC LIMIT ? OFFSET ?",
            (*params, per_page, offset),
        ).fetchall()
    finally:
        conn.close()

    items = []
    for r in rows:
        item = get_question(int(r["id"]), include_answers=include_answers)
        if item:
            items.append(item)
    from app.services.domain import build_page_numbers

    total_pages = max(1, (total + per_page - 1) // per_page)
    page = min(page, total_pages)
    return {
        "items": items,
        "total": total,
        "page": page,
        "per_page": per_page,
        "total_pages": total_pages,
        "has_prev": page > 1,
        "has_next": page < total_pages,
        "page_numbers": build_page_numbers(page, total_pages),
        "start_index": (offset + 1) if total > 0 else 0,
        "end_index": min(total, offset + len(items)),
        "search_id": "",
        "from_cache": False,
    }
