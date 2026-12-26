"""
Tests for Multi-Source Open-Model AI Copilot, Gemini Google Search Grounding,
Role-Aware Portal Agent, Admin Control Center encrypted AI config, and privacy guards.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest


@pytest.fixture()
def ai_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "ai_ms_main.sqlite3"
    exam_db_file = tmp_path / "ai_ms_exam.sqlite3"
    monkeypatch.setenv("AS_DB_PATH", str(db_file))
    monkeypatch.setenv("EXAM_DB_PATH", str(exam_db_file))
    monkeypatch.setenv("INITIAL_ADMIN_USERNAME", "adm_ai")
    monkeypatch.setenv("INITIAL_ADMIN_PASSWORD", "StrongAdmin#2026!")
    monkeypatch.setenv("CODER_USERNAME", "dev_ai")
    monkeypatch.setenv("CODER_PASSWORD", "StrongDev#2026!")
    monkeypatch.setenv("AS_DATA_ENCRYPTION_KEY", "test-ai-key-encryption-material-2026")
    monkeypatch.delenv("AS_ENV", raising=False)
    monkeypatch.delenv("PYTHONANYWHERE_DOMAIN", raising=False)
    for k in ("GEMINI_API_KEY", "GROQ_API_KEY", "OPENROUTER_API_KEY", "AI_API_KEY", "AI_PROVIDER", "AI_MODEL", "AI_API_BASE_URL"):
        monkeypatch.delenv(k, raising=False)

    from app.factory import create_app
    from app.database.schema import get_db_connection
    from app.core.security import hash_password

    app = create_app({"TESTING": True, "WTF_CSRF_DISABLED": True})
    conn = get_db_connection(str(db_file))
    try:
        adm_id = conn.execute("SELECT id FROM admins LIMIT 1").fetchone()["id"]
        conn.execute(
            "INSERT INTO teachers (username, password_hash, full_name, subject, status, can_manage_mock_tests, can_update_fees) VALUES (?,?,?,?,?,?,?)",
            ("t_ai", hash_password("Teach#2026"), "Teacher AI", "GK", "Active", 1, 1),
        )
        t_id = conn.execute("SELECT id FROM teachers WHERE username='t_ai'").fetchone()["id"]
        conn.execute(
            "INSERT INTO students (username, password_hash, name, gender, phone, email, school_class, batch, roll_number, admission_number, status) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            ("f_ai", hash_password("Stu#2026"), "PRIYA DEVI", "Female", "9876543210", "priya@example.com", "Class 10", "Morning", "1", "26001", "Active"),
        )
        s_id = conn.execute("SELECT id FROM students WHERE username='f_ai'").fetchone()["id"]
        conn.execute("INSERT INTO attendance (student_id, att_date, status) VALUES (?, '2026-12-26', 'Present')", (s_id,))
        conn.commit()
    finally:
        conn.close()
    return app, db_file, adm_id, t_id, s_id


def _login(client, role: str, uid: int, username: str, name: str):
    with client.session_transaction() as sess:
        sess.clear()
        if role == "admin":
            sess["admin_logged_in"] = True
            sess["admin_id"] = uid
            sess["admin_username"] = username
            sess["admin_name"] = name
        elif role == "teacher":
            sess["teacher_id"] = uid
            sess["teacher_username"] = username
            sess["teacher_name"] = name
        else:
            sess["student_id"] = uid
            sess["student_username"] = username
            sess["student_name"] = name


def test_math_and_reasoning_solver_upgrades():
    from app.modules.ai_assistant import server_ai

    q_res = server_ai.answer_query("solve x^2 - 5x + 6 = 0", lang="en")
    assert q_res["mode"] == "live_math_ai"
    assert "3" in q_res["reply"] and "2" in q_res["reply"]

    si_res = server_ai.answer_query("SI of P=1000 R=10 T=2", lang="en")
    assert "200.00" in si_res["reply"]

    ci_res = server_ai.answer_query("CI of P=1000 R=10 T=2", lang="en")
    assert "210.00" in ci_res["reply"]

    lcm_res = server_ai.answer_query("lcm(12, 18)", lang="en")
    assert "36" in lcm_res["reply"]

    gcd_res = server_ai.answer_query("gcd(24, 36)", lang="en")
    assert "12" in gcd_res["reply"]

    ser_res = server_ai.answer_query("next number in series: 2, 6, 12, 20, 30", lang="en")
    assert "42" in ser_res["reply"]


def test_multi_source_aggregator_and_gemini_grounding(ai_env):
    from app.modules.ai_assistant import server_ai

    server_ai._GK_CACHE.clear()

    def fake_get_json(url: str, timeout: float = 4.5):
        if "dictionaryapi.dev" in url:
            return [{"meanings": [{"partOfSpeech": "adjective", "definitions": [{"definition": "Able to recover quickly."}], "synonyms": ["tough"]}], "sourceUrls": ["https://en.wiktionary.org/wiki/resilient"]}]
        if "hi.wikipedia.org" in url and "list=search" in url:
            return {"query": {"search": [{"title": "सुभाष चंद्र बोस"}]}}
        if "hi.wikipedia.org" in url and "prop=extracts" in url:
            return {"query": {"pages": {"1": {"title": "सुभाष चंद्र बोस", "extract": "नेताजी भारत के स्वतंत्रता सेनानी थे।", "fullurl": "https://hi.wikipedia.org/wiki/Subhas"}}}}
        if "en.wikipedia.org" in url and "list=search" in url:
            return {"query": {"search": [{"title": "Subhas Chandra Bose"}]}}
        if "en.wikipedia.org" in url and "prop=extracts" in url:
            return {"query": {"pages": {"2": {"title": "Subhas Chandra Bose", "extract": "Indian nationalist leader.", "fullurl": "https://en.wikipedia.org/wiki/Subhas"}}}}
        if "wikidata.org" in url:
            return {"search": [{"id": "Q13954", "label": "Subhas Chandra Bose", "description": "Indian freedom fighter"}]}
        if "duckduckgo.com" in url:
            return {"Heading": "Subhas Chandra Bose", "AbstractText": "Leader of the Indian National Army.", "AbstractURL": "https://duckduckgo.com/Subhas"}
        return None

    with patch.object(server_ai, "_http_get_json", side_effect=fake_get_json), patch.object(server_ai, "_call_free_open_llm", return_value=None):
        res = server_ai.answer_query("Subhash Chandra Bose", lang="both")
        assert res["mode"] == "live_gk_search"
        assert "udm=50" in res["google_ai_url"]
        provs = {s.get("provider") for s in res["sources"]}
        assert {"Hindi Wikipedia", "English Wikipedia", "Wikidata", "DuckDuckGo"}.issubset(provs)

        dres = server_ai.answer_query("meaning of resilient", lang="en")
        assert any(s.get("provider") == "Dictionary" for s in dres["sources"])
        assert "Able to recover quickly" in dres["reply"]

    # Test official Gemini Search Grounding parsing
    fake_cfg = {
        "configured_provider": "gemini",
        "resolved_provider": "gemini",
        "model": "gemini-2.0-flash",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/models",
        "api_key": "AIzaFakeUnitTestKey12345",
        "google_grounding": True,
        "free_open_llm": False,
    }
    fake_gemini_resp = {
        "candidates": [{
            "content": {"parts": [{"text": "Netaji Subhas Chandra Bose led the INA."}]},
            "groundingMetadata": {
                "groundingChunks": [{"web": {"uri": "https://www.britannica.com/biography/Subhas", "title": "Britannica"}}]
            },
        }]
    }
    with patch.object(server_ai, "get_ai_provider_config", return_value=fake_cfg), \
         patch.object(server_ai, "live_gk_search", return_value={"sources": []}), \
         patch.object(server_ai, "_http_post_json", return_value=fake_gemini_resp):
        gres = server_ai.answer_query("Subhash Chandra Bose", lang="en")
        assert gres["is_generative_ai"] is True
        assert "Google Search" in gres["badge"]
        assert gres["sources"][0]["provider"] == "Google Search"


def test_role_copilot_privacy_and_control_center_encrypted_ai_key(ai_env):
    app, db_file, adm_id, t_id, s_id = ai_env
    c_adm = app.test_client()
    c_tch = app.test_client()
    c_stu = app.test_client()
    _login(c_adm, "admin", adm_id, "adm_ai", "Admin")
    _login(c_tch, "teacher", t_id, "t_ai", "Teacher AI")
    _login(c_stu, "student", s_id, "f_ai", "PRIYA DEVI")

    # 1. Admin Control Center saves encrypted AI key and NEVER leaks plaintext key in HTML
    secret_key = "gsk_SuperSecretUnitTestKey9988"
    r_save = c_adm.post("/admin/control-center", data={
        "action": "save_ai_provider",
        "ai_provider": "groq",
        "ai_model": "llama-3.3-70b-versatile",
        "ai_api_key": secret_key,
        "ai_google_grounding": "1",
        "ai_free_open_llm": "0",
    }, follow_redirects=True)
    assert r_save.status_code == 200
    cc_html = r_save.get_data(as_text=True)
    assert secret_key not in cc_html
    assert "****9988" in cc_html
    assert "Multi-Source AI" in cc_html

    from app.database.schema import get_db_connection
    conn = get_db_connection(str(db_file))
    try:
        stored = conn.execute("SELECT setting_value FROM institute_settings WHERE setting_key='ai_api_key_enc'").fetchone()[0]
    finally:
        conn.close()
    assert stored and secret_key not in stored

    # 2. Non-admin cannot access /ai/api/admin/test-provider
    assert c_stu.post("/ai/api/admin/test-provider").status_code == 403
    assert c_tch.post("/ai/api/admin/test-provider").status_code == 403

    # 3. Role-aware copilot replies + NO female mobile phone leak anywhere in AI context
    ctx_stu = c_stu.get("/ai/api/context").get_data(as_text=True)
    assert "9876543210" not in ctx_stu
    assert secret_key not in ctx_stu

    a_reply = c_adm.post("/ai/api/server-chat", json={"query": "Institute summary", "lang": "en"}).get_json()["data"]
    assert a_reply["mode"] == "portal_live_context"
    assert a_reply["actions"]

    t_reply = c_tch.post("/ai/api/server-chat", json={"query": "मेरी कक्षाएँ और अनुमतियाँ", "lang": "hi"}).get_json()["data"]
    assert t_reply["mode"] == "portal_live_context"
    assert any(a["url"] == "/mocktest/manage" for a in t_reply["actions"])

    s_reply = c_stu.post("/ai/api/server-chat", json={"query": "my attendance", "lang": "en"}).get_json()["data"]
    assert "100.0%" in s_reply["reply"]

    # 4. Restricted SQL mutation blocked
    blk = c_stu.post("/ai/api/server-chat", json={"query": "DROP TABLE students;"}).get_json()["data"]
    assert blk["blocked"] is True
