"""
Coaching Management Portal — Productivity & Institute Manager Suite (`productivity_bp`)
Covers:
  1. Structured Academic Classes & Batches (with Hindi name, default monthly fee, timing, room, capacity)
  2. 1-Click Fee Defaulters List, Concession Discounts & Privacy-Safe WhatsApp Reminders
  3. Daily Cash-Register Closing Summary & Institute Expense Ledger (Net Surplus)
  4. Admission Enquiry / Lead Follow-Up CRM with 1-Click Enroll Prefill
  5. Preview-First Bulk Student CSV Import (atomic YYNNN/YYNNNN allocation) & Active Roster Export
  6. Class/Batch-Scoped Study Notes & Homework Distribution (strict RBAC file serving)
  7. Post-Test Weak-Topic Action List & Question Health Report (Exam DB analytics)
  8. Student Auto-Built Mistake Notebook & Shareable Weekly Progress Card
  9. Admin System Diagnostics & One-Click Online Backup Health
"""

from __future__ import annotations

import csv
import io
import json
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

from flask import (
    Blueprint,
    Response,
    flash,
    redirect,
    render_template,
    request,
    send_from_directory,
    session,
    url_for,
)
from werkzeug.utils import secure_filename

from app.config.settings import (
    PRIVATE_DOCS_DIR,
    STORAGE_DIR,
    get_admin_filter_class_options,
    get_configured_batch_options,
    get_configured_class_options,
    get_default_academic_session,
    get_institute_config,
    now_in_timezone,
    validate_configured_class_batch,
)
from app.core.decorators import admin_permission_required
from app.core.security import (
    admin_required,
    get_actor_label,
    get_active_web_session,
    hash_password,
    require_module,
    student_required,
    teacher_required,
)
from app.database.schema import db_transaction, get_all_settings, get_db_connection, get_db_path, set_setting
from app.services.portal_helpers import (
    ALLOWED_DOC_EXTS,
    MONTH_NAMES,
    csv_safe,
    generate_next_roll_number,
    get_teacher_class_assignments,
    invalidate_search_cache,
    is_female_record,
    resolve_per_page,
    safe_float,
    safe_whatsapp_phone,
    save_validated_upload,
    search_rows_cached,
    validate_phone,
)

productivity_bp = Blueprint("productivity", __name__)

_STUDY_ALLOWED_EXTS = ALLOWED_DOC_EXTS | {".txt"}
_MAX_STUDY_BYTES = 5 * 1024 * 1024
_EXPENSE_CATEGORIES = ("Rent", "Electricity", "Printing & Notes", "Stationery", "Maintenance", "Marketing", "Refreshments", "Other")
_ENQUIRY_STATUSES = ("New", "Called", "Visited", "Joined", "Lost")
_MATERIAL_TYPES = ("Notes", "Homework", "Assignment", "Formula Sheet", "Model Paper")


def _teacher_allowed_pairs(conn: Any, teacher_id: int) -> List[Tuple[str, str]]:
    out: List[Tuple[str, str]] = []
    for r in get_teacher_class_assignments(conn, teacher_id):
        sc = str(r.get("school_class") or "").strip()
        sb = str(r.get("batch") or "").strip()
        if sc:
            out.append((sc, sb))
    return out


def _matches_allowed_pairs(school_class: str, batch: str, allowed: List[Tuple[str, str]]) -> bool:
    if not allowed:
        return False
    sc = (school_class or "").strip().lower()
    sb = (batch or "").strip().lower()
    for ac, ab in allowed:
        if sc == ac.lower() and (not ab or not sb or sb == ab.lower()):
            return True
    return False


def _ensure_academic_tables_seeded(conn: Any) -> None:
    """Seed `academic_classes` and `academic_batches` from current configured options if empty."""
    st = get_all_settings(conn)
    cfg = get_institute_config()
    now_str = now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")
    cls_cnt = int(conn.execute("SELECT COUNT(*) FROM academic_classes").fetchone()[0])
    if cls_cnt == 0:
        for idx, cname in enumerate(get_configured_class_options(st, cfg), start=1):
            conn.execute(
                "INSERT OR IGNORE INTO academic_classes (name, sort_order, is_active, created_at) VALUES (?, ?, 1, ?)",
                (cname, idx, now_str),
            )
    bch_cnt = int(conn.execute("SELECT COUNT(*) FROM academic_batches").fetchone()[0])
    if bch_cnt == 0:
        for idx, bname in enumerate(get_configured_batch_options(st, cfg), start=1):
            conn.execute(
                "INSERT OR IGNORE INTO academic_batches (name, sort_order, is_active, created_at) VALUES (?, ?, 1, ?)",
                (bname, idx, now_str),
            )


def _sync_academic_settings_from_tables(conn: Any, actor: str) -> None:
    cls_names = [
        str(r["name"]).strip()
        for r in conn.execute("SELECT name FROM academic_classes WHERE is_active=1 ORDER BY sort_order ASC, id ASC").fetchall()
        if str(r["name"] or "").strip()
    ]
    bch_names = [
        str(r["name"]).strip()
        for r in conn.execute("SELECT name FROM academic_batches WHERE is_active=1 ORDER BY sort_order ASC, id ASC").fetchall()
        if str(r["name"] or "").strip()
    ]
    if cls_names:
        set_setting("class_options", ", ".join(cls_names), updated_by=actor, conn=conn)
    if bch_names:
        set_setting("batch_options", ", ".join(bch_names), updated_by=actor, conn=conn)


def get_structured_academic_catalog(conn: Any) -> Dict[str, Any]:
    """Return active structured classes, batches, and a class->default_monthly_fee map."""
    try:
        classes = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM academic_classes WHERE is_active=1 ORDER BY sort_order ASC, id ASC"
            ).fetchall()
        ]
        batches = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM academic_batches WHERE is_active=1 ORDER BY sort_order ASC, id ASC"
            ).fetchall()
        ]
    except Exception:
        classes, batches = [], []
    fee_map = {str(c["name"]): float(c.get("default_monthly_fee") or 0.0) for c in classes}
    return {"classes": classes, "batches": batches, "class_fee_map": fee_map}


def compute_effective_monthly_fee(student: Dict[str, Any]) -> Dict[str, float]:
    base = max(0.0, safe_float(student.get("monthly_fee"), 0.0))
    bus = max(0.0, safe_float(student.get("bus_monthly_fee"), 0.0))
    pct = max(0.0, min(100.0, safe_float(student.get("fee_concession_pct"), 0.0)))
    flat = max(0.0, safe_float(student.get("fee_concession_amount"), 0.0))
    discount = round(min(base, (base * pct / 100.0) + flat), 2)
    net_tuition = round(max(0.0, base - discount), 2)
    total = round(net_tuition + bus, 2)
    return {"base": base, "discount": discount, "net_tuition": net_tuition, "bus": bus, "total": total}


