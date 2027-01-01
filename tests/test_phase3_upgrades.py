"""Phase 3 Role-Based Feature & UX Upgrades test suite."""

from __future__ import annotations

import hashlib
import hmac
import json

from app.database.schema import get_db_connection


def _session_csrf(c) -> str:
    with c.session_transaction() as sess:
        return str(sess.get("_csrf_token") or "")


def _user_ids() -> dict[str, int]:
    conn = get_db_connection()
    try:
        return {
            "admin_id": int(conn.execute("SELECT id FROM admins WHERE username='testadmin'").fetchone()["id"]),
            "stu1_id": int(conn.execute("SELECT id FROM students WHERE username='stu1'").fetchone()["id"]),
            "stu2_id": int(conn.execute("SELECT id FROM students WHERE username='stu2'").fetchone()["id"]),
            "tch1_id": int(conn.execute("SELECT id FROM teachers WHERE username='tch1'").fetchone()["id"]),
        }
    finally:
        conn.close()


def test_admin_fee_reversal_rbac_and_cash_register_lock(login_as):
    """Sub-admin without reverse_fees gets 403; Super Admin reverses immutably & locks cash register."""
    ids = _user_ids()
    conn = get_db_connection()
    cur = conn.execute(
        """
        INSERT INTO fees (student_id, month_year, amount, tuition_fee, bus_fee, status, payment_date, receipt_no, payment_mode, created_at)
        VALUES (?, '2026-04', 1500.0, 1500.0, 0.0, 'Paid', '2026-04-05', 'REC-P3-01', 'Cash', '2026-04-05 10:00:00')
        """,
        (ids["stu1_id"],),
    )
    fee_id = cur.lastrowid
    conn.execute("UPDATE admins SET admin_role = 'fee_collector' WHERE id = ?", (ids["admin_id"],))
    conn.commit()
    conn.close()

    c = login_as("admin", "testadmin", "AdminPass!2026")
    csrf = _session_csrf(c)

    r_deny = c.post(
        f"/admin/fees/{fee_id}/reverse",
        json={"reason": "Duplicate entry"},
        headers={"X-CSRFToken": csrf},
    )
    assert r_deny.status_code == 403

    conn = get_db_connection()
    conn.execute("UPDATE admins SET admin_role = 'super_admin' WHERE id = ?", (ids["admin_id"],))
    conn.commit()
    conn.close()

    r_ok = c.post(
        f"/admin/fees/{fee_id}/reverse",
        json={"reason": "Cashier duplicate entry"},
        headers={"X-CSRFToken": csrf},
    )
    assert r_ok.status_code == 200
    assert r_ok.get_json()["ok"] is True

    conn = get_db_connection()
    orig = conn.execute("SELECT amount, status FROM fees WHERE id = ?", (fee_id,)).fetchone()
    adj = conn.execute("SELECT amount_delta, reason FROM fee_ledger_adjustments WHERE original_fee_id = ?", (fee_id,)).fetchone()
    conn.close()
    assert float(orig["amount"]) == 1500.0
    assert float(adj["amount_delta"]) == -1500.0

    r_lock = c.post(
        "/admin/finance/cash-register/lock",
        json={"register_date": "2026-04-05", "declared_cash": 0.0, "notes": "Evening shift closed"},
        headers={"X-CSRFToken": csrf},
    )
    assert r_lock.status_code == 200
    assert r_lock.get_json()["ok"] is True


def test_idempotent_hmac_payment_webhook(client, monkeypatch):
    """Payment webhook rejects missing/bad HMAC with 403, records valid once, and ignores replays idempotently."""
    secret = "test_upi_webhook_secret_2026"
    monkeypatch.setenv("PAYMENT_WEBHOOK_SECRET", secret)

    body = json.dumps({"event_id": "evt_upi_9001", "student_id": 1, "amount": 1200, "status": "captured"}).encode("utf-8")
    good_sig = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()

    r_bad = client.post("/api/webhooks/payment", data=body, content_type="application/json", headers={"X-Webhook-Signature": "bad"})
    assert r_bad.status_code == 403

    r_ok1 = client.post("/api/webhooks/payment", data=body, content_type="application/json", headers={"X-Webhook-Signature": good_sig})
    assert r_ok1.status_code == 200
    assert r_ok1.get_json()["ok"] is True

    r_ok2 = client.post("/api/webhooks/payment", data=body, content_type="application/json", headers={"X-Webhook-Signature": good_sig})
    assert r_ok2.status_code == 200
    assert "duplicate" in r_ok2.get_json()["message"].lower()

    conn = get_db_connection()
    cnt = conn.execute("SELECT COUNT(*) FROM payment_webhook_events WHERE event_id = 'evt_upi_9001'").fetchone()[0]
    conn.close()
    assert cnt == 1


def test_admin_mfa_compliance_and_sub_admin_rbac_page(login_as):
    """Admin MFA compliance dashboard renders cleanly and allows Super Admin role preset updates."""
    c = login_as("admin", "testadmin", "AdminPass!2026")
    r = c.get("/admin/security/mfa-compliance")
    assert r.status_code == 200
    assert b"MFA Compliance" in r.data

    csrf = _session_csrf(c)
    conn = get_db_connection()
    cur = conn.execute(
        "INSERT INTO admins (username, password_hash, full_name, status) VALUES ('feeclerk', 'x', 'Fee Clerk', 'Active')"
    )
    sub_id = cur.lastrowid
    conn.commit()
    conn.close()

    r_upd = c.post(
        "/admin/sub-admins/role",
        data={"csrf_token": csrf, "target_admin_id": str(sub_id), "admin_role": "fee_collector", "centre_id": "2"},
        follow_redirects=False,
    )
    assert r_upd.status_code == 302
    conn = get_db_connection()
    row = conn.execute("SELECT admin_role, centre_id FROM admins WHERE id = ?", (sub_id,)).fetchone()
    conn.close()
    assert row["admin_role"] == "fee_collector"
    assert int(row["centre_id"]) == 2


def test_teacher_one_tap_attendance_and_ptm_summary_idor(login_as):
    """Teacher one-tap attendance marks assigned class (403 on unassigned) and PTM summary enforces class scope."""
    ids = _user_ids()
    c = login_as("teacher", "tch1", "UserPass!2026")
    csrf = _session_csrf(c)

    # tch1 is assigned to Class 10 / Morning (stu1), NOT Class 9 / Evening (stu2)
    r_forbid = c.post(
        "/teacher/attendance/one-tap",
        json={"att_date": "2026-04-10", "school_class": "Class 9", "batch": "Evening", "absent_ids": []},
        headers={"X-CSRFToken": csrf},
    )
    assert r_forbid.status_code == 403

    r_ok = c.post(
        "/teacher/attendance/one-tap",
        json={"att_date": "2026-04-10", "school_class": "Class 10", "batch": "Morning", "absent_ids": [ids["stu1_id"]]},
        headers={"X-CSRFToken": csrf},
    )
    assert r_ok.status_code == 200
    assert r_ok.get_json()["summary"]["absent"] == 1

    # PTM Summary: allowed for stu1 (Class 10 Morning), 403 for stu2 (Class 9 Evening)
    assert c.get(f"/teacher/student/{ids['stu1_id']}/ptm-summary").status_code == 200
    assert c.get(f"/teacher/student/{ids['stu2_id']}/ptm-summary").status_code == 403


def test_homework_doubts_leaves_timetable_and_pending_student_blocked(login_as):
    """End-to-end Teacher <-> Student workflow for homework, doubts, leaves, timetable + pending applicant isolation."""
    # 1. Admin adds a timetable slot for Class 10 Morning
    c_adm = login_as("admin", "testadmin", "AdminPass!2026")
    r_tt = c_adm.post(
        "/admin/timetable",
        data={
            "csrf_token": _session_csrf(c_adm),
            "school_class": "Class 10",
            "batch": "Morning",
            "day_of_week": "Monday",
            "start_time": "08:00",
            "end_time": "09:00",
            "subject": "Mathematics",
            "teacher_name": "ANITA SINGH",
            "room_name": "Room 101",
        },
        follow_redirects=False,
    )
    assert r_tt.status_code == 302

    # Assign tch1 as Class Teacher for Class 10 Morning (now strictly enforced to prevent IDOR)
    conn_assign = get_db_connection()
    tch_id = int(conn_assign.execute("SELECT id FROM teachers WHERE username='tch1'").fetchone()["id"])
    conn_assign.execute(
        "UPDATE teachers SET classes_assigned='Class 10', batches_assigned='Morning', can_manage_mock_tests=1 WHERE id=?",
        (tch_id,),
    )
    conn_assign.execute(
        "INSERT OR IGNORE INTO class_teacher_assignments (teacher_id, school_class, batch, assigned_at) VALUES (?, 'Class 10', 'Morning', '2026-01-01 00:00:00')",
        (tch_id,),
    )
    conn_assign.commit()
    conn_assign.close()

    # 2. Teacher publishes homework & checks blueprint/duplicate preview
    c_tch = login_as("teacher", "tch1", "UserPass!2026")
    t_csrf = _session_csrf(c_tch)
    r_hw = c_tch.post(
        "/teacher/homework",
        data={
            "csrf_token": t_csrf,
            "title": "Quadratic Equations Sheet 1",
            "description": "Solve Q1-Q10",
            "subject": "Mathematics",
            "school_class": "Class 10",
            "batch": "Morning",
            "due_date": "2026-04-20",
        },
        follow_redirects=False,
    )
    assert r_hw.status_code == 302

    r_bp = c_tch.post(
        "/teacher/exams/blueprint-preview",
        json={"blueprint": [{"subject": "Math", "count": 2}], "check_duplicates": [{"en": "What is 2+2?", "hi": ""}]},
        headers={"X-CSRFToken": t_csrf},
    )
    assert r_bp.status_code == 200
    assert r_bp.get_json()["ok"] is True

    # 3. Approved student views timetable, submits homework, asks a doubt, and applies for leave
    c_stu = login_as("student", "stu1", "UserPass!2026")
    s_csrf = _session_csrf(c_stu)

    r_stt = c_stu.get("/student/timetable")
    assert r_stt.status_code == 200
    assert b"Mathematics" in r_stt.data

    r_shw = c_stu.get("/student/homework")
    assert r_shw.status_code == 200
    assert b"Quadratic Equations Sheet 1" in r_shw.data

    conn = get_db_connection()
    hw_id = conn.execute("SELECT id FROM homework_assignments ORDER BY id DESC LIMIT 1").fetchone()["id"]
    conn.close()

    assert c_stu.post(
        "/student/homework",
        data={"csrf_token": s_csrf, "assignment_id": str(hw_id), "remarks": "Completed all 10 questions"},
        follow_redirects=False,
    ).status_code == 302

    assert c_stu.post(
        "/student/doubts",
        data={"csrf_token": s_csrf, "subject": "Mathematics", "question_text": "How do we factorize x^2 - 5x + 6?"},
        follow_redirects=False,
    ).status_code == 302

    assert c_stu.post(
        "/student/leave-requests",
        data={"csrf_token": s_csrf, "from_date": "2026-04-22", "to_date": "2026-04-23", "reason": "Family medical visit"},
        follow_redirects=False,
    ).status_code == 302

    # 4. Teacher replies to doubt & approves leave
    conn = get_db_connection()
    doubt_id = conn.execute("SELECT id FROM student_doubts ORDER BY id DESC LIMIT 1").fetchone()["id"]
    leave_id = conn.execute("SELECT id FROM student_leave_requests ORDER BY id DESC LIMIT 1").fetchone()["id"]
    conn.close()

    assert c_tch.post(
        "/teacher/doubts",
        data={"csrf_token": t_csrf, "doubt_id": str(doubt_id), "reply_text": "Split -5x into -2x and -3x: (x-2)(x-3)."},
        follow_redirects=False,
    ).status_code == 302
    assert c_tch.post(
        f"/teacher/leave-requests/{leave_id}/review",
        data={"csrf_token": t_csrf, "decision": "Approved"},
    ).status_code == 200

    # 5. Pending applicant is strictly blocked from ALL new student routes!
    c_pend = login_as("student", "pend1", "UserPass!2026")
    for path in ("/student/homework", "/student/doubts", "/student/leave-requests", "/student/timetable"):
        resp = c_pend.get(path, follow_redirects=False)
        assert resp.status_code == 302
        assert "/student/application-status" in (resp.headers.get("Location") or "")
    assert c_pend.get("/api/student/cbt-insights/1").status_code == 403


