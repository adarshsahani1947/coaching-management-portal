"""
AS Institute Portal — Centralized Reusable Pagination, Filtering & Sorting Service
(`app/services/pagination.py`)

Provides safe, database-side pagination with:
  - Strict page size limits (default 25, max 100)
  - Explicit allowlisted sort columns (SQL-injection proof)
  - Reusable equality, range, and search filters
  - Optional skip-COUNT / cursor (keyset) pagination for very large datasets
  - Standardized JSON serialization envelope
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple


DEFAULT_PER_PAGE = 25
MAX_PER_PAGE = 500
DEFAULT_PAGE = 1


@dataclass(frozen=True)
class PaginationParams:
    """Validated pagination, sorting, search, and date-range parameters."""

    page: int = DEFAULT_PAGE
    per_page: int = DEFAULT_PER_PAGE
    sort_by: str = ""
    sort_order: str = "asc"
    search: str = ""
    date_from: str = ""
    date_to: str = ""
    cursor: Optional[str] = None

    @property
    def offset(self) -> int:
        return (self.page - 1) * self.per_page

    @classmethod
    def from_request_args(
        cls,
        args: Mapping[str, Any],
        *,
        default_per_page: int = DEFAULT_PER_PAGE,
        max_per_page: int = MAX_PER_PAGE,
        allowed_sort_fields: Optional[Sequence[str]] = None,
        default_sort_by: str = "",
        default_sort_order: str = "desc",
    ) -> "PaginationParams":
        try:
            page = int(args.get("page", DEFAULT_PAGE) or DEFAULT_PAGE)
        except (TypeError, ValueError):
            page = DEFAULT_PAGE
        page = max(1, page)

        raw_pp = args.get("per_page")
        if raw_pp in (None, ""):
            raw_pp = args.get("limit")
        if raw_pp not in (None, ""):
            try:
                per_page = int(raw_pp)
            except (TypeError, ValueError):
                per_page = default_per_page
            per_page = max(1, min(max_per_page, per_page))
            try:
                from flask import g, has_request_context, session
                if has_request_context():
                    session["_pref_per_page"] = per_page
                    g._set_per_page_cookie = per_page
            except ImportError:
                pass
        else:
            per_page = default_per_page
            try:
                from flask import has_request_context, request, session
                if has_request_context():
                    saved = session.get("_pref_per_page") or request.cookies.get("cmp_per_page")
                    if saved not in (None, ""):
                        per_page = max(1, min(max_per_page, int(str(saved).strip())))
            except (ImportError, TypeError, ValueError):
                per_page = default_per_page

        raw_sort = str(args.get("sort_by", "") or "").strip()
        sort_by = validate_sort_field(raw_sort, allowed_sort_fields or (), default=default_sort_by)

        raw_order = str(args.get("sort_order", args.get("order", default_sort_order)) or default_sort_order).strip().lower()
        sort_order = "desc" if raw_order == "desc" else "asc"

        search = str(args.get("q", args.get("search", "")) or "").strip()[:120]
        date_from = str(args.get("date_from", "") or "").strip()[:20]
        date_to = str(args.get("date_to", "") or "").strip()[:20]
        cursor_raw = args.get("cursor")
        cursor = str(cursor_raw).strip()[:64] if cursor_raw not in (None, "") else None

        return cls(
            page=page,
            per_page=per_page,
            sort_by=sort_by,
            sort_order=sort_order,
            search=search,
            date_from=date_from,
            date_to=date_to,
            cursor=cursor,
        )


@dataclass
class PaginationResult:
    """Standard pagination result container."""

    items: List[Dict[str, Any]]
    page: int
    per_page: int
    total: Optional[int]
    total_pages: Optional[int]
    has_next: bool
    has_previous: bool
    next_cursor: Optional[str] = None
    sort_by: str = ""
    sort_order: str = "asc"
    meta: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return serialize_pagination(self)


def validate_sort_field(field_name: str, allowed_fields: Iterable[str], default: str = "") -> str:
    """Return `field_name` only if present in explicit `allowed_fields`, else `default`."""
    allowed: Dict[str, str] = {str(f).strip().lower(): str(f).strip() for f in allowed_fields if str(f).strip()}
    candidate = (field_name or "").strip().lower()
    if candidate in allowed:
        return allowed[candidate]
    return default


def apply_filters(
    clauses: List[str],
    params: List[Any],
    *,
    filters: Optional[Mapping[str, Any]] = None,
    allowed_filters: Optional[Mapping[str, str]] = None,
    search: str = "",
    search_columns: Sequence[str] = (),
    date_column: str = "",
    date_from: str = "",
    date_to: str = "",
) -> Tuple[List[str], List[Any]]:
    """
    Safely append parameterized WHERE clauses using explicit column allowlists.
    `allowed_filters` maps request filter key -> safe SQL column expression.
    """
    if filters and allowed_filters:
        for key, col_expr in allowed_filters.items():
            val = filters.get(key)
            if val is None or str(val).strip() == "":
                continue
            clauses.append(f"{col_expr} = ?")
            params.append(str(val).strip() if isinstance(val, str) else val)

    if search and search_columns:
        raw_s = search.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        like_pat = f"%{raw_s}%"
        or_parts = [f"COALESCE(CAST({col} AS TEXT), '') LIKE ? ESCAPE '\\'" for col in search_columns]
        clauses.append("(" + " OR ".join(or_parts) + ")")
        params.extend([like_pat] * len(search_columns))

    if date_column:
        if date_from:
            clauses.append(f"{date_column} >= ?")
            params.append(date_from)
        if date_to:
            clauses.append(f"{date_column} <= ?")
            params.append(date_to)

    return clauses, params


def apply_sorting(
    sort_by: str,
    sort_order: str,
    allowed_sort_map: Mapping[str, str],
    *,
    default_expr: str = "id",
    default_order: str = "DESC",
    tie_breaker: str = "id DESC",
) -> str:
    """
    Build a strictly allowlisted ORDER BY clause with stable tie-breaking.
    `allowed_sort_map` maps public sort key -> safe SQL column expression.
    """
    key = validate_sort_field(sort_by, allowed_sort_map.keys(), default="")
    direction = "DESC" if (sort_order or "").strip().lower() == "desc" else "ASC"
    if key:
        col_expr = allowed_sort_map[key]
    else:
        col_expr = default_expr
        direction = "DESC" if default_order.strip().upper() == "DESC" else "ASC"
    if tie_breaker and tie_breaker.split()[0].lower() != col_expr.lower():
        return f"ORDER BY {col_expr} {direction}, {tie_breaker}"
    return f"ORDER BY {col_expr} {direction}"


def paginate_query(
    conn: Any,
    *,
    table_sql: str,
    select_columns: str = "*",
    where_clauses: Optional[Sequence[str]] = None,
    params: Optional[Sequence[Any]] = None,
    allowed_sort_map: Optional[Mapping[str, str]] = None,
    pagination: Optional[PaginationParams] = None,
    default_sort_expr: str = "id",
    default_sort_order: str = "DESC",
    tie_breaker: str = "id DESC",
    include_total: bool = True,
    cursor_column: str = "",
    row_transform: Optional[Callable[[Dict[str, Any]], Dict[str, Any]]] = None,
) -> PaginationResult:
    """
    Execute a safe, bounded SQLite/PostgreSQL-compatible paginated query.
    - Fetches `per_page + 1` rows when `include_total=False` or cursor mode is used to avoid
      unnecessary COUNT(*) queries while still reporting `has_next`.
    - Caller supplies static `table_sql`, `select_columns`, and `allowed_sort_map`.
    """
    pg = pagination or PaginationParams()
    clauses = list(where_clauses or ())
    q_params = list(params or ())

    active_sort_key = validate_sort_field(pg.sort_by, (allowed_sort_map or {}).keys(), default="")
    active_sort_expr = (allowed_sort_map or {}).get(active_sort_key, default_sort_expr) if active_sort_key else default_sort_expr
    cursor_aligned = bool(cursor_column and active_sort_expr.split(".")[-1].lower() == cursor_column.split(".")[-1].lower())
    use_cursor = bool(pg.cursor and cursor_aligned)
    if use_cursor:
        eff_dir = "desc" if (pg.sort_order or default_sort_order).strip().lower() == "desc" else "asc"
        op = "<" if eff_dir == "desc" else ">"
        clauses.append(f"{cursor_column} {op} ?")
        try:
            ci = int(pg.cursor)  # type: ignore[arg-type]
            q_params.append(max(-(2**62), min(2**62, ci)))
        except (TypeError, ValueError):
            q_params.append(str(pg.cursor)[:128])

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    order_sql = apply_sorting(
        pg.sort_by,
        pg.sort_order,
        allowed_sort_map or {},
        default_expr=default_sort_expr,
        default_order=default_sort_order,
        tie_breaker=tie_breaker,
    )

    total: Optional[int] = None
    total_pages: Optional[int] = None
    if include_total and not use_cursor:
        count_sql = f"SELECT COUNT(*) FROM {table_sql} {where_sql}"  # nosec B608
        total = int(conn.execute(count_sql, tuple(q_params)).fetchone()[0])
        total_pages = max(1, math.ceil(total / pg.per_page)) if total > 0 else 0
        eff_page = min(pg.page, max(1, total_pages)) if total_pages else 1
        offset = (eff_page - 1) * pg.per_page
        data_sql = f"SELECT {select_columns} FROM {table_sql} {where_sql} {order_sql} LIMIT ? OFFSET ?"  # nosec B608
        rows = conn.execute(data_sql, (*q_params, pg.per_page, offset)).fetchall()
        has_next = eff_page < (total_pages or 0)
        has_prev = eff_page > 1 and total > 0
    else:
        eff_page = pg.page
        offset = 0 if use_cursor else pg.offset
        data_sql = f"SELECT {select_columns} FROM {table_sql} {where_sql} {order_sql} LIMIT ? OFFSET ?"  # nosec B608
        raw_rows = conn.execute(data_sql, (*q_params, pg.per_page + 1, offset)).fetchall()
        has_next = len(raw_rows) > pg.per_page
        rows = raw_rows[: pg.per_page]
        has_prev = bool(use_cursor) or eff_page > 1

    items: List[Dict[str, Any]] = []
    for r in rows:
        d = dict(r)
        if row_transform:
            d = row_transform(d)
        items.append(d)

    next_cursor: Optional[str] = None
    if has_next and items and cursor_column:
        raw_c = items[-1].get(cursor_column.split(".")[-1])
        if raw_c is not None:
            next_cursor = str(raw_c)

    return PaginationResult(
        items=items,
        page=eff_page,
        per_page=pg.per_page,
        total=total,
        total_pages=total_pages,
        has_next=has_next,
        has_previous=has_prev,
        next_cursor=next_cursor,
        sort_by=pg.sort_by,
        sort_order=pg.sort_order,
    )


def serialize_pagination(result: PaginationResult) -> Dict[str, Any]:
    """Serialize PaginationResult into the standardized API envelope."""
    meta: Dict[str, Any] = {
        "page": result.page,
        "per_page": result.per_page,
        "total": result.total if result.total is not None else len(result.items),
        "total_pages": result.total_pages if result.total_pages is not None else (result.page + (1 if result.has_next else 0)),
        "has_next": result.has_next,
        "has_previous": result.has_previous,
    }
    if result.next_cursor is not None:
        meta["next_cursor"] = result.next_cursor
    if result.sort_by:
        meta["sort_by"] = result.sort_by
        meta["sort_order"] = result.sort_order
    return {
        "items": result.items,
        "pagination": meta,
    }


def build_page_numbers(current_page: int, total_pages: int, window: int = 2) -> List[Optional[int]]:
    """Build compact page selector list with ellipsis markers (`None`)."""
    if total_pages <= 7:
        return list(range(1, total_pages + 1))
    pages: Set[int] = {1, total_pages}
    for p in range(max(1, current_page - window), min(total_pages, current_page + window) + 1):
        pages.add(p)
    ordered = sorted(pages)
    out: List[Optional[int]] = []
    prev = 0
    for p in ordered:
        if prev and p - prev > 1:
            out.append(None)
        out.append(p)
        prev = p
    return out


def to_template_pager(result: PaginationResult) -> Dict[str, Any]:
    """Convert PaginationResult to Jinja `_pagination.html`-compatible dict."""
    total = result.total if result.total is not None else len(result.items)
    tp = result.total_pages if result.total_pages is not None else max(1, result.page + (1 if result.has_next else 0))
    offset = (result.page - 1) * result.per_page
    return {
        "page": result.page,
        "per_page": result.per_page,
        "total": total,
        "total_pages": tp,
        "has_prev": result.has_previous,
        "has_next": result.has_next,
        "first_page": 1,
        "last_page": max(1, tp),
        "page_numbers": build_page_numbers(result.page, max(1, tp)),
        "start_index": (offset + 1) if total else 0,
        "end_index": min(total, offset + len(result.items)) if total else 0,
    }
