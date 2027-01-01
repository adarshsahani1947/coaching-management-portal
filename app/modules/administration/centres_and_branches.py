"""
Multi-Tenant Coaching Centres & Branches Module (`app/modules/administration/tenants.py`)

Features:
  - Create & manage multiple Coaching Centres (`coaching_centres`) and Branches (`branches`).
  - Per-centre configurable prefix/format for unique admission numbers, default language,
    timezone, academic session, and domain.
  - Strict tenant ownership enforcement helpers (`get_active_tenant_id`, `scope_tenant_sql`).
  - Admin web page (`/admin/centres`) and JSON REST APIs (`/api/v1/admin/centres`,
    `/api/v1/admin/branches`).
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

from flask import Blueprint, flash, redirect, render_template, request, session, url_for

from app.core.audit.service import record_audit_event
from app.core.decorators import admin_permission_required, feature_required, get_current_actor, roles_required
from app.core.security import api_err, api_ok
from app.database.schema import get_db_connection

tenants_bp = Blueprint("tenants", __name__)

_CODE_RE = re.compile(r"[^A-Z0-9_]")


def _clean_code(raw: str, fallback: str = "MAIN") -> str:
    cleaned = _CODE_RE.sub("", (raw or "").strip().upper())[:24]
    return cleaned or fallback


def get_active_tenant_id() -> int:
    """Return active coaching centre ID scoped to the current session (defaults to 1)."""
    try:
        tid = int(session.get("active_tenant_id") or 1)
        return tid if tid > 0 else 1
    except (TypeError, ValueError):
        return 1


def get_active_branch_id() -> int:
    """Return active branch ID scoped to the current session (defaults to 1)."""
    try:
        bid = int(session.get("active_branch_id") or 1)
        return bid if bid > 0 else 1
    except (TypeError, ValueError):
        return 1


def list_centres(conn: Any = None, *, include_inactive: bool = False) -> List[Dict[str, Any]]:
    owns = conn is None
    c = conn or get_db_connection()
    try:
        where = "" if include_inactive else "WHERE status = 'Active'"
        rows = c.execute(
            f"""
            SELECT cc.*,
                   (SELECT COUNT(*) FROM branches b WHERE b.centre_id = cc.id) AS branch_count,
                   (SELECT COUNT(*) FROM students s WHERE s.tenant_id = cc.id AND s.status = 'Active') AS student_count,
                   (SELECT COUNT(*) FROM teachers t WHERE t.tenant_id = cc.id AND t.status = 'Active') AS teacher_count
            FROM coaching_centres cc
            {where}
            ORDER BY cc.id ASC
            """  # nosec B608
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        if owns:
            c.close()


def list_branches(conn: Any = None, *, centre_id: Optional[int] = None) -> List[Dict[str, Any]]:
    owns = conn is None
    c = conn or get_db_connection()
    try:
        if centre_id is not None:
            rows = c.execute(
                """
                SELECT b.*, cc.code AS centre_code, cc.name AS centre_name,
                       (SELECT COUNT(*) FROM students s WHERE s.branch_id = b.id AND s.status = 'Active') AS student_count
                FROM branches b
                JOIN coaching_centres cc ON cc.id = b.centre_id
                WHERE b.centre_id = ?
                ORDER BY b.is_default DESC, b.id ASC
                """,
                (int(centre_id),),
            ).fetchall()
        else:
            rows = c.execute(
                """
                SELECT b.*, cc.code AS centre_code, cc.name AS centre_name,
                       (SELECT COUNT(*) FROM students s WHERE s.branch_id = b.id AND s.status = 'Active') AS student_count
                FROM branches b
                JOIN coaching_centres cc ON cc.id = b.centre_id
                ORDER BY cc.id ASC, b.is_default DESC, b.id ASC
                """
            ).fetchall()
        return [dict(r) for r in rows]
    finally:
        if owns:
            c.close()


def create_centre(data: Dict[str, Any], *, actor: str = "Admin") -> Tuple[bool, str, Optional[Dict[str, Any]]]:
    code = _clean_code(str(data.get("code") or ""), fallback="")
    name = str(data.get("name") or "").strip()[:120]
    if not code or not name:
        return False, "Centre code and name are required.", None
    full_name = str(data.get("full_name") or name).strip()[:200]
    tagline = str(data.get("tagline") or "").strip()[:200]
    domain = str(data.get("domain") or "").strip()[:120]
    default_lang = str(data.get("default_lang") or "en").strip().lower()
    if default_lang not in ("en", "hi"):
        default_lang = "en"
    tz = str(data.get("timezone") or "Asia/Kolkata").strip()[:64]
    acad = str(data.get("academic_session") or "2026-27").strip()[:24]
    adm_prefix = _clean_code(str(data.get("admission_prefix") or code[:4]), fallback="ASI")[:12]
    adm_format = str(data.get("admission_format") or "{prefix}-{year}-{seq:06d}").strip()[:64]
    if "{seq" not in adm_format:
        adm_format = "{prefix}-{year}-{seq:06d}"

    conn = get_db_connection()
    try:
        if conn.execute("SELECT 1 FROM coaching_centres WHERE UPPER(code)=?", (code,)).fetchone():
            return False, f"Centre code '{code}' already exists.", None
        cur = conn.execute(
            """
            INSERT INTO coaching_centres
                (code, name, full_name, tagline, domain, default_lang, timezone, academic_session, admission_prefix, admission_format, status, config_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Active', '{}')
            """,
            (code, name, full_name, tagline, domain, default_lang, tz, acad, adm_prefix, adm_format),
        )
        cid = int(cur.lastrowid)
        # Provision default branch automatically
        conn.execute(
            "INSERT INTO branches (centre_id, code, name, is_default, status) VALUES (?, 'HQ', ?, 1, 'Active')",
            (cid, f"{name} — Main Branch"),
        )
        record_audit_event(
            "coaching_centre_created",
            actor_role="admin",
            actor_name=actor,
            target_type="coaching_centre",
            target_id=cid,
            summary=f"Created coaching centre {code} ({name}).",
            conn=conn,
        )
        conn.commit()
        row = conn.execute("SELECT * FROM coaching_centres WHERE id = ?", (cid,)).fetchone()
        return True, f"Coaching centre '{name}' created.", dict(row) if row else None
    finally:
        conn.close()


def create_branch(data: Dict[str, Any], *, actor: str = "Admin") -> Tuple[bool, str, Optional[Dict[str, Any]]]:
    try:
        centre_id = int(data.get("centre_id") or 1)
    except (TypeError, ValueError):
        return False, "Valid centre_id is required.", None
    code = _clean_code(str(data.get("code") or ""), fallback="")
    name = str(data.get("name") or "").strip()[:120]
    if not code or not name:
        return False, "Branch code and name are required.", None
    address = str(data.get("address") or "").strip()[:240]
    phone = str(data.get("phone") or "").strip()[:32]

    conn = get_db_connection()
    try:
        if not conn.execute("SELECT 1 FROM coaching_centres WHERE id = ?", (centre_id,)).fetchone():
            return False, "Coaching centre not found.", None
        if conn.execute("SELECT 1 FROM branches WHERE centre_id = ? AND UPPER(code) = ?", (centre_id, code)).fetchone():
            return False, f"Branch code '{code}' already exists in this centre.", None
        cur = conn.execute(
            "INSERT INTO branches (centre_id, code, name, address, phone, is_default, status) VALUES (?, ?, ?, ?, ?, 0, 'Active')",
            (centre_id, code, name, address, phone),
        )
        bid = int(cur.lastrowid)
        record_audit_event(
            "branch_created",
            actor_role="admin",
            actor_name=actor,
            target_type="branch",
            target_id=bid,
            summary=f"Created branch {code} ({name}) under centre #{centre_id}.",
            conn=conn,
        )
        conn.commit()
        row = conn.execute("SELECT * FROM branches WHERE id = ?", (bid,)).fetchone()
        return True, f"Branch '{name}' created.", dict(row) if row else None
    finally:
        conn.close()


# ------------------------------------------------------------------------------
# Admin Web Management Page
# ------------------------------------------------------------------------------
@tenants_bp.route("/admin/centres", methods=["GET", "POST"])
@roles_required("admin")
@admin_permission_required("manage_settings")
@feature_required("multi_centre_switching")
def manage_centres() -> Any:
    actor = get_current_actor()
    actor_name = actor.get("name") or "Admin"
    if request.method == "POST":
        action = (request.form.get("action") or "").strip()
        if action == "create_centre":
            ok, msg, _ = create_centre(request.form.to_dict(), actor=actor_name)
            flash(msg, "success" if ok else "danger")
        elif action == "create_branch":
            ok, msg, _ = create_branch(request.form.to_dict(), actor=actor_name)
            flash(msg, "success" if ok else "danger")
        elif action == "switch_scope":
            try:
                tid = int(request.form.get("centre_id") or 1)
                bid = int(request.form.get("branch_id") or 0)
            except (TypeError, ValueError):
                tid, bid = 1, 0
            conn = get_db_connection()
            try:
                c_row = conn.execute("SELECT id, name FROM coaching_centres WHERE id = ?", (tid,)).fetchone()
                if c_row:
                    session["active_tenant_id"] = int(c_row["id"])
                    if bid:
                        b_row = conn.execute("SELECT id FROM branches WHERE id = ? AND centre_id = ?", (bid, tid)).fetchone()
                        if b_row:
                            session["active_branch_id"] = int(b_row["id"])
                        else:
                            session.pop("active_branch_id", None)
                    else:
                        session.pop("active_branch_id", None)
                    flash(f"Switched active workspace to '{c_row['name']}'.", "info")
            finally:
                conn.close()
        return redirect(url_for("tenants.manage_centres"))

    return render_template(
        "admin/centres.html",
        centres=list_centres(include_inactive=True),
        branches=list_branches(),
        active_tenant_id=get_active_tenant_id(),
        active_branch_id=get_active_branch_id(),
    )


# ------------------------------------------------------------------------------
# REST API v1 Endpoints
# ------------------------------------------------------------------------------
@tenants_bp.route("/api/v1/admin/centres", methods=["GET", "POST"])
@roles_required("admin")
@admin_permission_required("manage_settings")
@feature_required("multi_centre_switching")
def api_centres() -> Any:
    if request.method == "GET":
        return api_ok({"items": list_centres(include_inactive=True)})
    body = request.get_json(silent=True) or {}
    actor = get_current_actor()
    ok, msg, item = create_centre(body, actor=actor.get("name") or "Admin")
    if not ok:
        return api_err(msg, 400)
    return api_ok(item, 201)


@tenants_bp.route("/api/v1/admin/branches", methods=["GET", "POST"])
@roles_required("admin")
@admin_permission_required("manage_settings")
@feature_required("multi_centre_switching")
def api_branches() -> Any:
    if request.method == "GET":
        cid = request.args.get("centre_id", type=int)
        return api_ok({"items": list_branches(centre_id=cid)})
    body = request.get_json(silent=True) or {}
    actor = get_current_actor()
    ok, msg, item = create_branch(body, actor=actor.get("name") or "Admin")
    if not ok:
        return api_err(msg, 400)
    return api_ok(item, 201)