def test_pwa_service_worker_excludes_private_media_and_apis(client):
    """Service worker must NEVER cache authenticated /student/* pages, /media/, or /api/."""
    r = client.get("/sw.js")
    assert r.status_code == 200
    body = r.data.decode("utf-8")
    assert "/student/" not in body
    assert "/media/" in body
    assert "/api/" in body


def test_multiline_lumpsum_fee_receipt_pdf_and_public_whatsapp_pdf_route(client, login_as):
    """Multi-month lumpsum receipts split months across lines, label Combined Lumpsum on right, and serve verified PDFs."""
    from app.services.pdf.pdf_receipt_and_marksheet_generator import (
        build_candidate_receipts_pdf,
        build_combined_student_and_office_pdf,
    )
    from app.services.portal_helpers import collect_fee_payment

    ids = _user_ids()
    conn = get_db_connection()
    try:
        ok, _msg, rows = collect_fee_payment(
            conn,
            student_id=ids["stu1_id"],
            month_years=["January 2027", "February 2027", "March 2027"],
            tuition_fee=1000.0,
            bus_fee=0.0,
            combined_mode=True,
            payment_mode="UPI",
            actor_name="Test Principal",
            actor_role="Admin",
            actor_id=ids["admin_id"],
        )
        assert ok and len(rows) == 1
        rec = rows[0]
        assert rec["is_lumpsum"] is True
        assert rec["linked_months"] == ["January 2027", "February 2027", "March 2027"]

        # Standard per-month multi-month payment (non-lumpsum) for stu2
        ok2, _msg2, rows2 = collect_fee_payment(
            conn,
            student_id=ids["stu2_id"],
            month_years=["April 2027", "May 2027"],
            tuition_fee=1200.0,
            bus_fee=0.0,
            combined_mode=False,
            payment_mode="Cash",
            actor_name="Test Principal",
            actor_role="Admin",
            actor_id=ids["admin_id"],
        )
        assert ok2 and len(rows2) == 1
        rec_std = rows2[0]
        assert rec_std["is_lumpsum"] is False
    finally:
        conn.close()

    # Verify lumpsum PDF splits months onto separate lines with clean right total and NO '(Combined Lumpsum)' text
    pdf_lump = build_candidate_receipts_pdf([rec], ["https://example.test/verify/receipt/tok"], layout="1up")
    txt_lump = pdf_lump.decode("latin-1", errors="ignore")
    assert r"Jan - Mar 2027 \(3 Mos\)" in txt_lump
    assert "- January 2027" in txt_lump
    assert "- February 2027" in txt_lump
    assert "- March 2027" in txt_lump
    assert r"\(3 Months Total\)" in txt_lump
    assert "Lumpsum" not in txt_lump
    assert "LUMPSUM" not in txt_lump

    # Verify informative receipt numbering: PREFIX-YYMMDD-NNN (KM Campus -> KM, Gyan Sanchar Sansthan -> GSS)
    import re as _re
    from app.services.portal_helpers import derive_institute_receipt_prefix

    assert derive_institute_receipt_prefix("KM Campus") == "KM"
    assert derive_institute_receipt_prefix("KM Campus, Banwaripur") == "KM"
    assert derive_institute_receipt_prefix("km campus") == "KM"
    assert derive_institute_receipt_prefix("Gyan Sanchar Sansthan") == "GSS"
    assert derive_institute_receipt_prefix("Gyan Sanchar Sanstahan") == "GSS"
    assert derive_institute_receipt_prefix("A.S. Coaching Classes") == "AS"
    assert derive_institute_receipt_prefix("Bright Future Academy") == "BFA"

    assert _re.fullmatch(r"[A-Z0-9]{2,4}-\d{6}-\d{3,}", rec["receipt_no"])
    assert _re.fullmatch(r"[A-Z0-9]{2,4}-\d{6}-\d{3,}", rec_std["receipt_no"])
    assert rec["receipt_no"].endswith("-001")
    assert rec_std["receipt_no"].endswith("-002")

    # Verify combined Both (Student + Office on single A4 page) works cleanly
    pdf_both = build_combined_student_and_office_pdf(rec, "https://example.test/verify/receipt/tok")
    txt_both = pdf_both.decode("latin-1", errors="ignore")
    assert "STUDENT COPY  |  OFFICIAL FEE RECEIPT" in txt_both
    assert "OFFICE COPY  |  INSTITUTE RECORD" in txt_both

    # Verify non-lumpsum receipt itemizes each month separately with its own per-month amount
    pdf_std = build_candidate_receipts_pdf([rec_std], ["https://example.test/verify/receipt/tok2"], layout="1up")
    txt_std = pdf_std.decode("latin-1", errors="ignore")
    assert "1. April 2027 - Tuition Fee" in txt_std
    assert "2. May 2027 - Tuition Fee" in txt_std
    assert "INR 1,200.00" in txt_std

    # Verify public /verify/receipt/<token> and /verify/receipt/<token>/pdf endpoints (for WhatsApp PDF + details)
    tok = rec["verify_token"]
    r_html = client.get(f"/verify/receipt/{tok}")
    assert r_html.status_code == 200
    assert b"Combined Lumpsum" in r_html.data
    assert f"/verify/receipt/{tok}/pdf".encode() in r_html.data

    r_pdf = client.get(f"/verify/receipt/{tok}/pdf")
    assert r_pdf.status_code == 200
    assert r_pdf.mimetype == "application/pdf"
    assert r_pdf.data.startswith(b"%PDF-1.4")

    assert client.get("/verify/receipt/invalid_token_xyz/pdf").status_code == 404


def test_admin_dashboard_cards_precede_analytics_and_backup_bar(login_as):
    """Admin Dashboard renders core Module Hub cards before Analytics and Backup utilities, with no bogus setup banner."""
    c = login_as("admin", "testadmin", "AdminPass!2026")
    r = c.get("/admin/dashboard")
    assert r.status_code == 200
    html = r.data.decode("utf-8")
    assert "First-Time Setup Incomplete" not in html
    hub_idx = html.index("as-hub-grid")
    snap_idx = html.index("Institute Operations Snapshot")
    bkp_idx = html.index("Download Backup ZIP")
    assert hub_idx < snap_idx < bkp_idx


def test_persistent_per_page_presets_and_custom(app, login_as):
    """Selecting 50, 100, or custom rows-per-page persists across reloads and routes (including Attendance)."""
    from app.core.security import hash_password
    from app.services.portal_helpers import invalidate_search_cache

    with app.app_context():
        conn = get_db_connection()
        try:
            pw = hash_password("Pass!2026")
            for i in range(1, 56):
                conn.execute(
                    """
                    INSERT INTO students (
                        admission_number, username, password_hash, name, school_class,
                        batch, roll_number, status
                    ) VALUES (?, ?, ?, ?, 'Class 9', 'Morning', ?, 'Active')
                    """,
                    (f"27{500 + i:03d}", f"pp_stu_{i}", pw, f"Pager Student {i:02d}", str(i)),
                )
            conn.commit()
            total_c9 = int(
                conn.execute(
                    "SELECT COUNT(*) FROM students WHERE school_class='Class 9' AND COALESCE(status,'Active')='Active'"
                ).fetchone()[0]
            )
        finally:
            conn.close()
        invalidate_search_cache()

    c = login_as("admin", "testadmin", "AdminPass!2026")

    # 1. Select 50 on students list -> persists via session + cmp_per_page cookie
    r1 = c.get("/admin/students?apply=1&school_class=Class+9&per_page=50")
    assert r1.status_code == 200
    assert "cmp_per_page=50" in "\n".join(r1.headers.getlist("Set-Cookie"))
    h1 = r1.data.decode("utf-8")
    assert "1&ndash;50" in h1

    # 2. Reload WITHOUT per_page query param -> still remembers 50
    r2 = c.get("/admin/students?apply=1&school_class=Class+9")
    assert r2.status_code == 200
    h2 = r2.data.decode("utf-8")
    assert "1&ndash;50" in h2
    assert 'value="50" selected' in h2

    # 3. Select custom per_page=37 on Attendance -> Attendance respects it (was hardcoded to 50)
    r3 = c.get("/admin/attendance?load=1&school_class=Class+9&per_page=37")
    assert r3.status_code == 200
    assert "cmp_per_page=37" in "\n".join(r3.headers.getlist("Set-Cookie"))
    h3 = r3.data.decode("utf-8")
    assert "1&ndash;37" in h3
    assert 'value="37" selected' in h3

    # 4. Reload Attendance WITHOUT per_page query param -> still remembers custom 37
    r4 = c.get("/admin/attendance?load=1&school_class=Class+9")
    assert r4.status_code == 200
    h4 = r4.data.decode("utf-8")
    assert "1&ndash;37" in h4

    # 5. Select 100 -> fits all Class 9 students on page 1 and persists
    r5 = c.get("/admin/students?apply=1&school_class=Class+9&per_page=100")
    assert r5.status_code == 200
    assert "cmp_per_page=100" in "\n".join(r5.headers.getlist("Set-Cookie"))
    h5 = r5.data.decode("utf-8")
    assert f"1&ndash;{total_c9}" in h5

    # 6. Simulate a new login/visit where only the cmp_per_page cookie survives (session cleared of _pref_per_page)
    with c.session_transaction() as sess:
        sess.pop("_pref_per_page", None)
    r6 = c.get("/admin/students?apply=1&school_class=Class+9")
    assert r6.status_code == 200
    h6 = r6.data.decode("utf-8")
    assert f"1&ndash;{total_c9}" in h6
    assert 'value="100" selected' in h6


