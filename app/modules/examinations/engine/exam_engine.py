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
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from exam_system.database.connection import (
    exam_db_transaction as db_transaction,
    get_exam_db_connection as get_db_connection,
)
from app.modules.examinations.engine import (
    QUESTION_STATUS_NOT_VISITED,
    VALID_ERROR_CATEGORIES,
    compute_question_status,
    parse_utc_iso,
    safe_json_loads,
    utc_now,
    utc_now_iso,
)
from app.modules.examinations.engine.test_manager import get_test


_LAST_GUEST_PURGE_TS: Dict[str, float] = {}
_GUEST_PURGE_INTERVAL_SEC = 300.0


def purge_expired_guest_paused_attempts(
    max_age_days: int = 7,
    now_utc: Optional[datetime] = None,
    db_path: Optional[str] = None,
    *,
    force: bool = False,
) -> Dict[str, Any]:
    """Hard-delete unfinished/paused guest attempts older than `max_age_days` (throttled per DB)."""
    import time as _time
    from exam_system.database.migrations import purge_expired_guest_paused_attempts_conn

    throttle_key = str(db_path or "__default__")
    now_mono = _time.monotonic()
    if not force and now_utc is None:
        last_ts = _LAST_GUEST_PURGE_TS.get(throttle_key)
        if last_ts is not None and (now_mono - last_ts) < _GUEST_PURGE_INTERVAL_SEC:
            return {"purged": 0, "attempt_ids": [], "throttled": True}

    with db_transaction(db_path=db_path, immediate=True) as conn:
        res = purge_expired_guest_paused_attempts_conn(conn, max_age_days=max_age_days, now_utc=now_utc)
    if now_utc is None:
        _LAST_GUEST_PURGE_TS[throttle_key] = now_mono
    return res


def _purge_and_check_target_expired(conn: Any, attempt_uid: str, max_age_days: int = 7) -> bool:
    """Run guest paused-attempt purge on `conn` and report whether `attempt_uid` was just purged."""
    from exam_system.database.migrations import purge_expired_guest_paused_attempts_conn

    row = conn.execute(
        "SELECT id FROM mock_test_attempts WHERE attempt_uid = ?",
        (attempt_uid,),
    ).fetchone()
    purge_res = purge_expired_guest_paused_attempts_conn(conn, max_age_days=max_age_days)
    return bool(row and int(row["id"]) in set(purge_res.get("attempt_ids") or []))


def _parse_optional_bool(val: Any) -> Optional[bool]:
    if val is None:
        return None
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    s = str(val).strip().lower()
    if s in ("1", "true", "yes", "on"):
        return True
    if s in ("0", "false", "no", "off"):
        return False
    return None


