"""
Question Bank Bulk Import & Export (`app/modules/examinations/engine/importers.py`)
Supports JSON (including Markdown-fenced AI output from ChatGPT/Gemini/Claude),
standalone HTML files with embedded `<script type="application/json" id="cmp-question-paper-json">`,
CSV, and Excel (.xlsx via openpyxl) imports plus CSV/JSON export.
Handles Match-the-Following tables (`table_en`/`table_hi`), passages (`passage_en`/`passage_hi`),
LaTeX math auto-detection, and `[AI Generated]` explanation tagging.
"""

from __future__ import annotations

import csv
import io
import json
import re
from typing import Any, Dict, List, Optional, Tuple

from app.modules.examinations.engine.question_bank import create_question, list_questions

_TYPE_ALIASES = {
    "match": "match_following",
    "match_the_following": "match_following",
    "match-the-following": "match_following",
    "matching": "match_following",
    "match_list": "match_following",
    "single": "single_mcq",
    "mcq": "single_mcq",
    "single_choice": "single_mcq",
    "multi": "multi_mcq",
    "multiple": "multi_mcq",
    "multiple_correct": "multi_mcq",
}

_AI_TAG_RE = re.compile(r"^\s*\[\s*ai[\s_\-]*gen(?:erated|रेटेड)\s*\]\s*[:\-]?\s*", re.I)


def _normalize_table_json(val: Any) -> str:
    """Normalize table payloads into compact JSON `{"headers": [...], "rows": [[...]]}`."""
    if val is None or val == "":
        return ""
    parsed: Any = val
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return ""
        try:
            parsed = json.loads(s)
        except Exception:
            return ""
    if isinstance(parsed, list):
        # Accept list of row lists (e.g. [["A. ...", "1. ..."], ...])
        rows = [[str(c if c is not None else "").strip() for c in r] for r in parsed if isinstance(r, (list, tuple))]
        if not rows:
            return ""
        max_cols = max((len(r) for r in rows), default=2)
        headers = ["List I", "List II"] if max_cols == 2 else [f"Column {i + 1}" for i in range(max_cols)]
        return json.dumps({"headers": headers, "rows": rows}, ensure_ascii=False)
    if isinstance(parsed, dict):
        raw_rows = parsed.get("rows") or []
        if not isinstance(raw_rows, list) or not raw_rows:
            return ""
        headers = [str(h if h is not None else "").strip() for h in (parsed.get("headers") or [])]
        rows = [
            [str(c if c is not None else "").strip() for c in r]
            for r in raw_rows
            if isinstance(r, (list, tuple)) and any(str(c if c is not None else "").strip() for c in r)
        ]
        if not rows:
            return ""
        return json.dumps({"headers": headers, "rows": rows}, ensure_ascii=False)
    return ""


def _parse_correct_keys(val: Any) -> set:
    if isinstance(val, (list, tuple, set)):
        return {str(k).strip().upper() for k in val if str(k).strip()}
    s = str(val or "").strip().upper()
    if not s:
        return set()
    return {k.strip() for k in re.split(r"[,;\s]+", s) if k.strip()}


def _apply_ai_explanation_tag(
    exp_en: str,
    exp_hi: str,
    tags: List[str],
    is_ai: bool,
) -> Tuple[str, str, List[str], bool]:
    """Ensure AI-generated explanations are consistently prefixed with `[AI Generated]` and tagged."""
    norm_tags = [str(t).strip() for t in tags if str(t).strip()]
    tag_lc = {t.lower() for t in norm_tags}
    detected = bool(
        is_ai
        or _AI_TAG_RE.search(exp_en or "")
        or _AI_TAG_RE.search(exp_hi or "")
        or "[ai generated]" in (exp_en or "").lower()
        or "[ai generated]" in (exp_hi or "").lower()
        or "ai generated" in tag_lc
        or "ai_generated" in tag_lc
        or "ai_generated_explanation" in tag_lc
    )
    if detected:
        if exp_en and not re.search(r"^\s*\[\s*ai[\s_\-]*gen", exp_en, re.I):
            exp_en = f"[AI Generated] {exp_en}"
        if exp_hi and not re.search(r"^\s*\[\s*ai[\s_\-]*gen", exp_hi, re.I):
            exp_hi = f"[AI Generated] {exp_hi}"
        if not any(t.lower() == "ai generated" for t in norm_tags):
            norm_tags.append("AI Generated")
    return exp_en, exp_hi, norm_tags, detected


