"""
Coaching Management Portal — Standardized Paginated REST API Extensions
(`app/api/v1/ext_routes.py`)

Features:
  - Uses centralized `app/services/pagination.py` on every collection endpoint.
  - Strict web-session RBAC + IDOR scoping per role (student = own only,
    teacher = assigned classes only, admin = tenant scope, developer = ops/metrics).
  - Feature-flag backend enforcement (`@feature_required`).
"""

from __future__ import annotations

from typing import Any, List

from flask import Blueprint, jsonify, request

from app.core.decorators import feature_required, get_current_actor, roles_required
from app.core.features import get_feature_bool_map
from app.core.security import api_ok, is_rate_limited
from app.database.schema import get_db_connection
from app.services.pagination import (
    PaginationParams,
    apply_filters,
    paginate_query,
    serialize_pagination,
)

api_v1_ext_bp = Blueprint("api_v1_ext", __name__, url_prefix="/api/v1")


def _std_page_response(result: Any) -> Any:
    return jsonify({"ok": True, "data": serialize_pagination(result), "error": None})


def _teacher_scope_clause(conn: Any, teacher_id: int, params: List[Any], *, alias: str = "") -> str:
    pfx = f"{alias}." if alias else ""
    assigned = conn.execute(
        "SELECT school_class, batch FROM class_teacher_assignments WHERE teacher_id = ?",
        (teacher_id,),
    ).fetchall()
    if not assigned:
        return "1=0"
    or_cls = []
    for a in assigned:
        if a["batch"]:
            or_cls.append(f"(LOWER({pfx}school_class) = LOWER(?) AND LOWER({pfx}batch) = LOWER(?))")
            params.extend([a["school_class"], a["batch"]])
        else:
            or_cls.append(f"LOWER({pfx}school_class) = LOWER(?)")
            params.append(a["school_class"])
    return "(" + " OR ".join(or_cls) + ")"


# ------------------------------------------------------------------------------
# Standardized Paginated Collection Endpoints
# ------------------------------------------------------------------------------
@api_v1_ext_bp.route("/students")
@roles_required("admin", "teacher")
def api_list_students() -> Any:
    if is_rate_limited("api_v1_students", max_attempts=120, window_sec=60):
        return jsonify({"ok": False, "error": "Rate limit exceeded."}), 429
    actor = get_current_actor()
    pg = PaginationParams.from_request_args(
        request.args,
        allowed_sort_fields=("id", "name", "roll_number", "admission_number", "school_class", "batch", "status"),
        default_sort_by="name",
        default_sort_order="asc",
    )
    clauses: List[str] = []
    params: List[Any] = []
    conn = get_db_connection()
    try:
        if actor["role"] == "teacher":
            scope_sql = _teacher_scope_clause(conn, actor["user_id"], params)
            if scope_sql == "1=0":
                return _std_page_response(
                    paginate_query(conn, table_sql="students", where_clauses=["1=0"], pagination=pg)
                )
            clauses.append(scope_sql)

        apply_filters(
            clauses,
            params,
            filters=request.args,
            allowed_filters={"school_class": "school_class", "batch": "batch", "status": "status", "stream": "stream"},
            search=pg.search,
            search_columns=("name", "admission_number", "roll_number"),
        )
        res = paginate_query(
            conn,
            table_sql="students",
            select_columns="id, name, username, admission_number, roll_number, school_class, batch, stream, academic_session, status, id_type, national_id_masked, is_minor",
            where_clauses=clauses,
            params=params,
            allowed_sort_map={
                "id": "id",
                "name": "name",
                "roll_number": "roll_number",
                "admission_number": "admission_number",
                "school_class": "school_class",
                "batch": "batch",
                "status": "status",
            },
            pagination=pg,
            default_sort_expr="name",
            default_sort_order="ASC",
        )
    finally:
        conn.close()
    return _std_page_response(res)


