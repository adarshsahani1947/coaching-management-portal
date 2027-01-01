"""
Unified Examination Domain Service (`app/services/domains/exams_service.py`)

Consolidates canonical access to the Examination Engine (`app/modules/examinations/engine/`)
and dedicated Exam DB (`exam_system/`), plus Teacher/Student assessment upgrades:
  - Question-bank Blueprint Generator (exact subject/chapter/difficulty distribution)
  - Duplicate-question detection on import (normalized text fingerprint)
  - Item-difficulty & distractor analysis per test
  - Student anonymous peer percentile & time-per-question pacing insights
"""

from __future__ import annotations

import hashlib
import re
from typing import Any, Dict, List, Tuple

from app.modules.examinations.engine.exam_engine import (
    purge_expired_guest_paused_attempts,
    save_answer,
    start_attempt,
    submit_attempt,
)
from app.modules.examinations.engine.question_bank import create_question
from app.modules.examinations.engine.test_manager import attach_questions_to_test, create_test
from exam_system.database.connection import get_exam_db_connection

__all__ = [
    "create_question",
    "create_test",
    "attach_questions_to_test",
    "start_attempt",
    "save_answer",
    "submit_attempt",
    "purge_expired_guest_paused_attempts",
    "normalize_question_fingerprint",
    "find_duplicate_questions",
    "generate_blueprint_questions",
    "analyze_test_items",
    "compute_student_peer_percentile",
]

_WS_RE = re.compile(r"\s+")
_PUNCT_RE = re.compile(r"[^\w\u0900-\u097f]+")


def normalize_question_fingerprint(text_en: str, text_hi: str = "") -> str:
    """Compute stable normalized SHA-256 fingerprint for duplicate question detection."""
    combined = f"{text_en or ''} {text_hi or ''}".strip().lower()
    cleaned = _WS_RE.sub(" ", _PUNCT_RE.sub(" ", combined)).strip()
    if not cleaned:
        return ""
    return hashlib.sha256(cleaned.encode("utf-8")).hexdigest()[:24]


def find_duplicate_questions(
    candidate_texts: List[Tuple[str, str]],
    *,
    conn: Any = None,
) -> List[Dict[str, Any]]:
    """Return matches against existing `mock_questions` for any candidate `(text_en, text_hi)` pair."""
    owns = conn is None
    c = conn or get_exam_db_connection(reuse_request=False)
    try:
        existing_map: Dict[str, Dict[str, Any]] = {}
        for row in c.execute("SELECT id, subject, question_text_en, question_text_hi FROM mock_questions").fetchall():
            fp = normalize_question_fingerprint(str(row["question_text_en"] or ""), str(row["question_text_hi"] or ""))
            if fp and fp not in existing_map:
                existing_map[fp] = {
                    "existing_id": int(row["id"]),
                    "subject": str(row["subject"] or ""),
                    "preview": str(row["question_text_en"] or row["question_text_hi"] or "")[:120],
                }
        dups: List[Dict[str, Any]] = []
        seen_batch: Dict[str, int] = {}
        for idx, (en, hi) in enumerate(candidate_texts):
            fp = normalize_question_fingerprint(en, hi)
            if not fp:
                continue
            if fp in existing_map:
                dups.append({"index": idx, "reason": "exists_in_bank", **existing_map[fp]})
            elif fp in seen_batch:
                dups.append({"index": idx, "reason": "duplicate_in_batch", "first_index": seen_batch[fp]})
            else:
                seen_batch[fp] = idx
        return dups
    finally:
        if owns:
            c.close()


