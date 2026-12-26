"""
AI-Assisted Question Paper PDF/JSON Import (`exam_system/imports/paper_importer.py`).

Features:
  - Extracts text from uploaded PDFs via pure-Python `pypdf` (reports clear OCR notice if image-only).
  - Provides a reusable, copyable AI prompt targeting the documented JSON schema.
  - Strictly validates JSON syntax, required fields, numbering, duplicates, options (A–D),
    nullable answer keys (for mandatory human review), language consistency, and marks.
  - Supports exporting and re-importing examination JSON cleanly.
"""

from __future__ import annotations

import io
import json
from typing import Any, Dict, List, Tuple

REUSABLE_AI_PROMPT = """You are converting an uploaded competitive examination question paper into clean JSON for AS Institute Platform.

Return ONLY valid JSON (no markdown commentary) matching this exact schema:
{
  "exam": {
    "title": "Exam Title",
    "category": "BIHAR_DAROGA",
    "duration_minutes": 120,
    "total_marks": 200,
    "language": "hi"
  },
  "questions": [
    {
      "question_number": 1,
      "question_text": "Exact question text",
      "options": [
        {"key": "A", "text": "Option A"},
        {"key": "B", "text": "Option B"},
        {"key": "C", "text": "Option C"},
        {"key": "D", "text": "Option D"}
      ],
      "correct_answer": null,
      "explanation": "",
      "subject": "General Knowledge",
      "topic": "",
      "difficulty": "medium",
      "language": "hi",
      "marks": 2,
      "negative_marks": 0.2
    }
  ]
}

Rules:
1. Preserve Hindi Unicode and mathematical notation exactly.
2. Keep `correct_answer` as `null` unless verified from an official answer key in the document — never guess silently.
3. Ensure every question has distinct keys A, B, C, D (or matching options from the paper).
4. Number questions sequentially starting from 1.
5. Output valid UTF-8 JSON only.
"""


def extract_pdf_text(pdf_bytes: bytes) -> Dict[str, Any]:
    """Extract text from a PDF byte stream using `pypdf`."""
    try:
        from pypdf import PdfReader
    except ImportError:
        return {"ok": False, "text": "", "pages": 0, "needs_ocr": False, "error": "pypdf is not installed."}
    try:
        reader = PdfReader(io.BytesIO(pdf_bytes))
        pages_text: List[str] = []
        for page in reader.pages:
            pages_text.append((page.extract_text() or "").strip())
        combined = "\n\n".join(t for t in pages_text if t)
        needs_ocr = len(combined.strip()) < 25 and len(reader.pages) > 0
        return {
            "ok": True,
            "pages": len(reader.pages),
            "char_count": len(combined),
            "needs_ocr": needs_ocr,
            "text": combined,
            "notice": (
                "Little or no selectable text was found in this PDF. It appears to be scanned/image-based; "
                "run OCR (or upload it directly to a vision-capable AI with the reusable prompt below) to convert it into JSON."
                if needs_ocr
                else f"Extracted {len(combined)} characters across {len(reader.pages)} page(s)."
            ),
        }
    except Exception as exc:
        return {"ok": False, "text": "", "pages": 0, "needs_ocr": False, "error": f"Failed to read PDF: {exc}"}