def test_class_list_grouped_by_batch_chronologically_with_dividers(app, login_as):
    """Selecting a class across batches finishes Morning (Roll 1..N) before Afternoon and Evening, with visual dividers."""
    from app.core.security import hash_password
    from app.services.portal_helpers import invalidate_search_cache

    with app.app_context():
        conn = get_db_connection()
        try:
            pw = hash_password("Pass!2026")
            # Insert in scrambled order with duplicate roll numbers across batches
            samples = [
                ("27601", "bg_ev1", "Evening RollOne", "Evening", "1"),
                ("27602", "bg_mo2", "Morning RollTwo", "Morning", "2"),
                ("27603", "bg_ev2", "Evening RollTwo", "Evening", "2"),
                ("27604", "bg_af1", "Afternoon RollOne", "Afternoon", "1"),
                ("27605", "bg_mo1", "Morning RollOne", "Morning", "1"),
            ]
            for adm, uname, name, batch, roll in samples:
                conn.execute(
                    """
                    INSERT INTO students (
                        admission_number, username, password_hash, name, school_class,
                        batch, roll_number, status
                    ) VALUES (?, ?, ?, ?, 'Class 12', ?, ?, 'Active')
                    """,
                    (adm, uname, pw, name, batch, roll),
                )
            conn.commit()
        finally:
            conn.close()
        invalidate_search_cache()

    c = login_as("admin", "testadmin", "AdminPass!2026")

    for url in (
        "/admin/students?apply=1&school_class=Class+12&per_page=50",
        "/admin/attendance?load=1&school_class=Class+12&per_page=50",
    ):
        resp = c.get(url)
        assert resp.status_code == 200
        html = resp.data.decode("utf-8")

        # Chronological batch order: Morning (1, 2) -> Afternoon (1) -> Evening (1, 2)
        i_mo1 = html.index("Morning RollOne")
        i_mo2 = html.index("Morning RollTwo")
        i_af1 = html.index("Afternoon RollOne")
        i_ev1 = html.index("Evening RollOne")
        i_ev2 = html.index("Evening RollTwo")
        assert i_mo1 < i_mo2 < i_af1 < i_ev1 < i_ev2

        # Visual batch section dividers appear when multiple batches are present
        assert "as-batch-divider-row" in html
        assert "Morning Batch" in html
        assert "Afternoon Batch" in html
        assert "Evening Batch" in html

    # Single-batch filter should NOT clutter the table with a batch divider row
    r_single = c.get("/admin/students?apply=1&school_class=Class+12&batch=Morning&per_page=50")
    assert r_single.status_code == 200
    h_single = r_single.data.decode("utf-8")
    assert "Morning RollOne" in h_single and "Morning RollTwo" in h_single
    assert "Evening RollOne" not in h_single
    assert "as-batch-divider-row" not in h_single


def test_setup_wizard_renders_all_module_labels_and_descriptions(login_as):
    """Setup Wizard Step 3 must display every module's icon, title, and description (never blank boxes)."""
    import html as _html
    from app.config.settings import MODULE_DEFINITIONS

    c = login_as("admin", "testadmin", "AdminPass!2026")
    r = c.get("/admin/setup")
    assert r.status_code == 200
    body = _html.unescape(r.data.decode("utf-8"))
    for mdef in MODULE_DEFINITIONS:
        assert mdef["title"] in body
        assert mdef["description"] in body


def test_seating_plan_side_by_side_and_new_randomization_modes(app, login_as):
    """Seating plan prints bench-mates side-by-side and enforces 2D checkerboard, anti-friends, spaced, and gender bench policies."""
    from app.core.security import hash_password
    from app.services.portal_helpers import (
        build_seating_plan_views,
        generate_exam_seating_plan,
        invalidate_search_cache,
    )

    with app.app_context():
        conn = get_db_connection()
        try:
            pw = hash_password("Pass!2026")
            # Seed 8 Class 11 (4F/4M, Morning/Evening) + 8 Class 12 (4F/4M, Morning/Evening) = 16 students
            s_idx = 0
            for cls_name in ("Class 11", "Class 12"):
                for i in range(1, 9):
                    s_idx += 1
                    gender = "Female" if i <= 4 else "Male"
                    batch = "Morning" if i % 2 == 1 else "Evening"
                    conn.execute(
                        """
                        INSERT INTO students (
                            admission_number, username, password_hash, name, school_class,
                            batch, roll_number, gender, status
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'Active')
                        """,
                        (
                            f"27{700 + s_idx:03d}",
                            f"seat_u_{s_idx}",
                            pw,
                            f"SeatStu {cls_name[-2:]}-{i}",
                            cls_name,
                            batch,
                            str(i),
                            gender,
                        ),
                    )
            cur = conn.execute(
                """
                INSERT INTO exams (name, academic_session, target_class, target_classes, exam_date, created_at)
                VALUES ('Annual Side-by-Side Test', '2026-27', 'Class 11', 'Class 11,Class 12', '2027-02-10', '2027-01-01 10:00:00')
                """
            )
            exam_id = int(cur.lastrowid)
            # Room with 4 rows x 4 cols x 2 seats/bench = 32 seats (enough for spaced mode too!)
            conn.execute(
                """
                INSERT INTO exam_rooms (exam_id, room_no, room_name, bench_rows, bench_cols, seats_per_bench, capacity, gender_rule, include_in_shuffle, sort_order)
                VALUES (?, 'R1', 'Main Hall', 4, 4, 2, 32, 'mixed', 1, 1)
                """,
                (exam_id,),
            )
            conn.commit()
            expected_total = int(
                conn.execute(
                    "SELECT COUNT(*) FROM students WHERE school_class IN ('Class 11','Class 12') AND COALESCE(status,'Active')='Active'"
                ).fetchone()[0]
            )
            assert expected_total >= 16

            # 1) 2D Checkerboard + Default col_line_serial:
            #    - No same class side-by-side AND no same class front-to-back
            #    - Roll numbers flow front-to-back down C1-S1, then C1-S2, then C2-S1...
            ok, msg, info = generate_exam_seating_plan(
                conn, exam_id, gender_policy="mixed_gender", class_mixing="checkerboard_2d", shuffle_seed="seed_cb"
            )
            assert ok, msg
            assert info["assigned"] == expected_total
            plan = build_seating_plan_views(conn, exam_id)
            rv = plan["rooms"][0]
            assert "2D Checkerboard" in plan["seating_mode_label"]
            for r in range(rv["bench_rows"]):
                for c in range(rv["bench_cols"]):
                    occ = rv["bench_grid"][r][c]
                    if len(occ) == 2:
                        assert occ[0]["school_class"] != occ[1]["school_class"], "Side-by-side bench-mates must differ in class"
                        assert occ[0]["seat_slot"] == 1 and occ[1]["seat_slot"] == 2
                    if r > 0 and len(occ) == 2 and len(rv["bench_grid"][r - 1][c]) == 2:
                        assert occ[0]["school_class"] != rv["bench_grid"][r - 1][c][0]["school_class"]
                        assert occ[1]["school_class"] != rv["bench_grid"][r - 1][c][1]["school_class"]
            # Check col_line_serial: C1-S1 (R1..R4) = 001..004, then C1-S2 (R1..R4) = 005..008!
            c1_s1_rolls = [int(rv["bench_slots_grid"][r][0][0]["exam_roll_number"]) for r in range(4) if rv["bench_slots_grid"][r][0][0]]
            c1_s2_rolls = [int(rv["bench_slots_grid"][r][0][1]["exam_roll_number"]) for r in range(4) if rv["bench_slots_grid"][r][0][1]]
            assert len(c1_s1_rolls) >= 2 and len(c1_s2_rolls) >= 2
            assert c1_s1_rolls == list(range(c1_s1_rolls[0], c1_s1_rolls[0] + len(c1_s1_rolls)))
            assert c1_s2_rolls[0] == c1_s1_rolls[-1] + 1
            assert c1_s2_rolls == list(range(c1_s2_rolls[0], c1_s2_rolls[0] + len(c1_s2_rolls)))

            # 1b) Class-Wise Continuous Serial (front-to-back per class):
            #     All Class 11 get unbroken serial rolls, followed by all Class 12 unbroken serial rolls!
            ok, msg, _ = generate_exam_seating_plan(
                conn,
                exam_id,
                gender_policy="mixed_gender",
                class_mixing="class_seat_line_same_col",
                roll_order="class_wise_col_serial",
                shuffle_seed="seed_cw",
            )
            assert ok, msg
            plan_cw = build_seating_plan_views(conn, exam_id)
            rv_cw = plan_cw["rooms"][0]
            c11_rolls = sorted(int(s["exam_roll_number"]) for s in rv_cw["roster"] if s["school_class"] == "Class 11")
            c12_rolls = sorted(int(s["exam_roll_number"]) for s in rv_cw["roster"] if s["school_class"] == "Class 12")
            assert c11_rolls == list(range(c11_rolls[0], c11_rolls[0] + len(c11_rolls)))
            assert c12_rolls[0] == c11_rolls[-1] + 1
            assert c12_rolls == list(range(c12_rolls[0], c12_rolls[0] + len(c12_rolls)))

            # 2) Same-Gender Benches: ZERO benches have mixed Female + Male
            ok, msg, _ = generate_exam_seating_plan(
                conn, exam_id, gender_policy="same_gender_benches", class_mixing="mix_classes_interleaved", shuffle_seed="seed_sgb"
            )
            assert ok, msg
            rv_sgb = build_seating_plan_views(conn, exam_id)["rooms"][0]
            for r in range(rv_sgb["bench_rows"]):
                for c in range(rv_sgb["bench_cols"]):
                    occ = rv_sgb["bench_grid"][r][c]
                    if len(occ) == 2:
                        g0 = (occ[0].get("gender") or "").lower()
                        g1 = (occ[1].get("gender") or "").lower()
                        assert (g0 == "female") == (g1 == "female"), "No mixed-gender bench allowed in same_gender_benches"

            # 3) Separate Left/Right Columns in Same Room: Females left cols, Males right cols
            ok, msg, _ = generate_exam_seating_plan(
                conn, exam_id, gender_policy="separate_columns_same_room", class_mixing="checkerboard_2d", shuffle_seed="seed_cols"
            )
            assert ok, msg
            rv_sc = build_seating_plan_views(conn, exam_id)["rooms"][0]
            f_cols_seen = {int(s["bench_col"]) for s in rv_sc["roster"] if (s.get("gender") or "").lower() == "female"}
            m_cols_seen = {int(s["bench_col"]) for s in rv_sc["roster"] if (s.get("gender") or "").lower() != "female"}
            assert f_cols_seen and m_cols_seen
            assert max(f_cols_seen) < min(m_cols_seen), "Girls should occupy left columns and boys right columns"

            # 4) Spaced / Staggered Seating (alternate_empty_seats): 16 students across 16 benches -> 1 per bench!
            if expected_total == 16:
                ok, msg, _ = generate_exam_seating_plan(
                    conn, exam_id, gender_policy="mixed_gender", class_mixing="alternate_empty_seats", shuffle_seed="seed_sp"
                )
                assert ok, msg
                rv_sp = build_seating_plan_views(conn, exam_id)["rooms"][0]
                occ_counts = [
                    len(rv_sp["bench_grid"][r][c])
                    for r in range(rv_sp["bench_rows"])
                    for c in range(rv_sp["bench_cols"])
                ]
                assert all(cnt == 1 for cnt in occ_counts), "With 16 benches & 16 students, spaced mode puts 1 per bench"

            # 5) Anti-Friends (batch_anti_adjacent), Zig-Zag, and Class Row Bands all seat 100% cleanly
            for m_key in ("batch_anti_adjacent", "zigzag_snake_shuffled", "class_row_bands"):
                ok, msg, info_m = generate_exam_seating_plan(
                    conn, exam_id, gender_policy="mixed_gender", class_mixing=m_key, shuffle_seed=f"seed_{m_key}"
                )
                assert ok, f"{m_key}: {msg}"
                assert info_m["assigned"] == expected_total
        finally:
            conn.close()
        invalidate_search_cache()

    # 6) Print chart renders side-by-side bench container (.nb-bench-seats) and Landscape print default for 4x2=8 across
    c = login_as("admin", "testadmin", "AdminPass!2026")
    r_print = c.get(f"/admin/exams/{exam_id}/seating-plan/print")
    assert r_print.status_code == 200
    html_p = r_print.data.decode("utf-8")
    assert "nb-bench-seats" in html_p
    assert "grid-template-columns:repeat(2, minmax(0, 1fr));" in html_p
    assert "Side-by-Side" in html_p
    assert "size: A4 landscape" in html_p


