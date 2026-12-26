"""
Examination Engine (`core/mocktest_engine/exam_engine.py`)
Authoritative server-side CBT execution engine:
  - Atomic attempt creation (prevents duplicate active attempts)
  - Immutable versioned test snapshot per attempt (editing a test NEVER alters historical results)
  - Server-authoritative countdown & auto-submission (never trusts client clock)
  - Real pause & resume with full state recovery (refresh, tab close, network drop)
  - Conflicting browser tab detection via `active_tab_token`
  - 5-state Testbook-style question status tracking
  - Per-question timing (first_opened, last_opened, total_time, visits, time_before_first_answer)
    plus configurable per-question time limits (30/45/60/90s or unlimited)
  - Single-correct & multi-correct MCQ scoring + negative marking + duplicate submission protection
  - Practice Incorrect Questions reattempt mode
"""

from __future__ import annotations

import json
import random
import secrets
import uuid
from datetime import timedelta
from typing import Any, Dict, List, Optional, Tuple

from exam_system.database.connection import (
    exam_db_transaction as db_transaction,
    get_exam_db_connection as get_db_connection,
)
from app.modules.examinations.engine import (
    QUESTION_STATUS_NOT_VISITED,
    compute_question_status,
    parse_utc_iso,
    safe_json_loads,
    utc_now,
    utc_now_iso,
)
from app.modules.examinations.engine.test_manager import get_test


def _log_event(conn: Any, attempt_id: int, event_type: str, question_id: Optional[int] = None, payload: Optional[Dict[str, Any]] = None) -> None:
    conn.execute(
        """
        INSERT INTO mock_test_events (attempt_id, event_type, question_id, payload_json, created_at_utc)
        VALUES (?, ?, ?, ?, ?)
        """,
        (
            int(attempt_id),
            event_type,
            int(question_id) if question_id is not None else None,
            json.dumps(payload or {}, ensure_ascii=False),
            utc_now_iso(),
        ),
    )


def _compute_server_remaining_sec(attempt: Dict[str, Any]) -> Tuple[int, int]:
    """
    Authoritatively compute (remaining_sec, elapsed_sec) using server UTC clock only.
    Never trusts JavaScript timers or device clocks.
    """
    snapshot = safe_json_loads(attempt.get("test_snapshot_json"), {})
    total_duration = max(1, int(snapshot.get("duration_sec") or 3600))
    status = str(attempt.get("status") or "")

    if status in ("submitted", "auto_submitted", "expired"):
        elapsed = min(total_duration, max(0, int(attempt.get("elapsed_sec") or 0)))
        return 0, elapsed

    if status == "paused":
        rem = max(0, int(attempt.get("remaining_sec_at_pause") or 0))
        elapsed = max(0, total_duration - rem)
        return rem, elapsed

    # status == 'in_progress'
    raw_base_rem = attempt.get("remaining_sec_at_pause")
    base_rem = int(raw_base_rem) if raw_base_rem is not None else total_duration
    last_resumed = parse_utc_iso(attempt.get("last_resumed_at_utc") or attempt.get("started_at_utc"))
    if not last_resumed:
        return max(0, base_rem), max(0, total_duration - base_rem)
    since_resume = max(0, int((utc_now() - last_resumed).total_seconds()))
    rem = max(0, base_rem - since_resume)
    elapsed = min(total_duration, max(0, total_duration - rem))
    return rem, elapsed


def _build_sanitized_questions_for_client(snapshot: Dict[str, Any], q_order: List[int], opt_orders: Dict[str, List[str]]) -> List[Dict[str, Any]]:
    """
    Build student-facing question list WITHOUT correct answers or explanations.
    Guarantees answers are NEVER leaked to browser/API before submission.
    """
    q_map = {int(q["id"]): q for q in (snapshot.get("questions") or [])}
    out: List[Dict[str, Any]] = []
    for idx, qid in enumerate(q_order, start=1):
        q = q_map.get(int(qid))
        if not q:
            continue
        opt_map = {o["option_key"]: o for o in (q.get("options") or [])}
        order_keys = opt_orders.get(str(qid)) or [o["option_key"] for o in (q.get("options") or [])]
        clean_opts = []
        for ok in order_keys:
            o = opt_map.get(ok)
            if not o:
                continue
            clean_opts.append({
                "option_key": o["option_key"],
                "option_text_en": o.get("option_text_en", ""),
                "option_text_hi": o.get("option_text_hi", ""),
                "image_url": o.get("image_url", ""),
            })
        out.append({
            "index": idx - 1,
            "number": idx,
            "question_id": int(q["id"]),
            "section_id": q.get("section_id"),
            "question_type": q.get("question_type", "single_mcq"),
            "question_text_en": q.get("question_text_en", ""),
            "question_text_hi": q.get("question_text_hi", ""),
            "subject": q.get("subject", "General"),
            "topic": q.get("topic", ""),
            "chapter": q.get("chapter", ""),
            "difficulty": q.get("difficulty", "medium"),
            "pos_marks": float(q.get("effective_pos_marks", 4.0)),
            "neg_marks": float(q.get("effective_neg_marks", 1.0)),
            "time_limit_sec": int(q.get("effective_time_limit_sec") or 0),
            "image_url": q.get("image_url", ""),
            "passage_text": q.get("passage_text", ""),
            "assertion_text": q.get("assertion_text", ""),
            "reason_text": q.get("reason_text", ""),
            "match_pairs_json": q.get("match_pairs_json", ""),
            "table_en_json": q.get("table_en_json", ""),
            "table_hi_json": q.get("table_hi_json", ""),
            "math_enabled": bool(q.get("math_enabled")),
            "options": clean_opts,
        })
    return out