def _parse_tags(raw_tags: Any) -> List[str]:
    if isinstance(raw_tags, list):
        return [str(t).strip() for t in raw_tags if str(t).strip()]
    if isinstance(raw_tags, str):
        return [t.strip() for t in raw_tags.replace(";", ",").split(",") if t.strip()]
    return []


def _parse_passage(row: Dict[str, Any]) -> str:
    p_text = str(row.get("passage_text") or "").strip()
    if p_text:
        return p_text
    p_en = str(row.get("passage_en") or row.get("directions_en") or "").strip()
    p_hi = str(row.get("passage_hi") or row.get("directions_hi") or "").strip()
    if p_en and p_hi:
        return f"{p_en} ||| {p_hi}"
    return p_en or p_hi


def _has_latex_math(*parts: Any) -> bool:
    for p in parts:
        s = str(p or "")
        if "$" in s and re.search(r"\$[^$]+\$", s):
            return True
    return False


def _extract_is_ai_flag(row: Dict[str, Any]) -> bool:
    src = str(row.get("explanation_source") or "").strip().lower()
    if src in ("ai", "ai_generated", "ai-generated", "generated", "ai generated"):
        return True
    flag = row.get("explanation_ai_generated")
    if isinstance(flag, bool):
        return flag
    if str(flag or "").strip().lower() in ("1", "true", "yes", "ai"):
        return True
    return False


def _normalize_q_type(raw_type: Any, corr_count: int, has_table: bool = False) -> str:
    t = str(raw_type or "").strip().lower()
    if t in _TYPE_ALIASES:
        return _TYPE_ALIASES[t]
    if t:
        return t
    if corr_count > 1:
        return "multi_mcq"
    return "match_following" if has_table else "single_mcq"