def test_public_result_lookup_and_admit_card_print_layout(app, client, login_as):
    """Public /results works without login (DOB + silent alt verification), Admit Card has 2-col print & no mobile, Fee Receipt keeps mobile."""
    from app.core.security import hash_password
    from app.services.pdf.pdf_receipt_and_marksheet_generator import build_candidate_receipts_pdf
    from app.services.portal_helpers import generate_exam_seating_plan

    with app.app_context():
        conn = get_db_connection()
        try:
            pw = hash_password("Pass!2026")
            # Student A: HAS registered DOB
            c1 = conn.execute(
                """
                INSERT INTO students (
                    admission_number, username, password_hash, name, father_name, dob,
                    phone, school_class, batch, roll_number, gender, status
                ) VALUES ('27801', 'res_dob_stu', ?, 'Aarav DOB', 'Ramesh Kumar', '2010-05-14',
                          '9876543210', 'Class 8', 'Morning', '1', 'Male', 'Active')
                """,
                (pw,),
            )
            stu_dob_id = int(c1.lastrowid)
            # Student B: NO registered DOB
            c2 = conn.execute(
                """
                INSERT INTO students (
                    admission_number, username, password_hash, name, father_name, dob,
                    phone, school_class, batch, roll_number, gender, status
                ) VALUES ('27802', 'res_nodob_stu', ?, 'Roshni NoDob', 'Rajendra Verma', '',
                          '9988774563', 'Class 8', 'Morning', '2', 'Female', 'Active')
                """,
                (pw,),
            )
            stu_nodob_id = int(c2.lastrowid)

            ex_cur = conn.execute(
                """
                INSERT INTO exams (
                    name, academic_session, target_class, target_classes, exam_date,
                    admit_cards_released, results_published, created_at
                ) VALUES ('Public Result Test Exam', '2026-27', 'Class 8', 'Class 8', '2027-02-20',
                          0, 0, '2027-01-01 10:00:00')
                """
            )
            exam_id = int(ex_cur.lastrowid)
            conn.execute(
                """
                INSERT INTO exam_rooms (exam_id, room_no, room_name, bench_rows, bench_cols, seats_per_bench, capacity, gender_rule, include_in_shuffle, sort_order)
                VALUES (?, 'R8', 'Hall 8', 2, 2, 2, 8, 'mixed', 1, 1)
                """,
                (exam_id,),
            )
            sub_cur = conn.execute(
                """
                INSERT INTO exam_subjects (exam_id, subject_name, exam_date, start_time, end_time, max_marks, pass_marks)
                VALUES (?, 'Mathematics', '2027-02-20', '10:00', '12:00', 100, 33)
                """,
                (exam_id,),
            )
            sub_id = int(sub_cur.lastrowid)
            conn.commit()

            ok, msg, _ = generate_exam_seating_plan(conn, exam_id, shuffle_seed="pubres_seed")
            assert ok, msg
            ac_a = conn.execute(
                "SELECT exam_roll_number FROM exam_admit_cards WHERE exam_id=? AND student_id=?",
                (exam_id, stu_dob_id),
            ).fetchone()
            ac_b = conn.execute(
                "SELECT exam_roll_number FROM exam_admit_cards WHERE exam_id=? AND student_id=?",
                (exam_id, stu_nodob_id),
            ).fetchone()
            roll_a = str(ac_a["exam_roll_number"])
            roll_b = str(ac_b["exam_roll_number"])
        finally:
            conn.close()

    # Helper to grab fresh CSRF token on anonymous client
    def _anon_csrf() -> str:
        client.get("/results")
        with client.session_transaction() as sess:
            return str(sess.get("_csrf_token") or "")

    # 1) Before admit release / result publish / marks entry -> blocked
    r_pre = client.post(
        "/results",
        data={"csrf_token": _anon_csrf(), "step": "primary", "exam_roll_number": roll_a, "dob": "2010-05-14"},
    )
    assert r_pre.status_code == 200
    assert b"STATEMENT OF MARKS" not in r_pre.data

    # 2) Release admit cards, enter teacher marks, and publish results
    with app.app_context():
        conn = get_db_connection()
        try:
            conn.execute("UPDATE exams SET admit_cards_released=1, results_published=1 WHERE id=?", (exam_id,))
            conn.execute(
                "INSERT INTO student_marks (exam_id, student_id, subject_id, marks_obtained, is_absent, updated_by_name, updated_at) VALUES (?, ?, ?, 88, 0, 'Teacher', '2027-02-22 10:00:00')",
                (exam_id, stu_dob_id, sub_id),
            )
            conn.execute(
                "INSERT INTO student_marks (exam_id, student_id, subject_id, marks_obtained, is_absent, updated_by_name, updated_at) VALUES (?, ?, ?, 94, 0, 'Teacher', '2027-02-22 10:00:00')",
                (exam_id, stu_nodob_id, sub_id),
            )
            conn.commit()
        finally:
            conn.close()

    # 3) Student A (DOB registered): wrong DOB fails, right DOB reveals marks without login!
    r_bad_dob = client.post(
        "/results",
        data={"csrf_token": _anon_csrf(), "step": "primary", "exam_roll_number": roll_a, "dob": "2010-01-01"},
    )
    assert r_bad_dob.status_code == 200
    assert b"STATEMENT OF MARKS" not in r_bad_dob.data

    r_ok_dob = client.post(
        "/results",
        data={"csrf_token": _anon_csrf(), "step": "primary", "exam_roll_number": roll_a, "dob": "2010-05-14"},
    )
    assert r_ok_dob.status_code == 200
    h_ok_a = r_ok_dob.data.decode("utf-8")
    assert "STATEMENT OF MARKS" in h_ok_a
    assert "Aarav DOB" in h_ok_a
    assert "88" in h_ok_a
    assert "9876543210" not in h_ok_a  # never leak mobile on public result

    # 4) Student B (DOB NOT registered): asks for alternate identity fields WITHOUT disclosing DOB is missing!
    r_step1_b = client.post(
        "/results",
        data={"csrf_token": _anon_csrf(), "step": "primary", "exam_roll_number": roll_b, "dob": "2011-03-03"},
    )
    assert r_step1_b.status_code == 200
    h_s1_b = r_step1_b.data.decode("utf-8")
    assert "Additional Identity Verification" in h_s1_b
    assert "not registered" not in h_s1_b.lower()
    assert "missing" not in h_s1_b.lower()
    assert "Father / Guardian Name" in h_s1_b
    assert "Last 4 Digits of Registered Mobile" in h_s1_b
    with client.session_transaction() as sess:
        ch_tok = str((sess.get("_pub_res_challenge") or {}).get("token") or "")
        csrf_b = str(sess.get("_csrf_token") or "")
    assert ch_tok

    # Wrong alt details -> denied
    r_bad_alt = client.post(
        "/results",
        data={
            "csrf_token": csrf_b,
            "step": "alt_verify",
            "challenge_token": ch_tok,
            "exam_roll_number": roll_b,
            "alt_father_name": "Wrong Name",
            "alt_phone_last4": "0000",
        },
    )
    assert r_bad_alt.status_code == 200
    assert b"STATEMENT OF MARKS" not in r_bad_alt.data

    # Correct alt details -> reveals marks!
    r_ok_alt = client.post(
        "/results",
        data={
            "csrf_token": csrf_b,
            "step": "alt_verify",
            "challenge_token": ch_tok,
            "exam_roll_number": roll_b,
            "alt_father_name": "rajendra verma",
            "alt_phone_last4": "4563",
        },
    )
    assert r_ok_alt.status_code == 200
    h_ok_b = r_ok_alt.data.decode("utf-8")
    assert "STATEMENT OF MARKS" in h_ok_b
    assert "Roshni NoDob" in h_ok_b
    assert "94" in h_ok_b
    assert "9988774563" not in h_ok_b

    # 5) Admit Card Print: 2-column details grid (.ac-details-grid) and NO Mobile printed!
    admin_c = login_as("admin", "testadmin", "AdminPass!2026")
    r_ac = admin_c.get(f"/admin/admit-cards/print?exam_id={exam_id}&per_page=2")
    assert r_ac.status_code == 200
    h_ac = r_ac.data.decode("utf-8")
    assert "ac-details-grid" in h_ac
    assert "grid-template-columns: repeat(2, minmax(0, 1fr)) !important;" in h_ac
    assert "Mobile:" not in h_ac
    assert "9876543210" not in h_ac
    assert "4563" not in h_ac

    # 6) Fee Receipt PDF still prints privacy-safe mobile number!
    pdf_rcpt = build_candidate_receipts_pdf(
        [
            {
                "id": 1,
                "receipt_no": "KM-270101-001",
                "month_year": "January 2027",
                "amount": 500.0,
                "tuition_fee": 500.0,
                "bus_fee": 0.0,
                "payment_date": "2027-01-01",
                "payment_mode": "Cash",
                "updated_by": "Admin",
                "name": "Aarav DOB",
                "father_name": "Ramesh Kumar",
                "school_class": "Class 8",
                "batch": "Morning",
                "admission_number": "27801",
                "roll_number": "1",
                "phone": "9876543210",
                "gender": "Male",
            }
        ],
        ["https://example.test/verify/receipt/abc"],
        layout="1up",
    )
    txt_rcpt = pdf_rcpt.decode("latin-1", errors="ignore")
    assert "Mob: 9876543210" in txt_rcpt