def start_attempt(
    test_id: int,
    user_role: str,
    user_id: int,
    user_name: str = "",
    *,
    practice_incorrect_from_attempt_uid: Optional[str] = None,
    selected_lang: Optional[str] = None,
    is_guest_access: bool = False,
    guest_session_uid: str = "",
    candidate_admission_no: str = "",
) -> Tuple[Optional[Dict[str, Any]], Optional[str], int]:
    """
    Start a fresh attempt (or return existing active/paused attempt if resume is allowed).
    Returns (payload, error_message, http_status).
    """
    test = get_test(test_id, include_questions=True, include_answers=True)
    if not test:
        return None, "Mock test not found.", 404

    is_manager = user_role in ("admin", "teacher")
    if test["status"] != "published" and not is_manager:
        return None, "This mock test is not currently published.", 403

    now = utc_now()
    starts = parse_utc_iso(test.get("starts_at_utc"))
    ends = parse_utc_iso(test.get("ends_at_utc"))
    if not is_manager and not practice_incorrect_from_attempt_uid:
        if starts and now < starts:
            return None, f"This test has not started yet (starts at {test['starts_at_utc']}).", 403
        if ends and now > ends:
            return None, f"This test window has ended ({test['ends_at_utc']}).", 403

    questions = list(test.get("questions") or [])
    if not questions:
        return None, "This mock test has no questions.", 400

    now_iso = utc_now_iso()

    with db_transaction(immediate=True) as conn:
        # Check for existing active/paused attempt (prevents duplicate active attempts)
        existing_open = conn.execute(
            """
            SELECT * FROM mock_test_attempts
            WHERE test_id = ? AND user_role = ? AND user_id = ?
              AND status IN ('in_progress', 'paused')
              AND is_practice_incorrect = ?
            ORDER BY id DESC LIMIT 1
            """,
            (int(test_id), user_role, int(user_id), 1 if practice_incorrect_from_attempt_uid else 0),
        ).fetchone()

        if existing_open:
            att = dict(existing_open)
            rem_sec, _ = _compute_server_remaining_sec(att)
            auto_sub_flag = 1 if test.get("auto_submit_on_timeout") is None else int(test.get("auto_submit_on_timeout"))
            allow_res_flag = 1 if test.get("allow_resume") is None else int(test.get("allow_resume"))
            if rem_sec <= 0 and auto_sub_flag == 1:
                _finalize_attempt_locked(conn, att, auto_submitted=True)
            else:
                if allow_res_flag == 0:
                    return None, "An active attempt already exists and resume is disabled for this test.", 409
                new_tab_token = secrets.token_hex(16)
                conn.execute(
                    "UPDATE mock_test_attempts SET active_tab_token = ?, updated_at_utc = ? WHERE id = ?",
                    (new_tab_token, now_iso, int(att["id"])),
                )
                return _build_attempt_state_locked(conn, int(att["id"]), tab_token=new_tab_token), None, 200

        # Practice-incorrect mode: filter questions to those missed in source attempt
        source_attempt_id = None
        is_practice_incorrect = 0
        if practice_incorrect_from_attempt_uid:
            src_att = conn.execute(
                "SELECT * FROM mock_test_attempts WHERE attempt_uid = ? AND user_role = ? AND user_id = ?",
                (practice_incorrect_from_attempt_uid, user_role, int(user_id)),
            ).fetchone()
            if not src_att:
                return None, "Source attempt not found for practicing incorrect questions.", 404
            if int(src_att["test_id"]) != int(test_id):
                return None, "Source attempt does not belong to this mock test.", 400
            if str(src_att["status"] or "") not in ("submitted", "auto_submitted"):
                return None, "You can only practice missed questions from a completed attempt.", 403
            source_attempt_id = int(src_att["id"])
            is_practice_incorrect = 1
            wrong_rows = conn.execute(
                "SELECT question_id FROM mock_test_answers WHERE attempt_id = ? AND (is_correct = 0 OR is_correct IS NULL)",
                (source_attempt_id,),
            ).fetchall()
            wrong_ids = {int(r["question_id"]) for r in wrong_rows}
            src_snap = safe_json_loads(src_att["test_snapshot_json"], {})
            questions = [q for q in (src_snap.get("questions") or questions) if int(q["id"]) in wrong_ids]
            if not questions:
                return None, "No incorrect or unattempted questions found in that attempt!", 400

        # Enforce max_attempts (only for normal attempts, not practice-incorrect drills)
        max_attempts = int(test.get("max_attempts") or 0)
        done_count = int(
            conn.execute(
                """
                SELECT COUNT(*) FROM mock_test_attempts
                WHERE test_id = ? AND user_role = ? AND user_id = ? AND is_practice_incorrect = 0
                """,
                (int(test_id), user_role, int(user_id)),
            ).fetchone()[0]
        )
        if not is_practice_incorrect and max_attempts > 0 and done_count >= max_attempts:
            return None, f"Maximum attempt limit ({max_attempts}) reached for this test.", 403

        attempt_number = done_count + 1
        attempt_uid = str(uuid.uuid4())
        tab_token = secrets.token_hex(16)

        # Build deterministic/randomized question & option orders.
        # Keep consecutive questions sharing the same non-empty `passage_text` grouped atomically!
        if int(test.get("randomize_questions") or 0) == 1 and not int(test.get("has_sections") or 0):
            blocks: List[List[int]] = []
            last_passage: Optional[str] = None
            for q in questions:
                p_txt = str(q.get("passage_text") or "").strip()
                if p_txt and p_txt == last_passage and blocks:
                    blocks[-1].append(int(q["id"]))
                else:
                    blocks.append([int(q["id"])])
                    last_passage = p_txt if p_txt else None
            random.shuffle(blocks)
            q_order = [qid for blk in blocks for qid in blk]
        else:
            q_order = [int(q["id"]) for q in questions]
        opt_orders: Dict[str, List[str]] = {}
        for q in questions:
            keys = [o["option_key"] for o in (q.get("options") or [])]
            if int(test.get("randomize_options") or 0) == 1:
                random.shuffle(keys)
            opt_orders[str(q["id"])] = keys

        duration_sec = int(test["duration_sec"])
        deadline_iso = (now + timedelta(seconds=duration_sec)).strftime("%Y-%m-%dT%H:%M:%SZ")

        # Immutable versioned snapshot of test & questions
        snapshot = {
            "test_id": int(test["id"]),
            "slug": test["slug"],
            "title": test["title"],
            "description": test["description"],
            "instructions": test["instructions"],
            "test_type": test["test_type"],
            "subject": test["subject"],
            "version": int(test.get("version") or 1),
            "duration_sec": duration_sec,
            "passing_marks": float(test.get("passing_marks") or 0.0),
            "negative_marking_enabled": int(test.get("negative_marking_enabled") or 0),
            "default_pos_marks": float(test.get("default_pos_marks") or 4.0),
            "default_neg_marks": float(test.get("default_neg_marks") or 1.0),
            "per_question_time_limit_sec": int(test.get("per_question_time_limit_sec") or 0),
            "allow_pause": 1 if test.get("allow_pause") is None else int(test.get("allow_pause")),
            "allow_resume": 1 if test.get("allow_resume") is None else int(test.get("allow_resume")),
            "result_visibility": test.get("result_visibility", "immediate"),
            "explanation_visibility": test.get("explanation_visibility", "immediate"),
            "auto_submit_on_timeout": 1 if test.get("auto_submit_on_timeout") is None else int(test.get("auto_submit_on_timeout")),
            "default_lang": str(test.get("default_lang") or "en"),
            "ends_at_utc": test.get("ends_at_utc", ""),
            "sections": test.get("sections") or [],
            "questions": questions,
        }

        sec_remaining = {str(s["id"]): int(s.get("duration_sec") or 0) for s in (test.get("sections") or []) if int(s.get("duration_sec") or 0) > 0}
        chosen_lang = str(selected_lang or test.get("default_lang") or "en").strip().lower()
        if chosen_lang not in ("en", "hi"):
            chosen_lang = "en"

        cur = conn.execute(
            """
            INSERT INTO mock_test_attempts (
                attempt_uid, test_id, attempt_number, user_role, user_id, user_name,
                candidate_name, candidate_admission_no, selected_lang,
                is_guest_access, guest_session_uid,
                status, active_tab_token, is_practice_incorrect, source_attempt_id,
                test_snapshot_json, question_order_json, option_orders_json,
                current_question_index, current_section_index, section_remaining_json,
                started_at_utc, last_resumed_at_utc, paused_at_utc, submitted_at_utc,
                server_deadline_utc, total_paused_sec, remaining_sec_at_pause, elapsed_sec,
                created_at_utc, updated_at_utc
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                attempt_uid, int(test_id), attempt_number, user_role, int(user_id), user_name[:120],
                user_name[:120], candidate_admission_no[:20], chosen_lang,
                1 if is_guest_access else 0, guest_session_uid[:120],
                "in_progress", tab_token, is_practice_incorrect, source_attempt_id,
                json.dumps(snapshot, ensure_ascii=False),
                json.dumps(q_order),
                json.dumps(opt_orders),
                0, 0, json.dumps(sec_remaining),
                now_iso, now_iso, "", "",
                deadline_iso, 0, duration_sec, 0,
                now_iso, now_iso,
            ),
        )
        attempt_id = int(cur.lastrowid)

        # Initialize answer rows with not_visited status
        for qid in q_order:
            conn.execute(
                """
                INSERT INTO mock_test_answers (
                    attempt_id, question_id, selected_options_json, status,
                    is_marked_for_review, is_visited, updated_at_utc
                ) VALUES (?, ?, '[]', ?, 0, 0, ?)
                """,
                (attempt_id, int(qid), QUESTION_STATUS_NOT_VISITED, now_iso),
            )

        # Mark first question visited immediately
        first_qid = q_order[0]
        conn.execute(
            """
            UPDATE mock_test_answers SET is_visited = 1, status = 'not_answered', updated_at_utc = ?
            WHERE attempt_id = ? AND question_id = ?
            """,
            (now_iso, attempt_id, first_qid),
        )
        conn.execute(
            """
            INSERT INTO mock_test_question_visits (
                attempt_id, question_id, first_opened_at_utc, last_opened_at_utc,
                total_time_sec, visit_count, updated_at_utc
            ) VALUES (?, ?, ?, ?, 0, 1, ?)
            """,
            (attempt_id, first_qid, now_iso, now_iso, now_iso),
        )
        _log_event(conn, attempt_id, "start", first_qid, {"attempt_number": attempt_number})

        return _build_attempt_state_locked(conn, attempt_id, tab_token=tab_token), None, 201


def _build_attempt_state_locked(conn: Any, attempt_id: int, tab_token: Optional[str] = None) -> Dict[str, Any]:
    att = dict(conn.execute("SELECT * FROM mock_test_attempts WHERE id = ?", (int(attempt_id),)).fetchone())
    snapshot = safe_json_loads(att["test_snapshot_json"], {})
    q_order = safe_json_loads(att["question_order_json"], [])
    opt_orders = safe_json_loads(att["option_orders_json"], {})
    rem_sec, elapsed_sec = _compute_server_remaining_sec(att)

    ans_rows = conn.execute("SELECT * FROM mock_test_answers WHERE attempt_id = ?", (int(attempt_id),)).fetchall()
    vis_rows = conn.execute("SELECT * FROM mock_test_question_visits WHERE attempt_id = ?", (int(attempt_id),)).fetchall()

    answers_map: Dict[str, Any] = {}
    status_counts = {
        "not_visited": 0,
        "not_answered": 0,
        "answered": 0,
        "marked_for_review": 0,
        "answered_and_marked": 0,
    }
    for r in ans_rows:
        st = str(r["status"])
        if st in status_counts:
            status_counts[st] += 1
        answers_map[str(r["question_id"])] = {
            "selected_options": safe_json_loads(r["selected_options_json"], []),
            "status": st,
            "is_marked_for_review": bool(r["is_marked_for_review"]),
            "is_visited": bool(r["is_visited"]),
        }

    visits_map: Dict[str, Any] = {}
    for r in vis_rows:
        visits_map[str(r["question_id"])] = {
            "first_opened_at_utc": r["first_opened_at_utc"],
            "last_opened_at_utc": r["last_opened_at_utc"],
            "total_time_sec": int(r["total_time_sec"] or 0),
            "visit_count": int(r["visit_count"] or 0),
            "time_before_first_answer_sec": r["time_before_first_answer_sec"],
            "is_time_expired": bool(r["is_time_expired"]),
        }

    return {
        "attempt_id": int(att["id"]),
        "attempt_uid": att["attempt_uid"],
        "test_id": int(att["test_id"]),
        "attempt_number": int(att["attempt_number"]),
        "selected_lang": str(att.get("selected_lang") or snapshot.get("default_lang") or "en"),
        "candidate_name": str(att.get("candidate_name") or att.get("user_name") or "Candidate"),
        "candidate_admission_no": str(att.get("candidate_admission_no") or ""),
        "status": att["status"],
        "tab_token": tab_token or att["active_tab_token"],
        "is_practice_incorrect": bool(att["is_practice_incorrect"]),
        "current_question_index": int(att["current_question_index"] or 0),
        "current_section_index": int(att["current_section_index"] or 0),
        "remaining_sec": rem_sec,
        "elapsed_sec": elapsed_sec,
        "duration_sec": int(snapshot.get("duration_sec") or 3600),
        "server_time_utc": utc_now_iso(),
        "test": {
            "id": int(snapshot.get("test_id") or att["test_id"]),
            "title": snapshot.get("title", ""),
            "description": snapshot.get("description", ""),
            "instructions": snapshot.get("instructions", ""),
            "subject": snapshot.get("subject", ""),
            "test_type": snapshot.get("test_type", "full_length"),
            "allow_pause": bool(snapshot.get("allow_pause", 1)),
            "allow_resume": bool(snapshot.get("allow_resume", 1)),
            "per_question_time_limit_sec": int(snapshot.get("per_question_time_limit_sec") or 0),
            "negative_marking_enabled": bool(snapshot.get("negative_marking_enabled", 1)),
            "default_pos_marks": float(snapshot.get("default_pos_marks") or 4.0),
            "default_neg_marks": float(snapshot.get("default_neg_marks") or 1.0),
            "sections": snapshot.get("sections") or [],
        },
        "questions": _build_sanitized_questions_for_client(snapshot, q_order, opt_orders),
        "answers": answers_map,
        "visits": visits_map,
        "status_counts": status_counts,
    }


def _verify_attempt_owner(conn: Any, attempt_uid: str, user_role: str, user_id: int) -> Tuple[Optional[Dict[str, Any]], Optional[str], int]:
    row = conn.execute("SELECT * FROM mock_test_attempts WHERE attempt_uid = ?", (attempt_uid,)).fetchone()
    if not row:
        return None, "Attempt not found.", 404
    att = dict(row)
    if str(att["user_role"]) != str(user_role) or int(att["user_id"]) != int(user_id):
        return None, "Unauthorized: you do not own this attempt.", 403
    return att, None, 200


def get_attempt_state(attempt_uid: str, user_role: str, user_id: int, claim_tab: bool = False) -> Tuple[Optional[Dict[str, Any]], Optional[str], int]:
    with db_transaction(immediate=True) as conn:
        att, err, code = _verify_attempt_owner(conn, attempt_uid, user_role, user_id)
        if err or not att:
            return None, err, code
        snapshot = safe_json_loads(att["test_snapshot_json"], {})
        rem_sec, _ = _compute_server_remaining_sec(att)
        if att["status"] == "in_progress" and rem_sec <= 0 and int(snapshot.get("auto_submit_on_timeout", 1)) == 1:
            _finalize_attempt_locked(conn, att, auto_submitted=True)
        tab_tok = att["active_tab_token"]
        if claim_tab and att["status"] in ("in_progress", "paused"):
            tab_tok = secrets.token_hex(16)
            conn.execute(
                "UPDATE mock_test_attempts SET active_tab_token = ?, updated_at_utc = ? WHERE id = ?",
                (tab_tok, utc_now_iso(), int(att["id"])),
            )
        return _build_attempt_state_locked(conn, int(att["id"]), tab_token=tab_tok), None, 200


def _accumulate_visit_time_locked(conn: Any, attempt_id: int, question_id: int, client_delta_sec: Optional[int], q_limit_sec: int) -> Dict[str, Any]:
    now = utc_now()
    now_iso = utc_now_iso()
    vrow = conn.execute(
        "SELECT * FROM mock_test_question_visits WHERE attempt_id = ? AND question_id = ?",
        (int(attempt_id), int(question_id)),
    ).fetchone()
    if not vrow:
        conn.execute(
            """
            INSERT INTO mock_test_question_visits (
                attempt_id, question_id, first_opened_at_utc, last_opened_at_utc,
                total_time_sec, visit_count, updated_at_utc
            ) VALUES (?, ?, ?, ?, 0, 1, ?)
            """,
            (int(attempt_id), int(question_id), now_iso, now_iso, now_iso),
        )
        return {"total_time_sec": 0, "visit_count": 1, "is_time_expired": False}

    v = dict(vrow)
    last_dt = parse_utc_iso(v.get("last_opened_at_utc"))
    server_delta = max(0, int((now - last_dt).total_seconds())) if last_dt else 0
    if client_delta_sec is not None:
        # Never trust client to reduce or wildly inflate time beyond server wall-clock
        delta = max(0, min(int(client_delta_sec), server_delta + 5, 3600))
    else:
        delta = min(server_delta, 3600)
    new_total = int(v.get("total_time_sec") or 0) + delta
    expired = 1 if (q_limit_sec > 0 and new_total >= q_limit_sec) else int(v.get("is_time_expired") or 0)
    conn.execute(
        """
        UPDATE mock_test_question_visits
        SET total_time_sec = ?, last_opened_at_utc = ?, is_time_expired = ?, updated_at_utc = ?
        WHERE attempt_id = ? AND question_id = ?
        """,
        (new_total, now_iso, expired, now_iso, int(attempt_id), int(question_id)),
    )
    return {"total_time_sec": new_total, "visit_count": int(v.get("visit_count") or 1), "is_time_expired": bool(expired)}


def visit_question(
    attempt_uid: str,
    user_role: str,
    user_id: int,
    question_id: int,
    *,
    question_index: Optional[int] = None,
    previous_question_id: Optional[int] = None,
    previous_delta_sec: Optional[int] = None,
    tab_token: str = "",
) -> Tuple[Optional[Dict[str, Any]], Optional[str], int]:
    with db_transaction(immediate=True) as conn:
        att, err, code = _verify_attempt_owner(conn, attempt_uid, user_role, user_id)
        if err or not att:
            return None, err, code
        if att["status"] != "in_progress":
            return None, f"Cannot navigate while attempt is '{att['status']}'.", 409
        if tab_token and att["active_tab_token"] and tab_token != att["active_tab_token"]:
            _log_event(conn, int(att["id"]), "tab_conflict", question_id)
            return None, "Another browser tab is active for this attempt.", 409

        snapshot = safe_json_loads(att["test_snapshot_json"], {})
        rem_sec, _ = _compute_server_remaining_sec(att)
        if rem_sec <= 0 and int(snapshot.get("auto_submit_on_timeout", 1)) == 1:
            res = _finalize_attempt_locked(conn, att, auto_submitted=True)
            return {"auto_submitted": True, "result": res}, None, 200

        q_map = {int(q["id"]): q for q in (snapshot.get("questions") or [])}
        if int(question_id) not in q_map:
            return None, "Question does not belong to this attempt.", 400

        # Close out timing on previous question if provided
        if previous_question_id and int(previous_question_id) in q_map and int(previous_question_id) != int(question_id):
            prev_lim = int(q_map[int(previous_question_id)].get("effective_time_limit_sec") or 0)
            _accumulate_visit_time_locked(conn, int(att["id"]), int(previous_question_id), previous_delta_sec, prev_lim)

        now_iso = utc_now_iso()
        vrow = conn.execute(
            "SELECT * FROM mock_test_question_visits WHERE attempt_id = ? AND question_id = ?",
            (int(att["id"]), int(question_id)),
        ).fetchone()
        if not vrow:
            conn.execute(
                """
                INSERT INTO mock_test_question_visits (
                    attempt_id, question_id, first_opened_at_utc, last_opened_at_utc,
                    total_time_sec, visit_count, updated_at_utc
                ) VALUES (?, ?, ?, ?, 0, 1, ?)
                """,
                (int(att["id"]), int(question_id), now_iso, now_iso, now_iso),
            )
            visit_count = 1
            total_time = 0
            expired = False
        else:
            visit_count = int(vrow["visit_count"] or 0) + 1
            total_time = int(vrow["total_time_sec"] or 0)
            expired = bool(vrow["is_time_expired"])
            conn.execute(
                """
                UPDATE mock_test_question_visits
                SET last_opened_at_utc = ?, visit_count = ?, updated_at_utc = ?
                WHERE attempt_id = ? AND question_id = ?
                """,
                (now_iso, visit_count, now_iso, int(att["id"]), int(question_id)),
            )

        # Transition not_visited -> not_answered
        ans = conn.execute(
            "SELECT * FROM mock_test_answers WHERE attempt_id = ? AND question_id = ?",
            (int(att["id"]), int(question_id)),
        ).fetchone()
        if ans:
            sel = safe_json_loads(ans["selected_options_json"], [])
            new_st = compute_question_status(True, sel, bool(ans["is_marked_for_review"]))
            conn.execute(
                "UPDATE mock_test_answers SET is_visited = 1, status = ?, updated_at_utc = ? WHERE id = ?",
                (new_st, now_iso, int(ans["id"])),
            )

        if question_index is not None:
            conn.execute(
                "UPDATE mock_test_attempts SET current_question_index = ?, updated_at_utc = ? WHERE id = ?",
                (max(0, int(question_index)), now_iso, int(att["id"])),
            )
        _log_event(conn, int(att["id"]), "visit", question_id, {"visit_count": visit_count})
        return {
            "question_id": int(question_id),
            "visit_count": visit_count,
            "total_time_sec": total_time,
            "is_time_expired": expired,
            "remaining_sec": rem_sec,
        }, None, 200


def save_answer(
    attempt_uid: str,
    user_role: str,
    user_id: int,
    question_id: int,
    *,
    selected_options: Optional[List[str]] = None,
    is_marked_for_review: Optional[bool] = None,
    clear_response: bool = False,
    time_spent_delta_sec: Optional[int] = None,
    current_question_index: Optional[int] = None,
    tab_token: str = "",
) -> Tuple[Optional[Dict[str, Any]], Optional[str], int]:
    with db_transaction(immediate=True) as conn:
        att, err, code = _verify_attempt_owner(conn, attempt_uid, user_role, user_id)
        if err or not att:
            return None, err, code
        if att["status"] != "in_progress":
            return None, f"Cannot save answer while attempt is '{att['status']}'.", 409
        if tab_token and att["active_tab_token"] and tab_token != att["active_tab_token"]:
            _log_event(conn, int(att["id"]), "tab_conflict", question_id)
            return None, "Another browser tab is active for this attempt.", 409

        snapshot = safe_json_loads(att["test_snapshot_json"], {})
        rem_sec, _ = _compute_server_remaining_sec(att)
        if rem_sec <= 0 and int(snapshot.get("auto_submit_on_timeout", 1)) == 1:
            res = _finalize_attempt_locked(conn, att, auto_submitted=True)
            return {"auto_submitted": True, "result": res}, None, 200

        q_map = {int(q["id"]): q for q in (snapshot.get("questions") or [])}
        q = q_map.get(int(question_id))
        if not q:
            return None, "Question does not belong to this attempt.", 400

        q_limit = int(q.get("effective_time_limit_sec") or 0)
        visit_info = _accumulate_visit_time_locked(conn, int(att["id"]), int(question_id), time_spent_delta_sec, q_limit)
        if visit_info["is_time_expired"] and (selected_options is not None or clear_response):
            _log_event(conn, int(att["id"]), "question_timeout", question_id, {"limit": q_limit})
            return None, f"Per-question time limit ({q_limit}s) has expired for this question.", 409

        ans_row = conn.execute(
            "SELECT * FROM mock_test_answers WHERE attempt_id = ? AND question_id = ?",
            (int(att["id"]), int(question_id)),
        ).fetchone()
        if not ans_row:
            return None, "Answer slot not found.", 404

        cur_sel = safe_json_loads(ans_row["selected_options_json"], [])
        cur_marked = bool(ans_row["is_marked_for_review"])

        valid_opt_keys = {o["option_key"] for o in (q.get("options") or [])}
        if clear_response:
            new_sel: List[str] = []
        elif selected_options is not None:
            cleaned = sorted({str(k).strip().upper() for k in selected_options if str(k).strip().upper() in valid_opt_keys})
            if q.get("question_type") == "single_mcq" and len(cleaned) > 1:
                cleaned = [cleaned[-1]]
            new_sel = cleaned
        else:
            new_sel = cur_sel

        new_marked = bool(is_marked_for_review) if is_marked_for_review is not None else cur_marked
        new_status = compute_question_status(True, new_sel, new_marked)
        now_iso = utc_now_iso()

        # Record time_before_first_answer_sec on first non-empty answer
        if new_sel and not cur_sel:
            conn.execute(
                """
                UPDATE mock_test_question_visits
                SET time_before_first_answer_sec = COALESCE(time_before_first_answer_sec, total_time_sec),
                    updated_at_utc = ?
                WHERE attempt_id = ? AND question_id = ?
                """,
                (now_iso, int(att["id"]), int(question_id)),
            )

        conn.execute(
            """
            UPDATE mock_test_answers
            SET selected_options_json = ?, status = ?, is_marked_for_review = ?,
                is_visited = 1, answered_at_utc = CASE WHEN ? != '' THEN ? ELSE answered_at_utc END,
                updated_at_utc = ?
            WHERE id = ?
            """,
            (
                json.dumps(new_sel),
                new_status,
                1 if new_marked else 0,
                now_iso if new_sel else "",
                now_iso,
                now_iso,
                int(ans_row["id"]),
            ),
        )
        if current_question_index is not None:
            conn.execute(
                "UPDATE mock_test_attempts SET current_question_index = ?, updated_at_utc = ? WHERE id = ?",
                (max(0, int(current_question_index)), now_iso, int(att["id"])),
            )

        ev_type = "clear" if clear_response else ("mark_review" if is_marked_for_review is not None and selected_options is None else "answer")
        _log_event(conn, int(att["id"]), ev_type, question_id, {"status": new_status, "selected": new_sel})

        return {
            "question_id": int(question_id),
            "selected_options": new_sel,
            "is_marked_for_review": new_marked,
            "status": new_status,
            "remaining_sec": rem_sec,
            "total_time_sec": visit_info["total_time_sec"],
            "is_time_expired": visit_info["is_time_expired"],
        }, None, 200


def pause_attempt(
    attempt_uid: str,
    user_role: str,
    user_id: int,
    *,
    current_question_index: Optional[int] = None,
    current_question_id: Optional[int] = None,
    time_spent_delta_sec: Optional[int] = None,
    tab_token: str = "",
) -> Tuple[Optional[Dict[str, Any]], Optional[str], int]:
    with db_transaction(immediate=True) as conn:
        att, err, code = _verify_attempt_owner(conn, attempt_uid, user_role, user_id)
        if err or not att:
            return None, err, code
        snapshot = safe_json_loads(att["test_snapshot_json"], {})
        if not int(snapshot.get("allow_pause", 1)):
            return None, "Pausing is not allowed for this test.", 403
        if att["status"] == "paused":
            return {"status": "paused", "remaining_sec": int(att["remaining_sec_at_pause"] or 0)}, None, 200
        if att["status"] != "in_progress":
            return None, f"Cannot pause attempt in status '{att['status']}'.", 409
        if tab_token and att["active_tab_token"] and tab_token != att["active_tab_token"]:
            return None, "Another browser tab is active for this attempt.", 409

        rem_sec, elapsed_sec = _compute_server_remaining_sec(att)
        if rem_sec <= 0 and int(snapshot.get("auto_submit_on_timeout", 1)) == 1:
            res = _finalize_attempt_locked(conn, att, auto_submitted=True)
            return {"auto_submitted": True, "result": res}, None, 200

        if current_question_id:
            q_map = {int(q["id"]): q for q in (snapshot.get("questions") or [])}
            q_lim = int((q_map.get(int(current_question_id)) or {}).get("effective_time_limit_sec") or 0)
            _accumulate_visit_time_locked(conn, int(att["id"]), int(current_question_id), time_spent_delta_sec, q_lim)

        now_iso = utc_now_iso()
        cur_idx = int(current_question_index) if current_question_index is not None else int(att["current_question_index"] or 0)
        conn.execute(
            """
            UPDATE mock_test_attempts
            SET status = 'paused', paused_at_utc = ?, remaining_sec_at_pause = ?,
                elapsed_sec = ?, current_question_index = ?, updated_at_utc = ?
            WHERE id = ?
            """,
            (now_iso, rem_sec, elapsed_sec, cur_idx, now_iso, int(att["id"])),
        )
        _log_event(conn, int(att["id"]), "pause", current_question_id, {"remaining_sec": rem_sec})
        return {
            "attempt_uid": attempt_uid,
            "status": "paused",
            "remaining_sec": rem_sec,
            "elapsed_sec": elapsed_sec,
            "current_question_index": cur_idx,
            "paused_at_utc": now_iso,
        }, None, 200


def resume_attempt(attempt_uid: str, user_role: str, user_id: int) -> Tuple[Optional[Dict[str, Any]], Optional[str], int]:
    with db_transaction(immediate=True) as conn:
        att, err, code = _verify_attempt_owner(conn, attempt_uid, user_role, user_id)
        if err or not att:
            return None, err, code
        snapshot = safe_json_loads(att["test_snapshot_json"], {})
        if not int(snapshot.get("allow_resume", 1)):
            return None, "Resuming is not allowed for this test.", 403
        if att["status"] in ("submitted", "auto_submitted", "expired"):
            return None, "This attempt is already submitted.", 409

        ends_dt = parse_utc_iso(snapshot.get("ends_at_utc"))
        if user_role not in ("admin", "teacher") and ends_dt and utc_now() > ends_dt:
            res = _finalize_attempt_locked(conn, att, auto_submitted=True)
            return {"auto_submitted": True, "result": res}, None, 200

        now = utc_now()
        now_iso = utc_now_iso()
        new_tab_token = secrets.token_hex(16)

        if att["status"] == "paused":
            paused_dt = parse_utc_iso(att.get("paused_at_utc"))
            paused_delta = max(0, int((now - paused_dt).total_seconds())) if paused_dt else 0
            rem_sec = max(0, int(att.get("remaining_sec_at_pause") or 0))
            if rem_sec <= 0:
                res = _finalize_attempt_locked(conn, att, auto_submitted=True)
                return {"auto_submitted": True, "result": res}, None, 200
            new_deadline = (now + timedelta(seconds=rem_sec)).strftime("%Y-%m-%dT%H:%M:%SZ")
            conn.execute(
                """
                UPDATE mock_test_attempts
                SET status = 'in_progress', last_resumed_at_utc = ?, server_deadline_utc = ?,
                    total_paused_sec = total_paused_sec + ?, active_tab_token = ?, updated_at_utc = ?
                WHERE id = ?
                """,
                (now_iso, new_deadline, paused_delta, new_tab_token, now_iso, int(att["id"])),
            )
            # Refresh last_opened_at_utc of current question so paused time isn't billed to the question
            q_order = safe_json_loads(att["question_order_json"], [])
            cur_idx = int(att["current_question_index"] or 0)
            if 0 <= cur_idx < len(q_order):
                conn.execute(
                    "UPDATE mock_test_question_visits SET last_opened_at_utc = ?, updated_at_utc = ? WHERE attempt_id = ? AND question_id = ?",
                    (now_iso, now_iso, int(att["id"]), int(q_order[cur_idx])),
                )
            _log_event(conn, int(att["id"]), "resume", None, {"paused_delta_sec": paused_delta, "remaining_sec": rem_sec})
        else:
            # Already in_progress (e.g. browser refresh / network recovery) -> claim tab & return authoritative state
            rem_sec, _ = _compute_server_remaining_sec(att)
            if rem_sec <= 0 and int(snapshot.get("auto_submit_on_timeout", 1)) == 1:
                res = _finalize_attempt_locked(conn, att, auto_submitted=True)
                return {"auto_submitted": True, "result": res}, None, 200
            conn.execute(
                "UPDATE mock_test_attempts SET active_tab_token = ?, updated_at_utc = ? WHERE id = ?",
                (new_tab_token, now_iso, int(att["id"])),
            )
            _log_event(conn, int(att["id"]), "resume", None, {"recovery": True, "remaining_sec": rem_sec})

        return _build_attempt_state_locked(conn, int(att["id"]), tab_token=new_tab_token), None, 200


def _finalize_attempt_locked(conn: Any, att: Dict[str, Any], auto_submitted: bool = False) -> Dict[str, Any]:
    """Grade the attempt strictly from its immutable `test_snapshot_json` and store `mock_test_results`."""
    attempt_id = int(att["id"])
    snapshot = safe_json_loads(att["test_snapshot_json"], {})
    questions = snapshot.get("questions") or []
    sections_by_id = {int(s["id"]): s["name"] for s in (snapshot.get("sections") or []) if s.get("id")}
    neg_enabled = bool(snapshot.get("negative_marking_enabled", 1))
    passing_marks = float(snapshot.get("passing_marks") or 0.0)

    ans_rows = {
        int(r["question_id"]): dict(r)
        for r in conn.execute("SELECT * FROM mock_test_answers WHERE attempt_id = ?", (attempt_id,)).fetchall()
    }
    vis_rows = {
        int(r["question_id"]): dict(r)
        for r in conn.execute("SELECT * FROM mock_test_question_visits WHERE attempt_id = ?", (attempt_id,)).fetchall()
    }

    _, elapsed_sec = _compute_server_remaining_sec(att)
    now_iso = utc_now_iso()

    total_score = 0.0
    max_marks = 0.0
    pos_total = 0.0
    neg_total = 0.0
    correct_cnt = 0
    incorrect_cnt = 0
    unattempted_cnt = 0

    subj_bd: Dict[str, Dict[str, Any]] = {}
    topic_bd: Dict[str, Dict[str, Any]] = {}
    diff_bd: Dict[str, Dict[str, Any]] = {}
    sec_bd: Dict[str, Dict[str, Any]] = {}

    def _bump(bucket: Dict[str, Dict[str, Any]], key: str, is_corr: Optional[bool], marks: float, q_max: float, t_sec: int) -> None:
        k = key or "General"
        if k not in bucket:
            bucket[k] = {"total": 0, "correct": 0, "incorrect": 0, "unattempted": 0, "score": 0.0, "max_marks": 0.0, "time_sec": 0}
        b = bucket[k]
        b["total"] += 1
        b["max_marks"] = round(b["max_marks"] + q_max, 2)
        b["score"] = round(b["score"] + marks, 2)
        b["time_sec"] += t_sec
        if is_corr is True:
            b["correct"] += 1
        elif is_corr is False:
            b["incorrect"] += 1
        else:
            b["unattempted"] += 1

    for q in questions:
        qid = int(q["id"])
        q_pos = float(q.get("effective_pos_marks", snapshot.get("default_pos_marks", 4.0)))
        q_neg = float(q.get("effective_neg_marks", snapshot.get("default_neg_marks", 1.0))) if neg_enabled else 0.0
        max_marks += q_pos

        correct_keys = sorted(
            o["option_key"] for o in (q.get("options") or []) if int(o.get("is_correct") or 0) == 1
        )
        ans = ans_rows.get(qid)
        selected = sorted(safe_json_loads(ans["selected_options_json"], [])) if ans else []
        t_sec = int((vis_rows.get(qid) or {}).get("total_time_sec") or 0)

        if not selected:
            unattempted_cnt += 1
            is_corr_val: Optional[bool] = None
            marks = 0.0
            db_corr = None
        elif selected == correct_keys:
            correct_cnt += 1
            pos_total += q_pos
            total_score += q_pos
            is_corr_val = True
            marks = q_pos
            db_corr = 1
        else:
            incorrect_cnt += 1
            neg_total += q_neg
            total_score -= q_neg
            is_corr_val = False
            marks = -q_neg
            db_corr = 0

        if ans:
            conn.execute(
                "UPDATE mock_test_answers SET is_correct = ?, marks_awarded = ?, updated_at_utc = ? WHERE id = ?",
                (db_corr, round(marks, 2), now_iso, int(ans["id"])),
            )

        _bump(subj_bd, str(q.get("subject") or "General"), is_corr_val, marks, q_pos, t_sec)
        _bump(topic_bd, str(q.get("topic") or q.get("subject") or "General"), is_corr_val, marks, q_pos, t_sec)
        _bump(diff_bd, str(q.get("difficulty") or "medium").title(), is_corr_val, marks, q_pos, t_sec)
        sec_name = sections_by_id.get(int(q["section_id"])) if q.get("section_id") else str(q.get("subject") or "General")
        _bump(sec_bd, sec_name, is_corr_val, marks, q_pos, t_sec)

    attempted = correct_cnt + incorrect_cnt
    accuracy = round((correct_cnt / attempted) * 100.0, 2) if attempted > 0 else 0.0
    percentage = round((total_score / max_marks) * 100.0, 2) if max_marks > 0 else 0.0
    avg_time = round(elapsed_sec / len(questions), 2) if questions else 0.0
    passed = 1 if (total_score >= passing_marks if passing_marks > 0 else percentage >= 33.0) else 0
    final_status = "auto_submitted" if auto_submitted else "submitted"

    conn.execute(
        """
        UPDATE mock_test_attempts
        SET status = ?, submitted_at_utc = ?, elapsed_sec = ?, remaining_sec_at_pause = 0, updated_at_utc = ?
        WHERE id = ?
        """,
        (final_status, now_iso, elapsed_sec, now_iso, attempt_id),
    )

    conn.execute(
        """
        INSERT OR REPLACE INTO mock_test_results (
            attempt_id, test_id, user_role, user_id,
            total_score, max_marks, percentage, passed,
            correct_count, incorrect_count, unattempted_count,
            accuracy_pct, positive_marks_total, negative_marks_total,
            time_taken_sec, avg_time_per_question_sec,
            subject_breakdown_json, topic_breakdown_json,
            difficulty_breakdown_json, section_breakdown_json,
            computed_at_utc
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            attempt_id, int(att["test_id"]), att["user_role"], int(att["user_id"]),
            round(total_score, 2), round(max_marks, 2), percentage, passed,
            correct_cnt, incorrect_cnt, unattempted_cnt,
            accuracy, round(pos_total, 2), round(neg_total, 2),
            elapsed_sec, avg_time,
            json.dumps(subj_bd, ensure_ascii=False),
            json.dumps(topic_bd, ensure_ascii=False),
            json.dumps(diff_bd, ensure_ascii=False),
            json.dumps(sec_bd, ensure_ascii=False),
            now_iso,
        ),
    )
    _log_event(conn, attempt_id, final_status, None, {"total_score": round(total_score, 2), "accuracy_pct": accuracy})

    return {
        "attempt_uid": att["attempt_uid"],
        "status": final_status,
        "total_score": round(total_score, 2),
        "max_marks": round(max_marks, 2),
        "percentage": percentage,
        "passed": bool(passed),
        "correct_count": correct_cnt,
        "incorrect_count": incorrect_cnt,
        "unattempted_count": unattempted_cnt,
        "accuracy_pct": accuracy,
        "positive_marks_total": round(pos_total, 2),
        "negative_marks_total": round(neg_total, 2),
        "time_taken_sec": elapsed_sec,
        "avg_time_per_question_sec": avg_time,
    }


