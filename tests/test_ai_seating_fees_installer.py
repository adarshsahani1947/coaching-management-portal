"""Targeted tests for Live GK AI, Same-Line Class Seating, Fee Popup + WhatsApp Sharing, and install.py."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from app.core.security import hash_password
from app.database.schema import get_db_connection, init_db
from app.factory import create_app
from app.modules.ai_assistant import server_ai
from app.services.domain import generate_exam_seating_plan


@pytest.fixture()
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    main_db = tmp_path / "main.sqlite3"
    exam_db = tmp_path / "exams.sqlite3"
    monkeypatch.setenv("AS_DB_PATH", str(main_db))
    monkeypatch.setenv("EXAM_DB_PATH", str(exam_db))
    monkeypatch.setenv("AS_ENV", "testing")
    monkeypatch.setenv("FLASK_SECRET_KEY", "test-secret-key-for-ai-seating-fees-123456")
    init_db()
    conn = get_db_connection(str(main_db))
    try:
        conn.execute(
            "INSERT INTO admins (username, password_hash, full_name, email) VALUES (?, ?, ?, ?)",
            ("adm_t", hash_password("AdminTest@123"), "Test Admin", "adm@test.local"),
        )
        conn.execute(
            "INSERT INTO teachers (username, password_hash, full_name, phone, email, subject, status, can_update_fees, can_manage_exams) "
            "VALUES (?, ?, ?, ?, ?, ?, 'Active', 1, 1)",
            ("tch_t", hash_password("TeachTest@123"), "Test Teacher", "9876543210", "tch@test.local", "Math"),
        )
        # Seed Class 9 and Class 10 students (12 each)
        for cls, prefix in (("Class 9", "90"), ("Class 10", "10")):
            for i in range(1, 13):
                adm = f"{prefix}{i:03d}"
                conn.execute(
                    """INSERT INTO students (
                        username, password_hash, name, dob, gender, phone,
                        school_class, batch, status, admission_number, monthly_fee, academic_session
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 'Morning', 'Active', ?, 500, '2026-27')""",
                    (f"stu_{adm}", hash_password("StuTest@123"), f"{cls} Student {i}", "2009-01-10", "Male" if i % 2 else "Female", f"90000{prefix}{i:03d}"[-10:], cls, adm),
                )
        conn.commit()
    finally:
        conn.close()
    app = create_app()
    app.config["TESTING"] = True
    app.config["WTF_CSRF_ENABLED"] = False
    return app, str(main_db)


def _login_admin(client, db_path: str):
    import time
    conn = get_db_connection(db_path)
    try:
        aid = int(conn.execute("SELECT id FROM admins WHERE username='adm_t'").fetchone()["id"])
        conn.execute("UPDATE admins SET active_session_token='tok_adm_t', active_session_last_seen=strftime('%s','now') WHERE id=?", (aid,))
        conn.commit()
    finally:
        conn.close()
    client.get("/login")
    with client.session_transaction() as sess:
        sess["admin_logged_in"] = True
        sess["admin_id"] = aid
        sess["admin_username"] = "adm_t"
        sess["admin_name"] = "Test Admin"
        sess["admin_session_token"] = "tok_adm_t"
        sess["admin_last_activity"] = time.time()
        sess["_csrf_token"] = "testcsrf"
    return "testcsrf"


def _login_teacher(client, db_path: str):
    import time
    conn = get_db_connection(db_path)
    try:
        tid = int(conn.execute("SELECT id FROM teachers WHERE username='tch_t'").fetchone()["id"])
        conn.execute("UPDATE teachers SET active_session_token='tok_tch_t', active_session_last_seen=strftime('%s','now') WHERE id=?", (tid,))
        conn.commit()
    finally:
        conn.close()
    client.get("/login")
    with client.session_transaction() as sess:
        sess["teacher_logged_in"] = True
        sess["teacher_id"] = tid
        sess["teacher_username"] = "tch_t"
        sess["teacher_name"] = "Test Teacher"
        sess["teacher_session_token"] = "tok_tch_t"
        sess["teacher_last_activity"] = time.time()
        sess["_csrf_token"] = "testcsrf"
    return "testcsrf"


# ---------------------------------------------------------------------------
# 1. Live GK AI Search (Hindi default, English, Bilingual, Math, Guardrails)
# ---------------------------------------------------------------------------
def test_live_gk_ai_hindi_english_bilingual():
    server_ai._GK_CACHE.clear()
    fake_hi = {
        "lang": "hi",
        "title": "चंपारण सत्याग्रह",
        "extract": "चंपारण सत्याग्रह 1917 में महात्मा गांधी के नेतृत्व में बिहार में हुआ था।",
        "url": "https://hi.wikipedia.org/wiki/%E0%A4%9A%E0%A4%82%E0%A4%AA%E0%A4%BE%E0%A4%B0%E0%A4%A3",
        "hi_langlink": "",
    }
    fake_en = {
        "lang": "en",
        "title": "Champaran Satyagraha",
        "extract": "The Champaran Satyagraha of 1917 was the first satyagraha movement led by Mahatma Gandhi in Bihar.",
        "url": "https://en.wikipedia.org/wiki/Champaran_Satyagraha",
        "hi_langlink": "चंपारण सत्याग्रह",
    }

    with (
        patch.object(server_ai, "_wiki_search_and_summary", side_effect=lambda wl, q, include_hi_langlink=False: fake_hi if wl == "hi" else fake_en),
        patch.object(server_ai, "_wiki_summary_by_title", return_value=fake_hi),
        patch.object(server_ai, "_ddg_instant_answer", return_value=None),
        patch.object(server_ai, "_call_optional_llm", return_value=None),
    ):
        res_hi = server_ai.answer_query("चंपारण सत्याग्रह", lang="hi")
        assert res_hi["lang"] == "hi"
        assert "1917" in res_hi["reply"] and "महात्मा गांधी" in res_hi["reply"]
        assert res_hi["sources"] and "hi.wikipedia.org" in res_hi["sources"][0]["url"]

        res_en = server_ai.answer_query("Champaran Satyagraha", lang="en")
        assert res_en["lang"] == "en"
        assert "first satyagraha" in res_en["reply"].lower()
        assert res_en["sources"]

        res_both = server_ai.answer_query("Champaran Satyagraha", lang="both")
        assert res_both["lang"] == "both"
        assert "महात्मा गांधी" in res_both["reply"] and "first satyagraha" in res_both["reply"].lower()
        assert len(res_both["sources"]) >= 2

    # Safe math solver in Hindi default
    m_hi = server_ai.answer_query("solve 2x + 5 = 13", lang="hi")
    assert "x =" in m_hi["reply"] and "4" in m_hi["reply"] and "चरण-दर-चरण" in m_hi["reply"]
    m_en = server_ai.answer_query("15% of 800", lang="en")
    assert "120" in m_en["reply"]


def test_ai_route_defaults_to_hindi_and_blocks_restricted(isolated_env):
    app, db_path = isolated_env
    client = app.test_client()
    csrf = _login_admin(client, db_path)

    r_blk = client.post("/ai/api/server-chat", json={"query": "DROP TABLE students"}, headers={"X-CSRF-Token": csrf})
    assert r_blk.status_code == 200
    assert r_blk.get_json()["data"]["blocked"] is True

    r_math = client.post("/ai/api/server-chat", json={"query": "solve 3x + 6 = 21"}, headers={"X-CSRF-Token": csrf})
    assert r_math.status_code == 200
    d = r_math.get_json()["data"]
    assert d["lang"] == "hi"
    assert "5" in d["reply"]


# ---------------------------------------------------------------------------
# 2. Same-Line Class Seating ("One Behind One")
# ---------------------------------------------------------------------------
def test_seating_same_line_per_class(isolated_env):
    _app, db_path = isolated_env
    conn = get_db_connection(db_path)
    try:
        cur = conn.execute(
            "INSERT INTO exams (name, exam_type, academic_session, status, target_classes) VALUES (?, 'Term', '2026-27', 'Active', ?)",
            ("Line Test", "Class 9, Class 10"),
        )
        exam_id = int(cur.lastrowid)
        # 1 room: 6 rows x 2 cols x 2 seats per bench = 24 seats (exact fit for 12+12 students)
        conn.execute(
            "INSERT INTO exam_rooms (exam_id, room_no, room_name, bench_rows, bench_cols, seats_per_bench, capacity, gender_rule, include_in_shuffle, sort_order) "
            "VALUES (?, 'R1', 'Main Hall', 6, 2, 2, 24, 'mixed', 1, 1)",
            (exam_id,),
        )
        conn.commit()

        # Mode A: class_seat_line_same_col (each seat-line = 1 class front-to-back, adjacent seats different!)
        ok, msg, info = generate_exam_seating_plan(
            conn,
            exam_id,
            gender_policy="mixed_gender",
            class_mixing="class_seat_line_same_col",
            class_line_order=["Class 9", "Class 10"],
            shuffle_seed="seed-line-01",
        )
        assert ok, msg
        assert info["assigned"] == 24
        rows = [dict(r) for r in conn.execute("SELECT bench_row, bench_col, seat_no, class_snapshot, exam_roll_number FROM exam_admit_cards WHERE exam_id=?", (exam_id,)).fetchall()]
        assert len({r["exam_roll_number"] for r in rows}) == 24
        assert all(r["exam_roll_number"].isdigit() for r in rows)

        # Group by (bench_col, seat_slot) -> vertical line must all share the SAME class!
        by_line = {}
        by_bench = {}
        for r in rows:
            slot = r["seat_no"].split("-S")[-1]
            by_line.setdefault((r["bench_col"], slot), set()).add(r["class_snapshot"])
            by_bench.setdefault((r["bench_row"], r["bench_col"]), set()).add(r["class_snapshot"])
        assert all(len(classes) == 1 for classes in by_line.values()), f"Expected uniform class per vertical seat-line: {by_line}"
        assert all(len(classes) == 2 for classes in by_bench.values()), f"Expected mixed classes side-by-side on each bench: {by_bench}"

        # Mode B: class_bench_col_line (entire bench column = 1 class front-to-back)
        ok2, msg2, _ = generate_exam_seating_plan(
            conn,
            exam_id,
            gender_policy="mixed_gender",
            class_mixing="class_bench_col_line",
            class_line_order=["Class 9", "Class 10"],
            shuffle_seed="seed-col-02",
        )
        assert ok2, msg2
        rows2 = [dict(r) for r in conn.execute("SELECT bench_col, class_snapshot FROM exam_admit_cards WHERE exam_id=?", (exam_id,)).fetchall()]
        col1 = {r["class_snapshot"] for r in rows2 if r["bench_col"] == 1}
        col2 = {r["class_snapshot"] for r in rows2 if r["bench_col"] == 2}
        assert col1 == {"Class 9"} and col2 == {"Class 10"}
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 3. Fee Updation Instant Popup + WhatsApp Sharing Everywhere
# ---------------------------------------------------------------------------
def test_fee_popup_and_whatsapp_buttons(isolated_env):
    app, db_path = isolated_env
    conn = get_db_connection(db_path)
    try:
        sid = int(conn.execute("SELECT id FROM students WHERE admission_number='90001'").fetchone()["id"])
    finally:
        conn.close()

    # Admin fee collection -> instant popup modal with Print + WhatsApp
    ac = app.test_client()
    _login_admin(ac, db_path)
    resp = ac.post(
        "/admin/fees",
        data={
            "csrf_token": "testcsrf",
            "action_type": "save",
            "student_id": str(sid),
            "months[]": ["December 2026"],
            "fee_year": "2026",
            "tuition_fee": "500",
            "bus_fee": "0",
            "payment_mode": "UPI",
        },
        follow_redirects=True,
    )
    html = resp.get_data(as_text=True)
    assert resp.status_code == 200
    assert 'id="asFeeSuccessModal"' in html
    assert "CMPUI.shareWhatsApp" in html
    assert "Send to Student WhatsApp" in html

    # Admin dashboard public links include WhatsApp share buttons
    dash_html = ac.get("/admin/dashboard").get_data(as_text=True)
    assert dash_html.count("CMPUI.shareWhatsApp") >= 3

    # Admin admit cards & notices templates load cleanly
    assert ac.get("/admin/admit-cards").status_code == 200
    assert ac.get("/admin/notices").status_code == 200

    # Teacher fee collection -> instant popup modal too
    tc = app.test_client()
    _login_teacher(tc, db_path)
    t_resp = tc.post(
        "/teacher/fees",
        data={
            "csrf_token": "testcsrf",
            "action_type": "save",
            "student_id": str(sid),
            "months[]": ["November 2026"],
            "fee_year": "2026",
            "tuition_fee": "500",
            "bus_fee": "0",
            "payment_mode": "Cash",
        },
        follow_redirects=True,
    )
    t_html = t_resp.get_data(as_text=True)
    assert t_resp.status_code == 200
    assert 'id="asFeeSuccessModal"' in t_html
    assert "Send to Student WhatsApp" in t_html

    # Public verify receipt page shows WhatsApp share button
    conn = get_db_connection(db_path)
    try:
        tok = conn.execute("SELECT verify_token FROM fees WHERE student_id=? LIMIT 1", (sid,)).fetchone()["verify_token"]
    finally:
        conn.close()
    v_html = app.test_client().get(f"/verify/receipt/{tok}").get_data(as_text=True)
    assert "Share on WhatsApp" in v_html


# ---------------------------------------------------------------------------
# 4. install.py One-Command PythonAnywhere Setup
# ---------------------------------------------------------------------------
def test_install_py_creates_configs_dbs_and_prints_pa_guide(tmp_path: Path):
    target = tmp_path / "pa_deploy"
    target.mkdir()
    res = subprocess.run(
        [
            sys.executable,
            str(Path(__file__).resolve().parents[1] / "install.py"),
            "--non-interactive",
            "--target-dir",
            str(target),
            "--centre-name",
            "Test PA Academy",
            "--admin-username",
            "pa_admin",
            "--admin-password",
            "StrongPaPass@2026",
            "--admin-email",
            "admin@pa.example",
            "--env",
            "production",
        ],
        capture_output=True,
        text=True,
        timeout=45,
        check=False,
    )
    assert res.returncode == 0, res.stdout + "\n" + res.stderr
    assert (target / "config" / "institute.cfg").is_file()
    assert (target / "config" / "secrets.cfg").is_file()
    assert (target / "storage" / "as_institute.sqlite3").is_file()
    assert (target / "storage" / "as_exams.sqlite3").is_file()
    assert (target / ".installed.lock").is_file()
    sec_txt = (target / "config" / "secrets.cfg").read_text(encoding="utf-8")
    assert "ALLOW_TEST_OTP=false" in sec_txt
    assert "CHANGE_THIS" not in sec_txt.split("FLASK_SECRET_KEY=")[1].splitlines()[0]
    assert "PYTHONANYWHERE DEPLOYMENT GUIDE" in res.stdout
    assert "WSGI CONFIGURATION FILE" in res.stdout
    assert "/static/" in res.stdout


def test_install_py_pythonanywhere_autodetects_prod_and_rejects_weak_pw(tmp_path: Path):
    installer = str(Path(__file__).resolve().parents[1] / "install.py")
    env = dict(os.environ)
    env["PYTHONANYWHERE_DOMAIN"] = "pythonanywhere.com"
    env.pop("AS_ENV", None)

    # 1. Weak/short admin password fails cleanly without traceback or lock file
    bad_dir = tmp_path / "pa_bad"
    bad_dir.mkdir()
    r_bad = subprocess.run(
        [
            sys.executable,
            installer,
            "--non-interactive",
            "--target-dir",
            str(bad_dir),
            "--admin-username",
            "Admin",
            "--admin-password",
            "Admin@123",
            "--dev-password",
            "StrongDevPass@2026",
        ],
        capture_output=True,
        text=True,
        timeout=30,
        env=env,
        check=False,
    )
    assert r_bad.returncode == 1
    assert "Traceback" not in (r_bad.stdout + r_bad.stderr)
    assert "at least 10" in (r_bad.stdout + r_bad.stderr)
    assert not (bad_dir / ".installed.lock").exists()

    # 2. Strong >=10 char passwords succeed automatically under PYTHONANYWHERE_DOMAIN
    ok_dir = tmp_path / "pa_ok"
    ok_dir.mkdir()
    r_ok = subprocess.run(
        [
            sys.executable,
            installer,
            "--non-interactive",
            "--target-dir",
            str(ok_dir),
            "--centre-name",
            "KM Campus, Banwaripur",
            "--admin-username",
            "Admin",
            "--admin-password",
            "KmAdmin@2026!",
            "--dev-password",
            "KmDev@2026!Strong",
        ],
        capture_output=True,
        text=True,
        timeout=45,
        env=env,
        check=False,
    )
    assert r_ok.returncode == 0, r_ok.stdout + "\n" + r_ok.stderr
    assert (ok_dir / ".installed.lock").is_file()
    assert (ok_dir / "config" / "secrets.cfg").is_file()
    assert "Detected production environment" in r_ok.stdout
