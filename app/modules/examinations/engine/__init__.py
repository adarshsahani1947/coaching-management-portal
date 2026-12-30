"""
Coaching Management Portal — Independent Mock Test Engine Package (`core/mocktest_engine`)
Zero-budget, SQLite-backed, UTC-timestamped competitive examination engine.
"""

from __future__ import annotations

import json
import re
import secrets
from datetime import datetime, timezone
from typing import Any, List, Optional

QUESTION_STATUS_NOT_VISITED = "not_visited"
QUESTION_STATUS_NOT_ANSWERED = "not_answered"
QUESTION_STATUS_ANSWERED = "answered"
QUESTION_STATUS_MARKED = "marked_for_review"
QUESTION_STATUS_ANSWERED_AND_MARKED = "answered_and_marked"

VALID_QUESTION_STATUSES = {
    QUESTION_STATUS_NOT_VISITED,
    QUESTION_STATUS_NOT_ANSWERED,
    QUESTION_STATUS_ANSWERED,
    QUESTION_STATUS_MARKED,
    QUESTION_STATUS_ANSWERED_AND_MARKED,
}

VALID_TEST_TYPES = {"full_length", "subject_wise", "chapter_wise", "topic_wise", "practice"}
VALID_DIFFICULTIES = {"easy", "medium", "hard"}
VALID_QUESTION_TYPES = {
    "single_mcq",
    "multi_mcq",
    "numerical",
    "integer",
    "fill_blank",
    "true_false",
    "match_following",
    "assertion_reason",
    "passage",
    "image_mcq",
}
VALID_TEST_STATUSES = {"draft", "published", "scheduled", "archived"}
VALID_RESULT_VISIBILITY = {"immediate", "after_end_date", "manual", "hidden"}
VALID_EXPLANATION_VISIBILITY = {"immediate", "after_submit", "after_end_date", "hidden"}
VALID_UI_MODES = {"standard", "multi_section"}
VALID_REPORT_STATUSES = {"open", "in_review", "resolved", "dismissed"}
VALID_ERROR_CATEGORIES = {
    "question_error",
    "wrong_question",
    "wrong_answer",
    "wrong_options",
    "wrong_option",
    "typo",
    "missing_image",
    "wrong_explanation",
    "formatting",
    "translation",
    "translation_error",
    "image_missing",
    "formatting_error",
    "route_error",
    "other",
}


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def utc_now_iso() -> str:
    return utc_now().strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_utc_iso(raw: Optional[str]) -> Optional[datetime]:
    s = (raw or "").strip()
    if not s:
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M"):
        try:
            dt = datetime.strptime(s, fmt)
            return dt.replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def compute_question_status(is_visited: bool, selected_options: List[str], is_marked: bool) -> str:
    """Compute one of the 5 canonical Testbook-style question statuses."""
    has_answer = bool(selected_options)
    if not is_visited and not has_answer and not is_marked:
        return QUESTION_STATUS_NOT_VISITED
    if has_answer and is_marked:
        return QUESTION_STATUS_ANSWERED_AND_MARKED
    if has_answer:
        return QUESTION_STATUS_ANSWERED
    if is_marked:
        return QUESTION_STATUS_MARKED
    return QUESTION_STATUS_NOT_ANSWERED


def slugify_title(title: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", (title or "mock-test").lower()).strip("-")[:48] or "mock-test"
    return f"{base}-{secrets.token_hex(3)}"


def safe_json_loads(raw: Any, default: Any) -> Any:
    if raw is None or raw == "":
        return default
    if isinstance(raw, (dict, list)):
        return raw
    try:
        return json.loads(raw)
    except Exception:
        return default


def can_manage_resource(actor_role: str, actor_id: int, created_by_role: str, created_by_id: int) -> bool:
    """Granular permission check: Admins manage all; Teachers manage only their own resources."""
    if actor_role == "admin":
        return True
    if actor_role == "teacher":
        return str(created_by_role) == "teacher" and int(created_by_id or 0) == int(actor_id or 0)
    return False


_ANALYTICS_EXPORTS = {
    "get_dashboard_error_summary",
    "record_portal_error",
    "list_error_reports",
    "create_error_report",
    "resolve_error_report",
}
_ENGINE_EXPORTS = {
    "purge_expired_guest_paused_attempts",
    "submit_section",
    "toggle_bookmark",
    "list_bookmarks",
}


def __getattr__(name: str) -> Any:
    if name in _ANALYTICS_EXPORTS:
        from app.modules.examinations.engine import analytics as _analytics

        return getattr(_analytics, name)
    if name in _ENGINE_EXPORTS:
        from app.modules.examinations.engine import exam_engine as _exam_engine

        return getattr(_exam_engine, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

