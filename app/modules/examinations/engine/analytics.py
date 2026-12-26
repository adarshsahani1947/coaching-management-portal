"""
Results, Question Review & Performance Analytics (`core/mocktest_engine/analytics.py`)
Enforces result_visibility & explanation_visibility rules, builds question review mode,
compares historical attempts, and computes student & manager performance dashboards.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from exam_system.database.connection import get_exam_db_connection as get_db_connection
from app.modules.examinations.engine import (
    can_manage_resource,
    parse_utc_iso,
    safe_json_loads,
    utc_now,
)


def _fmt_human_date(iso_str: str) -> str:
    dt = parse_utc_iso(iso_str)
    if not dt:
        raw = str(iso_str or "")[:10]
        try:
            dt = datetime.strptime(raw, "%Y-%m-%d")
        except Exception:
            return raw
    return f"{dt.day} {dt.strftime('%b %Y')}"


def _classify_speed(is_correct: Optional[bool], spent_sec: int, avg_sec: float) -> str:
    if is_correct is None:
        return "unattempted"
    ref = max(15.0, float(avg_sec or 30.0))
    if is_correct:
        if spent_sec <= max(10.0, ref * 0.6):
            return "superfast"
        if spent_sec <= ref * 1.25:
            return "on_time"
        return "slow"
    # Incorrect
    if spent_sec <= ref * 1.25:
        return "on_time_wrong"
    return "slow_wrong"


def _visibility_allows(vis_mode: str, ends_at_utc: str, is_manager: bool, released_at_utc: str = "") -> bool:
    if is_manager:
        return True
    mode = (vis_mode or "immediate").lower()
    if mode in ("immediate", "after_submit"):
        return True
    if mode == "after_end_date":
        end_dt = parse_utc_iso(ends_at_utc)
        return bool(end_dt and utc_now() >= end_dt)
    if mode == "manual":
        return bool(released_at_utc)
    return False


def get_attempt_result_and_review(
    attempt_uid: str,
    viewer_role: str,
    viewer_id: int,
) -> Tuple[Optional[Dict[str, Any]], Optional[str], int]:
    """Return detailed result breakdown + question review mode respecting ownership & visibility."""
    conn = get_db_connection()
    try:
        att_row = conn.execute("SELECT * FROM mock_test_attempts WHERE attempt_uid = ?", (attempt_uid,)).fetchone()
        if not att_row:
            return None, "Attempt not found.", 404
        att = dict(att_row)

        test_row = conn.execute("SELECT * FROM mock_tests WHERE id = ?", (int(att["test_id"]),)).fetchone()
        test_live = dict(test_row) if test_row else {}

        is_owner = (str(att["user_role"]) == str(viewer_role) and int(att["user_id"]) == int(viewer_id))
        is_manager = False
        if viewer_role == "admin":
            is_manager = True
        elif viewer_role == "teacher" and test_live:
            is_manager = can_manage_resource(viewer_role, viewer_id, test_live.get("created_by_role", ""), int(test_live.get("created_by_id") or 0))

        if not is_owner and not is_manager:
            return None, "Unauthorized to view this attempt result.", 403

        if att["status"] not in ("submitted", "auto_submitted"):
            return None, "Attempt has not been submitted yet.", 400

        res_row = conn.execute("SELECT * FROM mock_test_results WHERE attempt_id = ?", (int(att["id"]),)).fetchone()
        if not res_row:
            return None, "Result record not found.", 404
        res = dict(res_row)

        snapshot = safe_json_loads(att["test_snapshot_json"], {})
        ends_at = str(test_live.get("ends_at_utc") or snapshot.get("ends_at_utc") or "")
        res_vis = str(test_live.get("result_visibility") or snapshot.get("result_visibility") or "immediate")
        exp_vis = str(test_live.get("explanation_visibility") or snapshot.get("explanation_visibility") or "immediate")

        released_at = str(test_live.get("results_released_at_utc") or "")
        can_see_result = _visibility_allows(res_vis, ends_at, is_manager, released_at)
        can_see_explanations = _visibility_allows(exp_vis, ends_at, is_manager, released_at)

        if not can_see_result:
            return {
                "attempt_uid": att["attempt_uid"],
                "test_id": int(att["test_id"]),
                "test_title": snapshot.get("title", ""),
                "attempt_number": int(att["attempt_number"]),
                "submitted_at_utc": att["submitted_at_utc"],
                "result_hidden": True,
                "message": "Results for this test will be published according to the test visibility settings.",
            }, None, 200

        ans_map = {
            int(r["question_id"]): dict(r)
            for r in conn.execute("SELECT * FROM mock_test_answers WHERE attempt_id = ?", (int(att["id"]),)).fetchall()
        }
        vis_map = {
            int(r["question_id"]): dict(r)
            for r in conn.execute("SELECT * FROM mock_test_question_visits WHERE attempt_id = ?", (int(att["id"]),)).fetchall()
        }

        # Historical attempts for this same test by the same user (for comparison)
        peer_attempts = [
            dict(r)
            for r in conn.execute(
                """
                SELECT a.attempt_uid, a.attempt_number, a.submitted_at_utc, a.is_practice_incorrect,
                       r.total_score, r.max_marks, r.percentage, r.accuracy_pct, r.time_taken_sec
                FROM mock_test_attempts a
                JOIN mock_test_results r ON r.attempt_id = a.id
                WHERE a.test_id = ? AND a.user_role = ? AND a.user_id = ?
                ORDER BY a.attempt_number ASC
                """,
                (int(att["test_id"]), att["user_role"], int(att["user_id"])),
            ).fetchall()
        ]

        # Real DB-backed peer analytics: Score distribution, Average, Median & Top Rankers
        all_scores_rows = conn.execute(
            """
            SELECT r.total_score, r.max_marks, r.accuracy_pct, r.time_taken_sec,
                   r.correct_count, r.incorrect_count, r.unattempted_count,
                   COALESCE(NULLIF(a.candidate_name, ''), NULLIF(a.user_name, ''), 'Candidate') AS disp_name,
                   a.user_role, a.user_id, a.attempt_uid
            FROM mock_test_results r
            JOIN mock_test_attempts a ON a.id = r.attempt_id
            WHERE r.test_id = ? AND a.is_practice_incorrect = 0
            ORDER BY r.total_score DESC, r.time_taken_sec ASC
            """,
            (int(att["test_id"]),),
        ).fetchall()

        # Per-question peer accuracy (% answered correctly) & average time spent (real DB only)
        q_acc_rows = conn.execute(
            """
            SELECT ans.question_id,
                   COUNT(*) AS total_attempts,
                   SUM(CASE WHEN ans.is_correct = 1 THEN 1 ELSE 0 END) AS correct_attempts
            FROM mock_test_answers ans
            JOIN mock_test_attempts a ON a.id = ans.attempt_id
            WHERE a.test_id = ?
              AND a.status IN ('submitted', 'auto_submitted')
              AND a.is_practice_incorrect = 0
            GROUP BY ans.question_id
            """,
            (int(att["test_id"]),),
        ).fetchall()
        q_peer_acc = {
            int(r["question_id"]): (
                round((int(r["correct_attempts"] or 0) / int(r["total_attempts"])) * 100.0, 2)
                if int(r["total_attempts"] or 0) > 0
                else 0.0
            )
            for r in q_acc_rows
        }

        q_time_rows = conn.execute(
            """
            SELECT v.question_id, AVG(v.total_time_sec) AS avg_sec
            FROM mock_test_question_visits v
            JOIN mock_test_attempts a ON a.id = v.attempt_id
            WHERE a.test_id = ?
              AND a.status IN ('submitted', 'auto_submitted')
              AND a.is_practice_incorrect = 0
            GROUP BY v.question_id
            """,
            (int(att["test_id"]),),
        ).fetchall()
        q_peer_avg_time = {
            int(r["question_id"]): round(float(r["avg_sec"] or 0.0), 1)
            for r in q_time_rows
        }
    finally:
        conn.close()

    # Numbered full-attempt history (excludes practice-incorrect drills)
    full_attempt_history: List[Dict[str, Any]] = []
    for pa in peer_attempts:
        if int(pa.get("is_practice_incorrect") or 0) != 0:
            continue
        pa_copy = dict(pa)
        pa_copy["submitted_date_label"] = _fmt_human_date(str(pa.get("submitted_at_utc") or ""))
        pa_copy["is_current"] = str(pa.get("attempt_uid")) == str(att["attempt_uid"])
        full_attempt_history.append(pa_copy)

    attempt_count = len(full_attempt_history)
    max_attempts = int(test_live.get("max_attempts") or 0)
    can_reattempt = (max_attempts == 0) or (attempt_count < max_attempts)
    submitted_date_label = _fmt_human_date(str(att.get("submitted_at_utc") or ""))

    peer_scores = [float(r["total_score"]) for r in all_scores_rows]
    peer_scores_desc = sorted(peer_scores, reverse=True)[:500]
    my_score = float(res["total_score"])
    my_max = max(1.0, float(res["max_marks"]))
    duration_sec = max(60, int(snapshot.get("duration_sec") or 3600))
    q_order = safe_json_loads(att["question_order_json"], [])
    total_q = max(1, len(q_order))

    raw_cutoff = float(test_live.get("passing_marks") or snapshot.get("passing_marks") or 0.0)
    cutoff_is_default = raw_cutoff <= 0.0
    cutoff_marks = round(my_max * 0.40, 2) if cutoff_is_default else round(raw_cutoff, 2)
    cutoff_gap = round(my_score - cutoff_marks, 2)

    peer_avg = round(sum(peer_scores) / len(peer_scores), 2) if peer_scores else my_score
    sorted_s = sorted(peer_scores)
    if sorted_s:
        mid = len(sorted_s) // 2
        peer_median = round((sorted_s[mid] if len(sorted_s) % 2 == 1 else (sorted_s[mid - 1] + sorted_s[mid]) / 2.0), 2)
    else:
        peer_median = my_score
    my_rank = 1 + sum(1 for sc in peer_scores if sc > my_score)
    total_candidates = max(1, len(peer_scores))
    percentile = round(((total_candidates - my_rank + 1) / total_candidates) * 100.0, 1)

    # Marks distribution buckets (6 clean intervals for SVG line chart)
    num_buckets = 6
    min_bound = min(0.0, min(peer_scores) if peer_scores else 0.0)
    span = max(1.0, my_max - min_bound)
    step = span / num_buckets
    dist_buckets = []
    b_start = min_bound
    for bi in range(num_buckets):
        b_end = my_max if bi == num_buckets - 1 else round(b_start + step, 1)
        is_last = (bi == num_buckets - 1)
        cnt = sum(1 for sc in peer_scores if (sc >= b_start and (sc <= b_end if is_last else sc < b_end)))
        in_rng = lambda val: (val >= b_start and (val <= b_end if is_last else val < b_end))
        dist_buckets.append({
            "label": f"{b_start:g} to {b_end:g}",
            "short_label": f"{b_start:g}–{b_end:g}",
            "mid_score": round((b_start + b_end) / 2.0, 2),
            "count": cnt,
            "has_me": in_rng(my_score),
            "has_avg": in_rng(peer_avg),
            "has_median": in_rng(peer_median),
        })
        b_start = b_end

    # Compare with Topper (real DB stats: You vs Topper vs Average)
    you_stats = {
        "score": round(my_score, 2),
        "max_marks": round(my_max, 2),
        "accuracy_pct": round(float(res["accuracy_pct"]), 2),
        "correct": int(res["correct_count"]),
        "wrong": int(res["incorrect_count"]),
        "unattempted": int(res["unattempted_count"]),
        "total_q": total_q,
        "time_sec": int(res["time_taken_sec"]),
        "duration_sec": duration_sec,
    }
    if all_scores_rows:
        top_r = all_scores_rows[0]
        topper_stats = {
            "score": round(float(top_r["total_score"]), 2),
            "max_marks": round(my_max, 2),
            "accuracy_pct": round(float(top_r["accuracy_pct"]), 2),
            "correct": int(top_r["correct_count"] or 0),
            "wrong": int(top_r["incorrect_count"] or 0),
            "unattempted": int(top_r["unattempted_count"] or 0),
            "total_q": total_q,
            "time_sec": int(top_r["time_taken_sec"] or 0),
            "duration_sec": duration_sec,
            "name": str(top_r["disp_name"]),
        }
        n_rows = len(all_scores_rows)
        avg_stats = {
            "score": round(sum(float(r["total_score"] or 0) for r in all_scores_rows) / n_rows, 2),
            "max_marks": round(my_max, 2),
            "accuracy_pct": round(sum(float(r["accuracy_pct"] or 0) for r in all_scores_rows) / n_rows, 2),
            "correct": round(sum(int(r["correct_count"] or 0) for r in all_scores_rows) / n_rows, 1),
            "wrong": round(sum(int(r["incorrect_count"] or 0) for r in all_scores_rows) / n_rows, 1),
            "total_q": total_q,
            "time_sec": int(round(sum(int(r["time_taken_sec"] or 0) for r in all_scores_rows) / n_rows)),
            "duration_sec": duration_sec,
        }
    else:
        topper_stats = dict(you_stats, name=str(att.get("candidate_name") or att.get("user_name") or "Candidate"))
        avg_stats = dict(you_stats)

    top_rankers = [
        {
            "rank": idx + 1,
            "name": str(r["disp_name"]),
            "score": round(float(r["total_score"]), 2),
            "max_marks": round(float(r["max_marks"]), 2),
            "accuracy_pct": round(float(r["accuracy_pct"]), 1),
            "is_me": str(r["attempt_uid"]) == str(att["attempt_uid"]),
        }
        for idx, r in enumerate(all_scores_rows[:10])
    ]

    q_map = {int(q["id"]): q for q in (snapshot.get("questions") or [])}
    review_items: List[Dict[str, Any]] = []
    for idx, qid in enumerate(q_order, start=1):
        q = q_map.get(int(qid))
        if not q:
            continue
        ans = ans_map.get(int(qid)) or {}
        vis = vis_map.get(int(qid)) or {}
        correct_keys = sorted(o["option_key"] for o in (q.get("options") or []) if int(o.get("is_correct") or 0) == 1)
        selected = safe_json_loads(ans.get("selected_options_json"), [])
        is_corr_val = None if ans.get("is_correct") is None else bool(ans.get("is_correct"))
        spent_sec = int(vis.get("total_time_sec") or 0)
        avg_q_sec = float(q_peer_avg_time.get(int(qid), spent_sec))
        speed_tag = _classify_speed(is_corr_val, spent_sec, avg_q_sec)
        review_items.append({
            "number": idx,
            "question_id": int(qid),
            "section_id": q.get("section_id"),
            "question_type": q.get("question_type", "single_mcq"),
            "question_text_en": q.get("question_text_en", ""),
            "question_text_hi": q.get("question_text_hi", ""),
            "subject": q.get("subject", "General"),
            "topic": q.get("topic", ""),
            "chapter": q.get("chapter", ""),
            "difficulty": q.get("difficulty", "medium"),
            "pos_marks": float(q.get("effective_pos_marks", snapshot.get("default_pos_marks", 4.0))),
            "neg_marks": float(q.get("effective_neg_marks", snapshot.get("default_neg_marks", 1.0))),
            "image_url": q.get("image_url", ""),
            "solution_image_url": q.get("solution_image_url", "") if can_see_explanations else "",
            "passage_text": q.get("passage_text", ""),
            "assertion_text": q.get("assertion_text", ""),
            "reason_text": q.get("reason_text", ""),
            "math_enabled": bool(q.get("math_enabled")),
            "table_en_json": q.get("table_en_json", ""),
            "table_hi_json": q.get("table_hi_json", ""),
            "options": [
                {
                    "option_key": o["option_key"],
                    "option_text_en": o.get("option_text_en", ""),
                    "option_text_hi": o.get("option_text_hi", ""),
                    "image_url": o.get("image_url", ""),
                    "is_correct": bool(o.get("is_correct")) if can_see_explanations else None,
                }
                for o in (q.get("options") or [])
            ],
            "selected_options": selected,
            "correct_options": correct_keys if can_see_explanations else [],
            "explanation_en": q.get("explanation_en", "") if can_see_explanations else "",
            "explanation_hi": q.get("explanation_hi", "") if can_see_explanations else "",
            "is_correct": is_corr_val,
            "marks_awarded": float(ans.get("marks_awarded") or 0.0),
            "time_spent_sec": spent_sec,
            "avg_time_sec": int(round(avg_q_sec)),
            "pct_answered_correctly": float(q_peer_acc.get(int(qid), 100.0 if is_corr_val is True else 0.0)),
            "speed_tag": speed_tag,
            "visit_count": int(vis.get("visit_count") or 0),
            "time_before_first_answer_sec": vis.get("time_before_first_answer_sec"),
        })

    # Weakness & Strengths grouped by chapter/topic (uncategorized fallback)
    chap_groups: Dict[str, Dict[str, Any]] = {}
    uncat_groups: Dict[str, Dict[str, Any]] = {}
    for item in review_items:
        chap_name = str(item.get("chapter") or item.get("topic") or "").strip()
        if chap_name:
            target = chap_groups
            key = chap_name
        else:
            target = uncat_groups
            key = str(item.get("subject") or "General").strip() or "General"
        if key not in target:
            target[key] = {"name": key, "total": 0, "correct": 0, "incorrect": 0, "unattempted": 0, "questions": []}
        g = target[key]
        g["total"] += 1
        if item["is_correct"] is True:
            g["correct"] += 1
            st_lbl = "correct"
        elif item["is_correct"] is False:
            g["incorrect"] += 1
            st_lbl = "incorrect"
        else:
            g["unattempted"] += 1
            st_lbl = "unattempted"
        g["questions"].append({"number": item["number"], "status": st_lbl})

    def _finalize_groups(mapping: Dict[str, Dict[str, Any]]) -> List[Dict[str, Any]]:
        out = []
        for g in mapping.values():
            g["correct_pct"] = round((g["correct"] / g["total"]) * 100.0, 2) if g["total"] > 0 else 0.0
            out.append(g)
        return out

    all_cat = _finalize_groups(chap_groups)
    weak_chapters = sorted([g for g in all_cat if g["correct_pct"] < 70.0], key=lambda x: (x["correct_pct"], -x["incorrect"]))
    strong_chapters = sorted([g for g in all_cat if g["correct_pct"] >= 70.0], key=lambda x: (-x["correct_pct"], -x["correct"]))
    uncat_chapters = sorted(_finalize_groups(uncat_groups), key=lambda x: (x["correct_pct"], x["name"]))

    # Sectional summary rows (prefer section_breakdown, fallback to subject_breakdown)
    sec_bd = safe_json_loads(res["section_breakdown_json"], {})
    subj_bd = safe_json_loads(res["subject_breakdown_json"], {})
    snap_sections = snapshot.get("sections") or []
    src_bd = sec_bd if sec_bd else subj_bd
    sectional_rows: List[Dict[str, Any]] = []
    if src_bd:
        for s_name, bd in src_bd.items():
            s_max = float(bd.get("max_marks") or 0.0)
            s_score = float(bd.get("score") or 0.0)
            s_corr = int(bd.get("correct") or 0)
            s_inc = int(bd.get("incorrect") or 0)
            s_un = int(bd.get("unattempted") or 0)
            s_tot = max(1, int(bd.get("total") or (s_corr + s_inc + s_un)))
            s_att = s_corr + s_inc
            s_acc = round((s_corr / s_att) * 100.0, 2) if s_att > 0 else 0.0
            s_cut = round((s_max / my_max) * cutoff_marks, 1) if my_max > 0 else 0.0
            sec_dur = duration_sec
            for ss in snap_sections:
                if str(ss.get("name") or "") == str(s_name) and int(ss.get("duration_sec") or 0) > 0:
                    sec_dur = int(ss["duration_sec"])
                    break
            sectional_rows.append({
                "name": str(s_name),
                "score": round(s_score, 2),
                "max_marks": round(s_max, 2),
                "cutoff": s_cut,
                "attempted": s_att,
                "total": s_tot,
                "correct": s_corr,
                "incorrect": s_inc,
                "unattempted": s_un,
                "accuracy_pct": s_acc,
                "time_sec": int(bd.get("time_sec") or 0),
                "duration_sec": sec_dur,
            })
    else:
        sectional_rows.append({
            "name": str(snapshot.get("subject") or "Overall Test"),
            "score": round(my_score, 2),
            "max_marks": round(my_max, 2),
            "cutoff": cutoff_marks,
            "attempted": int(res["correct_count"]) + int(res["incorrect_count"]),
            "total": total_q,
            "correct": int(res["correct_count"]),
            "incorrect": int(res["incorrect_count"]),
            "unattempted": int(res["unattempted_count"]),
            "accuracy_pct": round(float(res["accuracy_pct"]), 2),
            "time_sec": int(res["time_taken_sec"]),
            "duration_sec": duration_sec,
        })

    return {
        "attempt_uid": att["attempt_uid"],
        "test_id": int(att["test_id"]),
        "test_title": snapshot.get("title", ""),
        "test_subject": snapshot.get("subject", ""),
        "test_version": int(snapshot.get("version") or 1),
        "attempt_number": int(att["attempt_number"]),
        "attempt_count": attempt_count,
        "max_attempts": max_attempts,
        "can_reattempt": can_reattempt,
        "status": att["status"],
        "is_practice_incorrect": bool(att["is_practice_incorrect"]),
        "started_at_utc": att["started_at_utc"],
        "submitted_at_utc": att["submitted_at_utc"],
        "submitted_date_label": submitted_date_label,
        "result_hidden": False,
        "explanations_visible": can_see_explanations,
        "sections": snap_sections,
        "summary": {
            "total_score": float(res["total_score"]),
            "max_marks": float(res["max_marks"]),
            "percentage": float(res["percentage"]),
            "passed": bool(res["passed"]),
            "cutoff_marks": cutoff_marks,
            "cutoff_is_default": cutoff_is_default,
            "cutoff_gap": cutoff_gap,
            "correct_count": int(res["correct_count"]),
            "incorrect_count": int(res["incorrect_count"]),
            "unattempted_count": int(res["unattempted_count"]),
            "attempted_count": int(res["correct_count"]) + int(res["incorrect_count"]),
            "total_questions": total_q,
            "accuracy_pct": float(res["accuracy_pct"]),
            "positive_marks_total": float(res["positive_marks_total"]),
            "negative_marks_total": float(res["negative_marks_total"]),
            "time_taken_sec": int(res["time_taken_sec"]),
            "duration_sec": duration_sec,
            "avg_time_per_question_sec": float(res["avg_time_per_question_sec"]),
        },
        "sectional_rows": sectional_rows,
        "subject_breakdown": subj_bd,
        "topic_breakdown": safe_json_loads(res["topic_breakdown_json"], {}),
        "difficulty_breakdown": safe_json_loads(res["difficulty_breakdown_json"], {}),
        "section_breakdown": sec_bd,
        "chapters": {
            "weak": weak_chapters,
            "strong": strong_chapters,
            "uncategorized": uncat_chapters,
        },
        "questions_review": review_items,
        "attempt_history": peer_attempts,
        "full_attempt_history": full_attempt_history,
        "selected_lang": str(att.get("selected_lang") or "en"),
        "candidate_name": str(att.get("candidate_name") or att.get("user_name") or "Candidate"),
        "compare_with_topper": {
            "you": you_stats,
            "topper": topper_stats,
            "average": avg_stats,
        },
        "rank_predictor": {
            "min_marks": round(min_bound, 2),
            "max_marks": round(my_max, 2),
            "my_score": round(my_score, 2),
            "my_rank": my_rank,
            "total_candidates": total_candidates,
            "peer_scores_desc": peer_scores_desc,
        },
        "peer_stats": {
            "rank": my_rank,
            "total_candidates": total_candidates,
            "percentile": percentile,
            "average_score": peer_avg,
            "median_score": peer_median,
            "distribution": dist_buckets,
            "top_rankers": top_rankers,
        },
    }, None, 200


def get_student_performance_dashboard(user_role: str, user_id: int) -> Dict[str, Any]:
    """Compute student performance analytics: tests attempted, best/avg score, accuracy, trend, strong/weak subjects."""
    conn = get_db_connection()
    try:
        rows = conn.execute(
            """
            SELECT r.*, a.attempt_uid, a.attempt_number, a.submitted_at_utc,
                   a.is_practice_incorrect, mt.title AS test_title, mt.subject AS test_subject,
                   mt.result_visibility, mt.ends_at_utc, mt.results_released_at_utc
            FROM mock_test_results r
            JOIN mock_test_attempts a ON a.id = r.attempt_id
            JOIN mock_tests mt ON mt.id = r.test_id
            WHERE r.user_role = ? AND r.user_id = ?
            ORDER BY r.computed_at_utc ASC
            """,
            (user_role, int(user_id)),
        ).fetchall()
    finally:
        conn.close()

    records = [
        dict(r)
        for r in rows
        if _visibility_allows(
            str(r["result_visibility"] or "immediate"),
            str(r["ends_at_utc"] or ""),
            user_role in ("admin", "teacher"),
            str(r["results_released_at_utc"] or ""),
        )
    ]
    if not records:
        return {
            "tests_attempted": 0,
            "best_score": 0.0,
            "best_percentage": 0.0,
            "average_score": 0.0,
            "average_percentage": 0.0,
            "average_accuracy": 0.0,
            "improvement_trend": [],
            "strong_subjects": [],
            "weak_subjects": [],
            "recent_attempts": [],
        }
    scores = [float(r["total_score"]) for r in records]
    pcts = [float(r["percentage"]) for r in records]
    accs = [float(r["accuracy_pct"]) for r in records]

    subject_agg: Dict[str, Dict[str, float]] = {}
    trend: List[Dict[str, Any]] = []
    for r in records:
        trend.append({
            "attempt_uid": r["attempt_uid"],
            "test_title": r["test_title"],
            "date": (r["submitted_at_utc"] or r["computed_at_utc"] or "")[:10],
            "percentage": float(r["percentage"]),
            "accuracy_pct": float(r["accuracy_pct"]),
            "score": float(r["total_score"]),
            "max_marks": float(r["max_marks"]),
        })
        sbd = safe_json_loads(r["subject_breakdown_json"], {})
        for s_name, stats in sbd.items():
            if s_name not in subject_agg:
                subject_agg[s_name] = {"correct": 0, "incorrect": 0, "total": 0, "score": 0.0, "max_marks": 0.0}
            subject_agg[s_name]["correct"] += int(stats.get("correct") or 0)
            subject_agg[s_name]["incorrect"] += int(stats.get("incorrect") or 0)
            subject_agg[s_name]["total"] += int(stats.get("total") or 0)
            subject_agg[s_name]["score"] += float(stats.get("score") or 0.0)
            subject_agg[s_name]["max_marks"] += float(stats.get("max_marks") or 0.0)

    ranked_subjects = []
    for s_name, agg in subject_agg.items():
        att_cnt = agg["correct"] + agg["incorrect"]
        acc = round((agg["correct"] / att_cnt) * 100.0, 1) if att_cnt > 0 else 0.0
        pct = round((agg["score"] / agg["max_marks"]) * 100.0, 1) if agg["max_marks"] > 0 else 0.0
        ranked_subjects.append({
            "subject": s_name,
            "accuracy_pct": acc,
            "score_pct": pct,
            "questions": int(agg["total"]),
        })
    ranked_subjects.sort(key=lambda x: (x["accuracy_pct"], x["score_pct"]), reverse=True)

    strong = [s for s in ranked_subjects if s["accuracy_pct"] >= 60.0][:5]
    weak = sorted([s for s in ranked_subjects if s["accuracy_pct"] < 60.0], key=lambda x: x["accuracy_pct"])[:5]

    return {
        "tests_attempted": len(records),
        "best_score": round(max(scores), 2),
        "best_percentage": round(max(pcts), 2),
        "average_score": round(sum(scores) / len(scores), 2),
        "average_percentage": round(sum(pcts) / len(pcts), 2),
        "average_accuracy": round(sum(accs) / len(accs), 2),
        "improvement_trend": trend[-12:],
        "strong_subjects": strong,
        "weak_subjects": weak,
        "recent_attempts": list(reversed(records[-15:])),
    }


def get_test_analytics_for_manager(test_id: int, actor_role: str, actor_id: int) -> Tuple[Optional[Dict[str, Any]], Optional[str], int]:
    """Return authorized test attempt leaderboard & aggregate stats for Admin or owning Teacher."""
    conn = get_db_connection()
    try:
        trow = conn.execute("SELECT * FROM mock_tests WHERE id = ?", (int(test_id),)).fetchone()
        if not trow:
            return None, "Mock test not found.", 404
        test = dict(trow)
        if not can_manage_resource(actor_role, actor_id, test["created_by_role"], int(test["created_by_id"] or 0)):
            return None, "You do not have permission to view analytics for this test.", 403
        rows = conn.execute(
            """
            SELECT a.attempt_uid, a.attempt_number, a.user_role, a.user_id, a.user_name,
                   a.status, a.submitted_at_utc, r.total_score, r.max_marks,
                   r.percentage, r.accuracy_pct, r.correct_count, r.incorrect_count,
                   r.unattempted_count, r.time_taken_sec, r.passed
            FROM mock_test_attempts a
            LEFT JOIN mock_test_results r ON r.attempt_id = a.id
            WHERE a.test_id = ?
            ORDER BY COALESCE(r.total_score, -9999) DESC, a.id DESC
            LIMIT 200
            """,
            (int(test_id),),
        ).fetchall()
    finally:
        conn.close()

    attempts = [dict(r) for r in rows]
    scored = [a for a in attempts if a.get("total_score") is not None]
    avg_score = round(sum(float(a["total_score"]) for a in scored) / len(scored), 2) if scored else 0.0
    avg_acc = round(sum(float(a["accuracy_pct"]) for a in scored) / len(scored), 2) if scored else 0.0
    pass_rate = round((sum(1 for a in scored if a.get("passed")) / len(scored)) * 100.0, 2) if scored else 0.0

    return {
        "test": test,
        "total_attempts": len(attempts),
        "completed_attempts": len(scored),
        "average_score": avg_score,
        "average_accuracy": avg_acc,
        "pass_rate_pct": pass_rate,
        "attempts": attempts,
    }, None, 200
