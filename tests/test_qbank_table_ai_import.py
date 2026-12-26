"""
Tests for Match-the-Following Table Builder, AI PDF-to-JSON/HTML Master Prompt
importer (JSON, Markdown-fenced JSON, standalone HTML with embedded JSON),
`[AI Generated]` explanation tagging, duplicate preservation, and test attachment.
"""

from __future__ import annotations

import json
import os
import sys

import pytest

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from app.modules.examinations.engine import importers, question_bank, test_manager
from exam_system.database.connection import get_exam_db_connection


@pytest.fixture()
def isolated_exam_env(tmp_path, monkeypatch):
    main_db = str(tmp_path / "main.sqlite3")
    exam_db = str(tmp_path / "exams.sqlite3")
    monkeypatch.setenv("AS_ENV", "testing")
    monkeypatch.setenv("AS_DB_PATH", main_db)
    monkeypatch.setenv("EXAM_DB_PATH", exam_db)
    from app.factory import create_app
    app = create_app({"TESTING": True, "WTF_CSRF_ENABLED": False})
    yield app


def test_match_following_create_and_duplicate_preserves_tables(isolated_exam_env):
    tbl_en = json.dumps({
        "headers": ["List I", "List II"],
        "rows": [["A. Article 32", "1. Remedies"], ["B. Article 280", "2. Finance"]],
    })
    tbl_hi = json.dumps({
        "headers": ["सूची I", "सूची II"],
        "rows": [["A. अनुच्छेद 32", "1. उपचार"], ["B. अनुच्छेद 280", "2. वित्त"]],
    })
    q, err = question_bank.create_question(
        {
            "question_type": "match_following",
            "subject": "Polity",
            "question_text_en": "Match List I with List II:",
            "question_text_hi": "सूची I को सूची II से सुमेलित कीजिए:",
            "table_en_json": tbl_en,
            "table_hi_json": tbl_hi,
            "passage_text": "Read carefully ||| ध्यान से पढ़ें",
            "options": [
                {"option_key": "A", "option_text_en": "A-1, B-2", "is_correct": True},
                {"option_key": "B", "option_text_en": "A-2, B-1", "is_correct": False},
                {"option_key": "C", "option_text_en": "A-1, B-1", "is_correct": False},
                {"option_key": "D", "option_text_en": "A-2, B-2", "is_correct": False},
            ],
            "explanation_en": "Official key explanation.",
        },
        "admin",
        1,
    )
    assert err is None and q is not None
    assert q["question_type"] == "match_following"
    assert json.loads(q["table_en_json"])["rows"][0][0] == "A. Article 32"
    assert json.loads(q["table_hi_json"])["headers"] == ["सूची I", "सूची II"]

    # Duplicate preserves table and passage fields
    dq, derr = question_bank.duplicate_question(q["id"], "admin", 1)
    assert derr is None and dq is not None
    assert dq["table_en_json"] == q["table_en_json"]
    assert dq["table_hi_json"] == q["table_hi_json"]
    assert dq["passage_text"] == q["passage_text"]


def test_import_sample_json_tags_ai_explanation_and_saves_table(isolated_exam_env):
    sample = importers.build_sample_paper_json()
    res = importers.import_questions_json(sample, "admin", 1)
    assert res["imported_count"] == 2
    assert res["failed_count"] == 0
    assert res["table_count"] == 1
    assert res["ai_explanation_count"] == 1

    q1 = question_bank.get_question(res["created_ids"][0], include_answers=True)
    q2 = question_bank.get_question(res["created_ids"][1], include_answers=True)
    assert q1["question_type"] == "match_following"
    assert "[AI Generated]" not in q1["explanation_en"]
    assert json.loads(q1["table_en_json"])["headers"][0].startswith("List I")

    assert q2["explanation_en"].startswith("[AI Generated]")
    assert q2["math_enabled"] == 1
    assert "AI Generated" in q2["tags"]


def test_import_fenced_json_auto_prefixes_ai_generated(isolated_exam_env):
    fenced = """Here is your converted paper from the PDF:
```json
{
  "paper_meta": {"title": "Fenced Paper", "duration_mins": 20},
  "questions": [
    {
      "question_type": "match_the_following",
      "subject": "History",
      "question_text_en": "Match events with years:",
      "table_en": [["A. Plassey", "1. 1757"], ["B. Buxar", "2. 1764"]],
      "options": ["A-1, B-2", "A-2, B-1", "A-1, B-1", "A-2, B-2"],
      "correct_answer": "A",
      "explanation_source": "ai_generated",
      "explanation_en": "Plassey was fought in 1757 and Buxar in 1764."
    }
  ]
}
```
Hope this helps!"""
    res = importers.import_questions_json(fenced, "admin", 1)
    assert res["imported_count"] == 1
    assert res["table_count"] == 1
    assert res["ai_explanation_count"] == 1
    assert res["paper_meta"]["title"] == "Fenced Paper"
    q = question_bank.get_question(res["created_ids"][0], include_answers=True)
    assert q["question_type"] == "match_following"
    assert q["correct_options"] == ["A"]
    assert q["explanation_en"].startswith("[AI Generated] Plassey")


def test_import_standalone_html_and_attach_to_test(isolated_exam_env):
    payload = {
        "paper_meta": {"title": "BSSC HTML Paper", "duration_mins": 45, "default_pos_marks": 4, "default_neg_marks": 1},
        "questions": [
            {
                "question_type": "single_mcq",
                "subject": "English",
                "passage_en": "Water boils at 100 degrees Celsius at sea level.",
                "passage_hi": "समुद्र तल पर जल 100 डिग्री सेल्सियस पर उबलता है।",
                "question_text_en": "At what temperature does water boil?",
                "options": [
                    {"key": "A", "text_en": "90 C"},
                    {"key": "B", "text_en": "100 C"},
                    {"key": "C", "text_en": "110 C"},
                    {"key": "D", "text_en": "120 C"},
                ],
                "correct_option": "B",
                "explanation_ai_generated": True,
                "explanation_en": "The passage directly states 100 degrees Celsius.",
            }
        ],
    }
    html = (
        "<!doctype html><html><body><h1>BSSC HTML Paper</h1>"
        '<script type="application/json" id="cmp-question-paper-json">'
        + json.dumps(payload, ensure_ascii=False)
        + "</script></body></html>"
    )
    res = importers.import_questions_html(html, "admin", 1)
    assert res["imported_count"] == 1
    assert res["passage_count"] == 1
    assert res["ai_explanation_count"] == 1

    t_obj, t_err = test_manager.create_test(
        {"title": res["paper_meta"]["title"], "duration_mins": 45, "status": "draft", "question_ids": res["created_ids"]},
        "admin",
        1,
    )
    assert t_err is None and t_obj is not None
    assert t_obj["total_questions"] == 1

    # Add a second question via attach_questions_to_test
    q2, _ = question_bank.create_question(
        {
            "question_type": "single_mcq",
            "question_text_en": "2 + 2 = ?",
            "options": [
                {"option_key": "A", "option_text_en": "3", "is_correct": False},
                {"option_key": "B", "option_text_en": "4", "is_correct": True},
                {"option_key": "C", "option_text_en": "5", "is_correct": False},
                {"option_key": "D", "option_text_en": "6", "is_correct": False},
            ],
        },
        "admin",
        1,
    )
    t_upd, u_err = test_manager.attach_questions_to_test(t_obj["id"], [q2["id"]], "admin", 1)
    assert u_err is None and t_upd["total_questions"] == 2