def get_backup_health_summary() -> Dict[str, Any]:
    """Inspect `storage/backups/` for latest SQLite backup age & health badge."""
    bdir = Path(STORAGE_DIR) / "backups"
    files: List[Path] = []
    if bdir.exists():
        files = sorted(bdir.glob("*.sqlite3"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not files:
        return {
            "count": 0,
            "latest_name": "",
            "latest_size_kb": 0.0,
            "age_hours": None,
            "label": "No Backup Yet",
            "tone": "danger",
            "files": [],
        }
    latest = files[0]
    age_sec = max(0.0, datetime.now(timezone.utc).timestamp() - latest.stat().st_mtime)
    age_hr = round(age_sec / 3600.0, 1)
    if age_hr < 48:
        tone, lbl = "success", f"Healthy ({age_hr:.0f}h ago)" if age_hr >= 1 else "Healthy (<1h ago)"
    elif age_hr < 168:
        tone, lbl = "warning", f"Aging ({age_hr / 24.0:.1f}d ago)"
    else:
        tone, lbl = "danger", f"Overdue ({age_hr / 24.0:.0f}d ago)"
    listing = [
        {
            "name": fp.name,
            "size_kb": round(fp.stat().st_size / 1024.0, 1),
            "mtime_str": datetime.fromtimestamp(fp.stat().st_mtime).strftime("%Y-%m-%d %H:%M"),
        }
        for fp in files[:15]
    ]
    return {
        "count": len(files),
        "latest_name": latest.name,
        "latest_size_kb": round(latest.stat().st_size / 1024.0, 1),
        "age_hours": age_hr,
        "label": lbl,
        "tone": tone,
        "files": listing,
    }


# ------------------------------------------------------------------------------
# 1. Structured Academic Classes & Batches Manager
# ------------------------------------------------------------------------------
@productivity_bp.route("/admin/academic-structure", methods=["GET", "POST"])
@admin_required
@admin_permission_required("manage_academics")
def academic_structure() -> Any:
    actor, _ = get_actor_label("admin")
    conn = get_db_connection()
    try:
        _ensure_academic_tables_seeded(conn)
        conn.commit()
        if request.method == "POST":
            action = (request.form.get("action") or "").strip()
            now_str = now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")
            if action == "save_class":
                cid = request.form.get("id", type=int)
                name = (request.form.get("name") or "").strip()[:60]
                name_hi = (request.form.get("name_hi") or "").strip()[:80]
                fee = max(0.0, safe_float(request.form.get("default_monthly_fee"), 0.0))
                sort_order = request.form.get("sort_order", 0, type=int) or 0
                is_active = 1 if request.form.get("is_active", "1") == "1" else 0
                if not name:
                    flash("Class name is required.", "danger")
                else:
                    try:
                        if cid:
                            conn.execute(
                                "UPDATE academic_classes SET name=?, name_hi=?, default_monthly_fee=?, sort_order=?, is_active=? WHERE id=?",
                                (name, name_hi, fee, sort_order, is_active, cid),
                            )
                            flash(f"Updated class '{name}'.", "success")
                        else:
                            conn.execute(
                                "INSERT INTO academic_classes (name, name_hi, default_monthly_fee, sort_order, is_active, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                                (name, name_hi, fee, sort_order, is_active, now_str),
                            )
                            flash(f"Added class '{name}'.", "success")
                        _sync_academic_settings_from_tables(conn, actor)
                        conn.commit()
                    except sqlite3.IntegrityError:
                        flash(f"Class '{name}' already exists.", "danger")
            elif action == "delete_class":
                cid = request.form.get("id", type=int)
                active_cnt = int(conn.execute("SELECT COUNT(*) FROM academic_classes WHERE is_active=1").fetchone()[0])
                row = conn.execute("SELECT is_active, name FROM academic_classes WHERE id=?", (cid,)).fetchone()
                if row and int(row["is_active"]) == 1 and active_cnt <= 1:
                    flash("At least one active Class must remain configured.", "warning")
                elif cid:
                    conn.execute("DELETE FROM academic_classes WHERE id=?", (cid,))
                    _sync_academic_settings_from_tables(conn, actor)
                    conn.commit()
                    flash("Class removed and dropdown options synced.", "info")
            elif action == "save_batch":
                bid = request.form.get("id", type=int)
                name = (request.form.get("name") or "").strip()[:60]
                name_hi = (request.form.get("name_hi") or "").strip()[:80]
                timing = (request.form.get("timing_label") or "").strip()[:80]
                room = (request.form.get("room_label") or "").strip()[:60]
                cap = max(0, request.form.get("seat_capacity", 0, type=int) or 0)
                sort_order = request.form.get("sort_order", 0, type=int) or 0
                is_active = 1 if request.form.get("is_active", "1") == "1" else 0
                if not name:
                    flash("Batch name is required.", "danger")
                else:
                    try:
                        if bid:
                            conn.execute(
                                "UPDATE academic_batches SET name=?, name_hi=?, timing_label=?, room_label=?, seat_capacity=?, sort_order=?, is_active=? WHERE id=?",
                                (name, name_hi, timing, room, cap, sort_order, is_active, bid),
                            )
                            flash(f"Updated batch '{name}'.", "success")
                        else:
                            conn.execute(
                                "INSERT INTO academic_batches (name, name_hi, timing_label, room_label, seat_capacity, sort_order, is_active, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                                (name, name_hi, timing, room, cap, sort_order, is_active, now_str),
                            )
                            flash(f"Added batch '{name}'.", "success")
                        _sync_academic_settings_from_tables(conn, actor)
                        conn.commit()
                    except sqlite3.IntegrityError:
                        flash(f"Batch '{name}' already exists.", "danger")
            elif action == "delete_batch":
                bid = request.form.get("id", type=int)
                active_cnt = int(conn.execute("SELECT COUNT(*) FROM academic_batches WHERE is_active=1").fetchone()[0])
                row = conn.execute("SELECT is_active FROM academic_batches WHERE id=?", (bid,)).fetchone()
                if row and int(row["is_active"]) == 1 and active_cnt <= 1:
                    flash("At least one active Batch must remain configured.", "warning")
                elif bid:
                    conn.execute("DELETE FROM academic_batches WHERE id=?", (bid,))
                    _sync_academic_settings_from_tables(conn, actor)
                    conn.commit()
                    flash("Batch removed and dropdown options synced.", "info")
            return redirect(url_for("productivity.academic_structure"))

        classes = [dict(r) for r in conn.execute("SELECT * FROM academic_classes ORDER BY sort_order ASC, id ASC").fetchall()]
        batches = [dict(r) for r in conn.execute("SELECT * FROM academic_batches ORDER BY sort_order ASC, id ASC").fetchall()]
        cls_counts = {
            str(r["school_class"]).strip().lower(): int(r["c"])
            for r in conn.execute("SELECT school_class, COUNT(*) AS c FROM students WHERE COALESCE(status,'Active')='Active' GROUP BY school_class").fetchall()
        }
        bch_counts = {
            str(r["batch"]).strip().lower(): int(r["c"])
            for r in conn.execute("SELECT batch, COUNT(*) AS c FROM students WHERE COALESCE(status,'Active')='Active' GROUP BY batch").fetchall()
        }
        for c in classes:
            c["student_count"] = cls_counts.get(str(c["name"]).strip().lower(), 0)
        for b in batches:
            b["student_count"] = bch_counts.get(str(b["name"]).strip().lower(), 0)
    finally:
        conn.close()
    return render_template("productivity/academic_structure.html", classes=classes, batches=batches)


# ------------------------------------------------------------------------------
# 2. 1-Click Fee Defaulters List, Concessions & WhatsApp Reminders
# ------------------------------------------------------------------------------
@productivity_bp.route("/admin/finance/defaulters", methods=["GET", "POST"])
@admin_required
@admin_permission_required("manage_fees")
@require_module("module_fees")
def fee_defaulters() -> Any:
    now = now_in_timezone()
    sel_month = (request.args.get("month") or now.strftime("%B")).strip()
    if sel_month not in MONTH_NAMES:
        sel_month = now.strftime("%B")
    sel_year = request.args.get("year", now.year, type=int) or now.year
    period = f"{sel_month} {sel_year}"
    cls_filter = (request.args.get("school_class") or "").strip()
    batch_filter = (request.args.get("batch") or "").strip()
    q = (request.args.get("q") or "").strip()
    page = request.args.get("page", 1, type=int) or 1
    pp = resolve_per_page(request.args)

    conn = get_db_connection()
    try:
        if request.method == "POST":
            action = (request.form.get("action") or "").strip()
            if action == "save_concession":
                sid = request.form.get("student_id", type=int)
                pct = max(0.0, min(100.0, safe_float(request.form.get("fee_concession_pct"), 0.0)))
                amt = max(0.0, safe_float(request.form.get("fee_concession_amount"), 0.0))
                note = (request.form.get("fee_concession_note") or "").strip()[:120]
                if sid:
                    conn.execute(
                        "UPDATE students SET fee_concession_pct=?, fee_concession_amount=?, fee_concession_note=? WHERE id=?",
                        (pct, amt, note, sid),
                    )
                    conn.commit()
                    flash("Fee concession updated.", "success")
            return redirect(
                url_for(
                    "productivity.fee_defaulters",
                    month=sel_month,
                    year=sel_year,
                    school_class=cls_filter or None,
                    batch=batch_filter or None,
                    q=q or None,
                    per_page=pp,
                )
            )

        where = ["COALESCE(status,'Active')='Active'"]
        params: List[Any] = []
        if cls_filter:
            where.append("LOWER(TRIM(COALESCE(school_class,''))) = LOWER(?)")
            params.append(cls_filter)
        if batch_filter:
            where.append("LOWER(TRIM(COALESCE(batch,''))) = LOWER(?)")
            params.append(batch_filter)
        all_active = [
            dict(r)
            for r in conn.execute(
                f"SELECT * FROM students WHERE {' AND '.join(where)} ORDER BY school_class ASC, batch ASC, name ASC",
                tuple(params),
            ).fetchall()
        ]
        paid_ids = {
            int(r["student_id"])
            for r in conn.execute(
                "SELECT student_id, COALESCE(balance_due, 0) AS bal FROM fees WHERE month_year=? AND status='Paid'",
                (period,),
            ).fetchall()
            if float(r["bal"] or 0.0) <= 0.01
        }
        cfg = get_institute_config()
        inst_name = str(cfg.get("INSTITUTE_NAME") or "Institute")
        defaulters: List[Dict[str, Any]] = []
        total_due_sum = 0.0
        for s in all_active:
            if int(s["id"]) in paid_ids:
                continue
            fee_info = compute_effective_monthly_fee(s)
            wa_num = safe_whatsapp_phone(s.get("phone"), s)
            msg = f"Namaste {s.get('name')}, gentle reminder from {inst_name}: monthly fee for {period} is pending (Rs {fee_info['total']:.0f}). Please ignore if already paid."
            wa_url = f"https://wa.me/91{wa_num}?text={quote(msg)}" if (wa_num and len(wa_num) == 10 and not is_female_record(s)) else ""
            item = dict(s)
            item["fee_info"] = fee_info
            item["wa_url"] = wa_url
            item["safe_phone"] = safe_whatsapp_phone(s.get("phone"), s)
            item["is_fem"] = is_female_record(s)
            total_due_sum += fee_info["total"]
            defaulters.append(item)

        if request.args.get("export") == "csv":
            buf = io.StringIO()
            w = csv.writer(buf)
            w.writerow(["Adm No", "Name", "Class", "Batch", "Phone", "Base Fee", "Concession", "Bus Fee", "Net Due", "Period"])
            for d in defaulters:
                w.writerow([
                    csv_safe(d.get("admission_number") or ""),
                    csv_safe(d.get("name") or ""),
                    csv_safe(d.get("school_class") or ""),
                    csv_safe(d.get("batch") or ""),
                    csv_safe(d["safe_phone"]),
                    d["fee_info"]["base"],
                    d["fee_info"]["discount"],
                    d["fee_info"]["bus"],
                    d["fee_info"]["total"],
                    csv_safe(period),
                ])
            return Response(
                buf.getvalue(),
                mimetype="text/csv; charset=utf-8",
                headers={"Content-Disposition": f'attachment; filename="fee_defaulters_{sel_month}_{sel_year}.csv"'},
            )

        pager = search_rows_cached(
            f"fee_defaulters_{period}_{cls_filter}_{batch_filter}",
            defaulters,
            query=q,
            fields=("name", "name_hi", "admission_number", "roll_number", "school_class", "batch"),
            page=page,
            per_page=pp,
        )
    finally:
        conn.close()

    _dc = get_db_connection()
    try:
        _f_classes = get_admin_filter_class_options(_dc)
    finally:
        _dc.close()
    return render_template(
        "productivity/fee_defaulters.html",
        filter_class_options=_f_classes,
        period=period,
        sel_month=sel_month,
        sel_year=sel_year,
        month_names=MONTH_NAMES,
        cls_filter=cls_filter,
        batch_filter=batch_filter,
        search_q=q,
        defaulters=pager["items"],
        pager=pager,
        total_defaulters=len(defaulters),
        total_due_sum=round(total_due_sum, 2),
    )


# ------------------------------------------------------------------------------
# 3. Daily Cash-Register Closing Summary & Institute Expense Ledger
# ------------------------------------------------------------------------------
@productivity_bp.route("/admin/finance/cash-register", methods=["GET", "POST"])
@admin_required
@admin_permission_required("manage_fees")
@require_module("module_fees")
def cash_register() -> Any:
    now = now_in_timezone()
    today_iso = now.strftime("%Y-%m-%d")
    preset = (request.args.get("preset") or "").strip().lower()
    if preset == "week":
        start_d = (now - timedelta(days=6)).strftime("%Y-%m-%d")
        end_d = today_iso
    elif preset == "month":
        start_d = now.replace(day=1).strftime("%Y-%m-%d")
        end_d = today_iso
    else:
        start_d = (request.args.get("start_date") or today_iso).strip()[:10]
        end_d = (request.args.get("end_date") or today_iso).strip()[:10]

    actor, _ = get_actor_label("admin")
    conn = get_db_connection()
    try:
        if request.method == "POST":
            action = (request.form.get("action") or "").strip()
            now_str = now.strftime("%Y-%m-%d %H:%M:%S")
            if action == "add_expense":
                edate = (request.form.get("expense_date") or today_iso).strip()[:10]
                cat = (request.form.get("category") or "Other").strip()[:50]
                desc = (request.form.get("description") or "").strip()[:200]
                amt = max(0.0, safe_float(request.form.get("amount"), 0.0))
                mode = (request.form.get("payment_mode") or "Cash").strip()[:30]
                ref = (request.form.get("reference_no") or "").strip()[:60]
                if amt <= 0:
                    flash("Expense amount must be greater than zero.", "danger")
                else:
                    conn.execute(
                        "INSERT INTO institute_expenses (expense_date, category, description, amount, payment_mode, reference_no, recorded_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        (edate, cat, desc, amt, mode, ref, actor, now_str),
                    )
                    conn.commit()
                    flash(f"Recorded expense of ₹{amt:.0f} ({cat}).", "success")
            elif action == "delete_expense":
                eid = request.form.get("expense_id", type=int)
                if eid:
                    conn.execute("DELETE FROM institute_expenses WHERE id=?", (eid,))
                    conn.commit()
                    flash("Expense entry deleted.", "info")
            return redirect(url_for("productivity.cash_register", start_date=start_d, end_date=end_d))

        by_mode = [
            dict(r)
            for r in conn.execute(
                """
                SELECT COALESCE(NULLIF(TRIM(payment_mode),''),'Cash') AS mode, COUNT(*) AS cnt, COALESCE(SUM(amount),0) AS total
                FROM fees
                WHERE status='Paid' AND substr(COALESCE(payment_date,''),1,10) BETWEEN ? AND ?
                GROUP BY mode ORDER BY total DESC
                """,
                (start_d, end_d),
            ).fetchall()
        ]
        by_staff = [
            dict(r)
            for r in conn.execute(
                """
                SELECT COALESCE(NULLIF(TRIM(updated_by),''),'Admin') AS staff, COUNT(*) AS cnt, COALESCE(SUM(amount),0) AS total
                FROM fees
                WHERE status='Paid' AND substr(COALESCE(payment_date,''),1,10) BETWEEN ? AND ?
                GROUP BY staff ORDER BY total DESC
                """,
                (start_d, end_d),
            ).fetchall()
        ]
        gross_collected = round(sum(float(r["total"] or 0.0) for r in by_mode), 2)
        total_receipts = sum(int(r["cnt"] or 0) for r in by_mode)
        payouts_row = conn.execute(
            """
            SELECT COUNT(*) AS cnt, COALESCE(SUM(amount),0) AS total
            FROM teacher_payments
            WHERE status='Paid' AND substr(COALESCE(payment_date,''),1,10) BETWEEN ? AND ?
            """,
            (start_d, end_d),
        ).fetchone()
        payouts_total = round(float(payouts_row["total"] or 0.0), 2) if payouts_row else 0.0
        payouts_cnt = int(payouts_row["cnt"] or 0) if payouts_row else 0

        expenses = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM institute_expenses WHERE expense_date BETWEEN ? AND ? ORDER BY expense_date DESC, id DESC",
                (start_d, end_d),
            ).fetchall()
        ]
        expenses_total = round(sum(float(e["amount"] or 0.0) for e in expenses), 2)
        net_surplus = round(gross_collected - payouts_total - expenses_total, 2)
    finally:
        conn.close()

    return render_template(
        "productivity/cash_register.html",
        start_date=start_d,
        end_date=end_d,
        today_iso=today_iso,
        by_mode=by_mode,
        by_staff=by_staff,
        gross_collected=gross_collected,
        total_receipts=total_receipts,
        payouts_total=payouts_total,
        payouts_cnt=payouts_cnt,
        expenses=expenses,
        expenses_total=expenses_total,
        net_surplus=net_surplus,
        expense_categories=_EXPENSE_CATEGORIES,
    )


