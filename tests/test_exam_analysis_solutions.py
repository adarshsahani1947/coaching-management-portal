"""
Tests for strict Analysis vs Solutions separation, Testbook-style report metrics,
completed test card conversion, multi-attempt reattempt tracking, and explanation
visibility enforcement.
"""

from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture()
def exam_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "main_analysis.sqlite3"
    exam_db_file = tmp_path / "exam_analysis.sqlite3"
    monkeypatch.setenv("AS_DB_PATH", str(db_file))
    monkeypatch.setenv("EXAM_DB_PATH", str(exam_db_file))
    monkeypatch.setenv("INITIAL_ADMIN_USERNAME", "adm_ea")
    monkeypatch.setenv("INITIAL_ADMIN_PASSWORD", "StrongAdmin#2026!")
    monkeypatch.setenv("CODER_USERNAME", "dev_ea")
    monkeypatch.setenv("CODER_PASSWORD", "StrongDev#2026!")
    monkeypatch.delenv("AS_ENV", raising=False)
    monkeypatch.delenv("PYTHONANYWHERE_DOMAIN", raising=False)

    from app.factory import create_app
    from app.database.schema import get_db_connection
    from app.core.security import hash_password

    app = create_app({"TESTING": True, "WTF_CSRF_DISABLED": True})
    conn = get_db_connection(str(db_file))
    try:
        s_pw = hash_password("Student#2026")
        conn.execute(
            "INSERT INTO students (username, password_hash, name, school_class, batch, roll_number, admission_number, dob, address_line, status) VALUES (?,?,?,?,?,?,?,?,?,?)",
            ("s_ana", s_pw, "Rohan Kumar", "Class 12", "Morning", "201", "26101", "2008-05-14", "Banwaripur", "Active"),
        )
        sid = conn.execute("SELECT id FROM students WHERE username='s_ana'").fetchone()["id"]
        adm_id = conn.execute("SELECT id FROM admins LIMIT 1").fetchone()["id"]
        conn.commit()
    finally:
        conn.close()
    return app, adm_id, sid


def _login(client, role: str, uid: int, username: str, name: str):
    with client.session_transaction() as sess:
        sess.clear()
        if role == "admin":
            sess["admin_logged_in"] = True
            sess["admin_id"] = uid
            sess["admin_username"] = username
            sess["admin_name"] = name
        else:
            sess["student_id"] = uid
            sess["student_username"] = username
            sess["student_name"] = name


def _seed_test(c_adm, exp_vis: str = "immediate", max_attempts: int = 3):
    r1 = c_adm.post("/mocktest/api/questions", json={
        "question_text_en": "Capital of Bihar is?",
        "question_text_hi": "बिहार की राजधानी क्या है?",
        "subject": "GK",
        "topic": "Bihar Geography",
        "pos_marks": 4,
        "neg_marks": 1,
        "explanation_en": "SECRET_EXP_PATNA: Patna is the capital of Bihar.",
        "explanation_hi": "पटना बिहार की राजधानी है।",
        "options": [
            {"option_key": "A", "option_text_en": "Patna", "option_text_hi": "पटना", "is_correct": True},
            {"option_key": "B", "option_text_en": "Gaya", "option_text_hi": "गया", "is_correct": False},
            {"option_key": "C", "option_text_en": "Muzaffarpur", "option_text_hi": "मुजफ्फरपुर", "is_correct": False},
            {"option_key": "D", "option_text_en": "Bhagalpur", "option_text_hi": "भागलपुर", "is_correct": False},
        ],
    })
    assert r1.status_code == 201, r1.get_data(as_text=True)
    q1 = r1.get_json()["data"]["id"]
    r2 = c_adm.post("/mocktest/api/questions", json={
        "question_text_en": "What is 2 + 2?",
        "question_text_hi": "2 + 2 कितना होता है?",
        "subject": "Maths",
        "topic": "Arithmetic",
        "pos_marks": 4,
        "neg_marks": 1,
        "explanation_en": "SECRET_EXP_FOUR: Two plus two equals four.",
        "explanation_hi": "दो और दो चार होते हैं।",
        "options": [
            {"option_key": "A", "option_text_en": "3", "is_correct": False},
            {"option_key": "B", "option_text_en": "4", "is_correct": True},
            {"option_key": "C", "option_text_en": "5", "is_correct": False},
            {"option_key": "D", "option_text_en": "6", "is_correct": False},
        ],
    })
    assert r2.status_code == 201, r2.get_data(as_text=True)
    q2 = r2.get_json()["data"]["id"]
    t = c_adm.post("/mocktest/api/tests", json={
        "title": "BSSC Analysis Upgrade Test",
        "subject": "General",
        "duration_sec": 600,
        "max_attempts": max_attempts,
        "passing_marks": 4.0,
        "default_pos_marks": 4.0,
        "default_neg_marks": 1.0,
        "explanation_visibility": exp_vis,
        "status": "published",
        "question_ids": [q1, q2],
    }).get_json()["data"]
    return t["id"], q1, q2


