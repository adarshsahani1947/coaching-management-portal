"""
Unified Service Adapter for the Dedicated Examination System (`exam_system/services/exam_service.py`).

All categories, test definitions, reusable question bank items, options, import batches,
attempts, and results live strictly in `EXAM_DB_PATH` (`storage/as_exams.sqlite3`) using
the SAME canonical `mock_*` tables powering the live Testbook-grade CBT runner!
"""

from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from exam_system.database.connection import exam_db_transaction, get_exam_db_connection
from exam_system.database.migrations import init_exam_db


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _now_iso() -> str:
    return _now_utc().strftime("%Y-%m-%dT%H:%M:%SZ")


def _slug(raw: str, prefix: str = "EXAM") -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "-", (raw or "").strip().lower()).strip("-")[:48]
    return f"{cleaned}-{uuid.uuid4().hex[:6]}" if cleaned else f"{prefix.lower()}-{uuid.uuid4().hex[:8]}"


def list_categories(*, tenant_id: int = 1, db_path: Optional[str] = None) -> List[Dict[str, Any]]:
    init_exam_db(db_path)
    conn = get_exam_db_connection(db_path, reuse_request=False if db_path else True)
    try:
        rows = conn.execute(
            "SELECT * FROM exam_categories WHERE tenant_id = ? AND is_active = 1 ORDER BY id ASC",
            (int(tenant_id or 1),),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def create_category(
    *,
    code: str,
    name_en: str,
    name_hi: str = "",
    description: str = "",
    tenant_id: int = 1,
    db_path: Optional[str] = None,
) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
    init_exam_db(db_path)
    c_code = re.sub(r"[^A-Z0-9_]+", "_", (code or "").strip().upper()).strip("_")[:32]
    n_en = (name_en or "").strip()[:120]
    if not c_code or not n_en:
        return False, "Category code and English name are required.", None
    with exam_db_transaction(db_path) as conn:
        if conn.execute("SELECT 1 FROM exam_categories WHERE tenant_id = ? AND code = ?", (int(tenant_id), c_code)).fetchone():
            return False, f"Category '{c_code}' already exists.", None
        cur = conn.execute(
            """
            INSERT INTO exam_categories (tenant_id, code, name_en, name_hi, description, is_active, created_at_utc)
            VALUES (?, ?, ?, ?, ?, 1, ?)
            """,
            (int(tenant_id), c_code, n_en, (name_hi or "").strip()[:120], (description or "").strip()[:240], _now_iso()),
        )
        row = conn.execute("SELECT * FROM exam_categories WHERE id = ?", (cur.lastrowid,)).fetchone()
        return True, f"Category '{n_en}' created.", dict(row) if row else None


def _row_to_exam_dict(r: Dict[str, Any]) -> Dict[str, Any]:
    """Attach compatibility aliases (`duration_minutes`, `code`, `language`) alongside canonical `mock_tests` keys."""
    out = dict(r)
    out.setdefault("duration_minutes", max(1, int(round(int(out.get("duration_sec") or 3600) / 60))))
    out.setdefault("code", out.get("slug", ""))
    out.setdefault("language", out.get("default_lang") or "both")
    out.setdefault("instructions_en", out.get("instructions") or "")
    out.setdefault("question_count", int(out.get("question_count") or out.get("total_questions") or 0))
    return out


def create_exam_definition(
    data: Dict[str, Any],
    *,
    tenant_id: int = 1,
    actor_role: str = "admin",
    actor_id: Optional[int] = None,
    db_path: Optional[str] = None,
) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
    init_exam_db(db_path)
    title = str(data.get("title") or "").strip()[:200]
    if not title:
        return False, "Examination title is required.", None
    slug_val = _slug(str(data.get("slug") or data.get("code") or title))
    language = str(data.get("language") or data.get("default_lang") or "en").strip().lower()
    if language not in ("en", "hi", "both"):
        language = "en"
    duration_min = max(1, min(600, int(data.get("duration_minutes") or data.get("duration_mins") or 60)))
    total_marks = max(0.0, float(data.get("total_marks") or 0.0))
    pos_marks = max(0.0, float(data.get("default_pos_marks") if data.get("default_pos_marks") is not None else 4.0))
    neg_marks = max(0.0, float(data.get("default_neg_marks") if data.get("default_neg_marks") is not None else 0.0))
    passing = max(0.0, float(data.get("passing_marks") or 33.0))
    cat_id = data.get("category_id")
    cat_id_int = int(cat_id) if str(cat_id or "").isdigit() else None
    status = str(data.get("status") or "draft").strip().lower()
    if status not in ("draft", "published", "scheduled", "archived"):
        status = "draft"
    allow_guest = 0 if str(data.get("allow_guest") or "1").lower() in ("0", "false", "no") else 1
    now = _now_iso()

    with exam_db_transaction(db_path) as conn:
        cur = conn.execute(
            """
            INSERT INTO mock_tests (
                tenant_id, category_id, slug, title, description, instructions, instructions_hi,
                test_type, subject, default_lang, allow_guest,
                total_questions, total_marks, duration_sec, passing_marks,
                negative_marking_enabled, default_pos_marks, default_neg_marks,
                randomize_questions, randomize_options, allow_pause, allow_resume,
                auto_submit_on_timeout, result_visibility, explanation_visibility,
                status, version, created_by_role, created_by_id, created_at_utc, updated_at_utc
            ) VALUES (?,?,?,?,?,?,?,'full_length',?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1,?,?,?,?)
            """,
            (
                int(tenant_id), cat_id_int, slug_val, title,
                str(data.get("description") or "").strip()[:1000],
                str(data.get("instructions_en") or data.get("instructions") or "").strip(),
                str(data.get("instructions_hi") or "").strip(),
                str(data.get("subject") or "General").strip()[:100],
                "hi" if language == "hi" else "en",
                allow_guest,
                max(0, int(data.get("total_questions") or 0)),
                total_marks,
                duration_min * 60,
                passing,
                1 if neg_marks > 0 else 0,
                pos_marks,
                neg_marks,
                1 if str(data.get("shuffle_questions") or "").lower() in ("1", "true", "on", "yes") else 0,
                1 if str(data.get("shuffle_options") or "").lower() in ("1", "true", "on", "yes") else 0,
                0 if str(data.get("allow_pause") or "1").lower() in ("0", "false", "no") else 1,
                0 if str(data.get("allow_resume") or "1").lower() in ("0", "false", "no") else 1,
                0 if str(data.get("auto_submit_on_expiry") or data.get("auto_submit_on_timeout") or "1").lower() in ("0", "false", "no") else 1,
                "immediate" if str(data.get("publish_results") or "1").lower() not in ("0", "false", "no") else "manual",
                "immediate" if str(data.get("show_explanations") or "1").lower() not in ("0", "false", "no") else "hidden",
                status,
                actor_role, actor_id, now, now,
            ),
        )
        row = conn.execute("SELECT * FROM mock_tests WHERE id = ?", (cur.lastrowid,)).fetchone()
        return True, f"Examination '{title}' created in unified exam database.", _row_to_exam_dict(dict(row)) if row else None


def list_exams(*, tenant_id: int = 1, include_drafts: bool = True, db_path: Optional[str] = None) -> List[Dict[str, Any]]:
    init_exam_db(db_path)
    conn = get_exam_db_connection(db_path, reuse_request=False if db_path else True)
    try:
        where = "WHERE e.tenant_id = ?" if include_drafts else "WHERE e.tenant_id = ? AND e.status = 'published'"
        rows = conn.execute(
            f"""
            SELECT e.*, c.name_en AS category_name, c.name_hi AS category_name_hi, c.code AS category_code,
                   (SELECT COUNT(*) FROM mock_test_questions mtq WHERE mtq.test_id = e.id) AS question_count,
                   (SELECT COUNT(*) FROM mock_test_attempts a WHERE a.test_id = e.id) AS attempt_count
            FROM mock_tests e
            LEFT JOIN exam_categories c ON c.id = e.category_id
            {where}
            ORDER BY e.id DESC
            """,  # nosec B608
            (int(tenant_id or 1),),
        ).fetchall()
        return [_row_to_exam_dict(dict(r)) for r in rows]
    finally:
        conn.close()


def get_exam_with_questions(
    exam_id: int,
    *,
    tenant_id: int = 1,
    include_answers: bool = False,
    db_path: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    init_exam_db(db_path)
    conn = get_exam_db_connection(db_path, reuse_request=False if db_path else True)
    try:
        ex = conn.execute(
            """
            SELECT e.*, c.name_en AS category_name, c.name_hi AS category_name_hi, c.code AS category_code
            FROM mock_tests e
            LEFT JOIN exam_categories c ON c.id = e.category_id
            WHERE e.id = ? AND e.tenant_id = ?
            """,
            (int(exam_id), int(tenant_id or 1)),
        ).fetchone()
        if not ex:
            return None
        exam = _row_to_exam_dict(dict(ex))
        q_rows = conn.execute(
            """
            SELECT mq.*, mtq.question_order, mtq.pos_marks_override, mtq.neg_marks_override
            FROM mock_test_questions mtq
            JOIN mock_questions mq ON mq.id = mtq.question_id
            WHERE mtq.test_id = ?
            ORDER BY mtq.question_order ASC, mtq.id ASC
            """,
            (int(exam_id),),
        ).fetchall()
        questions: List[Dict[str, Any]] = []
        for idx, qr in enumerate(q_rows, start=1):
            qd = dict(qr)
            opts = [
                {
                    "option_key": o["option_key"],
                    "text_en": o["option_text_en"],
                    "text_hi": o["option_text_hi"],
                    "option_text_en": o["option_text_en"],
                    "option_text_hi": o["option_text_hi"],
                    "image_url": o["image_url"],
                    "is_correct": bool(o["is_correct"]) if include_answers else None,
                }
                for o in conn.execute(
                    "SELECT option_key, option_text_en, option_text_hi, image_url, is_correct FROM mock_question_options WHERE question_id = ? ORDER BY display_order ASC, option_key ASC",
                    (qd["id"],),
                ).fetchall()
            ]
            qd["options"] = opts
            # Load attached tables & figures for accurate PDF/preview rendering
            import json as _json
            t_rows = conn.execute(
                "SELECT id, lang, title, headers_json FROM mock_question_tables WHERE question_id = ? ORDER BY display_order ASC, id ASC",
                (qd["id"],),
            ).fetchall()
            tables_out: List[Dict[str, Any]] = []
            for tr in t_rows:
                try:
                    hdrs = _json.loads(tr["headers_json"] or "[]")
                except Exception:
                    hdrs = []
                r_rows = conn.execute(
                    "SELECT cells_json FROM mock_question_table_rows WHERE table_id = ? ORDER BY row_index ASC, id ASC",
                    (tr["id"],),
                ).fetchall()
                parsed_rows = []
                for rr in r_rows:
                    try:
                        parsed_rows.append(_json.loads(rr["cells_json"] or "[]"))
                    except Exception:
                        pass
                if parsed_rows:
                    tables_out.append({"lang": tr["lang"] or "en", "title": tr["title"] or "", "headers": hdrs if isinstance(hdrs, list) else [], "rows": parsed_rows})
            qd["tables"] = tables_out
            qd["figures"] = [
                dict(fr)
                for fr in conn.execute(
                    "SELECT figure_role, option_key, caption_en, caption_hi, mime_type, image_url FROM mock_question_figures WHERE question_id = ? ORDER BY display_order ASC, id ASC",
                    (qd["id"],),
                ).fetchall()
            ]
            qd["question_number"] = int(qd.get("question_order") or idx)
            qd["marks"] = float(qd["pos_marks_override"] if qd["pos_marks_override"] is not None else exam.get("default_pos_marks") or 4.0)
            qd["negative_marks"] = float(qd["neg_marks_override"] if qd["neg_marks_override"] is not None else exam.get("default_neg_marks") or 0.0)
            if include_answers:
                corr = [o["option_key"] for o in opts if o.get("is_correct")]
                qd["correct_answer"] = corr[0] if corr else None
            else:
                qd.pop("explanation_en", None)
                qd.pop("explanation_hi", None)
                qd.pop("solution_en", None)
                qd.pop("solution_hi", None)
                qd.pop("numeric_answer", None)
                qd.pop("numeric_tolerance", None)
                qd.pop("solution_image_url", None)
                qd.pop("match_pairs_json", None)
            questions.append(qd)
        exam["questions"] = questions
        exam["question_count"] = len(questions)
        return exam
    finally:
        conn.close()


def save_exam_questions(
    exam_id: int,
    questions: List[Dict[str, Any]],
    *,
    tenant_id: int = 1,
    replace_existing: bool = False,
    source_filename: str = "",
    imported_by: str = "admin",
    actor_role: str = "admin",
    actor_id: Optional[int] = None,
    db_path: Optional[str] = None,
) -> int:
    init_exam_db(db_path)
    now = _now_iso()
    eff_role = str(actor_role or "admin").strip().lower() or "admin"
    with exam_db_transaction(db_path, immediate=True) as conn:
        if replace_existing:
            # Detach links cleanly without destroying question rows or historical attempt snapshots
            conn.execute("DELETE FROM mock_test_questions WHERE test_id = ?", (int(exam_id),))
        saved = 0
        total_marks = 0.0
        for idx, q in enumerate(questions, start=1):
            raw_txt = q.get("question_text") or q.get("text") or ""
            t_en = str(q.get("question_text_en") or (raw_txt if q.get("language") != "hi" else "") or "").strip()
            t_hi = str(q.get("question_text_hi") or (raw_txt if q.get("language") == "hi" else "") or "").strip()
            if not t_en and not t_hi:
                continue
            pos_m = float(q.get("marks") if q.get("marks") is not None else 4.0)
            neg_m = float(q.get("negative_marks") if q.get("negative_marks") is not None else 0.0)
            corr_keys_raw = q.get("correct_keys")
            if isinstance(corr_keys_raw, list) and corr_keys_raw:
                corr_set = {str(c).strip().upper() for c in corr_keys_raw if str(c).strip()}
            else:
                corr_s = str(q.get("correct_answer") or "").strip().upper()
                corr_set = {c.strip() for c in corr_s.split(",") if c.strip()} if corr_s else set()
            q_type = str(q.get("question_type") or ("multi_mcq" if len(corr_set) > 1 else "single_mcq")).strip().lower()
            if q_type not in ("single_mcq", "multi_mcq", "match_following", "true_false", "numerical"):
                q_type = "single_mcq"
            from exam_system.services.media_storage import mime_type_for_url, save_exam_media_if_inline

            tbl_en = q.get("table_en_json") or (json.dumps(q["table_en"], ensure_ascii=False) if q.get("table_en") else "")
            tbl_hi = q.get("table_hi_json") or (json.dumps(q["table_hi"], ensure_ascii=False) if q.get("table_hi") else "")
            q_img_url = save_exam_media_if_inline(q.get("image_url") or q.get("svg") or "", db_path=db_path)
            sol_img_url = save_exam_media_if_inline(q.get("solution_image_url") or q.get("solution_svg") or "", db_path=db_path)
            q_cur = conn.execute(
                """
                INSERT INTO mock_questions (
                    tenant_id, question_type, question_text_en, question_text_hi,
                    explanation_en, explanation_hi, subject, topic, difficulty,
                    pos_marks, neg_marks, image_url, solution_image_url,
                    passage_text, table_en_json, table_hi_json, math_enabled,
                    status, created_by_role, created_by_id, created_at_utc, updated_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'published', ?, ?, ?, ?)
                """,
                (
                    int(tenant_id), q_type, t_en, t_hi,
                    str(q.get("explanation_en") or q.get("explanation") or "").strip(),
                    str(q.get("explanation_hi") or "").strip(),
                    str(q.get("subject") or "General").strip()[:100],
                    str(q.get("topic") or "").strip()[:120],
                    str(q.get("difficulty") or "medium").strip().lower(),
                    pos_m, neg_m,
                    q_img_url,
                    sol_img_url,
                    str(q.get("passage_text") or "").strip(),
                    str(tbl_en).strip(),
                    str(tbl_hi).strip(),
                    1 if bool(q.get("math_enabled")) else 0,
                    eff_role, actor_id, now, now,
                ),
            )
            qid = int(q_cur.lastrowid)
            fig_order = 0
            if q_img_url:
                fig_order += 1
                conn.execute(
                    """
                    INSERT INTO mock_question_figures (
                        question_id, figure_role, option_key, caption_en, caption_hi, mime_type, image_url, display_order, created_at_utc
                    ) VALUES (?, 'question', '', ?, '', ?, ?, ?, ?)
                    """,
                    (qid, str(q.get("image_caption") or "").strip(), mime_type_for_url(q_img_url), q_img_url, fig_order, now),
                )
            if sol_img_url:
                fig_order += 1
                conn.execute(
                    """
                    INSERT INTO mock_question_figures (
                        question_id, figure_role, option_key, caption_en, caption_hi, mime_type, image_url, display_order, created_at_utc
                    ) VALUES (?, 'solution', '', '', '', ?, ?, ?, ?)
                    """,
                    (qid, mime_type_for_url(sol_img_url), sol_img_url, fig_order, now),
                )
            for oi, opt in enumerate(q.get("options") or [], start=1):
                ok = str(opt.get("option_key") or opt.get("key") or chr(64 + oi)).strip().upper()[:8]
                o_img_url = save_exam_media_if_inline(opt.get("image_url") or opt.get("svg") or "", db_path=db_path)
                conn.execute(
                    """
                    INSERT OR IGNORE INTO mock_question_options (
                        question_id, option_key, option_text_en, option_text_hi, image_url, is_correct, display_order
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        qid, ok,
                        str(opt.get("text_en") or opt.get("option_text_en") or opt.get("text") or "").strip(),
                        str(opt.get("text_hi") or opt.get("option_text_hi") or "").strip(),
                        o_img_url,
                        1 if (ok in corr_set or bool(opt.get("is_correct"))) else 0,
                        oi,
                    ),
                )
                if o_img_url:
                    fig_order += 1
                    conn.execute(
                        """
                        INSERT INTO mock_question_figures (
                            question_id, figure_role, option_key, caption_en, caption_hi, mime_type, image_url, display_order, created_at_utc
                        ) VALUES (?, 'option', ?, '', '', ?, ?, ?, ?)
                        """,
                        (qid, ok, mime_type_for_url(o_img_url), o_img_url, fig_order, now),
                    )
            conn.execute(
                "INSERT INTO mock_test_questions (test_id, section_id, question_id, question_order, pos_marks_override, neg_marks_override) VALUES (?, ?, ?, ?, ?, ?)",
                (int(exam_id), q.get("section_id"), qid, idx, pos_m, neg_m),
            )
            saved += 1
            total_marks += pos_m

        has_neg = any(float(q.get("negative_marks") or 0.0) > 0 for q in questions)
        conn.execute(
            "UPDATE mock_tests SET total_questions = (SELECT COUNT(*) FROM mock_test_questions WHERE test_id = ?), total_marks = ?, negative_marking_enabled = CASE WHEN ? = 1 THEN 1 ELSE negative_marking_enabled END, updated_at_utc = ? WHERE id = ?",
            (int(exam_id), round(total_marks, 2), 1 if has_neg else 0, now, int(exam_id)),
        )
        conn.execute(
            "INSERT INTO exam_import_batches (tenant_id, exam_id, source_filename, language, question_count, warnings_json, imported_by, created_at_utc) VALUES (?, ?, ?, 'both', ?, '[]', ?, ?)",
            (int(tenant_id), int(exam_id), source_filename[:200], saved, imported_by[:80], now),
        )
        return saved


def start_attempt(
    exam_id: int,
    student_id: int,
    *,
    tenant_id: int = 1,
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Compatibility helper delegating to the unified CBT engine when using default Exam DB."""
    from app.modules.examinations.engine.exam_engine import start_attempt as _start
    state, err, code = _start(int(exam_id), "student", int(student_id), f"Student #{student_id}")
    if err or not state:
        raise ValueError(err or f"Unable to start attempt ({code})")
    return state


def submit_attempt(
    attempt_uid: str,
    student_id: int,
    answers: Dict[str, str],
    *,
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Compatibility helper persisting answers and finalizing atomically via the CBT engine."""
    from app.modules.examinations.engine.exam_engine import save_answer, submit_attempt as _submit
    for qid_raw, sel in (answers or {}).items():
        if str(qid_raw).isdigit() and sel:
            save_answer(attempt_uid, "student", int(student_id), int(qid_raw), selected_options=[str(sel)])
    res, err, code = _submit(attempt_uid, "student", int(student_id))
    if code == 409:
        # Idempotent compatibility return
        from app.modules.examinations.engine.analytics import get_attempt_result_and_review
        existing, _, _ = get_attempt_result_and_review(attempt_uid, "student", int(student_id))
        return {"already_submitted": True, **(existing.get("summary") if existing else {})}
    if err or not res:
        raise ValueError(err or f"Unable to submit attempt ({code})")
    return res