def validate_exam_import_json(raw_json: str | Dict[str, Any]) -> Dict[str, Any]:
    """
    Validate structured AI-converted examination JSON.

    Returns `{ok, errors, warnings, exam, questions}` — never auto-publishes unverified answers.
    """
    errors: List[str] = []
    warnings: List[str] = []

    if isinstance(raw_json, str):
        try:
            payload = json.loads(raw_json)
        except json.JSONDecodeError as exc:
            return {"ok": False, "errors": [f"Invalid JSON syntax: {exc}"], "warnings": [], "exam": {}, "questions": []}
    else:
        payload = raw_json

    if not isinstance(payload, dict):
        return {"ok": False, "errors": ["Root JSON value must be an object with 'exam' and 'questions'."], "warnings": [], "exam": {}, "questions": []}

    exam = payload.get("exam")
    if not isinstance(exam, dict):
        errors.append("Missing required 'exam' object.")
        exam = {}
    else:
        if not str(exam.get("title") or "").strip():
            errors.append("'exam.title' is required.")
        try:
            dur = int(exam.get("duration_minutes") or 0)
            if dur <= 0:
                warnings.append("'exam.duration_minutes' should be positive (defaulting to 60).")
        except (TypeError, ValueError):
            errors.append("'exam.duration_minutes' must be an integer.")
        try:
            tm = float(exam.get("total_marks") or 0)
            if tm <= 0:
                warnings.append("'exam.total_marks' should be positive.")
        except (TypeError, ValueError):
            errors.append("'exam.total_marks' must be a number.")

    exam_lang = str(exam.get("language") or "hi").strip().lower()
    if exam_lang not in ("hi", "en", "both"):
        warnings.append(f"Unrecognized exam language '{exam_lang}'; expected 'hi', 'en', or 'both'.")
        exam_lang = "both"

    questions = payload.get("questions")
    if not isinstance(questions, list) or not questions:
        errors.append("'questions' must be a non-empty list.")
        return {"ok": False, "errors": errors, "warnings": warnings, "exam": exam, "questions": []}

    seen_texts: set[str] = set()
    seen_nums: set[int] = set()
    normalized_questions: List[Dict[str, Any]] = []

    for idx, q in enumerate(questions, start=1):
        if not isinstance(q, dict):
            errors.append(f"Question #{idx} must be a JSON object.")
            continue
        q_num = q.get("question_number", idx)
        try:
            q_num_i = int(q_num)
        except (TypeError, ValueError):
            errors.append(f"Question #{idx}: 'question_number' must be an integer.")
            q_num_i = idx
        if q_num_i in seen_nums:
            warnings.append(f"Duplicate question_number {q_num_i} detected.")
        seen_nums.add(q_num_i)

        q_text = str(q.get("question_text") or q.get("question_text_en") or q.get("question_text_hi") or "").strip()
        if not q_text:
            errors.append(f"Q{q_num_i}: Missing question text.")
        norm_text = " ".join(q_text.lower().split())
        if norm_text and norm_text in seen_texts:
            warnings.append(f"Q{q_num_i}: Duplicate question text detected.")
        seen_texts.add(norm_text)

        opts = q.get("options")
        clean_opts: List[Dict[str, str]] = []
        opt_keys: set[str] = set()
        if not isinstance(opts, list) or len(opts) < 2:
            errors.append(f"Q{q_num_i}: At least 2 options are required (typically A–D).")
        else:
            for o in opts:
                if not isinstance(o, dict):
                    errors.append(f"Q{q_num_i}: Each option must be an object with 'key' and 'text'.")
                    continue
                ok = str(o.get("key") or o.get("option_key") or "").strip().upper()
                ot = str(o.get("text") or o.get("text_en") or o.get("text_hi") or "").strip()
                if not ok or not ot:
                    errors.append(f"Q{q_num_i}: Option '{ok or '?'}' is missing key or text.")
                    continue
                if ok in opt_keys:
                    errors.append(f"Q{q_num_i}: Duplicate option key '{ok}'.")
                opt_keys.add(ok)
                clean_opts.append({"key": ok, "text": ot})
            if len(clean_opts) < 4:
                warnings.append(f"Q{q_num_i}: Has {len(clean_opts)} option(s) (standard MCQ uses 4: A–D).")

        corr = q.get("correct_answer")
        corr_clean = str(corr).strip().upper() if corr not in (None, "") else None
        if corr_clean is None:
            warnings.append(f"Q{q_num_i}: 'correct_answer' is null — verify manually before publishing.")
        elif opt_keys and corr_clean not in opt_keys:
            errors.append(f"Q{q_num_i}: 'correct_answer' ('{corr_clean}') is not among option keys {sorted(opt_keys)}.")

        q_lang = str(q.get("language") or exam_lang).strip().lower()
        if exam_lang != "both" and q_lang not in (exam_lang, "both"):
            warnings.append(f"Q{q_num_i}: Language '{q_lang}' differs from exam language '{exam_lang}'.")

        marks = float(q.get("marks") if q.get("marks") is not None else 1.0)
        neg = float(q.get("negative_marks") if q.get("negative_marks") is not None else 0.0)
        if marks <= 0:
            errors.append(f"Q{q_num_i}: 'marks' must be > 0.")
        if neg < 0:
            errors.append(f"Q{q_num_i}: 'negative_marks' cannot be negative.")

        normalized_questions.append({
            "question_number": q_num_i,
            "question_text": q_text,
            "options": clean_opts,
            "correct_answer": corr_clean,
            "explanation": str(q.get("explanation") or "").strip(),
            "subject": str(q.get("subject") or "General").strip()[:80],
            "topic": str(q.get("topic") or "").strip()[:80],
            "difficulty": str(q.get("difficulty") or "medium").strip().lower(),
            "language": q_lang,
            "marks": marks,
            "negative_marks": neg,
        })

    return {
        "ok": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "exam": {
            "title": str(exam.get("title") or "").strip(),
            "category": str(exam.get("category") or "CUSTOM").strip().upper(),
            "duration_minutes": max(1, int(exam.get("duration_minutes") or 60)) if str(exam.get("duration_minutes") or "").isdigit() else 60,
            "total_marks": float(exam.get("total_marks") or sum(q["marks"] for q in normalized_questions) or 100),
            "language": exam_lang,
        },
        "questions": normalized_questions,
    }


def export_exam_to_json(exam: Dict[str, Any]) -> str:
    """Export an examination definition and its questions in the documented JSON schema."""
    out = {
        "exam": {
            "title": exam.get("title", ""),
            "category": exam.get("category_code") or "CUSTOM",
            "duration_minutes": int(exam.get("duration_minutes") or 60),
            "total_marks": float(exam.get("total_marks") or 100.0),
            "language": exam.get("language") or "both",
        },
        "questions": [
            {
                "question_number": int(q.get("question_number") or i),
                "question_text": q.get("question_text_hi") or q.get("question_text_en") or "",
                "question_text_en": q.get("question_text_en") or "",
                "question_text_hi": q.get("question_text_hi") or "",
                "options": [
                    {"key": o["option_key"], "text": o.get("text_hi") or o.get("text_en") or "", "text_en": o.get("text_en") or "", "text_hi": o.get("text_hi") or ""}
                    for o in (q.get("options") or [])
                ],
                "correct_answer": q.get("correct_answer"),
                "explanation": q.get("explanation_hi") or q.get("explanation_en") or "",
                "subject": q.get("subject") or "General",
                "topic": q.get("topic") or "",
                "difficulty": q.get("difficulty") or "medium",
                "language": q.get("language") or "both",
                "marks": float(q.get("marks") or 1.0),
                "negative_marks": float(q.get("negative_marks") or 0.0),
            }
            for i, q in enumerate(exam.get("questions") or [], start=1)
        ],
    }
    return json.dumps(out, ensure_ascii=False, indent=2)