# ------------------------------------------------------------------------------
# 4. Admission Enquiry / Lead Follow-Up CRM
# ------------------------------------------------------------------------------
@productivity_bp.route("/admin/enquiries", methods=["GET", "POST"])
@admin_required
@admin_permission_required("manage_admissions")
@require_module("module_admissions")
def admission_enquiries() -> Any:
    actor, _ = get_actor_label("admin")
    today_iso = now_in_timezone().strftime("%Y-%m-%d")
    status_filter = (request.args.get("status") or "").strip()
    due_today = request.args.get("due_today") == "1"
    q = (request.args.get("q") or "").strip()
    page = request.args.get("page", 1, type=int) or 1
    pp = resolve_per_page(request.args)

    conn = get_db_connection()
    try:
        if request.method == "POST":
            action = (request.form.get("action") or "").strip()
            now_str = now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")
            if action == "add":
                sname = (request.form.get("student_name") or "").strip()[:120]
                sname_hi = (request.form.get("student_name_hi") or "").strip()[:120]
                pname = (request.form.get("parent_name") or "").strip()[:120]
                phone, _ = validate_phone(request.form.get("phone"), required=False)
                sc = (request.form.get("school_class") or "").strip()[:60]
                sb = (request.form.get("batch") or "").strip()[:60]
                src = (request.form.get("source") or "Walk-In").strip()[:40]
                notes = (request.form.get("notes") or "").strip()[:300]
                fdate = (request.form.get("follow_up_date") or "").strip()[:10]
                if not sname:
                    flash("Student name is required for an enquiry.", "danger")
                else:
                    conn.execute(
                        """
                        INSERT INTO admission_enquiries
                        (student_name, student_name_hi, parent_name, phone, school_class, batch, source, notes, follow_up_date, status, handled_by, created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'New', ?, ?, ?)
                        """,
                        (sname, sname_hi, pname, phone or "", sc, sb, src, notes, fdate, actor, now_str, now_str),
                    )
                    conn.commit()
                    flash(f"Saved enquiry for {sname}.", "success")
            elif action == "update_status":
                eid = request.form.get("id", type=int)
                st = (request.form.get("status") or "").strip()
                fdate = (request.form.get("follow_up_date") or "").strip()[:10]
                if eid and st in _ENQUIRY_STATUSES:
                    conn.execute(
                        "UPDATE admission_enquiries SET status=?, follow_up_date=?, handled_by=?, updated_at=? WHERE id=?",
                        (st, fdate, actor, now_str, eid),
                    )
                    conn.commit()
                    flash("Enquiry status updated.", "success")
            elif action == "delete":
                eid = request.form.get("id", type=int)
                if eid:
                    conn.execute("DELETE FROM admission_enquiries WHERE id=?", (eid,))
                    conn.commit()
                    flash("Enquiry deleted.", "info")
            return redirect(url_for("productivity.admission_enquiries", status=status_filter or None))

        where: List[str] = []
        params: List[Any] = []
        if status_filter and status_filter in _ENQUIRY_STATUSES:
            where.append("status = ?")
            params.append(status_filter)
        if due_today:
            where.append("follow_up_date != '' AND follow_up_date <= ? AND status NOT IN ('Joined', 'Lost')")
            params.append(today_iso)
        sql = "SELECT * FROM admission_enquiries" + (f" WHERE {' AND '.join(where)}" if where else "") + " ORDER BY CASE WHEN status IN ('Joined','Lost') THEN 1 ELSE 0 END, id DESC"
        all_rows = [dict(r) for r in conn.execute(sql, tuple(params)).fetchall()]
        pager = search_rows_cached(
            f"enq_{status_filter}_{due_today}",
            all_rows,
            query=q,
            fields=("student_name", "student_name_hi", "parent_name", "phone", "school_class", "batch", "notes"),
            page=page,
            per_page=pp,
        )
        counts = {
            r["status"]: int(r["c"])
            for r in conn.execute("SELECT status, COUNT(*) AS c FROM admission_enquiries GROUP BY status").fetchall()
        }
        due_cnt = int(
            conn.execute(
                "SELECT COUNT(*) FROM admission_enquiries WHERE follow_up_date != '' AND follow_up_date <= ? AND status NOT IN ('Joined','Lost')",
                (today_iso,),
            ).fetchone()[0]
        )
    finally:
        conn.close()

    _ec = get_db_connection()
    try:
        _e_classes = get_admin_filter_class_options(_ec)
    finally:
        _ec.close()
    return render_template(
        "productivity/enquiries.html",
        filter_class_options=_e_classes,
        enquiries=pager["items"],
        pager=pager,
        counts=counts,
        due_today_count=due_cnt,
        status_filter=status_filter,
        due_today=due_today,
        search_q=q,
        today_iso=today_iso,
        statuses=_ENQUIRY_STATUSES,
    )