def _row_to_question_payload(row: Dict[str, Any]) -> Dict[str, Any]:
    """Normalize a flat CSV/Excel row or structured AI JSON question dict into create_question payload."""
    # Case 1: Structured JSON with `options` list (either dicts or plain strings)
    raw_opts = row.get("options")
    if isinstance(raw_opts, list) and raw_opts:
        top_corr = _parse_correct_keys(
            row.get("correct_options")
            or row.get("correct_option")
            or row.get("correct_answer")
            or row.get("answer")
            or row.get("ans")
        )
        options: List[Dict[str, Any]] = []
        any_opt_flag = False
        for idx, opt in enumerate(raw_opts, start=1):
            if isinstance(opt, dict):
                key = str(opt.get("option_key") or opt.get("key") or chr(64 + idx)).strip().upper()[:8]
                te = str(opt.get("option_text_en") or opt.get("text_en") or opt.get("text") or opt.get("en") or "").strip()
                th = str(opt.get("option_text_hi") or opt.get("text_hi") or opt.get("hi") or "").strip()
                img = str(opt.get("image_url") or "").strip()
                has_flag = "is_correct" in opt
                if has_flag:
                    any_opt_flag = True
                is_corr = bool(opt.get("is_correct")) if has_flag else (key in top_corr)
            else:
                key = chr(64 + idx)
                te = str(opt or "").strip()
                th = ""
                img = ""
                is_corr = key in top_corr
            if not te and not th and not img:
                continue
            options.append({
                "option_key": key,
                "option_text_en": te,
                "option_text_hi": th,
                "image_url": img,
                "is_correct": is_corr,
            })
        if not any_opt_flag and top_corr:
            for o in options:
                o["is_correct"] = o["option_key"] in top_corr

        corr_count = sum(1 for o in options if o.get("is_correct"))
        table_en_json = _normalize_table_json(
            row.get("table_en_json") or row.get("table_en") or row.get("match_table") or row.get("table")
        )
        table_hi_json = _normalize_table_json(row.get("table_hi_json") or row.get("table_hi"))
        passage_text = _parse_passage(row)
        tags = _parse_tags(row.get("tags"))
        exp_en = str(row.get("explanation_en") or row.get("explanation") or row.get("solution_en") or row.get("sol_en") or "").strip()
        exp_hi = str(row.get("explanation_hi") or row.get("solution_hi") or row.get("sol_hi") or "").strip()
        exp_en, exp_hi, tags, _ = _apply_ai_explanation_tag(exp_en, exp_hi, tags, _extract_is_ai_flag(row))
        q_en = str(row.get("question_text_en") or row.get("question_text") or row.get("question") or row.get("q_en") or "").strip()
        q_hi = str(row.get("question_text_hi") or row.get("q_hi") or "").strip()
        math_on = (
            str(row.get("math_enabled") or "").strip().lower() in ("1", "true", "yes")
            or _has_latex_math(q_en, q_hi, exp_en, exp_hi, passage_text, table_en_json, table_hi_json, *[o.get("option_text_en") for o in options])
        )
        return {
            "question_type": _normalize_q_type(row.get("question_type"), corr_count, has_table=False if row.get("question_type") else bool(table_en_json)),
            "question_text_en": q_en,
            "question_text_hi": q_hi,
            "explanation_en": exp_en,
            "explanation_hi": exp_hi,
            "subject": str(row.get("subject") or row.get("section") or "General").strip() or "General",
            "topic": str(row.get("topic") or "").strip(),
            "chapter": str(row.get("chapter") or "").strip(),
            "difficulty": str(row.get("difficulty") or "medium").strip().lower(),
            "pos_marks": float(row.get("pos_marks") if row.get("pos_marks") is not None else 4.0),
            "neg_marks": float(row.get("neg_marks") if row.get("neg_marks") is not None else 1.0),
            "image_url": str(row.get("image_url") or "").strip(),
            "solution_image_url": str(row.get("solution_image_url") or "").strip(),
            "passage_text": passage_text,
            "table_en_json": table_en_json,
            "table_hi_json": table_hi_json,
            "math_enabled": math_on,
            "status": str(row.get("status") or "published").strip().lower(),
            "options": options,
            "tags": tags,
        }

    # Case 2: Legacy BSSC bilingual JSON format (q_en, q_hi, opts_en, opts_hi, ans, sol_en, sol_hi)
    if "opts_en" in row or "q_en" in row:
        opts_en = row.get("opts_en") or []
        opts_hi = row.get("opts_hi") or []
        ans_keys = _parse_correct_keys(row.get("ans") or row.get("correct_options") or "A")
        options = []
        max_len = max(len(opts_en), len(opts_hi), 4)
        for i in range(max_len):
            key = chr(65 + i)
            te = str(opts_en[i]).strip() if i < len(opts_en) else ""
            th = str(opts_hi[i]).strip() if i < len(opts_hi) else ""
            if not te and not th:
                continue
            options.append({
                "option_key": key,
                "option_text_en": te,
                "option_text_hi": th,
                "is_correct": key in ans_keys,
            })
        table_en_json = _normalize_table_json(row.get("table_en_json") or row.get("table_en") or row.get("table"))
        table_hi_json = _normalize_table_json(row.get("table_hi_json") or row.get("table_hi"))
        passage_text = _parse_passage(row)
        tags = _parse_tags(row.get("tags"))
        exp_en = str(row.get("sol_en") or row.get("explanation_en") or "").strip()
        exp_hi = str(row.get("sol_hi") or row.get("explanation_hi") or "").strip()
        exp_en, exp_hi, tags, _ = _apply_ai_explanation_tag(exp_en, exp_hi, tags, _extract_is_ai_flag(row))
        q_en = str(row.get("q_en") or "").strip()
        q_hi = str(row.get("q_hi") or "").strip()
        return {
            "question_type": _normalize_q_type(row.get("question_type"), len(ans_keys), has_table=bool(table_en_json)),
            "question_text_en": q_en,
            "question_text_hi": q_hi,
            "explanation_en": exp_en,
            "explanation_hi": exp_hi,
            "subject": str(row.get("section") or row.get("subject") or "General").strip(),
            "topic": str(row.get("topic") or "").strip(),
            "chapter": str(row.get("chapter") or "").strip(),
            "difficulty": str(row.get("difficulty") or "medium").strip().lower(),
            "pos_marks": float(row.get("pos_marks") if row.get("pos_marks") is not None else 4.0),
            "neg_marks": float(row.get("neg_marks") if row.get("neg_marks") is not None else 1.0),
            "passage_text": passage_text,
            "table_en_json": table_en_json,
            "table_hi_json": table_hi_json,
            "math_enabled": _has_latex_math(q_en, q_hi, exp_en, exp_hi, passage_text),
            "status": "published",
            "options": options,
            "tags": tags,
        }

    # Case 3: Flat CSV / Excel columns
    norm = {str(k).strip().lower(): v for k, v in row.items() if k is not None}
    corr_keys = _parse_correct_keys(
        norm.get("correct_options") or norm.get("correct_option") or norm.get("correct_answer") or norm.get("correct") or norm.get("ans") or ""
    )
    options = []
    for letter in ("a", "b", "c", "d", "e", "f"):
        te = str(norm.get(f"option_{letter}") or norm.get(f"option_{letter}_en") or norm.get(letter) or "").strip()
        th = str(norm.get(f"option_{letter}_hi") or "").strip()
        if not te and not th:
            continue
        key = letter.upper()
        options.append({
            "option_key": key,
            "option_text_en": te,
            "option_text_hi": th,
            "is_correct": key in corr_keys,
        })
    table_en_json = _normalize_table_json(norm.get("table_en_json") or norm.get("table_en") or norm.get("table"))
    table_hi_json = _normalize_table_json(norm.get("table_hi_json") or norm.get("table_hi"))
    passage_text = _parse_passage(norm)
    tags = _parse_tags(norm.get("tags"))
    exp_en = str(norm.get("explanation_en") or norm.get("explanation") or "").strip()
    exp_hi = str(norm.get("explanation_hi") or "").strip()
    exp_en, exp_hi, tags, _ = _apply_ai_explanation_tag(exp_en, exp_hi, tags, _extract_is_ai_flag(norm))
    q_en = str(norm.get("question_text_en") or norm.get("question_text") or norm.get("question") or "").strip()
    q_hi = str(norm.get("question_text_hi") or "").strip()
    return {
        "question_type": _normalize_q_type(norm.get("question_type"), len(corr_keys), has_table=bool(table_en_json)),
        "question_text_en": q_en,
        "question_text_hi": q_hi,
        "explanation_en": exp_en,
        "explanation_hi": exp_hi,
        "subject": str(norm.get("subject") or "General").strip(),
        "topic": str(norm.get("topic") or "").strip(),
        "chapter": str(norm.get("chapter") or "").strip(),
        "difficulty": str(norm.get("difficulty") or "medium").strip().lower(),
        "pos_marks": float(norm.get("pos_marks") or 4.0),
        "neg_marks": float(norm.get("neg_marks") or 1.0),
        "image_url": str(norm.get("image_url") or "").strip(),
        "passage_text": passage_text,
        "table_en_json": table_en_json,
        "table_hi_json": table_hi_json,
        "math_enabled": (
            str(norm.get("math_enabled") or "0").strip().lower() in ("1", "true", "yes")
            or _has_latex_math(q_en, q_hi, exp_en, exp_hi, passage_text)
        ),
        "status": str(norm.get("status") or "published").strip().lower(),
        "options": options,
        "tags": tags,
    }