def test_versatile_multi_class_stream_elective_exams_and_report_card_print(app, login_as):
    """
    Verify:
      1) Report Card print uses 2-column paired details grid (.rc-bio-grid) with !important print lock & displays stream.
      2) Same-day different subjects for different classes (05 Jan: Class 9 -> Science, Class 10 -> History)
         AND same subject name on different dates for different classes/streams (Math Class 9 vs Math Class 12 Science).
      3) Class 11/12 Science (PCM vs PCB), Commerce, and Arts students each receive ONLY their own subjects
         on Admit Cards, Marks Entry Sheet, Marks Progress, Report Cards, and Public /results.
      4) Per-(school_class, stream) ranking isolates Class 9, Class 10, Class 12 Science, Commerce, Arts.
      5) Admin Web UI actions (add_subject, add_subject_bundle, bulk_assign_stream, save_student_exam_subjects)
         and legacy DB migration `ensure_exam_subject_scoping_schema` preserve IDs cleanly.
    """
    import re
    import sqlite3
    from app.database.schema import get_db_connection
    from app.core.security import hash_password
    from app.services.portal_helpers import (
        build_marks_entry_progress,
        build_marks_sheet,
        build_report_card_dataset,
        ensure_exam_subject_scoping_schema,
        get_student_exam_subjects,
        save_marks_entries,
    )

    # 0) Test legacy DB migration preserves exact row IDs while upgrading UNIQUE constraint
    mem = sqlite3.connect(":memory:")
    mem.row_factory = sqlite3.Row
    mem.execute("CREATE TABLE exams (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT)")
    mem.execute("CREATE TABLE students (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT)")
    mem.execute(
        """
        CREATE TABLE exam_subjects (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            exam_id INTEGER NOT NULL,
            subject_name TEXT NOT NULL,
            exam_date TEXT DEFAULT '',
            start_time TEXT DEFAULT '',
            end_time TEXT DEFAULT '',
            room_no TEXT DEFAULT '',
            max_marks REAL NOT NULL DEFAULT 100,
            pass_marks REAL NOT NULL DEFAULT 33,
            assigned_teacher_id INTEGER,
            sort_order INTEGER NOT NULL DEFAULT 0,
            UNIQUE(exam_id, subject_name)
        )
        """
    )
    mem.execute("INSERT INTO exams (id, name) VALUES (1, 'Legacy Exam')")
    mem.execute("INSERT INTO exam_subjects (id, exam_id, subject_name, exam_date) VALUES (42, 1, 'Mathematics', '2027-01-05')")
    mem.commit()
    ensure_exam_subject_scoping_schema(mem)
    mem.execute(
        "INSERT INTO exam_subjects (exam_id, subject_name, target_class, target_stream, exam_date) VALUES (1, 'Mathematics', 'Class 12', 'Science', '2027-01-07')"
    )
    rows_mig = mem.execute("SELECT id, subject_name, target_class, target_stream FROM exam_subjects ORDER BY id").fetchall()
    assert len(rows_mig) == 2
    assert int(rows_mig[0]["id"]) == 42
    assert rows_mig[1]["target_class"] == "Class 12" and rows_mig[1]["target_stream"] == "Science"
    mem.close()

    # 1) Seed multi-class + Class 12 Science (PCM & PCB) / Commerce / Arts students
    with app.app_context():
        conn = get_db_connection()
        ensure_exam_subject_scoping_schema(conn)
        pw = hash_password("StudentPass!2027")
        students_spec = [
            ("v_c9", "Rohan C9", "Class 9", "Morning", "", "", "27901", "1"),
            ("v_c10", "Sita C10", "Class 10", "Morning", "", "", "27902", "1"),
            ("v_12pcm", "Aryan PCM", "Class 12", "Morning", "Science", "Mathematics", "27903", "1"),
            ("v_12pcb", "Kavya PCB", "Class 12", "Morning", "Science", "Biology", "27904", "2"),
            ("v_12com", "Dev Commerce", "Class 12", "Morning", "Commerce", "", "27905", "3"),
            ("v_12art", "Meera Arts", "Class 12", "Morning", "Arts", "", "27906", "4"),
        ]
        sids = {}
        for uname, nm, cls, bat, strm, enr, adm, rn in students_spec:
            cur = conn.execute(
                """
                INSERT INTO students (
                    username, password_hash, name, father_name, dob, gender, phone,
                    school_class, batch, stream, enrolled_subjects, admission_number, roll_number, status
                ) VALUES (?, ?, ?, 'Guardian', '2010-05-05', 'Male', '9800000001', ?, ?, ?, ?, ?, ?, 'Active')
                """,
                (uname, pw, nm, cls, bat, strm, enr, adm, rn),
            )
            sids[uname] = int(cur.lastrowid)

        cur_ex = conn.execute(
            """
            INSERT INTO exams (
                name, exam_type, academic_session, exam_date, target_class, target_classes,
                status, admit_cards_released, results_published, created_at
            ) VALUES ('Annual Multi-Stream Exam 2027', 'Annual', '2026-27', '2027-01-05',
                      'Class 9', 'Class 9,Class 10,Class 12', 'Active', 1, 1, '2027-01-01 09:00:00')
            """
        )
        exam_id = int(cur_ex.lastrowid)
        conn.commit()
        conn.close()

    # 2) Use Admin Web UI POST actions to schedule same-day different subjects, same subject across classes, and bundles
    admin_c = login_as("admin", "testadmin", "AdminPass!2026")
    r_ov = admin_c.get(f"/admin/exams?exam_id={exam_id}&tab=overview")
    assert r_ov.status_code == 200
    csrf_m = re.search(r'name="csrf_token"\s+value="([^"]+)"', r_ov.data.decode("utf-8"))
    assert csrf_m
    csrf_tok = csrf_m.group(1)

    def _post_exam(payload):
        payload = {"csrf_token": csrf_tok, "exam_id": str(exam_id), **payload}
        resp = admin_c.post("/admin/exams", data=payload, follow_redirects=True)
        assert resp.status_code == 200
        return resp

    # Same day 2027-01-05: Class 9 -> Science, Class 10 -> History!
    _post_exam({"action": "add_subject", "subject_name": "Science", "target_class": "Class 9", "target_stream": "", "is_optional": "0", "exam_date": "2027-01-05"})
    _post_exam({"action": "add_subject", "subject_name": "History", "target_class": "Class 10", "target_stream": "", "is_optional": "0", "exam_date": "2027-01-05"})
    # Same subject name 'Mathematics' on DIFFERENT days for Class 9 vs Class 12 Science (Optional)!
    _post_exam({"action": "add_subject", "subject_name": "Mathematics", "target_class": "Class 9", "target_stream": "", "is_optional": "0", "exam_date": "2027-01-06"})
    _post_exam({"action": "add_subject", "subject_name": "Physics", "target_class": "Class 12", "target_stream": "Science", "is_optional": "0", "exam_date": "2027-01-05"})
    _post_exam({"action": "add_subject", "subject_name": "Mathematics", "target_class": "Class 12", "target_stream": "Science", "is_optional": "1", "exam_date": "2027-01-07"})
    _post_exam({"action": "add_subject", "subject_name": "Biology", "target_class": "Class 12", "target_stream": "Science", "is_optional": "1", "exam_date": "2027-01-07"})
    _post_exam({"action": "add_subject", "subject_name": "Accountancy", "target_class": "Class 12", "target_stream": "Commerce", "is_optional": "0", "exam_date": "2027-01-05"})
    # 1-click Arts bundle for Class 12 Arts
    _post_exam({"action": "add_subject_bundle", "bundle_key": "arts", "target_class": "Class 12", "target_stream_override": "__AUTO__", "start_date": "2027-01-05"})

    with app.app_context():
        conn = get_db_connection()
        subs_all = [dict(r) for r in conn.execute("SELECT * FROM exam_subjects WHERE exam_id=? ORDER BY id", (exam_id,)).fetchall()]
        by_key = {(s["subject_name"], s["target_class"], s["target_stream"]): s for s in subs_all}

        # Verify Class 9 student gets ONLY Class 9 Science + Class 9 Math
        st_c9 = dict(conn.execute("SELECT * FROM students WHERE id=?", (sids["v_c9"],)).fetchone())
        c9_subs = [s["subject_name"] for s in get_student_exam_subjects(conn, exam_id, st_c9)]
        assert set(c9_subs) == {"Science", "Mathematics"}

        # Verify Class 10 student gets ONLY Class 10 History (same day 05 Jan, different subject!)
        st_c10 = dict(conn.execute("SELECT * FROM students WHERE id=?", (sids["v_c10"],)).fetchone())
        c10_subs = [s["subject_name"] for s in get_student_exam_subjects(conn, exam_id, st_c10)]
        assert c10_subs == ["History"]

        # Verify Class 12 PCM gets Physics + Mathematics (NOT Biology, NOT Accountancy, NOT Arts History)
        st_pcm = dict(conn.execute("SELECT * FROM students WHERE id=?", (sids["v_12pcm"],)).fetchone())
        pcm_subs = [s["subject_name"] for s in get_student_exam_subjects(conn, exam_id, st_pcm)]
        assert set(pcm_subs) == {"Physics", "Mathematics"}

        # Verify Class 12 PCB gets Physics + Biology (NOT Mathematics)
        st_pcb = dict(conn.execute("SELECT * FROM students WHERE id=?", (sids["v_12pcb"],)).fetchone())
        pcb_subs = [s["subject_name"] for s in get_student_exam_subjects(conn, exam_id, st_pcb)]
        assert set(pcb_subs) == {"Physics", "Biology"}

        # Verify Marks Entry Sheet for Class 12 Commerce Accountancy lists ONLY Dev Commerce
        acc_sub = by_key[("Accountancy", "Class 12", "Commerce")]
        ms_acc = build_marks_sheet(conn, exam_id, subject_id=acc_sub["id"])
        assert [r["student_id"] for r in ms_acc["rows"]] == [sids["v_12com"]]

        # Verify Marks Entry Progress counts ONLY eligible students per subject
        prog = {p["subject_id"]: p for p in build_marks_entry_progress(conn, exam_id)}
        assert prog[acc_sub["id"]]["total"] == 1
        assert prog[by_key[("Physics", "Class 12", "Science")]["id"]]["total"] == 2
        assert prog[by_key[("Biology", "Class 12", "Science")]["id"]]["total"] == 1

        # Save marks for each student in their own subjects
        save_marks_entries(conn, exam_id=exam_id, subject_id=by_key[("Science", "Class 9", "")]["id"], entries=[{"student_id": sids["v_c9"], "marks_obtained": 88}], actor_role="Admin", actor_name="Admin")
        save_marks_entries(conn, exam_id=exam_id, subject_id=by_key[("Mathematics", "Class 9", "")]["id"], entries=[{"student_id": sids["v_c9"], "marks_obtained": 92}], actor_role="Admin", actor_name="Admin")
        save_marks_entries(conn, exam_id=exam_id, subject_id=by_key[("History", "Class 10", "")]["id"], entries=[{"student_id": sids["v_c10"], "marks_obtained": 80}], actor_role="Admin", actor_name="Admin")
        save_marks_entries(conn, exam_id=exam_id, subject_id=by_key[("Physics", "Class 12", "Science")]["id"], entries=[{"student_id": sids["v_12pcm"], "marks_obtained": 95}, {"student_id": sids["v_12pcb"], "marks_obtained": 85}], actor_role="Admin", actor_name="Admin")
        save_marks_entries(conn, exam_id=exam_id, subject_id=by_key[("Mathematics", "Class 12", "Science")]["id"], entries=[{"student_id": sids["v_12pcm"], "marks_obtained": 91}], actor_role="Admin", actor_name="Admin")
        save_marks_entries(conn, exam_id=exam_id, subject_id=by_key[("Biology", "Class 12", "Science")]["id"], entries=[{"student_id": sids["v_12pcb"], "marks_obtained": 90}], actor_role="Admin", actor_name="Admin")
        save_marks_entries(conn, exam_id=exam_id, subject_id=acc_sub["id"], entries=[{"student_id": sids["v_12com"], "marks_obtained": 78}], actor_role="Admin", actor_name="Admin")

        # Report card dataset: each student graded ONLY on own subjects, ranked within (class, stream)!
        ds = build_report_card_dataset(conn, exam_id)
        by_stu = {e["student"]["id"]: e for e in ds["entries"]}
        assert by_stu[sids["v_c9"]]["summary"]["total_max"] == 200.0
        assert by_stu[sids["v_c9"]]["rank"] == 1
        assert by_stu[sids["v_c10"]]["summary"]["total_max"] == 100.0
        assert by_stu[sids["v_c10"]]["rank"] == 1
        assert by_stu[sids["v_12pcm"]]["rank"] == 1
        assert by_stu[sids["v_12pcb"]]["rank"] == 2
        assert by_stu[sids["v_12com"]]["rank"] == 1
        assert [s["subject_name"] for s in by_stu[sids["v_12com"]]["subjects"]] == ["Accountancy"]
        conn.close()

    # 3) Test per-student override via Web UI (give Aryan PCM also Biology for this exam)
    with app.app_context():
        conn = get_db_connection()
        subs_all = [dict(r) for r in conn.execute("SELECT * FROM exam_subjects WHERE exam_id=?", (exam_id,)).fetchall()]
        by_key = {(s["subject_name"], s["target_class"], s["target_stream"]): s for s in subs_all}
        phy_id = str(by_key[("Physics", "Class 12", "Science")]["id"])
        m12_id = str(by_key[("Mathematics", "Class 12", "Science")]["id"])
        bio_id = str(by_key[("Biology", "Class 12", "Science")]["id"])
        conn.close()
    _post_exam({
        "action": "save_student_exam_subjects",
        "student_id": str(sids["v_12pcm"]),
        "student_stream": "Science",
        "student_enrolled_subjects": "Mathematics",
        "subject_ids[]": [phy_id, m12_id, bio_id],
    })
    with app.app_context():
        conn = get_db_connection()
        st_pcm = dict(conn.execute("SELECT * FROM students WHERE id=?", (sids["v_12pcm"],)).fetchone())
        pcm_subs_after = {s["subject_name"] for s in get_student_exam_subjects(conn, exam_id, st_pcm)}
        assert pcm_subs_after == {"Physics", "Mathematics", "Biology"}
        conn.close()

    # 4) Verify Admit Card Print renders ONLY student's scoped subjects (e.g. Dev Commerce -> Accountancy only)
    r_ac_com = admin_c.get(f"/admin/admit-cards/print?exam_id={exam_id}&student_id={sids['v_12com']}&per_page=1")
    assert r_ac_com.status_code == 200
    h_ac_com = r_ac_com.data.decode("utf-8")
    assert "Accountancy" in h_ac_com
    assert "Commerce" in h_ac_com
    assert "Physics" not in h_ac_com
    assert "Biology" not in h_ac_com

    # 5) Verify Report Card Print uses 2-column paired bio grid (.rc-bio-grid) + displays stream!
    r_rc = admin_c.get(f"/admin/exams/{exam_id}/report-cards?per_page=2")
    assert r_rc.status_code == 200
    h_rc = r_rc.data.decode("utf-8")
    assert "rc-bio-grid" in h_rc
    assert "grid-template-columns: repeat(2, minmax(0, 1fr)) !important;" in h_rc
    assert "Commerce" in h_rc
    assert "Science" in h_rc

    # 6) Verify CSV export aligns columns cleanly with N/A for non-applicable subjects
    r_csv = admin_c.get(f"/admin/exams/{exam_id}/export.csv")
    assert r_csv.status_code == 200
    csv_txt = r_csv.data.decode("utf-8")
    assert "Stream" in csv_txt.splitlines()[0]
    assert "N/A" in csv_txt