def _get_ordered_executable_sections(sections: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Return leaf executable sections ordered by `(parent.section_order, section_order, id)`."""
    if not sections:
        return []
    by_parent: Dict[Optional[int], List[Dict[str, Any]]] = {}
    all_ids = {int(s["id"]) for s in sections if s.get("id") is not None}
    for s in sections:
        pid_raw = s.get("parent_section_id")
        pid = int(pid_raw) if pid_raw is not None and int(pid_raw) in all_ids else None
        by_parent.setdefault(pid, []).append(s)

    def _sort_key(sec: Dict[str, Any]) -> Tuple[int, int]:
        return (int(sec.get("section_order") or 1), int(sec.get("id") or 0))

    ordered: List[Dict[str, Any]] = []
    seen: set[int] = set()
    for top in sorted(by_parent.get(None, []), key=_sort_key):
        tid = int(top["id"])
        children = sorted(by_parent.get(tid, []), key=_sort_key)
        if children:
            for ch in children:
                cid = int(ch["id"])
                if cid not in seen:
                    seen.add(cid)
                    ordered.append(ch)
        elif tid not in seen:
            seen.add(tid)
            ordered.append(top)

    for s in sorted(sections, key=_sort_key):
        sid = int(s["id"])
        if sid not in seen and sid not in by_parent:
            seen.add(sid)
            ordered.append(s)
    return ordered


def _get_submitted_section_set(att: Dict[str, Any], sections: List[Dict[str, Any]]) -> set[int]:
    """Return set of submitted section IDs, expanding parent locks onto child sub-sections."""
    raw = safe_json_loads(att.get("submitted_sections_json"), [])
    submitted = {int(x) for x in raw if str(x).isdigit()} if isinstance(raw, list) else set()
    if not submitted or not sections:
        return submitted
    changed = True
    while changed:
        changed = False
        for s in sections:
            sid = int(s["id"])
            pid = s.get("parent_section_id")
            if pid is not None and int(pid) in submitted and sid not in submitted:
                submitted.add(sid)
                changed = True
    return submitted


def _is_section_locked(
    section_id: Optional[int],
    att: Dict[str, Any],
    snapshot: Dict[str, Any],
) -> Tuple[bool, str]:
    if section_id is None:
        return False, ""
    sid = int(section_id)
    sections = snapshot.get("sections") or []
    submitted_set = _get_submitted_section_set(att, sections)
    if sid in submitted_set:
        return True, "This section has already been submitted and is locked."
    if int(snapshot.get("strict_section_order") or 0) == 1:
        active_sid = att.get("active_section_id")
        if active_sid is not None and sid != int(active_sid):
            return True, "Complete and submit the current section before moving to another section."
    return False, ""


def _compute_section_remaining_map(att: Dict[str, Any], snapshot: Dict[str, Any]) -> Dict[int, Optional[int]]:
    sections = snapshot.get("sections") or []
    sec_rem_raw = safe_json_loads(att.get("section_remaining_json"), {})
    if not isinstance(sec_rem_raw, dict):
        sec_rem_raw = {}
    submitted_set = _get_submitted_section_set(att, sections)
    status = str(att.get("status") or "")
    active_sid = int(att["active_section_id"]) if att.get("active_section_id") is not None else None
    now = utc_now()

    result: Dict[int, Optional[int]] = {}
    for s in sections:
        sid = int(s["id"])
        dur = int(s.get("duration_sec") or 0)
        if dur <= 0 and str(sid) not in sec_rem_raw:
            result[sid] = None
            continue
        if sid in submitted_set or status in ("submitted", "auto_submitted", "expired"):
            result[sid] = 0
            continue
        base = max(0, int(sec_rem_raw.get(str(sid), dur)))
        if status == "in_progress" and active_sid == sid:
            dt_sec = parse_utc_iso(att.get("section_started_at_utc"))
            dt_res = parse_utc_iso(att.get("last_resumed_at_utc"))
            dt_start = parse_utc_iso(att.get("started_at_utc"))
            candidates = [d for d in (dt_sec, dt_res) if d is not None]
            ref_dt = max(candidates) if candidates else dt_start
            elapsed = max(0, int((now - ref_dt).total_seconds())) if ref_dt else 0
            result[sid] = max(0, base - elapsed)
        else:
            result[sid] = base
    return result


def _build_enriched_sections(att: Dict[str, Any], snapshot: Dict[str, Any]) -> List[Dict[str, Any]]:
    sections = snapshot.get("sections") or []
    submitted_set = _get_submitted_section_set(att, sections)
    rem_map = _compute_section_remaining_map(att, snapshot)
    out: List[Dict[str, Any]] = []
    for s in sections:
        sid = int(s["id"])
        out.append({
            "id": sid,
            "name": str(s.get("name") or ""),
            "title": str(s.get("name") or s.get("title") or ""),
            "subject": str(s.get("subject") or ""),
            "section_order": int(s.get("section_order") or 1),
            "parent_section_id": int(s["parent_section_id"]) if s.get("parent_section_id") is not None else None,
            "part_label": str(s.get("part_label") or ""),
            "duration_sec": int(s.get("duration_sec") or 0),
            "is_bilingual": bool(1 if s.get("is_bilingual") is None else int(s["is_bilingual"])),
            "is_submitted": sid in submitted_set,
            "remaining_sec": rem_map.get(sid),
            "question_count": int(s.get("question_count") or 0),
        })
    return out


def _enforce_active_section_timeout_locked(
    conn: Any,
    att: Dict[str, Any],
    snapshot: Dict[str, Any],
) -> Dict[str, Any]:
    """If the active timed section has reached 0s, lock it and advance to the next unlocked section."""
    if str(att.get("status") or "") != "in_progress" or att.get("active_section_id") is None:
        return att
    sections = snapshot.get("sections") or []
    if not sections:
        return att
    active_sid = int(att["active_section_id"])
    rem_map = _compute_section_remaining_map(att, snapshot)
    rem = rem_map.get(active_sid)
    if rem is None or rem > 0:
        return att

    now_iso = utc_now_iso()
    submitted_set = _get_submitted_section_set(att, sections)
    submitted_set.add(active_sid)
    # Lock children if parent timed out; lock parent if all children are now submitted
    for s in sections:
        if s.get("parent_section_id") is not None and int(s["parent_section_id"]) == active_sid:
            submitted_set.add(int(s["id"]))
    for s in sections:
        if s.get("parent_section_id") is None:
            pid = int(s["id"])
            kids = [int(c["id"]) for c in sections if c.get("parent_section_id") is not None and int(c["parent_section_id"]) == pid]
            if kids and all(k in submitted_set for k in kids):
                submitted_set.add(pid)

    sec_rem = safe_json_loads(att.get("section_remaining_json"), {})
    if not isinstance(sec_rem, dict):
        sec_rem = {}
    for sid in submitted_set:
        sec_rem[str(sid)] = 0

    exec_sections = _get_ordered_executable_sections(sections)
    next_sec = next((s for s in exec_sections if int(s["id"]) not in submitted_set), None)
    next_sid = int(next_sec["id"]) if next_sec else None
    if next_sec and int(next_sec.get("duration_sec") or 0) > 0 and str(next_sid) not in sec_rem:
        sec_rem[str(next_sid)] = int(next_sec["duration_sec"])

    conn.execute(
        """
        UPDATE mock_test_attempts
        SET submitted_sections_json = ?, active_section_id = ?, section_remaining_json = ?,
            section_started_at_utc = ?, updated_at_utc = ?
        WHERE id = ?
        """,
        (
            json.dumps(sorted(submitted_set)),
            next_sid,
            json.dumps(sec_rem),
            now_iso,
            now_iso,
            int(att["id"]),
        ),
    )
    _log_event(conn, int(att["id"]), "section_timeout", None, {"section_id": active_sid, "next_section_id": next_sid})
    reloaded = conn.execute("SELECT * FROM mock_test_attempts WHERE id = ?", (int(att["id"]),)).fetchone()
    return dict(reloaded) if reloaded else att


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
    since_resume = max(0.0, (utc_now() - last_resumed).total_seconds())
    import math
    charged = int(math.ceil(since_resume)) if since_resume > 0.05 else 0
    rem = max(0, base_rem - charged)
    elapsed = min(total_duration, max(0, total_duration - rem))
    return rem, elapsed


def _build_sanitized_questions_for_client(snapshot: Dict[str, Any], q_order: List[int], opt_orders: Dict[str, List[str]]) -> List[Dict[str, Any]]:
    """
    Build student-facing question list WITHOUT correct answers or explanations.
    Guarantees answers and solution figures are NEVER leaked to browser/API before submission.
    """
    q_map = {int(q["id"]): q for q in (snapshot.get("questions") or [])}
    out: List[Dict[str, Any]] = []
    for idx, qid in enumerate(q_order, start=1):
        q = q_map.get(int(qid))
        if not q:
            continue
        clean_figs: List[Dict[str, Any]] = []
        opt_figs_map: Dict[str, List[Dict[str, Any]]] = {}
        for f in (q.get("figures") or []):
            if not isinstance(f, dict):
                continue
            role = str(f.get("figure_role") or "question").strip().lower()
            if role in ("solution", "explanation"):
                continue
            cap_en = str(f.get("caption_en") or "")
            cap_hi = str(f.get("caption_hi") or "")
            opt_k = str(f.get("option_key") or "").strip().upper()
            fig_entry = {
                "id": f.get("id"),
                "figure_role": role,
                "option_key": opt_k,
                "image_url": str(f.get("image_url") or ""),
                "caption": str(f.get("caption") or cap_en or cap_hi),
                "caption_en": cap_en,
                "caption_hi": cap_hi,
                "mime_type": str(f.get("mime_type") or ""),
            }
            clean_figs.append(fig_entry)
            if role == "option" and opt_k and fig_entry["image_url"]:
                opt_figs_map.setdefault(opt_k, []).append(fig_entry)

        opt_map = {o["option_key"]: o for o in (q.get("options") or [])}
        order_keys = opt_orders.get(str(qid)) or [o["option_key"] for o in (q.get("options") or [])]
        clean_opts = []
        for ok in order_keys:
            o = opt_map.get(ok)
            if not o:
                continue
            ok_upper = str(o["option_key"]).strip().upper()
            o_figs = opt_figs_map.get(ok_upper, [])
            img_u = str(o.get("image_url") or "").strip() or (o_figs[0]["image_url"] if o_figs else "")
            clean_opts.append({
                "option_key": o["option_key"],
                "option_text_en": o.get("option_text_en", ""),
                "option_text_hi": o.get("option_text_hi", ""),
                "image_url": img_u,
                "figures": o_figs,
            })
        out.append({
            "index": idx - 1,
            "number": idx,
            "question_id": int(q["id"]),
            "section_id": q.get("section_id"),
            "question_type": q.get("question_type", "single_mcq"),
            "question_text_en": q.get("question_text_en", ""),
            "question_text_hi": q.get("question_text_hi", ""),
            "direction_text_en": q.get("direction_text_en", ""),
            "direction_text_hi": q.get("direction_text_hi", ""),
            "subject": q.get("subject", "General"),
            "topic": q.get("topic", ""),
            "chapter": q.get("chapter", ""),
            "difficulty": q.get("difficulty", "medium"),
            "pos_marks": float(q.get("effective_pos_marks", 4.0)),
            "neg_marks": float(q.get("effective_neg_marks", 1.0)),
            "time_limit_sec": int(q.get("effective_time_limit_sec") or 0),
            "image_url": q.get("image_url", ""),
            "passage_text": q.get("passage_text", ""),
            "passage_text_hi": q.get("passage_text_hi", ""),
            "assertion_text": q.get("assertion_text", ""),
            "reason_text": q.get("reason_text", ""),
            "table_en_json": q.get("table_en_json", ""),
            "table_hi_json": q.get("table_hi_json", ""),
            "tables": q.get("tables") or [],
            "figures": clean_figs,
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

    is_manager = user_role in ("admin", "teacher") and not is_guest_access
    if test["status"] != "published" and not is_manager:
        return None, "This mock test is not currently published.", 403
    if (is_guest_access or user_role == "guest") and int(test.get("allow_guest") or 0) != 1:
        return None, "Guest access is not enabled for this mock test.", 403
    if not is_manager and user_role == "student":
        elig_classes = [str(x).strip().lower() for x in (safe_json_loads(test.get("eligible_classes_json"), []) or []) if str(x).strip()]
        elig_batches = [str(x).strip().lower() for x in (safe_json_loads(test.get("eligible_batches_json"), []) or []) if str(x).strip()]
        if elig_classes or elig_batches:
            from app.database.schema import get_db_connection as _get_main_db
            mc = _get_main_db()
            try:
                srow = mc.execute("SELECT school_class, batch, status FROM students WHERE id = ?", (int(user_id),)).fetchone()
            finally:
                mc.close()
            if not srow or str(srow["status"] or "Active") != "Active":
                return None, "Student account is not active.", 403
            stu_cls = str(srow["school_class"] or "").strip().lower()
            stu_bch = str(srow["batch"] or "").strip().lower()
            if elig_classes and stu_cls not in elig_classes:
                return None, "This mock test is not open to your class.", 403
            if elig_batches and stu_bch not in elig_batches:
                return None, "This mock test is not open to your batch.", 403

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
        # Automatically purge expired (>=7d) unfinished guest attempts before checking open/done attempts
        from exam_system.database.migrations import purge_expired_guest_paused_attempts_conn
        purge_expired_guest_paused_attempts_conn(conn, max_age_days=7)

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
            "instructions_hi": str(test.get("instructions_hi") or ""),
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
            "ui_mode": str(test.get("ui_mode") or "standard"),
            "strict_section_order": int(test.get("strict_section_order") or 0),
            "has_sections": int(test.get("has_sections") or (1 if test.get("sections") else 0)),
            "syllabus_json": str(test.get("syllabus_json") or ""),
            "ends_at_utc": test.get("ends_at_utc", ""),
            "sections": test.get("sections") or [],
            "questions": questions,
        }

        sec_remaining = {str(s["id"]): int(s.get("duration_sec") or 0) for s in (test.get("sections") or []) if int(s.get("duration_sec") or 0) > 0}
        exec_sections = _get_ordered_executable_sections(test.get("sections") or [])
        initial_active_section_id: Optional[int] = (
            int(exec_sections[0]["id"])
            if exec_sections
            else (int(questions[0]["section_id"]) if questions and questions[0].get("section_id") is not None else None)
        )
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
                submitted_sections_json, active_section_id, section_started_at_utc,
                started_at_utc, last_resumed_at_utc, paused_at_utc, submitted_at_utc,
                server_deadline_utc, total_paused_sec, remaining_sec_at_pause, elapsed_sec,
                created_at_utc, updated_at_utc
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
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
                "[]", initial_active_section_id, now_iso,
                now_iso, now_iso, None, "",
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
            "text_answer": str(r["text_answer"] or ""),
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

    bookmarked_question_ids: List[int] = []
    try:
        bm_rows = conn.execute(
            """
            SELECT question_id FROM mock_test_bookmarks
            WHERE user_role = ? AND user_id = ? AND test_id = ?
            ORDER BY id ASC
            """,
            (str(att["user_role"]), int(att["user_id"]), int(att["test_id"])),
        ).fetchall()
        bookmarked_question_ids = [int(r["question_id"]) for r in bm_rows]
    except Exception:
        bookmarked_question_ids = []

    enriched_sections = _build_enriched_sections(att, snapshot)
    submitted_sections = sorted(_get_submitted_section_set(att, snapshot.get("sections") or []))
    active_section_id = int(att["active_section_id"]) if att.get("active_section_id") is not None else None
    ui_mode = str(snapshot.get("ui_mode") or "standard")
    strict_section_order = bool(snapshot.get("strict_section_order", 0))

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
        "ui_mode": ui_mode,
        "strict_section_order": strict_section_order,
        "sections": enriched_sections,
        "submitted_sections": submitted_sections,
        "active_section_id": active_section_id,
        "bookmarked_question_ids": bookmarked_question_ids,
        "test": {
            "id": int(snapshot.get("test_id") or att["test_id"]),
            "title": snapshot.get("title", ""),
            "description": snapshot.get("description", ""),
            "instructions": snapshot.get("instructions", ""),
            "instructions_hi": snapshot.get("instructions_hi", ""),
            "subject": snapshot.get("subject", ""),
            "test_type": snapshot.get("test_type", "full_length"),
            "ui_mode": ui_mode,
            "strict_section_order": strict_section_order,
            "allow_pause": bool(snapshot.get("allow_pause", 1)),
            "allow_resume": bool(snapshot.get("allow_resume", 1)),
            "per_question_time_limit_sec": int(snapshot.get("per_question_time_limit_sec") or 0),
            "negative_marking_enabled": bool(snapshot.get("negative_marking_enabled", 1)),
            "default_pos_marks": float(snapshot.get("default_pos_marks") or 4.0),
            "default_neg_marks": float(snapshot.get("default_neg_marks") or 1.0),
            "sections": enriched_sections,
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
        if _purge_and_check_target_expired(conn, attempt_uid, max_age_days=7):
            return {"expired": True}, "Paused guest test expired after 7 days and was removed.", 410
        att, err, code = _verify_attempt_owner(conn, attempt_uid, user_role, user_id)
        if err or not att:
            return None, err, code
        snapshot = safe_json_loads(att["test_snapshot_json"], {})
        rem_sec, _ = _compute_server_remaining_sec(att)
        if att["status"] == "in_progress" and rem_sec <= 0 and int(snapshot.get("auto_submit_on_timeout", 1)) == 1:
            _finalize_attempt_locked(conn, att, auto_submitted=True)
        elif att["status"] == "in_progress":
            att = _enforce_active_section_timeout_locked(conn, att, snapshot)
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
        # Never allow client to reduce elapsed time below authoritative server wall-clock
        delta = max(server_delta, min(int(client_delta_sec), server_delta + 5, 3600))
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
        if att["active_tab_token"] and tab_token != att["active_tab_token"]:
            _log_event(conn, int(att["id"]), "tab_conflict", question_id)
            return None, "Another browser tab is active for this attempt.", 409

        snapshot = safe_json_loads(att["test_snapshot_json"], {})
        ends_dt = parse_utc_iso(snapshot.get("ends_at_utc"))
        if ends_dt and utc_now() > ends_dt and att.get("user_role") not in ("admin", "teacher"):
            res = _finalize_attempt_locked(conn, att, auto_submitted=True)
            return {"auto_submitted": True, "result": res}, "This test window has closed.", 409
        rem_sec, _ = _compute_server_remaining_sec(att)
        if rem_sec <= 0:
            if int(snapshot.get("auto_submit_on_timeout", 1)) == 1:
                res = _finalize_attempt_locked(conn, att, auto_submitted=True)
                return {"auto_submitted": True, "result": res}, None, 200
            return None, "Time has expired for this attempt.", 409

        q_map = {int(q["id"]): q for q in (snapshot.get("questions") or [])}
        if int(question_id) not in q_map:
            return None, "Question does not belong to this attempt.", 400

        att = _enforce_active_section_timeout_locked(conn, att, snapshot)
        target_q = q_map[int(question_id)]
        locked, lock_msg = _is_section_locked(target_q.get("section_id"), att, snapshot)
        if locked:
            return None, lock_msg, 409

        # In non-strict mode, switching unlocked sections snapshots the old section's live remaining time
        now_iso = utc_now_iso()
        new_sec_id = int(target_q["section_id"]) if target_q.get("section_id") is not None else None
        old_sec_id = int(att["active_section_id"]) if att.get("active_section_id") is not None else None
        if new_sec_id is not None and new_sec_id != old_sec_id:
            sec_rem = safe_json_loads(att.get("section_remaining_json"), {})
            if not isinstance(sec_rem, dict):
                sec_rem = {}
            rem_map = _compute_section_remaining_map(att, snapshot)
            if old_sec_id is not None and rem_map.get(old_sec_id) is not None:
                sec_rem[str(old_sec_id)] = int(rem_map[old_sec_id] or 0)
            conn.execute(
                """
                UPDATE mock_test_attempts
                SET active_section_id = ?, section_remaining_json = ?, section_started_at_utc = ?, updated_at_utc = ?
                WHERE id = ?
                """,
                (new_sec_id, json.dumps(sec_rem), now_iso, now_iso, int(att["id"])),
            )

        # Close out timing on previous question if provided
        if previous_question_id and int(previous_question_id) in q_map and int(previous_question_id) != int(question_id):
            prev_lim = int(q_map[int(previous_question_id)].get("effective_time_limit_sec") or 0)
            _accumulate_visit_time_locked(conn, int(att["id"]), int(previous_question_id), previous_delta_sec, prev_lim)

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
            txt = str(ans["text_answer"] or "").strip()
            eff_sel = sel if sel else ([txt] if txt else [])
            new_st = compute_question_status(True, eff_sel, bool(ans["is_marked_for_review"]))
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
    selected_option: Optional[str] = None,
    numeric_answer: Optional[Any] = None,
    text_answer: Optional[str] = None,
    is_marked_for_review: Optional[Any] = None,
    clear_response: bool = False,
    time_spent_delta_sec: Optional[int] = None,
    current_question_index: Optional[int] = None,
    tab_token: str = "",
) -> Tuple[Optional[Dict[str, Any]], Optional[str], int]:
    if selected_options is None and selected_option is not None:
        raw_so = str(selected_option).strip()
        selected_options = [raw_so] if raw_so else []
    if text_answer is None and numeric_answer is not None:
        text_answer = str(numeric_answer).strip()
    parsed_mark = _parse_optional_bool(is_marked_for_review)

    with db_transaction(immediate=True) as conn:
        att, err, code = _verify_attempt_owner(conn, attempt_uid, user_role, user_id)
        if err or not att:
            return None, err, code
        if att["status"] != "in_progress":
            return None, f"Cannot save answer while attempt is '{att['status']}'.", 409
        if att["active_tab_token"] and tab_token != att["active_tab_token"]:
            _log_event(conn, int(att["id"]), "tab_conflict", question_id)
            return None, "Another browser tab is active for this attempt.", 409

        snapshot = safe_json_loads(att["test_snapshot_json"], {})
        ends_dt = parse_utc_iso(snapshot.get("ends_at_utc"))
        if ends_dt and utc_now() > ends_dt and att.get("user_role") not in ("admin", "teacher"):
            res = _finalize_attempt_locked(conn, att, auto_submitted=True)
            return {"auto_submitted": True, "result": res}, "This test window has closed.", 409
        rem_sec, _ = _compute_server_remaining_sec(att)
        if rem_sec <= 0:
            if int(snapshot.get("auto_submit_on_timeout", 1)) == 1:
                res = _finalize_attempt_locked(conn, att, auto_submitted=True)
                return {"auto_submitted": True, "result": res}, None, 200
            return None, "Time has expired for this attempt.", 409

        q_map = {int(q["id"]): q for q in (snapshot.get("questions") or [])}
        q = q_map.get(int(question_id))
        if not q:
            return None, "Question does not belong to this attempt.", 400

        att = _enforce_active_section_timeout_locked(conn, att, snapshot)
        locked, lock_msg = _is_section_locked(q.get("section_id"), att, snapshot)
        if locked:
            return None, lock_msg, 409

        q_limit = int(q.get("effective_time_limit_sec") or 0)
        visit_info = _accumulate_visit_time_locked(conn, int(att["id"]), int(question_id), time_spent_delta_sec, q_limit)
        if visit_info["is_time_expired"] and (selected_options is not None or text_answer is not None or clear_response):
            _log_event(conn, int(att["id"]), "question_timeout", question_id, {"limit": q_limit})
            return None, f"Per-question time limit ({q_limit}s) has expired for this question.", 409

        ans_row = conn.execute(
            "SELECT * FROM mock_test_answers WHERE attempt_id = ? AND question_id = ?",
            (int(att["id"]), int(question_id)),
        ).fetchone()
        if not ans_row:
            return None, "Answer slot not found.", 404

        cur_sel = safe_json_loads(ans_row["selected_options_json"], [])
        cur_txt = str(ans_row["text_answer"] or "").strip()
        cur_marked = bool(ans_row["is_marked_for_review"])

        valid_opt_keys = {o["option_key"] for o in (q.get("options") or [])}
        if clear_response:
            new_sel: List[str] = []
            new_txt = ""
        else:
            if selected_options is not None:
                cleaned = sorted({str(k).strip().upper() for k in selected_options if str(k).strip().upper() in valid_opt_keys})
                if q.get("question_type") == "single_mcq" and len(cleaned) > 1:
                    cleaned = [cleaned[-1]]
                new_sel = cleaned
            else:
                new_sel = cur_sel
            if text_answer is not None:
                new_txt = str(text_answer).strip()[:200]
            else:
                new_txt = cur_txt

        new_marked = parsed_mark if parsed_mark is not None else cur_marked
        eff_answer_tokens = new_sel if new_sel else ([new_txt] if new_txt else [])
        had_prev_answer = bool(cur_sel or cur_txt)
        new_status = compute_question_status(True, eff_answer_tokens, new_marked)
        now_iso = utc_now_iso()

        # Record time_before_first_answer_sec on first non-empty answer
        if eff_answer_tokens and not had_prev_answer:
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
            SET selected_options_json = ?, text_answer = ?, status = ?, is_marked_for_review = ?,
                is_visited = 1, answered_at_utc = CASE WHEN ? != '' THEN ? ELSE answered_at_utc END,
                updated_at_utc = ?
            WHERE id = ?
            """,
            (
                json.dumps(new_sel),
                new_txt,
                new_status,
                1 if new_marked else 0,
                now_iso if eff_answer_tokens else "",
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

        ev_type = (
            "clear"
            if clear_response
            else ("mark_review" if parsed_mark is not None and selected_options is None and text_answer is None else "answer")
        )
        _log_event(conn, int(att["id"]), ev_type, question_id, {"status": new_status, "selected": new_sel, "text_answer": new_txt})

        return {
            "question_id": int(question_id),
            "selected_options": new_sel,
            "text_answer": new_txt,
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
            return {
                "attempt_uid": attempt_uid,
                "status": "paused",
                "remaining_sec": int(att["remaining_sec_at_pause"] or 0),
                "paused_at_utc": att.get("paused_at_utc"),
            }, None, 200
        if att["status"] != "in_progress":
            return None, f"Cannot pause attempt in status '{att['status']}'.", 409
        if att["active_tab_token"] and tab_token != att["active_tab_token"]:
            return None, "Another browser tab is active for this attempt.", 409

        rem_sec, elapsed_sec = _compute_server_remaining_sec(att)
        if rem_sec <= 0 and int(snapshot.get("auto_submit_on_timeout", 1)) == 1:
            res = _finalize_attempt_locked(conn, att, auto_submitted=True)
            return {"auto_submitted": True, "result": res}, None, 200

        if current_question_id:
            q_map = {int(q["id"]): q for q in (snapshot.get("questions") or [])}
            q_lim = int((q_map.get(int(current_question_id)) or {}).get("effective_time_limit_sec") or 0)
            _accumulate_visit_time_locked(conn, int(att["id"]), int(current_question_id), time_spent_delta_sec, q_lim)

        # Snapshot active section's live remaining time into section_remaining_json
        sec_rem = safe_json_loads(att.get("section_remaining_json"), {})
        if not isinstance(sec_rem, dict):
            sec_rem = {}
        rem_map = _compute_section_remaining_map(att, snapshot)
        active_sid = int(att["active_section_id"]) if att.get("active_section_id") is not None else None
        if active_sid is not None and rem_map.get(active_sid) is not None:
            sec_rem[str(active_sid)] = int(rem_map[active_sid] or 0)

        now_iso = utc_now_iso()
        cur_idx = int(current_question_index) if current_question_index is not None else int(att["current_question_index"] or 0)
        conn.execute(
            """
            UPDATE mock_test_attempts
            SET status = 'paused', paused_at_utc = ?, remaining_sec_at_pause = ?,
                section_remaining_json = ?, elapsed_sec = ?, current_question_index = ?, updated_at_utc = ?
            WHERE id = ?
            """,
            (now_iso, rem_sec, json.dumps(sec_rem), elapsed_sec, cur_idx, now_iso, int(att["id"])),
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
        if _purge_and_check_target_expired(conn, attempt_uid, max_age_days=7):
            return {"expired": True}, "Paused guest test expired after 7 days and was removed.", 410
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
                SET status = 'in_progress', paused_at_utc = NULL,
                    last_resumed_at_utc = ?, section_started_at_utc = ?, server_deadline_utc = ?,
                    total_paused_sec = total_paused_sec + ?, active_tab_token = ?, updated_at_utc = ?
                WHERE id = ?
                """,
                (now_iso, now_iso, new_deadline, paused_delta, new_tab_token, now_iso, int(att["id"])),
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
                "UPDATE mock_test_attempts SET paused_at_utc = NULL, active_tab_token = ?, updated_at_utc = ? WHERE id = ?",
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
        txt_ans = str((ans or {}).get("text_answer") or "").strip()
        q_type = str(q.get("question_type") or "single_mcq").strip().lower()
        t_sec = int((vis_rows.get(qid) or {}).get("total_time_sec") or 0)

        if q_type in ("numerical", "integer", "fill_blank") and not correct_keys:
            expected_num = str(q.get("numeric_answer") or "").strip()
            tol = abs(float(q.get("numeric_tolerance") or 0.0))
            if not txt_ans:
                unattempted_cnt += 1
                is_corr_val: Optional[bool] = None
                marks = 0.0
                db_corr = None
            else:
                matched = False
                if expected_num:
                    if q_type in ("numerical", "integer"):
                        try:
                            matched = abs(float(txt_ans) - float(expected_num)) <= tol + 1e-9
                        except Exception:
                            matched = txt_ans.lower() == expected_num.lower()
                    else:
                        matched = txt_ans.lower() == expected_num.lower()
                if matched:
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
        elif not selected:
            unattempted_cnt += 1
            is_corr_val = None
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
        SET status = ?, paused_at_utc = NULL, submitted_at_utc = ?, elapsed_sec = ?,
            remaining_sec_at_pause = 0, updated_at_utc = ?
        WHERE id = ?
        """,
        (final_status, now_iso, elapsed_sec, now_iso, attempt_id),
    )

    conn.execute(
        """
        INSERT OR REPLACE INTO mock_test_results (
            attempt_id, test_id, user_role, user_id,
            total_questions, attempted_count,
            total_score, max_marks, percentage, passed,
            correct_count, incorrect_count, unattempted_count,
            accuracy_pct, positive_marks_total, negative_marks_total,
            time_taken_sec, avg_time_per_question_sec,
            subject_breakdown_json, topic_breakdown_json,
            difficulty_breakdown_json, section_breakdown_json,
            computed_at_utc
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            attempt_id, int(att["test_id"]), att["user_role"], int(att["user_id"]),
            len(questions), attempted,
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
        if att["active_tab_token"] and tab_token != att["active_tab_token"]:
            return None, "Another browser tab is active for this attempt.", 409
        res = _finalize_attempt_locked(conn, att, auto_submitted=auto_submitted)
        return res, None, 200


def submit_section(
    attempt_uid: str,
    section_id: int,
    actor_role: str,
    actor_id: int,
    *,
    tab_token: str = "",
    guest_session_uid: str = "",
) -> Tuple[Optional[Dict[str, Any]], Optional[str], int]:
    """Lock a section (and its child sub-sections) and advance `active_section_id` to the next unlocked section."""
    with db_transaction(immediate=True) as conn:
        if _purge_and_check_target_expired(conn, attempt_uid, max_age_days=7):
            return {"expired": True}, "Paused guest test expired after 7 days and was removed.", 410
        att, err, code = _verify_attempt_owner(conn, attempt_uid, actor_role, actor_id)
        if err or not att:
            return None, err, code
        if guest_session_uid and att.get("guest_session_uid") and str(att["guest_session_uid"]) != str(guest_session_uid):
            return None, "Unauthorized guest session for this attempt.", 403
        if att["status"] != "in_progress":
            return None, f"Cannot submit section while attempt is '{att['status']}'.", 409
        if att["active_tab_token"] and tab_token != att["active_tab_token"]:
            return None, "Another browser tab is active for this attempt.", 409

        snapshot = safe_json_loads(att["test_snapshot_json"], {})
        sections = snapshot.get("sections") or []
        sec_by_id = {int(s["id"]): s for s in sections if s.get("id") is not None}
        sid = int(section_id)
        if sid not in sec_by_id:
            return None, "Section does not belong to this attempt.", 400

        submitted_set = _get_submitted_section_set(att, sections)
        if sid in submitted_set:
            return None, "Section has already been submitted.", 409
        if int(snapshot.get("strict_section_order") or 0) == 1:
            active_sid_now = int(att["active_section_id"]) if att.get("active_section_id") is not None else None
            active_parent = None
            if active_sid_now is not None and active_sid_now in sec_by_id:
                p = sec_by_id[active_sid_now].get("parent_section_id")
                active_parent = int(p) if p is not None else None
            if active_sid_now is not None and sid not in (active_sid_now, active_parent):
                return None, "Sections must be submitted strictly in order.", 409

        # Lock this section + any child sub-sections
        newly_locked = {sid}
        for s in sections:
            if s.get("parent_section_id") is not None and int(s["parent_section_id"]) == sid:
                newly_locked.add(int(s["id"]))
        submitted_set |= newly_locked

        # If all children of a parent section are now submitted, mark the parent submitted too
        for s in sections:
            if s.get("parent_section_id") is None:
                pid = int(s["id"])
                kids = [
                    int(c["id"])
                    for c in sections
                    if c.get("parent_section_id") is not None and int(c["parent_section_id"]) == pid
                ]
                if kids and all(k in submitted_set for k in kids):
                    submitted_set.add(pid)

        sec_rem = safe_json_loads(att.get("section_remaining_json"), {})
        if not isinstance(sec_rem, dict):
            sec_rem = {}
        rem_map = _compute_section_remaining_map(att, snapshot)
        # Preserve live remaining seconds of any OTHER unlocked timed section
        old_active = int(att["active_section_id"]) if att.get("active_section_id") is not None else None
        if old_active is not None and old_active not in submitted_set and rem_map.get(old_active) is not None:
            sec_rem[str(old_active)] = int(rem_map[old_active] or 0)
        for locked_id in submitted_set:
            sec_rem[str(locked_id)] = 0

        exec_sections = _get_ordered_executable_sections(sections)
        next_sec = next((s for s in exec_sections if int(s["id"]) not in submitted_set), None)
        next_sid = int(next_sec["id"]) if next_sec else None
        if next_sec and int(next_sec.get("duration_sec") or 0) > 0 and str(next_sid) not in sec_rem:
            sec_rem[str(next_sid)] = int(next_sec["duration_sec"])

        q_order = safe_json_loads(att["question_order_json"], [])
        q_map = {int(q["id"]): q for q in (snapshot.get("questions") or [])}
        now_iso = utc_now_iso()
        next_q_idx = int(att.get("current_question_index") or 0)
        next_sec_idx = int(att.get("current_section_index") or 0)
        if next_sec is not None:
            for e_idx, es in enumerate(exec_sections):
                if int(es["id"]) == next_sid:
                    next_sec_idx = e_idx
                    break
            for q_idx, qid in enumerate(q_order):
                qobj = q_map.get(int(qid))
                if qobj and qobj.get("section_id") is not None and int(qobj["section_id"]) == next_sid:
                    next_q_idx = q_idx
                    # Mark first question of next section visited if still not_visited
                    ans_r = conn.execute(
                        "SELECT id, is_visited, selected_options_json, text_answer, is_marked_for_review FROM mock_test_answers WHERE attempt_id = ? AND question_id = ?",
                        (int(att["id"]), int(qid)),
                    ).fetchone()
                    if ans_r and not int(ans_r["is_visited"] or 0):
                        sel = safe_json_loads(ans_r["selected_options_json"], [])
                        txt = str(ans_r["text_answer"] or "").strip()
                        eff = sel if sel else ([txt] if txt else [])
                        nst = compute_question_status(True, eff, bool(ans_r["is_marked_for_review"]))
                        conn.execute(
                            "UPDATE mock_test_answers SET is_visited = 1, status = ?, updated_at_utc = ? WHERE id = ?",
                            (nst, now_iso, int(ans_r["id"])),
                        )
                    break

        conn.execute(
            """
            UPDATE mock_test_attempts
            SET submitted_sections_json = ?, active_section_id = ?, section_remaining_json = ?,
                section_started_at_utc = ?, current_section_index = ?, current_question_index = ?,
                updated_at_utc = ?
            WHERE id = ?
            """,
            (
                json.dumps(sorted(submitted_set)),
                next_sid,
                json.dumps(sec_rem),
                now_iso,
                next_sec_idx,
                next_q_idx,
                now_iso,
                int(att["id"]),
            ),
        )

        # Build section summary from mock_test_answers
        sec_qids = [
            int(q["id"])
            for q in (snapshot.get("questions") or [])
            if q.get("section_id") is not None and int(q["section_id"]) in newly_locked
        ]
        attempted_cnt = 0
        marked_cnt = 0
        if sec_qids:
            ph = ",".join("?" for _ in sec_qids)
            arows = conn.execute(
                f"SELECT selected_options_json, text_answer, is_marked_for_review FROM mock_test_answers WHERE attempt_id = ? AND question_id IN ({ph})",  # nosec B608
                [int(att["id"]), *sec_qids],
            ).fetchall()
            for ar in arows:
                sel = safe_json_loads(ar["selected_options_json"], [])
                txt = str(ar["text_answer"] or "").strip()
                if sel or txt:
                    attempted_cnt += 1
                if int(ar["is_marked_for_review"] or 0) == 1:
                    marked_cnt += 1
        total_sec_q = len(sec_qids)
        section_summary = {
            "section_id": sid,
            "section_name": str(sec_by_id[sid].get("name") or ""),
            "total": total_sec_q,
            "attempted": attempted_cnt,
            "unattempted": max(0, total_sec_q - attempted_cnt),
            "marked": marked_cnt,
        }

        _log_event(conn, int(att["id"]), "section_submitted", None, {"section_id": sid, "next_section_id": next_sid})
        updated_att = dict(conn.execute("SELECT * FROM mock_test_attempts WHERE id = ?", (int(att["id"]),)).fetchone())
        rem_sec, _ = _compute_server_remaining_sec(updated_att)
        enriched_sections = _build_enriched_sections(updated_att, snapshot)
        active_sec_rem = next((s["remaining_sec"] for s in enriched_sections if s["id"] == next_sid), None)

        return {
            "attempt_uid": attempt_uid,
            "submitted_section_id": sid,
            "submitted_sections": sorted(submitted_set),
            "active_section_id": next_sid,
            "all_sections_submitted": next_sid is None,
            "remaining_sec": rem_sec,
            "active_section_remaining_sec": active_sec_rem,
            "current_question_index": next_q_idx,
            "section_summary": section_summary,
            "sections": enriched_sections,
        }, None, 200


def toggle_bookmark(
    attempt_uid: str,
    question_id: int,
    user_role: str,
    user_id: int,
    *,
    bookmarked: Optional[Any] = None,
    guest_session_uid: str = "",
) -> Tuple[Optional[Dict[str, Any]], Optional[str], int]:
    """Persist or remove a question bookmark for a student or guest (works on active, paused, and submitted attempts)."""
    want_opt = _parse_optional_bool(bookmarked)
    with db_transaction(immediate=True) as conn:
        att, err, code = _verify_attempt_owner(conn, attempt_uid, user_role, user_id)
        if err or not att:
            return None, err, code
        snapshot = safe_json_loads(att["test_snapshot_json"], {})
        q_ids = {int(q["id"]) for q in (snapshot.get("questions") or [])}
        qid = int(question_id)
        if qid not in q_ids:
            return None, "Question does not belong to this attempt.", 400

        tid = int(att["test_id"])
        existing = conn.execute(
            "SELECT id FROM mock_test_bookmarks WHERE user_role = ? AND user_id = ? AND test_id = ? AND question_id = ?",
            (str(user_role), int(user_id), tid, qid),
        ).fetchone()
        want_bm = (existing is None) if want_opt is None else bool(want_opt)
        eff_guest_uid = str(guest_session_uid or att.get("guest_session_uid") or "")[:120]
        guest_sid_int = int(user_id) if str(user_role) == "guest" else None

        if want_bm:
            conn.execute(
                """
                INSERT OR REPLACE INTO mock_test_bookmarks (
                    user_role, user_id, guest_session_id, guest_session_uid,
                    test_id, question_id, attempt_id, created_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (str(user_role), int(user_id), guest_sid_int, eff_guest_uid, tid, qid, int(att["id"]), utc_now_iso()),
            )
        else:
            conn.execute(
                "DELETE FROM mock_test_bookmarks WHERE user_role = ? AND user_id = ? AND test_id = ? AND question_id = ?",
                (str(user_role), int(user_id), tid, qid),
            )

        bm_rows = conn.execute(
            "SELECT question_id FROM mock_test_bookmarks WHERE user_role = ? AND user_id = ? AND test_id = ? ORDER BY id ASC",
            (str(user_role), int(user_id), tid),
        ).fetchall()
        updated_ids = [int(r["question_id"]) for r in bm_rows]
        return {
            "question_id": qid,
            "bookmarked": want_bm,
            "bookmarked_question_ids": updated_ids,
        }, None, 200


def list_bookmarks(
    user_role: str,
    user_id: int,
    *,
    test_id: Optional[int] = None,
    guest_session_uid: str = "",
) -> List[Dict[str, Any]]:
    """Return enriched bookmarked questions for a student or guest candidate."""
    conn = get_db_connection()
    try:
        where = ["b.user_role = ?", "b.user_id = ?"]
        params: List[Any] = [str(user_role), int(user_id)]
        if test_id is not None:
            where.append("b.test_id = ?")
            params.append(int(test_id))
        if guest_session_uid and str(user_role) == "guest":
            where.append("(b.guest_session_uid = '' OR b.guest_session_uid = ?)")
            params.append(str(guest_session_uid))
        rows = conn.execute(
            f"""
            SELECT b.id, b.test_id, b.question_id, b.attempt_id, b.created_at_utc,
                   mt.title AS test_title,
                   q.question_text_en, q.question_text_hi, q.subject, q.topic, q.difficulty
            FROM mock_test_bookmarks b
            JOIN mock_questions q ON q.id = b.question_id
            JOIN mock_tests mt ON mt.id = b.test_id
            WHERE {' AND '.join(where)}
            ORDER BY b.created_at_utc DESC, b.id DESC
            """,  # nosec B608
            params,
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def report_question(
    attempt_uid: str,
    question_id: int,
    reason: str,
    user_role: str,
    user_id: int,
    *,
    reporter_name: str = "",
    error_category: str = "question_error",
    route_path: str = "",
) -> Tuple[bool, str, int]:
    """Record a candidate-submitted issue report for a question (100% backward compatible with 5-arg call)."""
    clean_reason = " ".join(str(reason or "").strip().split())[:500]
    if not clean_reason:
        return False, "Please describe the issue with this question.", 400
    clean_cat = str(error_category or "question_error").strip().lower()
    if clean_cat not in VALID_ERROR_CATEGORIES:
        clean_cat = "question_error"
    now_iso = utc_now_iso()
    with db_transaction(immediate=True) as conn:
        att, err, code = _verify_attempt_owner(conn, attempt_uid, user_role, user_id)
        if err or not att:
            return False, err or "Attempt not found.", code
        eff_name = str(reporter_name or att.get("candidate_name") or att.get("user_name") or user_role).strip()[:120]
        eff_route = str(route_path or f"/mocktest/take/{int(att['test_id'])}").strip()[:240]
        conn.execute(
            """
            INSERT INTO question_reports (
                attempt_id, test_id, question_id, reporter_role, reporter_id,
                reporter_name, error_category, route_path, reason, status,
                created_at_utc, updated_at_utc
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'open', ?, ?)
            """,
            (
                int(att["id"]),
                int(att["test_id"]),
                int(question_id),
                user_role,
                int(user_id),
                eff_name,
                clean_cat,
                eff_route,
                clean_reason,
                now_iso,
                now_iso,
            ),
        )
        _log_event(
            conn,
            int(att["id"]),
            "question_reported",
            int(question_id),
            {"reason": clean_reason[:200], "error_category": clean_cat},
        )
    return True, "Question reported for faculty review. Thank you!", 201