def _bulk_insert(rows: List[Dict[str, Any]], actor_role: str, actor_id: int) -> Dict[str, Any]:
    created_ids: List[int] = []
    errors: List[Dict[str, Any]] = []
    ai_explanation_count = 0
    table_count = 0
    passage_count = 0
    for idx, raw in enumerate(rows, start=1):
        try:
            payload = _row_to_question_payload(raw)
            q, err = create_question(payload, actor_role, actor_id)
            if err or not q:
                errors.append({"row": idx, "error": err or "Validation failed"})
            else:
                created_ids.append(int(q["id"]))
                if payload.get("table_en_json") or payload.get("table_hi_json"):
                    table_count += 1
                if payload.get("passage_text"):
                    passage_count += 1
                tag_lc = {str(t).lower() for t in (payload.get("tags") or [])}
                if (
                    "ai generated" in tag_lc
                    or "[ai generated]" in str(payload.get("explanation_en") or "").lower()
                    or "[ai generated]" in str(payload.get("explanation_hi") or "").lower()
                ):
                    ai_explanation_count += 1
        except Exception as exc:
            errors.append({"row": idx, "error": str(exc)})
    return {
        "imported_count": len(created_ids),
        "failed_count": len(errors),
        "created_ids": created_ids,
        "ai_explanation_count": ai_explanation_count,
        "table_count": table_count,
        "passage_count": passage_count,
        "errors": errors[:50],
    }