@api_v1_ext_bp.route("/teachers")
@roles_required("admin", "developer")
def api_list_teachers() -> Any:
    if is_rate_limited("api_v1_teachers", max_attempts=120, window_sec=60):
        return jsonify({"ok": False, "error": "Rate limit exceeded."}), 429
    pg = PaginationParams.from_request_args(
        request.args,
        allowed_sort_fields=("id", "full_name", "subject", "status"),
        default_sort_by="full_name",
        default_sort_order="asc",
    )
    clauses: List[str] = []
    params: List[Any] = []
    apply_filters(
        clauses,
        params,
        filters=request.args,
        allowed_filters={"status": "status", "subject": "subject"},
        search=pg.search,
        search_columns=("full_name", "username", "subject"),
    )
    conn = get_db_connection()
    try:
        res = paginate_query(
            conn,
            table_sql="teachers",
            select_columns="id, full_name, username, subject, qualification, status, joining_date",
            where_clauses=clauses,
            params=params,
            allowed_sort_map={"id": "id", "full_name": "full_name", "subject": "subject", "status": "status"},
            pagination=pg,
            default_sort_expr="full_name",
            default_sort_order="ASC",
        )
    finally:
        conn.close()
    return _std_page_response(res)


@api_v1_ext_bp.route("/fees")
@roles_required("admin", "teacher", "student")
def api_list_fees() -> Any:
    """Strictly denies Developer role from accessing financial records."""
    if is_rate_limited("api_v1_fees", max_attempts=120, window_sec=60):
        return jsonify({"ok": False, "error": "Rate limit exceeded."}), 429
    actor = get_current_actor()
    pg = PaginationParams.from_request_args(
        request.args,
        allowed_sort_fields=("id", "payment_date", "amount", "status", "month_year"),
        default_sort_by="id",
        default_sort_order="desc",
    )
    clauses: List[str] = []
    params: List[Any] = []
    conn = get_db_connection()
    try:
        if actor["role"] == "student":
            clauses.append("student_id = ?")
            params.append(actor["user_id"])
        elif actor["role"] == "teacher":
            from app.services.portal_helpers import get_teacher_permissions
            if not get_teacher_permissions(conn, actor["user_id"]).get("can_update_fees"):
                return jsonify({"ok": False, "error": "Permission required: can_update_fees."}), 403
            sub_params: List[Any] = []
            scope_sql = _teacher_scope_clause(conn, actor["user_id"], sub_params)
            if scope_sql == "1=0":
                return _std_page_response(paginate_query(conn, table_sql="fees", where_clauses=["1=0"], pagination=pg))
            clauses.append(f"student_id IN (SELECT id FROM students WHERE {scope_sql})")
            params.extend(sub_params)
        apply_filters(
            clauses,
            params,
            filters=request.args,
            allowed_filters={"status": "status", "payment_mode": "payment_mode", "student_id": "student_id"},
            search=pg.search,
            search_columns=("receipt_no", "month_year"),
            date_column="payment_date",
            date_from=pg.date_from,
            date_to=pg.date_to,
        )
        res = paginate_query(
            conn,
            table_sql="fees",
            select_columns="id, student_id, month_year, amount, tuition_fee, bus_fee, status, payment_date, receipt_no, payment_mode, collected_by_role",
            where_clauses=clauses,
            params=params,
            allowed_sort_map={"id": "id", "payment_date": "payment_date", "amount": "amount", "status": "status", "month_year": "month_year"},
            pagination=pg,
            default_sort_expr="id",
            default_sort_order="DESC",
        )
    finally:
        conn.close()
    return _std_page_response(res)