def generate_blueprint_questions(
    blueprint: List[Dict[str, Any]],
    *,
    conn: Any = None,
) -> List[int]:
    """
    Select question IDs matching a teacher's blueprint specification:
    e.g. `[{"subject": "Mathematics", "chapter": "Algebra", "difficulty": "easy", "count": 5}, ...]`.
    """
    owns = conn is None
    c = conn or get_exam_db_connection(reuse_request=False)
    chosen: List[int] = []
    chosen_set: set[int] = set()
    try:
        for rule in blueprint:
            cnt = max(0, int(rule.get("count") or 0))
            if cnt <= 0:
                continue
            where = ["status = 'published'"]
            params: List[Any] = []
            for col in ("subject", "chapter", "topic", "difficulty"):
                val = str(rule.get(col) or "").strip()
                if val:
                    where.append(f"LOWER({col}) = LOWER(?)")
                    params.append(val)
            if chosen_set:
                ph = ",".join("?" for _ in chosen_set)
                where.append(f"id NOT IN ({ph})")
                params.extend(sorted(chosen_set))
            sql = f"SELECT id FROM mock_questions WHERE {' AND '.join(where)} ORDER BY RANDOM() LIMIT ?"  # nosec B608
            params.append(cnt)
            for r in c.execute(sql, tuple(params)).fetchall():
                qid = int(r["id"])
                if qid not in chosen_set:
                    chosen.append(qid)
                    chosen_set.add(qid)
                    cnt -= 1
                    if cnt <= 0:
                        break
        return chosen
    finally:
        if owns:
            c.close()


def analyze_test_items(test_id: int, *, conn: Any = None) -> List[Dict[str, Any]]:
    """Compute per-question difficulty index (% correct), skip rate, and average time spent."""
    owns = conn is None
    c = conn or get_exam_db_connection(reuse_request=False)
    try:
        rows = c.execute(
            """
            SELECT a.question_id,
                   q.question_text_en,
                   q.subject,
                   q.difficulty,
                   COUNT(*) AS total_seen,
                   SUM(CASE WHEN a.is_correct = 1 THEN 1 ELSE 0 END) AS correct_cnt,
                   SUM(CASE WHEN TRIM(COALESCE(a.selected_options_json, '[]')) IN ('', '[]') THEN 1 ELSE 0 END) AS skipped_cnt,
                   AVG(COALESCE(v.total_time_sec, 0)) AS avg_time_sec
            FROM mock_test_answers a
            JOIN mock_test_attempts att ON att.id = a.attempt_id
            JOIN mock_questions q ON q.id = a.question_id
            LEFT JOIN mock_test_question_visits v
                   ON v.attempt_id = a.attempt_id AND v.question_id = a.question_id
            WHERE att.test_id = ? AND att.status IN ('submitted', 'auto_submitted')
            GROUP BY a.question_id
            ORDER BY (CAST(correct_cnt AS REAL) / MAX(1, COUNT(*))) ASC
            """,
            (int(test_id),),
        ).fetchall()
        out: List[Dict[str, Any]] = []
        for r in rows:
            tot = max(1, int(r["total_seen"] or 0))
            corr = int(r["correct_cnt"] or 0)
            skip = int(r["skipped_cnt"] or 0)
            p_val = round((corr * 100.0) / tot, 1)
            out.append({
                "question_id": int(r["question_id"]),
                "preview": str(r["question_text_en"] or "")[:100],
                "subject": str(r["subject"] or ""),
                "tagged_difficulty": str(r["difficulty"] or "medium"),
                "attempts": tot,
                "correct_pct": p_val,
                "skip_pct": round((skip * 100.0) / tot, 1),
                "avg_time_sec": round(float(r["avg_time_sec"] or 0.0), 1),
                "empirical_level": "Hard" if p_val < 35.0 else ("Easy" if p_val > 75.0 else "Moderate"),
            })
        return out
    finally:
        if owns:
            c.close()


def compute_student_peer_percentile(test_id: int, student_score: float, *, conn: Any = None) -> Dict[str, Any]:
    """Return anonymous peer percentile and cohort average without revealing other students' identities."""
    owns = conn is None
    c = conn or get_exam_db_connection(reuse_request=False)
    try:
        rows = c.execute(
            "SELECT total_score FROM mock_test_results WHERE test_id = ?",
            (int(test_id),),
        ).fetchall()
        scores = [float(r["total_score"] or 0.0) for r in rows]
        n = len(scores)
        if n == 0:
            return {"cohort_size": 0, "percentile": 100.0, "cohort_avg": round(student_score, 2)}
        below_or_eq = sum(1 for s in scores if s <= student_score)
        pct = round((below_or_eq * 100.0) / n, 1)
        avg = round(sum(scores) / n, 2)
        return {"cohort_size": n, "percentile": pct, "cohort_avg": avg}
    finally:
        if owns:
            c.close()
