"""Phase 0 baseline business-logic tests: fees, attendance percentages, and CBT exam grading."""

from __future__ import annotations

from typing import Any


def test_fee_collection_totals_and_combined_allocation(app: Any) -> None:
    from app.database.schema import get_db_connection
    from app.services.portal_helpers import collect_fee_payment

    conn = get_db_connection()
    try:
        sid = conn.execute("SELECT id FROM students WHERE username='stu1'").fetchone()["id"]
        ok, msg, receipts = collect_fee_payment(
            conn,
            student_id=sid,
            month_years=["2026-04", "2026-05"],
            tuition_fee=1500.0,
            bus_fee=300.0,
            combined_mode=False,
            payment_mode="UPI",
            actor_name="Test Principal",
            actor_role="Admin",
        )
        assert ok, f"collect_fee_payment failed: {msg}"
        assert len(receipts) == 1
        assert float(receipts[0]["amount"]) == 3600.0
        # Verify both fee rows were recorded under the single unified receipt number
        db_rows = conn.execute("SELECT month_year, amount, receipt_no FROM fees WHERE student_id=?", (sid,)).fetchall()
        assert len(db_rows) == 2
        assert sum(float(r["amount"]) for r in db_rows) == 3600.0
        assert db_rows[0]["receipt_no"] == db_rows[1]["receipt_no"] == receipts[0]["receipt_no"]
        conn.commit()
    finally:
        conn.close()


def test_student_attendance_percentage_calculation(app: Any, login_as: Any) -> None:
    from app.database.schema import get_db_connection

    conn = get_db_connection()
    try:
        sid = conn.execute("SELECT id FROM students WHERE username='stu1'").fetchone()["id"]
        for dt, st in (
            ("2026-04-01", "Present"),
            ("2026-04-02", "Present"),
            ("2026-04-03", "Present"),
            ("2026-04-04", "Absent"),
        ):
            conn.execute(
                "INSERT INTO attendance (student_id, att_date, status, marked_by_teacher, created_at) VALUES (?, ?, ?, 'Admin', '2026-04-01 09:00:00')",
                (sid, dt, st),
            )
        conn.commit()
    finally:
        conn.close()

    stu = login_as("student", "stu1", "UserPass!2026")
    html = stu.get("/student/dashboard").get_data(as_text=True)
    assert "75.0%" in html or "75%" in html


def test_cbt_exam_grading_with_negative_marking(app: Any) -> None:
    from app.modules.examinations.engine.exam_engine import save_answer, start_attempt, submit_attempt
    from app.modules.examinations.engine.question_bank import create_question
    from app.modules.examinations.engine.test_manager import attach_questions_to_test, create_test

    q_ids = []
    for idx, correct_idx in enumerate((0, 1, 2), start=1):
        q, q_err = create_question(
            {
                "question_type": "single_mcq",
                "question_text_en": f"Question {idx}?",
                "subject": "Mathematics",
                "topic": "Algebra",
                "difficulty": "easy",
                "pos_marks": 4.0,
                "neg_marks": 1.0,
                "status": "published",
                "options": [
                    {"option_key": "A", "option_text_en": "OptA", "is_correct": correct_idx == 0},
                    {"option_key": "B", "option_text_en": "OptB", "is_correct": correct_idx == 1},
                    {"option_key": "C", "option_text_en": "OptC", "is_correct": correct_idx == 2},
                    {"option_key": "D", "option_text_en": "OptD", "is_correct": False},
                ],
            },
            actor_role="admin",
            actor_id=1,
        )
        assert not q_err and q, f"create_question failed: {q_err}"
        q_ids.append(int(q["id"]))

    test_obj, t_err = create_test(
        {
            "title": "Negative Marking Unit Test",
            "test_type": "full_length",
            "subject": "Mathematics",
            "duration_sec": 1800,
            "default_pos_marks": 4.0,
            "default_neg_marks": 1.0,
            "negative_marking_enabled": 1,
            "passing_marks": 4.0,
            "allow_guest": 1,
            "status": "published",
        },
        actor_role="admin",
        actor_id=1,
    )
    assert not t_err and test_obj, f"create_test failed: {t_err}"
    tid = int(test_obj["id"])
    attached, a_err = attach_questions_to_test(tid, q_ids, "admin", 1)
    assert not a_err and attached and int(attached["total_questions"]) == 3, f"attach_questions_to_test failed: {a_err}"

    att, err, code = start_attempt(tid, "student", 1, "AMIT KUMAR")
    assert code in (200, 201) and att and not err
    auid = att["attempt_uid"]
    tab_tok = att.get("tab_token") or att.get("active_tab_token") or ""

    # Q1 correct (+4), Q2 wrong (-1), Q3 unattempted (0) -> Net score = 3.0 / 12.0
    _, e1, c1 = save_answer(auid, "student", 1, q_ids[0], selected_options=["A"], tab_token=tab_tok)
    assert c1 == 200 and not e1
    _, e2, c2 = save_answer(auid, "student", 1, q_ids[1], selected_options=["D"], tab_token=tab_tok)
    assert c2 == 200 and not e2

    res, e_sub, c_sub = submit_attempt(auid, "student", 1, tab_token=tab_tok)
    assert c_sub == 200 and not e_sub and res
    assert float(res["total_score"]) == 3.0
    assert float(res["max_marks"]) == 12.0
    assert float(res["positive_marks_total"]) == 4.0
    assert float(res["negative_marks_total"]) == 1.0
    assert int(res["correct_count"]) == 1
    assert int(res["incorrect_count"]) == 1
    assert int(res["unattempted_count"]) == 1