def test_fee_student_status_shows_already_paid_amounts(app, login_as):
    """Verify Fee Update page exposes already-paid month status & exact paid amounts for Admin and Teacher."""
    from app.database.schema import get_db_connection
    from app.core.security import hash_password
    from app.services.portal_helpers import collect_fee_payment

    with app.app_context():
        conn = get_db_connection()
        pw = hash_password("StudentPass!2027")
        cur = conn.execute(
            """
            INSERT INTO students (
                username, password_hash, name, father_name, dob, gender, phone,
                school_class, batch, admission_number, roll_number, monthly_fee, status
            ) VALUES ('fee_paid_stu', ?, 'Adarsh Paid Test', 'Guardian', '2011-01-01', 'Male',
                      '9811111111', 'Class 9', 'Morning', '27950', '9', 1500, 'Active')
            """,
            (pw,),
        )
        sid = int(cur.lastrowid)
        ok, _msg, _rows = collect_fee_payment(
            conn,
            student_id=sid,
            month_years=["January 2027", "February 2027"],
            tuition_fee=1200.0,
            bus_fee=300.0,
            combined_mode=False,
            payment_mode="UPI",
            payment_date="2027-01-01",
            actor_name="Admin",
        )
        assert ok
        conn.close()

    admin_c = login_as("admin", "testadmin", "AdminPass!2026")
    # 1) Fee page renders status template attribute + notice container + sub-label
    r_page = admin_c.get("/admin/fees")
    assert r_page.status_code == 200
    h = r_page.data.decode("utf-8")
    assert "data-student-status-tpl" in h
    assert "feePaidNotice" in h
    assert "feeYearPaidSummary" in h
    assert "fee-pill-sub" in h

    # 2) Student fee status API returns exact Paid status & paid amounts
    r_st = admin_c.get(f"/admin/fees/student-status/{sid}")
    assert r_st.status_code == 200
    payload = r_st.get_json()
    assert payload["ok"] is True
    jan = payload["periods"]["January 2027"]
    feb = payload["periods"]["February 2027"]
    assert jan["status"] == "Paid"
    assert jan["amount"] == 1500.0
    assert jan["tuition_fee"] == 1200.0
    assert jan["bus_fee"] == 300.0
    assert jan["payment_mode"] == "UPI"
    assert feb["status"] == "Paid"
    assert feb["amount"] == 1500.0

    # 3) Unauthenticated request blocked
    anon = app.test_client()
    r_anon = anon.get(f"/admin/fees/student-status/{sid}")
    assert r_anon.status_code in (302, 401, 403)