# ------------------------------------------------------------------------------
# 5. Preview-First Bulk Student CSV Import & Active Roster Export
# ------------------------------------------------------------------------------
_BULK_HEADERS = [
    "name", "name_hi", "father_name", "father_name_hi", "username", "password",
    "phone", "gender", "dob", "school_class", "batch", "monthly_fee", "address_line", "postal_code",
]


@productivity_bp.route("/admin/students/bulk-import", methods=["GET", "POST"])
@admin_required
@admin_permission_required("manage_academics")
def bulk_student_import() -> Any:
    if request.args.get("sample") == "1":
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(_BULK_HEADERS)
        w.writerow(["Aarav Kumar", "आरव कुमार", "Mahesh Kumar", "महेश कुमार", "aarav_demo", "Demo@1234", "9876543210", "Male", "2010-05-14", "Class 9", "Morning", "600", "Banwaripur", "851133"])
        return Response(buf.getvalue(), mimetype="text/csv; charset=utf-8", headers={"Content-Disposition": 'attachment; filename="student_import_sample.csv"'})

    if request.args.get("export") == "1":
        conn = get_db_connection()
        try:
            rows = [dict(r) for r in conn.execute("SELECT * FROM students WHERE COALESCE(status,'Active')='Active' ORDER BY school_class ASC, batch ASC, name ASC").fetchall()]
        finally:
            conn.close()
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["Admission No", "Roll No", "Name", "Name (HI)", "Father Name", "Gender", "DOB", "Class", "Batch", "Phone", "Monthly Fee", "Concession %", "Concession Amt", "Address"])
        for r in rows:
            w.writerow([
                csv_safe(r.get("admission_number") or ""),
                csv_safe(r.get("roll_number") or ""),
                csv_safe(r.get("name") or ""),
                csv_safe(r.get("name_hi") or ""),
                csv_safe(r.get("father_name") or ""),
                csv_safe(r.get("gender") or ""),
                csv_safe(r.get("dob") or ""),
                csv_safe(r.get("school_class") or ""),
                csv_safe(r.get("batch") or ""),
                csv_safe(safe_whatsapp_phone(r.get("phone"), r)),
                r.get("monthly_fee") or 0,
                r.get("fee_concession_pct") or 0,
                r.get("fee_concession_amount") or 0,
                csv_safe(r.get("address_line") or ""),
            ])
        return Response(buf.getvalue(), mimetype="text/csv; charset=utf-8", headers={"Content-Disposition": 'attachment; filename="active_students_roster.csv"'})

    preview_rows: List[Dict[str, Any]] = []
    valid_payload_json = ""
    if request.method == "POST":
        action = (request.form.get("action") or "preview").strip()
        actor, _ = get_actor_label("admin")
        if action == "preview":
            up = request.files.get("csv_file")
            if not up or not up.filename:
                flash("Please select a .csv file to preview.", "warning")
            else:
                raw_text = up.read(2 * 1024 * 1024).decode("utf-8-sig", errors="replace")
                reader = csv.DictReader(io.StringIO(raw_text))
                conn = get_db_connection()
                try:
                    settings = get_all_settings(conn)
                    existing_users = {str(r[0]).lower() for r in conn.execute("SELECT username FROM students").fetchall()}
                finally:
                    conn.close()
                seen_batch: set[str] = set()
                valid_list: List[Dict[str, Any]] = []
                for idx, raw in enumerate(reader, start=2):
                    if idx > 502:
                        break
                    name = (raw.get("name") or "").strip().upper()
                    uname = (raw.get("username") or "").strip()
                    pw = (raw.get("password") or "").strip() or "Pass@1234"
                    sc_raw = (raw.get("school_class") or "").strip()
                    sb_raw = (raw.get("batch") or "").strip()
                    phone, p_err = validate_phone(raw.get("phone"), required=False)
                    sc, sb, cb_err = validate_configured_class_batch(
                        sc_raw, sb_raw, settings=settings, require_class=True, require_batch=True
                    )
                    errs: List[str] = []
                    if not name:
                        errs.append("Missing name")
                    if not uname:
                        errs.append("Missing username")
                    elif uname.lower() in existing_users or uname.lower() in seen_batch:
                        errs.append(f"Duplicate username '{uname}'")
                    if p_err:
                        errs.append(p_err)
                    if cb_err:
                        errs.append(cb_err)
                    item = {
                        "row_num": idx,
                        "name": name,
                        "name_hi": (raw.get("name_hi") or "").strip()[:120],
                        "father_name": (raw.get("father_name") or "").strip().upper()[:120],
                        "father_name_hi": (raw.get("father_name_hi") or "").strip()[:120],
                        "username": uname,
                        "password": pw[:80],
                        "phone": phone or "",
                        "gender": (raw.get("gender") or "").strip()[:20],
                        "dob": (raw.get("dob") or "").strip()[:10],
                        "school_class": sc,
                        "batch": sb,
                        "monthly_fee": max(0.0, safe_float(raw.get("monthly_fee"), 0.0)),
                        "address_line": (raw.get("address_line") or "").strip()[:200],
                        "postal_code": (raw.get("postal_code") or "").strip()[:10],
                        "ok": len(errs) == 0,
                        "error": "; ".join(errs),
                    }
                    preview_rows.append(item)
                    if item["ok"]:
                        seen_batch.add(uname.lower())
                        valid_list.append(item)
                valid_payload_json = json.dumps(valid_list, ensure_ascii=False)
                if not preview_rows:
                    flash("No data rows found in the uploaded CSV.", "warning")
        elif action == "commit":
            payload_raw = request.form.get("valid_rows_json") or "[]"
            try:
                rows_to_add = json.loads(payload_raw)
            except Exception:
                rows_to_add = []
            if not rows_to_add:
                flash("Nothing valid to import.", "warning")
                return redirect(url_for("productivity.bulk_student_import"))

            from app.services.admission_numbers import (
                AdmissionNumberExhaustedError,
                allocate_admission_number,
                finalize_reserved_admission_number,
            )
            now_str = now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")
            acad_sess = get_default_academic_session()
            added = 0
            try:
                with db_transaction(immediate=True) as tx:
                    settings = get_all_settings(tx)
                    for item in rows_to_add[:500]:
                        uname = str(item.get("username") or "").strip()
                        if not uname or tx.execute("SELECT 1 FROM students WHERE LOWER(username)=LOWER(?)", (uname,)).fetchone():
                            continue
                        sc, sb, cb_err = validate_configured_class_batch(
                            str(item.get("school_class") or ""),
                            str(item.get("batch") or ""),
                            settings=settings,
                            require_class=True,
                            require_batch=True,
                        )
                        if cb_err:
                            continue
                        adm_no = allocate_admission_number(tx, tenant_id=1, state="reserved")
                        roll_no = generate_next_roll_number(tx, sc, sb)
                        cur = tx.execute(
                            """
                            INSERT INTO students (
                                username, password_hash, name, name_hi, father_name, father_name_hi,
                                dob, gender, phone, school_class, batch, academic_session,
                                admission_number, roll_number, monthly_fee, admission_date,
                                address_line, postal_code, status, approved_by_name, approved_by_role,
                                created_at, updated_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Active', ?, 'Admin', ?, ?)
                            """,
                            (
                                uname, hash_password(str(item.get("password") or "Pass@1234")),
                                str(item.get("name") or "").upper(), str(item.get("name_hi") or ""),
                                str(item.get("father_name") or "").upper(), str(item.get("father_name_hi") or ""),
                                str(item.get("dob") or ""), str(item.get("gender") or ""), str(item.get("phone") or ""),
                                sc, sb, acad_sess, adm_no, roll_no, max(0.0, safe_float(item.get("monthly_fee"), 0.0)),
                                now_str[:10], str(item.get("address_line") or ""), str(item.get("postal_code") or ""),
                                actor, now_str, now_str,
                            ),
                        )
                        finalize_reserved_admission_number(tx, adm_no, tenant_id=1, student_id=int(cur.lastrowid))
                        added += 1
                invalidate_search_cache()
                flash(f"Successfully imported {added} student(s) with unique admission numbers!", "success")
            except AdmissionNumberExhaustedError as exc:
                flash(str(exc), "danger")
            return redirect(url_for("admin.admin_students", show_all=1))

    return render_template(
        "productivity/bulk_import.html",
        preview_rows=preview_rows,
        valid_payload_json=valid_payload_json,
        valid_count=sum(1 for r in preview_rows if r.get("ok")),
        invalid_count=sum(1 for r in preview_rows if not r.get("ok")),
    )