def test_analysis_hides_solutions_until_clicked_and_tracks_reattempts(exam_env):
    app, adm_id, sid = exam_env
    c_adm = app.test_client()
    c_stu = app.test_client()
    _login(c_adm, "admin", adm_id, "adm_ea", "Admin")
    _login(c_stu, "student", sid, "s_ana", "Rohan Kumar")

    tid, q1, q2 = _seed_test(c_adm, exp_vis="immediate", max_attempts=3)

    # Attempt 1: Answer Q1 wrong (B), Q2 correct (B) -> score = 3
    s1 = c_stu.post(f"/mocktest/api/tests/{tid}/start").get_json()["data"]
    uid1 = s1["attempt_uid"]
    c_stu.post(f"/mocktest/api/attempts/{uid1}/answer", json={"question_id": q1, "selected_options": ["B"], "tab_token": s1["tab_token"]})
    c_stu.post(f"/mocktest/api/attempts/{uid1}/answer", json={"question_id": q2, "selected_options": ["B"], "tab_token": s1["tab_token"]})
    c_stu.post(f"/mocktest/api/attempts/{uid1}/submit", json={"tab_token": s1["tab_token"]})

    # 1. Default Analysis page must NOT contain inline explanations
    r_ana1 = c_stu.get(f"/mocktest/result/{uid1}")
    assert r_ana1.status_code == 200
    html_ana1 = r_ana1.get_data(as_text=True)
    assert "Overall Performance Summary" in html_ana1
    assert "Cutoff Gap" in html_ana1
    assert "Compare with Topper" in html_ana1
    assert "Your Weakness and Strengths" in html_ana1
    assert "Rank Predictor" in html_ana1
    assert "Marks Distribution" in html_ana1
    assert "Question Distribution" in html_ana1
    assert "view=solutions" in html_ana1
    assert "SECRET_EXP_PATNA" not in html_ana1
    assert "SECRET_EXP_FOUR" not in html_ana1
    assert "solRunnerRoot" not in html_ana1

    # 2. Dedicated Solutions workspace shows explanations ONLY on ?view=solutions
    r_sol1 = c_stu.get(f"/mocktest/result/{uid1}?view=solutions")
    assert r_sol1.status_code == 200
    html_sol1 = r_sol1.get_data(as_text=True)
    assert "solRunnerRoot" in html_sol1
    assert "SECRET_EXP_PATNA" in html_sol1
    assert "SECRET_EXP_FOUR" in html_sol1
    assert "ANALYTICS" in html_sol1

    # 3. Student dashboard converts same test card to Attempted 1× with Solutions, Analysis, Reattempt
    dash1 = c_stu.get("/mocktest/student").get_data(as_text=True)
    assert "Attempted 1×" in dash1
    assert "Solutions" in dash1
    assert "Analysis" in dash1
    assert "Reattempt →" in dash1

    # 4. Reattempt creates Attempt 2 with independent UID & score (Q1 correct A, Q2 correct B -> score = 8)
    s2 = c_stu.post(f"/mocktest/api/tests/{tid}/start").get_json()["data"]
    uid2 = s2["attempt_uid"]
    assert uid2 != uid1
    assert s2["attempt_number"] == 2
    c_stu.post(f"/mocktest/api/attempts/{uid2}/answer", json={"question_id": q1, "selected_options": ["A"], "tab_token": s2["tab_token"]})
    c_stu.post(f"/mocktest/api/attempts/{uid2}/answer", json={"question_id": q2, "selected_options": ["B"], "tab_token": s2["tab_token"]})
    c_stu.post(f"/mocktest/api/attempts/{uid2}/submit", json={"tab_token": s2["tab_token"]})

    # Student dashboard now shows Attempted 2×
    dash2 = c_stu.get("/mocktest/student").get_data(as_text=True)
    assert "Attempted 2×" in dash2

    # Analysis page for Attempt 2 shows both Attempt 1 and Attempt 2 tabs with independent scores
    html_ana2 = c_stu.get(f"/mocktest/result/{uid2}").get_data(as_text=True)
    assert "Attempt 1" in html_ana2
    assert "Attempt 2" in html_ana2
    assert "2 Total Attempts" in html_ana2
    assert "more than cutoff" in html_ana2
    assert "SECRET_EXP_PATNA" not in html_ana2

    # Attempt 1 still shows its own independent score (3 < 4 cutoff)
    html_ana1_after = c_stu.get(f"/mocktest/result/{uid1}").get_data(as_text=True)
    assert "less than cutoff" in html_ana1_after


def test_solutions_respects_hidden_visibility_and_last_question_modal(exam_env):
    app, adm_id, sid = exam_env
    c_adm = app.test_client()
    c_stu = app.test_client()
    _login(c_adm, "admin", adm_id, "adm_ea", "Admin")
    _login(c_stu, "student", sid, "s_ana", "Rohan Kumar")

    tid, q1, _q2 = _seed_test(c_adm, exp_vis="hidden", max_attempts=1)

    # Check runner HTML includes Last Question Wrap-Around Modal
    runner_html = c_stu.get(f"/mocktest/take/{tid}").get_data(as_text=True)
    assert "cbtLastQuestionModal" in runner_html
    assert "You have reached the last question of the exam. Do you want to go to the first question?" in runner_html

    # Submit attempt
    s1 = c_stu.post(f"/mocktest/api/tests/{tid}/start").get_json()["data"]
    uid1 = s1["attempt_uid"]
    c_stu.post(f"/mocktest/api/attempts/{uid1}/answer", json={"question_id": q1, "selected_options": ["A"], "tab_token": s1["tab_token"]})
    c_stu.post(f"/mocktest/api/attempts/{uid1}/submit", json={"tab_token": s1["tab_token"]})

    # Even on ?view=solutions, unreleased manual explanations MUST NOT leak!
    html_sol = c_stu.get(f"/mocktest/result/{uid1}?view=solutions").get_data(as_text=True)
    assert "SECRET_EXP_PATNA" not in html_sol
    assert "SECRET_EXP_FOUR" not in html_sol

    # Max attempts == 1 reached -> pre_exam_instructions redirects cleanly back to student hub
    r_pre = c_stu.get(f"/mocktest/pre-exam/{tid}", follow_redirects=False)
    assert r_pre.status_code == 302