def extract_json_from_text_or_html(raw_text: str) -> Tuple[Optional[Any], Optional[str]]:
    """
    Extract JSON question paper payload from:
      1. Pure JSON text
      2. Standalone HTML with `<script type="application/json" id="cmp-question-paper-json">...</script>`
         (or any `<script type="application/json">`)
      3. Markdown fenced code blocks (` ```json ... ``` `) copied from ChatGPT/Gemini/Claude
      4. JSON object/array wrapped inside short conversational prose
    """
    s = (raw_text or "").lstrip("\ufeff").strip()
    if not s:
        return None, "Empty import payload."

    # 1. Direct JSON
    if s[0] in "{[":
        try:
            return json.loads(s), None
        except Exception:
            pass

    # 2. Embedded HTML JSON script tag (priority to canonical id)
    m_html = re.search(
        r'<script[^>]*id\s*=\s*["\']cmp-question-paper-json["\'][^>]*>(.*?)</script>',
        s,
        flags=re.I | re.S,
    )
    if not m_html:
        m_html = re.search(
            r'<script[^>]*type\s*=\s*["\']application/json["\'][^>]*>(.*?)</script>',
            s,
            flags=re.I | re.S,
        )
    if m_html:
        inner = m_html.group(1).strip()
        try:
            return json.loads(inner), None
        except Exception as exc:
            return None, f"Embedded HTML JSON is invalid: {exc}"

    # 3. Markdown code fence
    for m_fence in re.finditer(r"```(?:json|JSON)?\s*([\s\S]*?)```", s):
        candidate = m_fence.group(1).strip()
        if candidate and candidate[0] in "{[":
            try:
                return json.loads(candidate), None
            except Exception:
                continue

    # 4. Balanced outer `{...}` or `[...]` slice fallback
    first_obj = s.find("{")
    last_obj = s.rfind("}")
    if first_obj != -1 and last_obj > first_obj:
        try:
            return json.loads(s[first_obj : last_obj + 1]), None
        except Exception:
            pass
    first_arr = s.find("[")
    last_arr = s.rfind("]")
    if first_arr != -1 and last_arr > first_arr:
        try:
            return json.loads(s[first_arr : last_arr + 1]), None
        except Exception:
            pass

    return None, "Could not find valid JSON question payload in the uploaded file or pasted text."


def _import_parsed_payload(parsed: Any, actor_role: str, actor_id: int) -> Dict[str, Any]:
    paper_meta: Dict[str, Any] = {}
    if isinstance(parsed, dict):
        rows = parsed.get("questions") or []
        if isinstance(parsed.get("paper_meta"), dict):
            paper_meta = parsed["paper_meta"]
        elif parsed.get("title"):
            paper_meta = {"title": parsed.get("title"), "duration_mins": parsed.get("duration_mins", 60)}
    elif isinstance(parsed, list):
        rows = parsed
    else:
        return {
            "imported_count": 0,
            "failed_count": 1,
            "created_ids": [],
            "ai_explanation_count": 0,
            "table_count": 0,
            "passage_count": 0,
            "paper_meta": {},
            "errors": [{"row": 0, "error": "JSON must be a list or an object with a 'questions' list."}],
        }
    res = _bulk_insert(rows, actor_role, actor_id)
    res["paper_meta"] = paper_meta
    return res


def import_questions_csv(csv_text: str, actor_role: str, actor_id: int) -> Dict[str, Any]:
    reader = csv.DictReader(io.StringIO(csv_text.lstrip("\ufeff")))
    rows = [dict(r) for r in reader if any(str(v or "").strip() for v in r.values())]
    res = _bulk_insert(rows, actor_role, actor_id)
    res["paper_meta"] = {}
    return res


def import_questions_json(json_text: str, actor_role: str, actor_id: int) -> Dict[str, Any]:
    parsed, err = extract_json_from_text_or_html(json_text)
    if err or parsed is None:
        return {
            "imported_count": 0,
            "failed_count": 1,
            "created_ids": [],
            "ai_explanation_count": 0,
            "table_count": 0,
            "passage_count": 0,
            "paper_meta": {},
            "errors": [{"row": 0, "error": err or "Invalid JSON."}],
        }
    return _import_parsed_payload(parsed, actor_role, actor_id)


def import_questions_html(html_text: str, actor_role: str, actor_id: int) -> Dict[str, Any]:
    return import_questions_json(html_text, actor_role, actor_id)