@api_v1_ext_bp.route("/attendance")
@roles_required("admin", "teacher", "student")
def api_list_attendance() -> Any:
    if is_rate_limited("api_v1_attendance", max_attempts=120, window_sec=60):
        return jsonify({"ok": False, "error": "Rate limit exceeded."}), 429
    actor = get_current_actor()
    pg = PaginationParams.from_request_args(
        request.args,
        allowed_sort_fields=("id", "att_date", "status"),
        default_sort_by="att_date",
        default_sort_order="desc",
    )
    clauses: List[str] = []
    params: List[Any] = []
    conn = get_db_connection()
    try:
        if actor["role"] == "student":
            clauses.append("student_id = ?")
            params.append(actor["user_id"])
        elif actor["role"] == "teacher":
            sub_params: List[Any] = []
            scope_sql = _teacher_scope_clause(conn, actor["user_id"], sub_params)
            if scope_sql == "1=0":
                return _std_page_response(paginate_query(conn, table_sql="attendance", where_clauses=["1=0"], pagination=pg))
            clauses.append(f"student_id IN (SELECT id FROM students WHERE {scope_sql})")
            params.extend(sub_params)
        apply_filters(
            clauses,
            params,
            filters=request.args,
            allowed_filters={"status": "status", "student_id": "student_id", "batch": "batch"},
            date_column="att_date",
            date_from=pg.date_from,
            date_to=pg.date_to,
        )
        res = paginate_query(
            conn,
            table_sql="attendance",
            select_columns="id, student_id, att_date, status, batch, remark, marked_by_teacher",
            where_clauses=clauses,
            params=params,
            allowed_sort_map={"id": "id", "att_date": "att_date", "status": "status"},
            pagination=pg,
            default_sort_expr="att_date",
            default_sort_order="DESC",
        )
    finally:
        conn.close()
    return _std_page_response(res)


@api_v1_ext_bp.route("/exams")
@roles_required("admin", "teacher", "student")
@feature_required("live_examinations")
def api_list_exams() -> Any:
    if is_rate_limited("api_v1_exams", max_attempts=120, window_sec=60):
        return jsonify({"ok": False, "error": "Rate limit exceeded."}), 429
    actor = get_current_actor()
    pg = PaginationParams.from_request_args(
        request.args,
        allowed_sort_fields=("id", "name", "exam_date", "status"),
        default_sort_by="id",
        default_sort_order="desc",
    )
    clauses: List[str] = []
    params: List[Any] = []
    conn = get_db_connection()
    try:
        if actor["role"] == "student":
            stu = conn.execute("SELECT school_class FROM students WHERE id = ?", (actor["user_id"],)).fetchone()
            s_cls = str(stu["school_class"] or "").strip() if stu else ""
            clauses.append("(LOWER(COALESCE(target_class,'')) IN ('', 'all') OR LOWER(COALESCE(target_class,'')) = LOWER(?))")
            params.append(s_cls)
            clauses.append("COALESCE(status,'') <> 'Draft'")
        elif actor["role"] == "teacher":
            clauses.append("(id IN (SELECT exam_id FROM exam_subjects WHERE assigned_teacher_id = ?) OR id IN (SELECT exam_id FROM teacher_subject_assignments WHERE teacher_id = ?) OR LOWER(COALESCE(target_class,'')) IN (SELECT LOWER(school_class) FROM class_teacher_assignments WHERE teacher_id = ?))")
            params.extend([actor["user_id"], actor["user_id"], actor["user_id"]])
        apply_filters(
            clauses,
            params,
            filters=request.args,
            allowed_filters={"status": "status", "academic_session": "academic_session"},
            search=pg.search,
            search_columns=("name", "exam_type", "target_class"),
        )
        res = paginate_query(
            conn,
            table_sql="exams",
            select_columns="id, name, exam_type, academic_session, exam_date, exam_end_date, target_class, status, results_published",
            where_clauses=clauses,
            params=params,
            allowed_sort_map={"id": "id", "name": "name", "exam_date": "exam_date", "status": "status"},
            pagination=pg,
            default_sort_expr="id",
            default_sort_order="DESC",
        )
    finally:
        conn.close()
    return _std_page_response(res)


@api_v1_ext_bp.route("/results")
@roles_required("admin", "teacher", "student")
def api_list_results() -> Any:
    if is_rate_limited("api_v1_results", max_attempts=120, window_sec=60):
        return jsonify({"ok": False, "error": "Rate limit exceeded."}), 429
    actor = get_current_actor()
    pg = PaginationParams.from_request_args(
        request.args,
        allowed_sort_fields=("id", "total_score", "percentage", "computed_at_utc"),
        default_sort_by="id",
        default_sort_order="desc",
    )
    clauses: List[str] = []
    params: List[Any] = []
    if actor["role"] == "student":
        clauses.append("user_role = 'student' AND user_id = ?")
        params.append(actor["user_id"])
        clauses.append("test_id IN (SELECT id FROM mock_tests WHERE LOWER(COALESCE(result_visibility,'immediate')) IN ('immediate','after_submit'))")
    elif actor["role"] == "teacher":
        clauses.append("test_id IN (SELECT id FROM mock_tests WHERE created_by_role = 'teacher' AND created_by_id = ?)")
        params.append(actor["user_id"])
    from exam_system.database.connection import get_exam_db_connection
    conn = get_exam_db_connection()
    try:
        res = paginate_query(
            conn,
            table_sql="mock_test_results",
            select_columns="id, attempt_id, test_id, user_role, user_id, total_score, max_marks, percentage, passed, accuracy_pct, computed_at_utc",
            where_clauses=clauses,
            params=params,
            allowed_sort_map={"id": "id", "total_score": "total_score", "percentage": "percentage", "computed_at_utc": "computed_at_utc"},
            pagination=pg,
            default_sort_expr="id",
            default_sort_order="DESC",
        )
    finally:
        conn.close()
    return _std_page_response(res)