def submit_attempt(
    attempt_uid: str,
    user_role: str,
    user_id: int,
    *,
    auto_submitted: bool = False,
    tab_token: str = "",
) -> Tuple[Optional[Dict[str, Any]], Optional[str], int]:
    """Atomically submit and grade an attempt with duplicate-submission protection."""
    with db_transaction(immediate=True) as conn:
        att, err, code = _verify_attempt_owner(conn, attempt_uid, user_role, user_id)
        if err or not att:
            return None, err, code
        if att["status"] in ("submitted", "auto_submitted"):
            return None, "Attempt has already been submitted.", 409
        if tab_token and att["active_tab_token"] and tab_token != att["active_tab_token"]:
            return None, "Another browser tab is active for this attempt.", 409
        res = _finalize_attempt_locked(conn, att, auto_submitted=auto_submitted)
        return res, None, 200


def report_question(
    attempt_uid: str,
    question_id: int,
    reason: str,
    user_role: str,
    user_id: int,
) -> Tuple[bool, str, int]:
    """Record a candidate-submitted issue report for a question."""
    clean_reason = " ".join(str(reason or "").strip().split())[:500]
    if not clean_reason:
        return False, "Please describe the issue with this question.", 400
    with db_transaction(immediate=True) as conn:
        att, err, code = _verify_attempt_owner(conn, attempt_uid, user_role, user_id)
        if err or not att:
            return False, err or "Attempt not found.", code
        conn.execute(
            """
            INSERT INTO question_reports (attempt_id, test_id, question_id, reporter_role, reporter_id, reason, status, created_at_utc)
            VALUES (?, ?, ?, ?, ?, ?, 'open', ?)
            """,
            (int(att["id"]), int(att["test_id"]), int(question_id), user_role, int(user_id), clean_reason, utc_now_iso()),
        )
        _log_event(conn, int(att["id"]), "question_reported", int(question_id), {"reason": clean_reason[:200]})
    return True, "Question reported for faculty review. Thank you!", 201