def import_questions_excel(xlsx_bytes: bytes, actor_role: str, actor_id: int) -> Dict[str, Any]:
    try:
        import openpyxl
    except ImportError:
        return {
            "imported_count": 0,
            "failed_count": 1,
            "created_ids": [],
            "ai_explanation_count": 0,
            "table_count": 0,
            "passage_count": 0,
            "paper_meta": {},
            "errors": [{"row": 0, "error": "openpyxl is not installed on this server."}],
        }
    wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes), read_only=True, data_only=True)
    ws = wb.active
    rows_iter = ws.iter_rows(values_only=True)
    try:
        headers = [str(h or "").strip() for h in next(rows_iter)]
    except StopIteration:
        return {
            "imported_count": 0,
            "failed_count": 0,
            "created_ids": [],
            "ai_explanation_count": 0,
            "table_count": 0,
            "passage_count": 0,
            "paper_meta": {},
            "errors": [],
        }
    rows: List[Dict[str, Any]] = []
    for vals in rows_iter:
        if not vals or not any(v is not None and str(v).strip() for v in vals):
            continue
        rows.append({headers[i]: ("" if vals[i] is None else vals[i]) for i in range(min(len(headers), len(vals)))})
    wb.close()
    res = _bulk_insert(rows, actor_role, actor_id)
    res["paper_meta"] = {}
    return res


def build_sample_paper_json() -> str:
    """Return a clean sample JSON paper demonstrating Match-the-Following table + `[AI Generated]` tagging."""
    sample = {
        "paper_meta": {
            "title": "Sample Competitive Practice Paper (Match + Math)",
            "subject": "General Studies & Quantitative Aptitude",
            "duration_mins": 30,
            "default_pos_marks": 4.0,
            "default_neg_marks": 1.0,
        },
        "questions": [
            {
                "question_type": "match_following",
                "subject": "Indian Polity & History",
                "topic": "Reforms & Constitutional Bodies",
                "difficulty": "medium",
                "pos_marks": 4,
                "neg_marks": 1,
                "question_text_en": "Match List-I with List-II and select the correct answer using the code given below:",
                "question_text_hi": "सूची-I को सूची-II से सुमेलित कीजिए और नीचे दिए गए कूट का प्रयोग कर सही उत्तर चुनिए:",
                "table_en": {
                    "headers": ["List I (Article / Event)", "List II (Provision / Year)"],
                    "rows": [
                        ["A. Article 32", "1. Panchayati Raj"],
                        ["B. Article 280", "2. Constitutional Remedies"],
                        ["C. 73rd Amendment", "3. Finance Commission"],
                        ["D. Champaran Satyagraha", "4. 1917"],
                    ],
                },
                "table_hi": {
                    "headers": ["सूची I (अनुच्छेद / घटना)", "सूची II (प्रावधान / वर्ष)"],
                    "rows": [
                        ["A. अनुच्छेद 32", "1. पंचायती राज"],
                        ["B. अनुच्छेद 280", "2. संवैधानिक उपचार"],
                        ["C. 73वाँ संशोधन", "3. वित्त आयोग"],
                        ["D. चंपारण सत्याग्रह", "4. 1917"],
                    ],
                },
                "options": [
                    {"option_key": "A", "option_text_en": "A-2, B-3, C-1, D-4", "option_text_hi": "A-2, B-3, C-1, D-4", "is_correct": True},
                    {"option_key": "B", "option_text_en": "A-3, B-2, C-4, D-1", "option_text_hi": "A-3, B-2, C-4, D-1", "is_correct": False},
                    {"option_key": "C", "option_text_en": "A-1, B-4, C-2, D-3", "option_text_hi": "A-1, B-4, C-2, D-3", "is_correct": False},
                    {"option_key": "D", "option_text_en": "A-2, B-1, C-3, D-4", "option_text_hi": "A-2, B-1, C-3, D-4", "is_correct": False},
                ],
                "explanation_source": "pdf",
                "explanation_ai_generated": False,
                "explanation_en": "Article 32 provides Constitutional Remedies, Article 280 sets up the Finance Commission, the 73rd Amendment constitutionalized Panchayati Raj, and Champaran Satyagraha took place in 1917.",
                "explanation_hi": "अनुच्छेद 32 संवैधानिक उपचारों से, अनुच्छेद 280 वित्त आयोग से, 73वाँ संशोधन पंचायती राज से और चंपारण सत्याग्रह 1917 से संबंधित है।",
                "tags": ["match", "polity", "bihar"],
            },
            {
                "question_type": "single_mcq",
                "subject": "Quantitative Aptitude",
                "topic": "Algebra",
                "difficulty": "easy",
                "pos_marks": 4,
                "neg_marks": 1,
                "math_enabled": True,
                "question_text_en": "If $x + \\frac{1}{x} = 5$, what is the value of $x^2 + \\frac{1}{x^2}$?",
                "question_text_hi": "यदि $x + \\frac{1}{x} = 5$ हो, तो $x^2 + \\frac{1}{x^2}$ का मान क्या होगा?",
                "options": [
                    {"option_key": "A", "option_text_en": "21", "option_text_hi": "21", "is_correct": False},
                    {"option_key": "B", "option_text_en": "23", "option_text_hi": "23", "is_correct": True},
                    {"option_key": "C", "option_text_en": "25", "option_text_hi": "25", "is_correct": False},
                    {"option_key": "D", "option_text_en": "27", "option_text_hi": "27", "is_correct": False},
                ],
                "explanation_source": "ai_generated",
                "explanation_ai_generated": True,
                "explanation_en": "[AI Generated] Squaring both sides: $(x + \\frac{1}{x})^2 = x^2 + \\frac{1}{x^2} + 2 = 25$. Therefore, $x^2 + \\frac{1}{x^2} = 25 - 2 = 23$.",
                "explanation_hi": "[AI Generated] दोनों पक्षों का वर्ग करने पर: $(x + \\frac{1}{x})^2 = x^2 + \\frac{1}{x^2} + 2 = 25$। अतः $x^2 + \\frac{1}{x^2} = 25 - 2 = 23$।",
                "tags": ["algebra", "AI Generated"],
            },
        ],
    }
    return json.dumps(sample, ensure_ascii=False, indent=2)