@api_v1_ext_bp.route("/audit-logs")
@roles_required("admin", "developer")
def api_list_audit_logs() -> Any:
    if is_rate_limited("api_v1_audit", max_attempts=60, window_sec=60):
        return jsonify({"ok": False, "error": "Rate limit exceeded."}), 429
    pg = PaginationParams.from_request_args(
        request.args,
        allowed_sort_fields=("id", "created_at_utc", "event_type", "actor_role"),
        default_sort_by="id",
        default_sort_order="desc",
    )
    clauses: List[str] = []
    params: List[Any] = []
    apply_filters(
        clauses,
        params,
        filters=request.args,
        allowed_filters={"event_type": "event_type", "actor_role": "actor_role"},
        search=pg.search,
        search_columns=("summary", "actor_name", "event_type"),
        date_column="created_at_utc",
        date_from=pg.date_from,
        date_to=pg.date_to,
    )
    conn = get_db_connection()
    try:
        res = paginate_query(
            conn,
            table_sql="audit_events",
            select_columns="id, event_type, actor_role, actor_id, actor_name, target_type, target_id, summary, ip_address, created_at_utc",
            where_clauses=clauses,
            params=params,
            allowed_sort_map={"id": "id", "created_at_utc": "created_at_utc", "event_type": "event_type", "actor_role": "actor_role"},
            pagination=pg,
            default_sort_expr="id",
            default_sort_order="DESC",
            cursor_column="id",
        )
    finally:
        conn.close()
    return _std_page_response(res)


@api_v1_ext_bp.route("/developer/metrics")
@roles_required("developer", "admin")
def api_developer_metrics() -> Any:
    """Operational diagnostics ONLY — zero financial totals or student PII."""
    if is_rate_limited("api_v1_metrics", max_attempts=30, window_sec=60):
        return jsonify({"ok": False, "error": "Rate limit exceeded."}), 429
    from app.core.cache import ttl_stats
    from app.core.sessions import get_active_session_count
    from app.version import APP_VERSION
    from exam_system.database.connection import exam_db_status
    conn = get_db_connection()
    try:
        journal = conn.execute("PRAGMA journal_mode").fetchone()[0]
        fk = conn.execute("PRAGMA foreign_keys").fetchone()[0]
        integrity = conn.execute("PRAGMA quick_check").fetchone()[0]
        active_web_sessions = get_active_session_count(conn=conn)
        open_privacy = int(conn.execute("SELECT COUNT(*) FROM privacy_requests WHERE status IN ('open','in_review')").fetchone()[0])
        flags_map = get_feature_bool_map(conn=conn)
        enabled_flags = sum(1 for v in flags_map.values() if v)
        total_flags = len(flags_map)
        audit_cnt = int(conn.execute("SELECT COUNT(*) FROM audit_events").fetchone()[0])
    finally:
        conn.close()
    return api_ok({
        "version": APP_VERSION,
        "sqlite_journal_mode": str(journal),
        "foreign_keys_enabled": bool(int(fk)),
        "db_quick_check": str(integrity),
        "active_web_sessions": active_web_sessions,
        "open_privacy_requests": open_privacy,
        "feature_flags_enabled": enabled_flags,
        "feature_flags_total": total_flags,
        "audit_events_count": audit_cnt,
        "ttl_cache": ttl_stats(),
        "exam_db": exam_db_status(),
    })
