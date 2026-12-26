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
    can_manage_resource,
    parse_utc_iso,
    safe_json_loads,
    slugify_title,
    utc_now,
    utc_now_iso,
)
from app.modules.examinations.engine.question_bank import get_question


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
    # Update section question counts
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
    return total_q, total_m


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

    now = utc_now_iso()
    slug = slugify_title(title)

    with db_transaction() as conn:
        cur = conn.execute(
            """
            INSERT INTO mock_tests (
                slug, title, description, instructions, test_type, subject, topics_json,
                total_questions, total_marks, duration_sec, starts_at_utc, ends_at_utc,
                max_attempts, passing_marks, negative_marking_enabled,
                default_pos_marks, default_neg_marks,
                randomize_questions, randomize_options, has_sections,
                per_question_time_limit_sec, allow_pause, allow_resume,
                result_visibility, explanation_visibility, auto_submit_on_timeout,
                status, version, created_by_role, created_by_id, created_by_name,
                created_at_utc, updated_at_utc
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                slug,
                title,
                str(data.get("description") or "").strip()[:1000],
                str(data.get("instructions") or "").strip()[:4000],
                test_type,
                str(data.get("subject") or "General").strip()[:100] or "General",
                json.dumps(topics, ensure_ascii=False),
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
                now,
                now,
            ),
        )
        test_id = int(cur.lastrowid)

        # Optional sections
        section_id_map: Dict[str, int] = {}
        raw_sections = data.get("sections") or []
        for s_idx, sec in enumerate(raw_sections, start=1):
            if not isinstance(sec, dict):
                continue
            s_name = str(sec.get("name") or f"Section {s_idx}").strip()[:120]
            s_cur = conn.execute(
                """
                INSERT INTO mock_test_sections (
                    test_id, name, subject, section_order, duration_sec, pos_marks, neg_marks, question_count
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 0)
                """,
                (
                    test_id,
                    s_name,
                    str(sec.get("subject") or "").strip()[:100],
                    int(sec.get("section_order") or s_idx),
                    max(0, int(sec.get("duration_sec") or 0)),
                    float(sec.get("pos_marks") if sec.get("pos_marks") is not None else default_pos),
                    float(sec.get("neg_marks") if sec.get("neg_marks") is not None else default_neg),
                ),
            )
            section_id_map[s_name] = int(s_cur.lastrowid)
            section_id_map[str(s_idx)] = int(s_cur.lastrowid)

        # Optional question attachments
        raw_qids = data.get("question_ids") or []
        for q_idx, item in enumerate(raw_qids, start=1):
            if isinstance(item, dict):
                qid = int(item["question_id"])
                sec_ref = item.get("section_id") or section_id_map.get(str(item.get("section_name") or ""))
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
        row = conn.execute("SELECT * FROM mock_tests WHERE id = ?", (int(test_id),)).fetchone()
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

    now = utc_now_iso()
    new_version = int(existing.get("version") or 1) + 1

    with db_transaction() as conn:
        conn.execute(
            """
            UPDATE mock_tests SET
                title = ?, description = ?, instructions = ?, test_type = ?, subject = ?,
                topics_json = ?, duration_sec = ?, starts_at_utc = ?, ends_at_utc = ?,
                max_attempts = ?, passing_marks = ?, negative_marking_enabled = ?,
                default_pos_marks = ?, default_neg_marks = ?,
                randomize_questions = ?, randomize_options = ?, has_sections = ?,
                per_question_time_limit_sec = ?, allow_pause = ?, allow_resume = ?,
                result_visibility = ?, explanation_visibility = ?, auto_submit_on_timeout = ?,
                status = ?, version = ?, updated_at_utc = ?
            WHERE id = ?
            """,
            (
                title,
                str(data.get("description") if "description" in data else existing["description"]).strip()[:1000],
                str(data.get("instructions") if "instructions" in data else existing["instructions"]).strip()[:4000],
                str(data.get("test_type") or existing["test_type"]).strip().lower(),
                str(data.get("subject") or existing["subject"]).strip()[:100],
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
    existing = get_test(test_id)
    if not existing:
        return None, "Mock test not found."
    if not can_manage_resource(actor_role, actor_id, existing["created_by_role"], existing["created_by_id"]):
        return None, "Permission denied."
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
        for offset, item in enumerate(question_ids):
            if isinstance(item, dict):
                qid = int(item["question_id"])
                sec_id = item.get("section_id")
                pm_ov = item.get("pos_marks_override")
                nm_ov = item.get("neg_marks_override")
                tl_ov = item.get("time_limit_sec_override")
            else:
                qid = int(item)
                sec_id = None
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
                (int(test_id), sec_id, qid, start_order + offset, pm_ov, nm_ov, tl_ov),
            )
        _recalculate_test_totals(conn, int(test_id))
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
    payload = {
        "title": f"{src['title']} (Copy)",
        "description": src["description"],
        "instructions": src["instructions"],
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
        "sections": [
            {
                "name": s["name"],
                "subject": s["subject"],
                "section_order": s["section_order"],
                "duration_sec": s["duration_sec"],
                "pos_marks": s["pos_marks"],
                "neg_marks": s["neg_marks"],
            }
            for s in src.get("sections") or []
        ],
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
                (SELECT COUNT(*) FROM mock_test_attempts a WHERE a.test_id = mt.id AND a.status IN ('submitted','auto_submitted')) AS completed_attempts,
                (SELECT COUNT(*) FROM mock_test_attempts a WHERE a.test_id = mt.id AND a.status IN ('in_progress','paused')) AS active_attempts
            FROM mock_tests mt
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
            SELECT * FROM mock_tests
            WHERE status IN ('published', 'scheduled')
            ORDER BY id DESC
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

    return {
        "available": available,
        "upcoming": upcoming,
        "active": active,
        "resumable": resumable,
        "completed": completed,
        "practice": practice,
        "previous_attempts": all_attempts[:30],
    }


def attach_questions_to_test(
    test_id: int,
    question_ids: List[int],
    actor_role: str,
    actor_id: int,
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Append newly imported questions to an existing mock test and recalculate totals."""
    existing = get_test(test_id, include_questions=False, include_answers=False)
    if not existing:
        return None, "Target mock test not found."
    if not can_manage_resource(actor_role, actor_id, existing["created_by_role"], existing["created_by_id"]):
        return None, "You do not have permission to modify this mock test."
    clean_ids = [int(qid) for qid in (question_ids or []) if str(qid).isdigit() and int(qid) > 0]
    if not clean_ids:
        return existing, None
    with db_transaction() as conn:
        max_ord = int(
            conn.execute(
                "SELECT COALESCE(MAX(question_order), 0) FROM mock_test_questions WHERE test_id = ?",
                (int(test_id),),
            ).fetchone()[0]
        )
        for offset, qid in enumerate(clean_ids, start=1):
            conn.execute(
                """
                INSERT OR IGNORE INTO mock_test_questions (
                    test_id, section_id, question_id, question_order
                ) VALUES (?, NULL, ?, ?)
                """,
                (int(test_id), qid, max_ord + offset),
            )
        _recalculate_test_totals(conn, int(test_id))
    return get_test(int(test_id), include_questions=False, include_answers=False), None