def export_questions_json(filters: Dict[str, Any]) -> str:
    res = list_questions(
        subject=filters.get("subject", ""),
        topic=filters.get("topic", ""),
        difficulty=filters.get("difficulty", ""),
        status=filters.get("status", ""),
        per_page=100,
        page=1,
        include_answers=True,
    )
    return json.dumps({"questions": res["items"], "total": res["total"]}, ensure_ascii=False, indent=2)


def export_questions_csv(filters: Dict[str, Any]) -> str:
    res = list_questions(
        subject=filters.get("subject", ""),
        topic=filters.get("topic", ""),
        difficulty=filters.get("difficulty", ""),
        status=filters.get("status", ""),
        per_page=100,
        page=1,
        include_answers=True,
    )
    buf = io.StringIO()
    fieldnames = [
        "id", "question_type", "subject", "topic", "chapter", "difficulty",
        "pos_marks", "neg_marks", "question_text_en", "question_text_hi",
        "option_a", "option_b", "option_c", "option_d", "option_e",
        "correct_options", "explanation_en", "explanation_hi",
        "passage_text", "table_en_json", "table_hi_json", "math_enabled", "tags", "status",
    ]
    writer = csv.DictWriter(buf, fieldnames=fieldnames)
    writer.writeheader()
    for q in res["items"]:
        opt_map = {o["option_key"]: o["option_text_en"] or o["option_text_hi"] for o in q.get("options") or []}
        writer.writerow({
            "id": q["id"],
            "question_type": q["question_type"],
            "subject": q["subject"],
            "topic": q["topic"],
            "chapter": q["chapter"],
            "difficulty": q["difficulty"],
            "pos_marks": q["pos_marks"],
            "neg_marks": q["neg_marks"],
            "question_text_en": q["question_text_en"],
            "question_text_hi": q["question_text_hi"],
            "option_a": opt_map.get("A", ""),
            "option_b": opt_map.get("B", ""),
            "option_c": opt_map.get("C", ""),
            "option_d": opt_map.get("D", ""),
            "option_e": opt_map.get("E", ""),
            "correct_options": ",".join(q.get("correct_options") or []),
            "explanation_en": q.get("explanation_en", ""),
            "explanation_hi": q.get("explanation_hi", ""),
            "passage_text": q.get("passage_text", ""),
            "table_en_json": q.get("table_en_json", ""),
            "table_hi_json": q.get("table_hi_json", ""),
            "math_enabled": q.get("math_enabled", 0),
            "tags": ",".join(q.get("tags") or []),
            "status": q["status"],
        })
    return buf.getvalue()