def test_fee_no_default_month_and_revert_workflows(app, login_as):
    """Verify zero default month selection, empty submit guard, single-month revert sibling sync, full-receipt revert, RBAC, and FK safety."""
    import re
    from app.services.portal_helpers import collect_fee_payment

    ids = _user_ids()
    sid = ids["stu1_id"]
    tid = ids["tch1_id"]
    aid = ids["admin_id"]

    conn = get_db_connection()
    try:
        conn.execute("UPDATE teachers SET can_update_fees = 1 WHERE id = ?", (tid,))
        conn.commit()
    finally:
        conn.close()

    admin_c = login_as("admin", "testadmin", "AdminPass!2026")
    csrf = _session_csrf(admin_c)

    # 1) Admin & Teacher fee pages must NOT pre-check any month checkbox
    r_adm = admin_c.get("/admin/fees")
    assert r_adm.status_code == 200
    adm_html = r_adm.data.decode("utf-8")
    adm_month_inputs = re.findall(r'<input[^>]*class="fee-m-chk"[^>]*>', adm_html)
    assert len(adm_month_inputs) == 24
    assert all("checked" not in tag for tag in adm_month_inputs)
    assert "No month selected" in adm_html
    assert 'data-revert-url="/admin/fees/revert"' in adm_html

    tch_c = login_as("teacher", "tch1", "UserPass!2026")
    t_csrf = _session_csrf(tch_c)
    r_tch = tch_c.get("/teacher/fees")
    assert r_tch.status_code == 200
    tch_html = r_tch.data.decode("utf-8")
    tch_month_inputs = re.findall(r'<input[^>]*class="fee-m-chk"[^>]*>', tch_html)
    assert len(tch_month_inputs) == 24
    assert all("checked" not in tag for tag in tch_month_inputs)
    assert "No month selected" in tch_html
    assert "data-revert-url" not in tch_html

    # 2) Submitting empty months[] must reject without inserting January
    r_empty_adm = admin_c.post(
        "/admin/fees",
        data={"csrf_token": csrf, "action_type": "save", "student_id": str(sid), "fee_year": "2027", "tuition_fee": "1500"},
        follow_redirects=True,
    )
    assert r_empty_adm.status_code == 200
    assert "select at least one month" in r_empty_adm.data.decode("utf-8").lower()

    r_empty_tch = tch_c.post(
        "/teacher/fees",
        data={"csrf_token": t_csrf, "action_type": "save", "student_id": str(sid), "fee_year": "2027", "tuition_fee": "1500"},
        follow_redirects=True,
    )
    assert r_empty_tch.status_code == 200
    assert "select at least one month" in r_empty_tch.data.decode("utf-8").lower()

    conn = get_db_connection()
    try:
        assert conn.execute("SELECT COUNT(*) FROM fees WHERE student_id = ?", (sid,)).fetchone()[0] == 0
    finally:
        conn.close()

    # 3) Collect January 2027 + July 2027 combined (lumpsum 3000) and verify success modal revert controls
    r_pay = admin_c.post(
        "/admin/fees",
        data={
            "csrf_token": csrf,
            "action_type": "save",
            "student_id": str(sid),
            "fee_year": "2027",
            "months[]": ["January 2027", "July 2027"],
            "amount_mode": "combined",
            "tuition_fee": "3000",
            "bus_fee": "0",
            "payment_mode": "UPI",
            "payment_date": "2027-01-01",
        },
        follow_redirects=True,
    )
    assert r_pay.status_code == 200
    pay_html = r_pay.data.decode("utf-8")
    assert "Revert January 2027" in pay_html
    assert "Revert July 2027" in pay_html
    assert "Mistake? Revert Entire Payment" in pay_html

    # 4) Revert ONLY January 2027 via JSON inline endpoint; July 2027 must stay Paid & re-sync
    r_rev_jan = admin_c.post(
        "/admin/fees/revert",
        json={"student_id": sid, "month": "January 2027", "reason": "Accidentally selected Jan"},
        headers={"X-CSRFToken": csrf, "Accept": "application/json"},
    )
    assert r_rev_jan.status_code == 200
    rev_payload = r_rev_jan.get_json()
    assert rev_payload["ok"] is True
    assert "January 2027" in rev_payload["data"]["reverted_months"]
    assert rev_payload["data"]["remaining_months"] == ["July 2027"]
    assert rev_payload["data"]["remaining_total"] == 1500.0
    assert "January 2027" not in rev_payload["status"]["periods"]
    assert "July 2027" in rev_payload["status"]["periods"]

    conn = get_db_connection()
    try:
        rows = conn.execute("SELECT * FROM fees WHERE student_id = ?", (sid,)).fetchall()
        assert len(rows) == 1
        jul = dict(rows[0])
        assert jul["month_year"] == "July 2027"
        assert jul["status"] == "Paid"
        assert jul["covered_months"] == "July 2027"
        assert float(jul["combined_total"]) == 1500.0
        assert int(jul["is_lumpsum"]) == 0
        # 5) Collect March + April 2027 and test full-receipt revert (scope=receipt)
        ok, _, created = collect_fee_payment(
            conn,
            student_id=sid,
            month_years=["March 2027", "April 2027"],
            tuition_fee=1000.0,
            bus_fee=0.0,
            combined_mode=False,
            payment_mode="Cash",
            payment_date="2027-01-01",
            actor_name="Admin",
        )
        assert ok and created
        mar_id = int(created[0]["id"])
    finally:
        conn.close()

    r_rev_rcpt = admin_c.post(
        f"/admin/fees/revert/{mar_id}",
        data={"csrf_token": csrf, "scope": "receipt", "reason": "Wrong student"},
        follow_redirects=True,
    )
    assert r_rev_rcpt.status_code == 200
    conn = get_db_connection()
    try:
        rem_months = {
            r["month_year"]
            for r in conn.execute("SELECT month_year FROM fees WHERE student_id = ?", (sid,)).fetchall()
        }
        assert rem_months == {"July 2027"}

        # 6) Verify sub-admin without reverse_fees is blocked everywhere
        jul_id = int(conn.execute("SELECT id FROM fees WHERE student_id = ? AND month_year = 'July 2027'", (sid,)).fetchone()["id"])
        conn.execute("UPDATE admins SET admin_role = 'fee_collector' WHERE id = ?", (aid,))
        conn.commit()
    finally:
        conn.close()

    assert "data-revert-url" not in admin_c.get("/admin/fees").data.decode("utf-8")
    assert admin_c.post(
        "/admin/fees/revert",
        json={"student_id": sid, "month": "July 2027"},
        headers={"X-CSRFToken": csrf},
    ).status_code == 403
    assert admin_c.post(
        f"/admin/fees/revert/{jul_id}",
        json={"scope": "month"},
        headers={"X-CSRFToken": csrf},
    ).status_code == 403
    admin_c.post(
        "/admin/fees",
        data={"csrf_token": csrf, "action_type": "clear_unpaid", "student_id": str(sid), "months[]": ["July 2027"]},
    )
    conn = get_db_connection()
    try:
        assert conn.execute("SELECT COUNT(*) FROM fees WHERE id = ?", (jul_id,)).fetchone()[0] == 1
        # Restore super_admin and create an immutable reversal to verify FK safety
        conn.execute("UPDATE admins SET admin_role = 'super_admin' WHERE id = ?", (aid,))
        conn.commit()
    finally:
        conn.close()

    r_imm = admin_c.post(
        f"/admin/fees/{jul_id}/reverse",
        json={"reason": "Immutable refund test"},
        headers={"X-CSRFToken": csrf},
    )
    assert r_imm.status_code == 200
    r_fk_guard = admin_c.post(
        f"/admin/fees/revert/{jul_id}",
        json={"scope": "month", "reason": "Try delete reversed"},
        headers={"X-CSRFToken": csrf},
    )
    assert r_fk_guard.status_code == 400
    assert "immutable adjustment" in r_fk_guard.get_json()["message"].lower()

    # Check Single-Month Fee Matrix & Recent Fee Receipts render Revert buttons for super_admin
    r_full = admin_c.get("/admin/fees?apply=1&ledger_year=2027&ledger_month=July&show_receipts=1")
    assert r_full.status_code == 200
    full_html = r_full.data.decode("utf-8")
    assert f"/admin/fees/revert/{jul_id}" in full_html
    assert "↩️ Revert" in full_html


def test_teacher_fee_search_shows_students_without_class_teacher_assignment(app, login_as):
    """
    Regression: Faculty with can_update_fees=1 (even with zero class_teacher_assignments)
    must see matching active students on /teacher/fees via /teacher/fees/suggest and be able
    to collect & update fees, while teachers without can_update_fees are denied (403).
    """
    import re
    from app.database.schema import get_db_connection
    from app.core.security import hash_password

    with app.app_context():
        conn = get_db_connection()
        pw_t = hash_password("FacultyPass!2027")
        pw_s = hash_password("StudentPass!2027")
        conn.execute(
            """
            INSERT INTO teachers (
                username, password_hash, full_name, subject, phone, status, can_update_fees
            ) VALUES ('fee_fac_no_ct', ?, 'Fee Collector Faculty', 'Math', '9822222222', 'Active', 1)
            """,
            (pw_t,),
        )
        conn.execute(
            """
            INSERT INTO teachers (
                username, password_hash, full_name, subject, phone, status, can_update_fees
            ) VALUES ('nofee_fac', ?, 'Non-Fee Faculty', 'Hindi', '9833333333', 'Active', 0)
            """,
            (pw_t,),
        )
        cur = conn.execute(
            """
            INSERT INTO students (
                username, password_hash, name, father_name, dob, gender, phone,
                school_class, batch, admission_number, roll_number, monthly_fee, bus_monthly_fee, status
            ) VALUES ('fac_fee_stu', ?, 'Priya Fee Search', 'Suresh', '2010-03-03', 'Female',
                      '9844445678', 'Class 11', 'Evening', '27988', '12', 1800, 200, 'Active')
            """,
            (pw_s,),
        )
        sid = int(cur.lastrowid)
        conn.commit()
        conn.close()

    # 1) Authorized teacher with ZERO class_teacher_assignments opens /teacher/fees
    fac_c = login_as("teacher", "fee_fac_no_ct", "FacultyPass!2027")
    r_page = fac_c.get("/teacher/fees")
    assert r_page.status_code == 200
    html_page = r_page.data.decode("utf-8")
    assert 'data-search-endpoint="/teacher/fees/suggest"' in html_page

    # 2) Search returns student cleanly with safe fields (female phone masked, zero secrets)
    r_srch = fac_c.get("/teacher/fees/suggest?q=Priya&page=1&per_page=15")
    assert r_srch.status_code == 200
    data = r_srch.get_json()
    assert data["ok"] is True
    assert len(data["items"]) >= 1
    assert len(data["suggestions"]) == len(data["items"])
    hit = next((x for x in data["items"] if x["id"] == sid), None)
    assert hit is not None
    assert hit["monthly_fee"] == 1800.0
    assert hit["bus_monthly_fee"] == 200.0
    assert "password_hash" not in hit
    assert "national_id" not in hit
    assert "9844445678" not in (hit.get("phone") or "")

    # 3) Teacher collects fee for that student and student-status API reflects paid amount
    csrf_m = re.search(r'name="csrf_token"\s+value="([^"]+)"', html_page)
    assert csrf_m
    r_post = fac_c.post(
        "/teacher/fees",
        data={
            "csrf_token": csrf_m.group(1),
            "action_type": "save",
            "student_id": str(sid),
            "fee_year": "2027",
            "months[]": ["March 2027"],
            "amount_mode": "per_month",
            "tuition_fee": "1800",
            "bus_fee": "200",
            "payment_mode": "Cash",
        },
        follow_redirects=True,
    )
    assert r_post.status_code == 200
    r_st = fac_c.get(f"/teacher/fees/student-status/{sid}")
    assert r_st.status_code == 200
    st_json = r_st.get_json()
    assert st_json["periods"]["March 2027"]["status"] == "Paid"
    assert st_json["periods"]["March 2027"]["amount"] == 2000.0

    # 4) Unauthorized teacher (can_update_fees=0) is strictly blocked (403)
    nofee_c = login_as("teacher", "nofee_fac", "FacultyPass!2027")
    r_denied = nofee_c.get("/teacher/fees/suggest?q=Priya")
    assert r_denied.status_code == 403


