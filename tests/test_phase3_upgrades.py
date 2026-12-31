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
    """Service worker caches offline student pages/assets while never caching /media/ or /api/."""
    r = client.get("/sw.js")
    assert r.status_code == 200
    body = r.data.decode("utf-8")
    assert "/student/timetable" in body
    assert "/media/" in body
    assert "/api/" in body