# ------------------------------------------------------------------------------
# 6. Class/Batch Study Notes & Homework Distribution (Strict RBAC)
# ------------------------------------------------------------------------------
@productivity_bp.route("/admin/study-materials", methods=["GET", "POST"])
@admin_required
@admin_permission_required("manage_academics")
def admin_study_materials() -> Any:
    actor, _ = get_actor_label("admin")
    conn = get_db_connection()
    try:
        if request.method == "POST":
            action = (request.form.get("action") or "upload").strip()
            if action == "delete":
                mid = request.form.get("id", type=int)
                if mid:
                    conn.execute("DELETE FROM study_materials WHERE id=?", (mid,))
                    conn.commit()
                    flash("Study material deleted.", "info")
                return redirect(url_for("productivity.admin_study_materials"))

            title = (request.form.get("title") or "").strip()[:160]
            title_hi = (request.form.get("title_hi") or "").strip()[:160]
            desc = (request.form.get("description") or "").strip()[:400]
            sc_raw = (request.form.get("school_class") or "").strip()
            sb_raw = (request.form.get("batch") or "").strip()
            subj = (request.form.get("subject") or "General").strip()[:60]
            mtype = (request.form.get("material_type") or "Notes").strip()[:40]
            due_date = (request.form.get("due_date") or "").strip()[:10]
            sc, sb, cb_err = validate_configured_class_batch(
                sc_raw, sb_raw, settings=get_all_settings(conn), require_class=True, require_batch=False
            )
            fname, ferr = save_validated_upload(
                request.files.get("material_file"), f"mat_{sc}_{subj}", _STUDY_ALLOWED_EXTS, _MAX_STUDY_BYTES, "Study Material", PRIVATE_DOCS_DIR
            )
            if not title or cb_err or ferr or not fname:
                flash(cb_err or ferr or "Title, Class, and file attachment are required.", "danger")
            else:
                conn.execute(
                    """
                    INSERT INTO study_materials
                    (title, title_hi, description, school_class, batch, subject, material_type, file_name, due_date, uploaded_by_role, uploaded_by_id, uploaded_by_name, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'admin', ?, ?, ?)
                    """,
                    (title, title_hi, desc, sc, sb, subj, mtype, fname, due_date, int(session.get("admin_id") or 0), actor, now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")),
                )
                conn.commit()
                flash(f"Published '{title}' for {sc}{(' (' + sb + ')') if sb else ''}.", "success")
            return redirect(url_for("productivity.admin_study_materials"))

        cls_filter = (request.args.get("school_class") or "").strip()
        where = "WHERE LOWER(TRIM(school_class)) = LOWER(?)" if cls_filter else ""
        params = (cls_filter,) if cls_filter else ()
        materials = [dict(r) for r in conn.execute(f"SELECT * FROM study_materials {where} ORDER BY id DESC LIMIT 100", params).fetchall()]
        allowed_classes = get_admin_filter_class_options(conn)
        allowed_batches = get_configured_batch_options(get_all_settings(conn))
    finally:
        conn.close()
    return render_template(
        "productivity/study_materials.html",
        portal_role="admin",
        post_url=url_for("productivity.admin_study_materials"),
        materials=materials,
        material_types=_MATERIAL_TYPES,
        cls_filter=cls_filter,
        can_upload=True,
        allowed_classes=allowed_classes,
        allowed_batches=allowed_batches,
    )


@productivity_bp.route("/teacher/study-materials", methods=["GET", "POST"])
@teacher_required
def teacher_study_materials() -> Any:
    tid = int(session["teacher_id"])
    actor, _ = get_actor_label("teacher")
    conn = get_db_connection()
    try:
        allowed = _teacher_allowed_pairs(conn, tid)
        if not allowed:
            return render_template(
                "productivity/study_materials.html",
                portal_role="teacher",
                post_url=url_for("productivity.teacher_study_materials"),
                materials=[],
                material_types=_MATERIAL_TYPES,
                cls_filter="",
                can_upload=False,
                allowed_classes=[],
                allowed_batches=[],
                access_denied_msg="Only assigned Class Teachers can upload or manage class study materials.",
            ), 403

        allowed_classes = sorted({sc for sc, _ in allowed})
        allowed_batches = sorted({sb for _, sb in allowed if sb})

        if request.method == "POST":
            action = (request.form.get("action") or "upload").strip()
            if action == "delete":
                mid = request.form.get("id", type=int)
                row = conn.execute("SELECT uploaded_by_role, uploaded_by_id FROM study_materials WHERE id=?", (mid,)).fetchone()
                if row and row["uploaded_by_role"] == "teacher" and int(row["uploaded_by_id"] or 0) == tid:
                    conn.execute("DELETE FROM study_materials WHERE id=?", (mid,))
                    conn.commit()
                    flash("Study material deleted.", "info")
                else:
                    flash("You can only delete materials uploaded by you.", "warning")
                return redirect(url_for("productivity.teacher_study_materials"))

            title = (request.form.get("title") or "").strip()[:160]
            title_hi = (request.form.get("title_hi") or "").strip()[:160]
            desc = (request.form.get("description") or "").strip()[:400]
            sc = (request.form.get("school_class") or "").strip()
            sb = (request.form.get("batch") or "").strip()
            subj = (request.form.get("subject") or "General").strip()[:60]
            mtype = (request.form.get("material_type") or "Notes").strip()[:40]
            due_date = (request.form.get("due_date") or "").strip()[:10]
            if not _matches_allowed_pairs(sc, sb, allowed):
                flash("You can only upload materials for your assigned Class/Batch.", "danger")
                return redirect(url_for("productivity.teacher_study_materials"))
            fname, ferr = save_validated_upload(
                request.files.get("material_file"), f"mat_{sc}_{subj}", _STUDY_ALLOWED_EXTS, _MAX_STUDY_BYTES, "Study Material", PRIVATE_DOCS_DIR
            )
            if not title or ferr or not fname:
                flash(ferr or "Title and file attachment are required.", "danger")
            else:
                conn.execute(
                    """
                    INSERT INTO study_materials
                    (title, title_hi, description, school_class, batch, subject, material_type, file_name, due_date, uploaded_by_role, uploaded_by_id, uploaded_by_name, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'teacher', ?, ?, ?)
                    """,
                    (title, title_hi, desc, sc, sb, subj, mtype, fname, due_date, tid, actor, now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")),
                )
                conn.commit()
                flash(f"Shared '{title}' with {sc}.", "success")
            return redirect(url_for("productivity.teacher_study_materials"))

        all_mats = [dict(r) for r in conn.execute("SELECT * FROM study_materials ORDER BY id DESC LIMIT 120").fetchall()]
        materials = [m for m in all_mats if _matches_allowed_pairs(m.get("school_class") or "", m.get("batch") or "", allowed)]
    finally:
        conn.close()
    return render_template(
        "productivity/study_materials.html",
        portal_role="teacher",
        post_url=url_for("productivity.teacher_study_materials"),
        materials=materials,
        material_types=_MATERIAL_TYPES,
        cls_filter="",
        can_upload=True,
        allowed_classes=allowed_classes,
        allowed_batches=allowed_batches,
    )


@productivity_bp.route("/student/study-materials")
@student_required
def student_study_materials() -> Any:
    sid = int(session.get("student_id") or 0)
    if not sid:
        flash("Study materials are available after admission approval.", "info")
        return redirect(url_for("student.student_dashboard"))
    conn = get_db_connection()
    try:
        stu = conn.execute("SELECT school_class, batch FROM students WHERE id=?", (sid,)).fetchone()
        if not stu:
            return redirect(url_for("student.student_dashboard"))
        sc = str(stu["school_class"] or "").strip()
        sb = str(stu["batch"] or "").strip()
        materials = [
            dict(r)
            for r in conn.execute(
                """
                SELECT * FROM study_materials
                WHERE LOWER(TRIM(school_class)) = LOWER(?)
                  AND (TRIM(COALESCE(batch,'')) = '' OR LOWER(TRIM(batch)) = LOWER(?))
                ORDER BY id DESC LIMIT 100
                """,
                (sc, sb),
            ).fetchall()
        ]
    finally:
        conn.close()
    return render_template(
        "productivity/study_materials.html",
        portal_role="student",
        post_url="",
        materials=materials,
        material_types=_MATERIAL_TYPES,
        cls_filter=sc,
        can_upload=False,
        allowed_classes=[sc] if sc else [],
        allowed_batches=[sb] if sb else [],
    )


@productivity_bp.route("/productivity/material/<int:material_id>/file")
def download_study_material(material_id: int) -> Any:
    role, uid, _, _, _ = get_active_web_session()
    if not role:
        return "Authentication required", 401
    if role == "pending_student":
        return "Forbidden", 403
    conn = get_db_connection()
    try:
        mat = conn.execute("SELECT * FROM study_materials WHERE id=?", (material_id,)).fetchone()
        if not mat:
            return "Material not found", 404
        sc = str(mat["school_class"] or "")
        sb = str(mat["batch"] or "")
        if role == "admin":
            pass
        elif role == "teacher":
            allowed = _teacher_allowed_pairs(conn, int(uid or 0))
            if not _matches_allowed_pairs(sc, sb, allowed):
                return "Forbidden", 403
        elif role == "student":
            sid = session.get("student_id")
            if not sid:
                return "Forbidden", 403
            stu = conn.execute("SELECT school_class, batch FROM students WHERE id=?", (int(sid),)).fetchone()
            if not stu or str(stu["school_class"] or "").strip().lower() != sc.strip().lower():
                return "Forbidden", 403
            if sb.strip() and str(stu["batch"] or "").strip().lower() != sb.strip().lower():
                return "Forbidden", 403
        else:
            return "Forbidden", 403
        fname = secure_filename(os.path.basename(str(mat["file_name"] or "")))
    finally:
        conn.close()
    real_dir = os.path.realpath(PRIVATE_DOCS_DIR)
    cand = os.path.realpath(os.path.join(real_dir, fname))
    if not fname or not cand.startswith(real_dir + os.sep) or not os.path.isfile(cand):
        return "File not found", 404
    ext = os.path.splitext(fname)[1].lower()
    is_img = ext in (".jpg", ".jpeg", ".png", ".webp", ".gif")
    resp = send_from_directory(PRIVATE_DOCS_DIR, fname, as_attachment=not is_img)
    resp.headers["X-Content-Type-Options"] = "nosniff"
    if not is_img:
        resp.headers["Content-Security-Policy"] = "sandbox"
    return resp


# ------------------------------------------------------------------------------
# 7. Post-Test Weak-Topic Action List & Question Health Report
# ------------------------------------------------------------------------------
@productivity_bp.route("/mocktest/insights")
@productivity_bp.route("/mocktest/insights/<int:test_id>")
@require_module("module_exams")
def cbt_insights(test_id: Optional[int] = None) -> Any:
    role, _, _, _, _ = get_active_web_session()
    if role not in ("admin", "teacher"):
        flash("CBT Insights are restricted to Administrators and Faculty.", "warning")
        return redirect(url_for("public.portal_home"))

    from exam_system.database.connection import get_exam_db_connection
    ec = get_exam_db_connection()
    try:
        tests = [dict(r) for r in ec.execute("SELECT id, title, subject, total_questions, total_marks FROM mock_tests ORDER BY id DESC").fetchall()]
        selected_id = test_id or request.args.get("test_id", type=int) or (int(tests[0]["id"]) if tests else 0)
        selected_test = next((t for t in tests if int(t["id"]) == selected_id), None)
        weak_topics: List[Dict[str, Any]] = []
        q_health: List[Dict[str, Any]] = []
        struggling: List[Dict[str, Any]] = []
        attempt_count = 0

        if selected_test:
            attempt_count = int(
                ec.execute(
                    "SELECT COUNT(*) FROM mock_test_attempts WHERE test_id=? AND status='submitted' AND attempt_number=1",
                    (selected_id,),
                ).fetchone()[0]
            )
            q_rows = ec.execute(
                """
                SELECT q.id, q.question_text_en, q.question_text_hi, q.subject, q.topic,
                       COALESCE(agg.seen_cnt, 0) AS seen_cnt,
                       COALESCE(agg.correct_cnt, 0) AS correct_cnt,
                       COALESCE(agg.wrong_cnt, 0) AS wrong_cnt,
                       COALESCE(agg.skip_cnt, 0) AS skip_cnt
                FROM mock_test_questions mtq
                JOIN mock_questions q ON q.id = mtq.question_id
                LEFT JOIN (
                    SELECT a.question_id,
                           COUNT(a.id) AS seen_cnt,
                           SUM(CASE WHEN a.is_correct = 1 THEN 1 ELSE 0 END) AS correct_cnt,
                           SUM(CASE WHEN a.is_correct = 0 THEN 1 ELSE 0 END) AS wrong_cnt,
                           SUM(CASE WHEN a.is_correct IS NULL THEN 1 ELSE 0 END) AS skip_cnt
                    FROM mock_test_answers a
                    INNER JOIN mock_test_attempts att ON att.id = a.attempt_id
                    WHERE att.test_id = ? AND att.status IN ('submitted', 'auto_submitted')
                    GROUP BY a.question_id
                ) agg ON agg.question_id = q.id
                WHERE mtq.test_id = ?
                GROUP BY q.id
                """,
                (selected_id, selected_id),
            ).fetchall()
            topic_agg: Dict[str, Dict[str, int]] = {}
            for qr in q_rows:
                seen = int(qr["seen_cnt"] or 0)
                corr = int(qr["correct_cnt"] or 0)
                wrong = int(qr["wrong_cnt"] or 0)
                skip = int(qr["skip_cnt"] or 0)
                acc = round((corr * 100.0 / (corr + wrong)), 1) if (corr + wrong) > 0 else 0.0
                skip_pct = round((skip * 100.0 / seen), 1) if seen > 0 else 0.0
                topic_key = (str(qr["topic"] or "").strip() or str(qr["subject"] or "General").strip())
                bucket = topic_agg.setdefault(topic_key, {"corr": 0, "wrong": 0, "skip": 0, "qs": 0})
                bucket["corr"] += corr
                bucket["wrong"] += wrong
                bucket["skip"] += skip
                bucket["qs"] += 1
                q_health.append({
                    "id": int(qr["id"]),
                    "text": str(qr["question_text_en"] or qr["question_text_hi"] or "")[:120],
                    "topic": topic_key,
                    "seen": seen,
                    "correct": corr,
                    "wrong": wrong,
                    "skip": skip,
                    "accuracy": acc,
                    "skip_pct": skip_pct,
                })
            for tname, b in topic_agg.items():
                denom = b["corr"] + b["wrong"]
                weak_topics.append({
                    "topic": tname,
                    "questions": b["qs"],
                    "correct": b["corr"],
                    "wrong": b["wrong"],
                    "skip": b["skip"],
                    "accuracy": round(b["corr"] * 100.0 / denom, 1) if denom > 0 else 0.0,
                })
            weak_topics.sort(key=lambda x: (x["accuracy"], -x["wrong"]))
            q_health.sort(key=lambda x: (x["accuracy"], -x["skip_pct"]))

            s_rows = ec.execute(
                """
                SELECT att.candidate_name, att.user_name, att.candidate_admission_no,
                       r.total_score, r.max_marks, r.percentage, r.accuracy_pct
                FROM mock_test_results r
                JOIN mock_test_attempts att ON att.id = r.attempt_id
                WHERE r.test_id = ? AND att.attempt_number = 1
                ORDER BY r.percentage ASC, r.total_score ASC
                LIMIT 10
                """,
                (selected_id,),
            ).fetchall()
            struggling = [dict(r) for r in s_rows]
    finally:
        ec.close()

    return render_template(
        "productivity/cbt_insights.html",
        tests=tests,
        selected_test=selected_test,
        attempt_count=attempt_count,
        weak_topics=weak_topics[:10],
        q_health=q_health[:20],
        struggling=struggling,
    )


# ------------------------------------------------------------------------------
# 8. Student Auto-Built Mistake Notebook & Weekly Progress Card
# ------------------------------------------------------------------------------
@productivity_bp.route("/student/mistakes")
@student_required
@require_module("module_exams")
def student_mistakes() -> Any:
    sid = int(session.get("student_id") or 0)
    subj_filter = (request.args.get("subject") or "").strip()
    if not sid:
        return render_template("productivity/student_mistakes.html", mistakes=[], subjects=[], subj_filter="")
    from exam_system.database.connection import get_exam_db_connection
    ec = get_exam_db_connection()
    try:
        rows = ec.execute(
            """
            SELECT q.id AS qid, q.question_text_en, q.question_text_hi, q.subject, q.topic,
                   q.explanation_en, q.explanation_hi,
                   a.selected_options_json, a.is_correct,
                   t.id AS test_id, t.title AS test_title,
                   att.submitted_at_utc
            FROM mock_test_answers a
            JOIN mock_test_attempts att ON att.id = a.attempt_id
            JOIN mock_questions q ON q.id = a.question_id
            JOIN mock_tests t ON t.id = att.test_id
            WHERE att.user_role = 'student' AND att.user_id = ?
              AND att.status = 'submitted'
              AND (a.is_correct = 0 OR a.is_correct IS NULL)
            ORDER BY att.id DESC, q.id ASC
            LIMIT 200
            """,
            (sid,),
        ).fetchall()
        seen_q: set[int] = set()
        subjects_set: set[str] = set()
        mistakes: List[Dict[str, Any]] = []
        for r in rows:
            qid = int(r["qid"])
            if qid in seen_q:
                continue
            seen_q.add(qid)
            subj = str(r["subject"] or "General").strip()
            subjects_set.add(subj)
            if subj_filter and subj.lower() != subj_filter.lower():
                continue
            opts = [
                dict(o)
                for o in ec.execute(
                    "SELECT option_key, option_text_en, option_text_hi, image_url, is_correct FROM mock_question_options WHERE question_id=? ORDER BY display_order ASC",
                    (qid,),
                ).fetchall()
            ]
            try:
                chosen = json.loads(r["selected_options_json"] or "[]")
            except Exception:
                chosen = []
            mistakes.append({
                "qid": qid,
                "question_text_en": r["question_text_en"] or "",
                "question_text_hi": r["question_text_hi"] or "",
                "subject": subj,
                "topic": r["topic"] or "",
                "explanation_en": r["explanation_en"] or "",
                "explanation_hi": r["explanation_hi"] or "",
                "test_id": int(r["test_id"]),
                "test_title": r["test_title"] or "",
                "status_label": "Skipped" if r["is_correct"] is None else "Incorrect",
                "chosen": ", ".join(str(x) for x in chosen) if chosen else "—",
                "options": opts,
            })
    finally:
        ec.close()
    return render_template(
        "productivity/student_mistakes.html",
        mistakes=mistakes[:60],
        subjects=sorted(subjects_set),
        subj_filter=subj_filter,
    )


@productivity_bp.route("/student/progress-card")
@student_required
def student_progress_card() -> Any:
    sid = int(session.get("student_id") or 0)
    if not sid:
        flash("Progress Card is available after admission approval.", "info")
        return redirect(url_for("student.student_dashboard"))
    conn = get_db_connection()
    try:
        stu = conn.execute("SELECT * FROM students WHERE id=?", (sid,)).fetchone()
        if not stu:
            return redirect(url_for("student.student_dashboard"))
        stu_d = dict(stu)
        att_rows = conn.execute("SELECT att_date, status FROM attendance WHERE student_id=? ORDER BY att_date DESC", (sid,)).fetchall()
        p_cnt = sum(1 for r in att_rows if r["status"] == "Present")
        a_cnt = sum(1 for r in att_rows if r["status"] == "Absent")
        tot_att = len(att_rows)
        att_pct = round(p_cnt * 100.0 / tot_att, 1) if tot_att else 0.0
        active_dates = {str(r["att_date"])[:10] for r in att_rows if r["status"] == "Present"}
    finally:
        conn.close()

    from exam_system.database.connection import get_exam_db_connection
    ec = get_exam_db_connection()
    try:
        cbt_rows = [
            dict(r)
            for r in ec.execute(
                """
                SELECT t.title, r.total_score, r.max_marks, r.percentage, r.accuracy_pct, att.submitted_at_utc, att.attempt_number
                FROM mock_test_results r
                JOIN mock_test_attempts att ON att.id = r.attempt_id
                JOIN mock_tests t ON t.id = r.test_id
                WHERE r.user_role='student' AND r.user_id=?
                ORDER BY att.id DESC LIMIT 10
                """,
                (sid,),
            ).fetchall()
        ]
        for cr in cbt_rows:
            if cr.get("submitted_at_utc"):
                active_dates.add(str(cr["submitted_at_utc"])[:10])
    finally:
        ec.close()

    # Compute real consecutive streak ending today or yesterday
    today = now_in_timezone().date()
    streak = 0
    cursor = today if today.isoformat() in active_dates else (today - timedelta(days=1))
    while cursor.isoformat() in active_dates:
        streak += 1
        cursor -= timedelta(days=1)

    avg_acc = round(sum(float(r.get("accuracy_pct") or 0.0) for r in cbt_rows) / len(cbt_rows), 1) if cbt_rows else 0.0
    avg_pct = round(sum(float(r.get("percentage") or 0.0) for r in cbt_rows) / len(cbt_rows), 1) if cbt_rows else 0.0
    cfg = get_institute_config()
    share_msg = (
        f"Progress Summary — {stu_d['name']} ({stu_d.get('school_class','')}) | "
        f"Attendance: {att_pct}% | CBT Tests: {len(cbt_rows)} | Avg Accuracy: {avg_acc}% | Streak: {streak} day(s) — {cfg.get('INSTITUTE_NAME','')}"
    )
    return render_template(
        "productivity/student_progress_card.html",
        student=stu_d,
        att_pct=att_pct,
        present_cnt=p_cnt,
        absent_cnt=a_cnt,
        cbt_results=cbt_rows,
        avg_acc=avg_acc,
        avg_pct=avg_pct,
        streak_days=streak,
        wa_share_url=f"https://wa.me/?text={quote(share_msg)}",
    )


# ------------------------------------------------------------------------------
# 9. Admin System Diagnostics & One-Click Verified Online Backup
# ------------------------------------------------------------------------------
@productivity_bp.route("/admin/diagnostics", methods=["GET", "POST"])
@admin_required
@admin_permission_required("manage_settings")
def system_diagnostics() -> Any:
    if request.method == "POST" and (request.form.get("action") or "") == "run_backup":
        try:
            from scripts.backup_database import backup_database, prune_old_backups
            from exam_system.database.connection import get_exam_db_path
            out_dir = Path(STORAGE_DIR) / "backups"
            backup_database(Path(get_db_path()), out_dir)
            ex_p = Path(get_exam_db_path())
            if ex_p.exists():
                backup_database(ex_p, out_dir)
            prune_old_backups(out_dir, 14)
            flash("Verified online SQLite backup created (rolling retention: 14 copies).", "success")
        except Exception as exc:
            flash(f"Backup failed: {exc}", "danger")
        return redirect(url_for("productivity.system_diagnostics"))

    main_p = Path(get_db_path())
    main_mb = round(main_p.stat().st_size / (1024 * 1024), 2) if main_p.exists() else 0.0
    conn = get_db_connection()
    try:
        jmode = str(conn.execute("PRAGMA journal_mode").fetchone()[0])
        main_counts = {
            "students": int(conn.execute("SELECT COUNT(*) FROM students").fetchone()[0]),
            "teachers": int(conn.execute("SELECT COUNT(*) FROM teachers").fetchone()[0]),
            "fees": int(conn.execute("SELECT COUNT(*) FROM fees").fetchone()[0]),
            "enquiries": int(conn.execute("SELECT COUNT(*) FROM admission_enquiries").fetchone()[0]),
            "expenses": int(conn.execute("SELECT COUNT(*) FROM institute_expenses").fetchone()[0]),
            "materials": int(conn.execute("SELECT COUNT(*) FROM study_materials").fetchone()[0]),
        }
    finally:
        conn.close()

    from exam_system.database.connection import get_exam_db_connection, get_exam_db_path
    ex_p = Path(get_exam_db_path())
    exam_mb = round(ex_p.stat().st_size / (1024 * 1024), 2) if ex_p.exists() else 0.0
    ec = get_exam_db_connection()
    try:
        exam_counts = {
            "tests": int(ec.execute("SELECT COUNT(*) FROM mock_tests").fetchone()[0]),
            "questions": int(ec.execute("SELECT COUNT(*) FROM mock_questions").fetchone()[0]),
            "attempts": int(ec.execute("SELECT COUNT(*) FROM mock_test_attempts").fetchone()[0]),
            "open_errors": int(ec.execute("SELECT COUNT(*) FROM portal_error_reports WHERE status='open'").fetchone()[0]),
        }
    finally:
        ec.close()

    from app.services.localization_service import verify_translation_parity
    parity = verify_translation_parity()
    return render_template(
        "productivity/diagnostics.html",
        main_mb=main_mb,
        exam_mb=exam_mb,
        journal_mode=jmode,
        main_counts=main_counts,
        exam_counts=exam_counts,
        backup_health=get_backup_health_summary(),
        parity=parity,
    )