def test_two_minute_other_device_and_tab_login_cooldown_all_roles(app):
    """All 4 roles (admin, teacher, student, developer) enforce a 2-minute cooldown for other-device/browser/tab login."""
    import re
    import time
    from app.core.security import hash_password

    with app.app_context():
        conn = get_db_connection()
        pw = hash_password("CoolPass!2027")
        conn.execute(
            "INSERT INTO teachers (username, password_hash, full_name, subject, phone, status) VALUES ('cd_tchr', ?, 'Cooldown Teacher', 'Math', '9876501111', 'Active')",
            (pw,),
        )
        conn.execute(
            "INSERT INTO students (username, password_hash, name, father_name, phone, school_class, batch, admission_number, status) VALUES ('cd_stu', ?, 'Cooldown Student', 'Father', '9876502222', 'Class 10', 'Morning', '27991', 'Active')",
            (pw,),
        )
        conn.execute(
            "INSERT INTO developers (username, password_hash, full_name, status) VALUES ('cd_dev', ?, 'Cooldown Dev', 'Active')",
            (pw,),
        )
        conn.commit()
        conn.close()

    def _get_csrf(cl, path):
        r = cl.get(path)
        assert r.status_code == 200
        m = re.search(r'name="csrf_token"\s+value="([^"]+)"', r.data.decode("utf-8"))
        assert m, f"Missing csrf_token on {path}"
        return m.group(1)

    role_cases = [
        ("admin", "testadmin", "AdminPass!2026", "/login?role=admin", "/admin/dashboard", "admins"),
        ("teacher", "cd_tchr", "CoolPass!2027", "/login?role=teacher", "/teacher/dashboard", "teachers"),
        ("student", "cd_stu", "CoolPass!2027", "/login?role=student", "/student/dashboard", "students"),
        ("developer", "cd_dev", "CoolPass!2027", "/developer/login", "/developer/console", "developers"),
    ]

    for role, uname, pwd, login_path, dash_path, tbl in role_cases:
        dev_a = app.test_client()
        dev_b = app.test_client()

        # 1) Device A logs in normally with tab_id = tab_A
        csrf_a = _get_csrf(dev_a, login_path)
        payload_a = {"csrf_token": csrf_a, "username": uname, "password": pwd, "client_tab_id": "tab_A"}
        if role != "developer":
            payload_a["role"] = role
        r_a = dev_a.post(login_path.split("?")[0], data=payload_a, follow_redirects=False)
        assert r_a.status_code == 302, f"{role} Device A login failed"

        # 2) Same browser (Device A) trying to log in again from ANOTHER TAB (tab_B) hits 2-min cooldown
        if role != "developer":
            csrf_tab = _get_csrf(dev_a, login_path)
            r_tab = dev_a.post(
                "/login",
                data={"csrf_token": csrf_tab, "role": role, "username": uname, "password": pwd, "client_tab_id": "tab_B"},
                follow_redirects=False,
            )
            assert r_tab.status_code == 302
            with dev_a.session_transaction() as sa:
                pt_tab = sa.pop("pending_takeover", None)
                assert pt_tab is not None and pt_tab["role"] == role
                assert 1 <= int(pt_tab["remaining_wait"]) <= 120

        # 3) Device B tries to log in immediately -> blocked with 2-min countdown modal
        csrf_b = _get_csrf(dev_b, login_path)
        payload_b = {"csrf_token": csrf_b, "username": uname, "password": pwd, "client_tab_id": "tab_B"}
        if role != "developer":
            payload_b["role"] = role
        r_b = dev_b.post(login_path.split("?")[0], data=payload_b, follow_redirects=True)
        assert r_b.status_code == 200
        html_b = r_b.data.decode("utf-8")
        assert "data-takeover-countdown=" in html_b
        assert 'id="asTakeoverConfirmBtn"' in html_b
        with dev_b.session_transaction() as sb:
            pt = sb.get("pending_takeover")
            assert isinstance(pt, dict) and pt["role"] == role
            tk_tok = pt["token"]
            assert float(pt["unlock_at"]) > time.time()

        # 4) Early takeover confirmation BEFORE 2 minutes is strictly rejected server-side
        r_early = dev_b.post(
            "/auth/session-takeover",
            data={"csrf_token": csrf_b, "takeover_token": tk_tok, "takeover_action": "confirm", "client_tab_id": "tab_B"},
            follow_redirects=False,
        )
        assert r_early.status_code == 302
        with dev_b.session_transaction() as sb:
            assert sb.get("pending_takeover") is not None, f"{role} early takeover should stay blocked"
            assert not sb.get(f"{role}_session_token"), f"{role} should not be logged in before 2 minutes"

        # 5) After 2 minutes elapse (unlock_at <= now), Device B confirms and signs in cleanly
        with dev_b.session_transaction() as sb:
            sb["pending_takeover"] = {**sb["pending_takeover"], "unlock_at": time.time() - 2.0}
        r_ok = dev_b.post(
            "/auth/session-takeover",
            data={"csrf_token": csrf_b, "takeover_token": tk_tok, "takeover_action": "confirm", "client_tab_id": "tab_B"},
            follow_redirects=False,
        )
        assert r_ok.status_code == 302
        with dev_b.session_transaction() as sb:
            assert sb.get(f"{role}_session_token"), f"{role} Device B should now be signed in"
            assert sb.get(f"{role}_tab_id") == "tab_B"

        # 6) Device A is now kicked out cleanly on its next request
        r_kick = dev_a.get(dash_path, follow_redirects=False)
        assert r_kick.status_code == 302

        # 7) If Device B has been idle >= 120s, Device C can sign in IMMEDIATELY without countdown
        with app.app_context():
            conn = get_db_connection()
            conn.execute(f"UPDATE {tbl} SET active_session_last_seen = ? WHERE username = ?", (time.time() - 130.0, uname))
            conn.commit()
            conn.close()
        dev_c = app.test_client()
        csrf_c = _get_csrf(dev_c, login_path)
        payload_c = {"csrf_token": csrf_c, "username": uname, "password": pwd, "client_tab_id": "tab_C"}
        if role != "developer":
            payload_c["role"] = role
        r_c = dev_c.post(login_path.split("?")[0], data=payload_c, follow_redirects=False)
        assert r_c.status_code == 302
        with dev_c.session_transaction() as sc:
            assert sc.get("pending_takeover") is None
            assert sc.get(f"{role}_session_token"), f"{role} Device C should sign in immediately after >=2m idle"


def test_ten_minute_inactivity_logout_and_state_marks_attendance_persistence(app, login_as):
    """Backend enforces 10-min inactivity logout, saves/restores forms, marks sheets, & attendance state, and strips secrets."""
    import re
    import time
    from app.core.security import hash_password

    with app.app_context():
        conn = get_db_connection()
        pw = hash_password("StatePass!2027")
        conn.execute(
            "INSERT INTO teachers (username, password_hash, full_name, subject, phone, status) VALUES ('state_tchr', ?, 'State Teacher', 'Physics', '9876503333', 'Active')",
            (pw,),
        )
        conn.commit()
        conn.close()

    tc = login_as("teacher", "state_tchr", "StatePass!2027")
    r_dash = tc.get("/teacher/dashboard")
    assert r_dash.status_code == 200
    m_csrf = re.search(r'<meta\s+name="csrf-token"\s+content="([^"]+)"', r_dash.data.decode("utf-8"))
    assert m_csrf
    csrf = m_csrf.group(1)

    # 1) Save half-filled Exam Marks Sheet + standalone attendance remarks + attendance widget + forbidden secret fields
    with tc.session_transaction() as sess:
        old_act = time.time() - 300.0
        sess["teacher_last_activity"] = old_act

    marks_url = "/teacher/exams?exam_id=5&subject_id=12"
    r_save = tc.post(
        "/api/session/save-state",
        headers={"X-CSRFToken": csrf},
        json={
            "role": "teacher",
            "url": marks_url,
            "path": marks_url,
            "scroll_y": 420,
            "auto_logout": True,
            "forms": {
                "act:save_marks:12:0": {
                    "marks_101": "87.5",
                    "remarks_101": "Great diagram",
                    "marks_102": "74",
                    "csrf_token": "MUST_BE_STRIPPED",
                    "password": "MUST_BE_STRIPPED",
                    "otp_code": "123456",
                }
            },
            "standalone": {
                "t_att_rem:101": "Arrived 5 min late",
                "mfa_secret": "STRIP_ME",
            },
            "widgets": {
                "attendance": {"tchr_stu:101": "Present", "tchr_stu:102": "Absent"},
                "open_details": ["d:0"],
            },
        },
    )
    assert r_save.status_code == 200
    assert r_save.get_json()["ok"] is True

    # 2) Saving state MUST NOT extend the 10-minute inactivity timer
    with tc.session_transaction() as sess:
        assert abs(float(sess["teacher_last_activity"]) - old_act) < 2.0

    # 3) Heartbeat with active=False reports true remaining seconds without extending
    r_hb_idle = tc.post(
        "/api/session/heartbeat",
        headers={"X-CSRFToken": csrf},
        json={"active": False, "role": "teacher"},
    )
    assert r_hb_idle.status_code == 200
    hb_data = r_hb_idle.get_json()
    assert hb_data["extended"] is False
    assert 250 <= int(hb_data["remaining_seconds"]) <= 310

    # 4) Simulate > 10 minutes (605s) browser inactivity -> backend auto-logs out
    with tc.session_transaction() as sess:
        sess["teacher_last_activity"] = time.time() - 605.0
    r_exp = tc.get("/teacher/dashboard", follow_redirects=False)
    assert r_exp.status_code == 302
    assert "/login" in (r_exp.headers.get("Location") or "")
    with tc.session_transaction() as sess:
        assert not sess.get("teacher_id")

    # 5) Re-login redirects straight back to the saved pre-timeout Exam Marks Sheet URL!
    r_login_page = tc.get("/login?role=teacher")
    m_lcsrf = re.search(r'name="csrf_token"\s+value="([^"]+)"', r_login_page.data.decode("utf-8"))
    assert m_lcsrf
    r_relog = tc.post(
        "/login",
        data={"csrf_token": m_lcsrf.group(1), "role": "teacher", "username": "state_tchr", "password": "StatePass!2027"},
        follow_redirects=False,
    )
    assert r_relog.status_code == 302
    assert r_relog.headers.get("Location") == marks_url

    # 6) Restore-state returns half-filled marks, attendance remarks & widgets, with ALL secrets stripped
    r_rest = tc.get(f"/api/session/restore-state?role=teacher&path={marks_url.replace('&', '%26')}")
    assert r_rest.status_code == 200
    rest = r_rest.get_json()
    assert rest["ok"] is True
    st = rest["state"]
    assert st["scroll_y"] == 420
    form_fields = st["forms"]["act:save_marks:12:0"]
    assert form_fields["marks_101"] == "87.5"
    assert form_fields["remarks_101"] == "Great diagram"
    assert form_fields["marks_102"] == "74"
    assert "password" not in form_fields
    assert "csrf_token" not in form_fields
    assert "otp_code" not in form_fields
    assert st["standalone"]["t_att_rem:101"] == "Arrived 5 min late"
    assert "mfa_secret" not in st["standalone"]
    assert st["widgets"]["attendance"]["tchr_stu:101"] == "Present"
    assert st["widgets"]["attendance"]["tchr_stu:102"] == "Absent"

    # 7) Clear-state removes the draft cleanly after form submit or discard
    r_dash2 = tc.get("/teacher/dashboard")
    m_csrf2 = re.search(r'<meta\s+name="csrf-token"\s+content="([^"]+)"', r_dash2.data.decode("utf-8"))
    assert m_csrf2
    r_clr = tc.post(
        "/api/session/clear-state",
        headers={"X-CSRFToken": m_csrf2.group(1)},
        json={"role": "teacher", "path": marks_url},
    )
    assert r_clr.status_code == 200
    r_rest2 = tc.get(f"/api/session/restore-state?role=teacher&path={marks_url.replace('&', '%26')}")
    assert r_rest2.status_code == 200
    assert r_rest2.get_json()["state"] == {}
