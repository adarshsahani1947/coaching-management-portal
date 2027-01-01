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
import os
import re
from typing import Any, Dict, List, Optional, Tuple, Union

from app.modules.examinations.engine import VALID_TEST_TYPES, VALID_UI_MODES
from app.modules.examinations.engine.question_bank import (
    _resolve_media_or_svg,
    create_question,
    list_questions,
    normalize_option_key,
)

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


def _contains_devanagari(text: str) -> bool:
    return any("\u0900" <= ch <= "\u097f" for ch in (text or ""))


def _normalize_table_obj(val: Any) -> Optional[Dict[str, Any]]:
    """Normalize table payloads into `{"headers": [...], "rows": [[...]], ...}` preserving optional `title`."""
    if val is None or val == "":
        return None
    parsed: Any = val
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return None
        try:
            parsed = json.loads(s)
        except Exception:
            return None
    if isinstance(parsed, list):
        rows = [[str(c if c is not None else "").strip() for c in r] for r in parsed if isinstance(r, (list, tuple))]
        if not rows:
            return None
        max_cols = max((len(r) for r in rows), default=2)
        headers = ["List I", "List II"] if max_cols == 2 else [f"Column {i + 1}" for i in range(max_cols)]
        return {"headers": headers, "rows": rows}
    if isinstance(parsed, dict):
        raw_rows = parsed.get("rows") or []
        if not isinstance(raw_rows, list) or not raw_rows:
            return None
        headers = [str(h if h is not None else "").strip() for h in (parsed.get("headers") or [])]
        rows = [
            [str(c if c is not None else "").strip() for c in r]
            for r in raw_rows
            if isinstance(r, (list, tuple)) and any(str(c if c is not None else "").strip() for c in r)
        ]
        if not rows:
            return None
        out: Dict[str, Any] = {"headers": headers, "rows": rows}
        title = str(parsed.get("title") or "").strip()
        if title:
            out["title"] = title
        return out
    return None


def _normalize_table_json(val: Any) -> str:
    """Normalize table payloads into compact JSON `{"headers": [...], "rows": [[...]]}` (preserving `title`)."""
    obj = _normalize_table_obj(val)
    if not obj:
        return ""
    return json.dumps(obj, ensure_ascii=False)


def _parse_correct_keys(val: Any) -> set:
    if isinstance(val, (list, tuple, set)):
        return {normalize_option_key(k) for k in val if str(k).strip()}
    s = str(val or "").strip().upper()
    if not s:
        return set()
    return {normalize_option_key(k) for k in re.split(r"[,;\s]+", s) if k.strip()}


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


def _extract_passage_parts(row: Dict[str, Any]) -> Tuple[str, str, str]:
    """Return `(combined_passage_text, passage_en, passage_hi)`."""
    p_en = str(row.get("passage_en") or row.get("directions_en") or "").strip()
    p_hi = str(row.get("passage_hi") or row.get("passage_text_hi") or row.get("directions_hi") or "").strip()
    p_text = str(row.get("passage_text") or "").strip()
    if p_text:
        if not p_en and not p_hi:
            if " ||| " in p_text:
                left, right = p_text.split(" ||| ", 1)
                p_en = left.strip()
                p_hi = right.strip()
            else:
                p_en = p_text
        elif p_hi and " ||| " not in p_text:
            p_en = p_en or p_text
        return p_text, p_en, p_hi
    if p_en and p_hi:
        return f"{p_en} ||| {p_hi}", p_en, p_hi
    return (p_en or p_hi), p_en, p_hi


def _resolve_float(val: Any, default: float) -> float:
    if val is None or val == "":
        return float(default)
    try:
        return float(val)
    except Exception:
        return float(default)


def _route_explanations(row: Dict[str, Any], *, en_keys: Tuple[str, ...], hi_keys: Tuple[str, ...], single_key: str = "exp") -> Tuple[str, str]:
    exp_en = ""
    for k in en_keys:
        v = str(row.get(k) or "").strip()
        if v:
            exp_en = v
            break
    exp_hi = ""
    for k in hi_keys:
        v = str(row.get(k) or "").strip()
        if v:
            exp_hi = v
            break
    if not exp_en and not exp_hi and single_key:
        raw_single = str(row.get(single_key) or "").strip()
        if raw_single:
            if _contains_devanagari(raw_single):
                exp_hi = raw_single
            else:
                exp_en = raw_single
    return exp_en, exp_hi


def _row_to_question_payload(
    row: Dict[str, Any],
    *,
    default_pos: float = 4.0,
    default_neg: float = 1.0,
) -> Dict[str, Any]:
    """Normalize a flat CSV/Excel row or structured AI JSON question dict into create_question payload."""
    dir_en = str(
        row.get("direction_text_en")
        or row.get("direction_en")
        or row.get("pre_diagram_text_en")
        or row.get("direction_text")
        or ""
    ).strip()
    dir_hi = str(
        row.get("direction_text_hi")
        or row.get("direction_hi")
        or row.get("pre_diagram_text_hi")
        or ""
    ).strip()
    sec_name = str(row.get("section_name") or row.get("section") or row.get("sec") or "").strip()
    sub_sec_name = str(
        row.get("sub_section_name") or row.get("sub_section") or row.get("sub_sec") or row.get("subsection") or ""
    ).strip()

    # Case 1: Structured JSON with `options` list (either dicts or plain strings)
    raw_opts = row.get("options")
    if isinstance(raw_opts, list) and (
        raw_opts or str(row.get("question_type") or "").strip().lower() in ("numerical", "integer", "fill_blank")
    ):
        top_corr = _parse_correct_keys(
            row.get("correct_options")
            or row.get("correct_option")
            or row.get("correct_key")
            or row.get("correct_answer")
            or row.get("answer")
            or row.get("ans")
        )
        lang_hint = str(row.get("language") or "").strip().lower()
        options: List[Dict[str, Any]] = []
        any_opt_flag = False
        for idx, opt in enumerate(raw_opts, start=1):
            if isinstance(opt, dict):
                key = normalize_option_key(opt.get("option_key") or opt.get("key"), idx)
                te = str(opt.get("option_text_en") or opt.get("text_en") or opt.get("en") or "").strip()
                th = str(opt.get("option_text_hi") or opt.get("text_hi") or opt.get("hi") or "").strip()
                raw_single_opt = str(opt.get("text") or "").strip()
                if raw_single_opt and not te and not th:
                    if lang_hint == "hi":
                        th = raw_single_opt
                    else:
                        te = raw_single_opt
                img = _resolve_media_or_svg(
                    opt.get("image_url") or opt.get("img"),
                    opt.get("svg"),
                    opt.get("figure_svg"),
                    opt.get("diagram_svg"),
                    opt.get("image_svg"),
                )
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
        passage_text, _p_en, p_hi = _extract_passage_parts(row)
        tags = _parse_tags(row.get("tags"))
        exp_en, exp_hi = _route_explanations(
            row,
            en_keys=("explanation_en", "explanation", "solution_en", "sol_en", "exp_en"),
            hi_keys=("explanation_hi", "solution_hi", "sol_hi", "exp_hi"),
            single_key="exp",
        )
        exp_en, exp_hi, tags, _ = _apply_ai_explanation_tag(exp_en, exp_hi, tags, _extract_is_ai_flag(row))
        q_en = str(row.get("question_text_en") or row.get("q_en") or "").strip()
        q_hi = str(row.get("question_text_hi") or row.get("q_hi") or "").strip()
        raw_single_q = str(row.get("question_text") or row.get("question") or "").strip()
        if raw_single_q and not q_en and not q_hi:
            if lang_hint == "hi":
                q_hi = raw_single_q
            else:
                q_en = raw_single_q
        pos_val = _resolve_float(
            row.get("pos_marks") if row.get("pos_marks") is not None else row.get("marks"),
            default_pos,
        )
        neg_val = _resolve_float(
            row.get("neg_marks") if row.get("neg_marks") is not None else row.get("negative_marks"),
            default_neg,
        )
        math_on = (
            str(row.get("math_enabled") or "").strip().lower() in ("1", "true", "yes")
            or _has_latex_math(q_en, q_hi, exp_en, exp_hi, passage_text, table_en_json, table_hi_json, *[o.get("option_text_en") for o in options])
        )
        stem_img = _resolve_media_or_svg(
            row.get("image_url") or row.get("img"),
            row.get("svg"),
            row.get("figure_svg"),
            row.get("diagram_svg"),
            row.get("image_svg"),
        )
        sol_img = _resolve_media_or_svg(
            row.get("solution_image_url") or row.get("sol_img"),
            row.get("solution_svg"),
        )
        return {
            "question_type": _normalize_q_type(row.get("question_type"), corr_count, has_table=False if row.get("question_type") else bool(table_en_json)),
            "question_text_en": q_en,
            "question_text_hi": q_hi,
            "direction_text_en": dir_en,
            "direction_text_hi": dir_hi,
            "explanation_en": exp_en,
            "explanation_hi": exp_hi,
            "subject": str(row.get("subject") or sec_name or "General").strip() or "General",
            "section_name": sec_name,
            "sub_section_name": sub_sec_name,
            "topic": str(row.get("topic") or "").strip(),
            "chapter": str(row.get("chapter") or "").strip(),
            "difficulty": str(row.get("difficulty") or "medium").strip().lower(),
            "pos_marks": pos_val,
            "neg_marks": neg_val,
            "image_url": stem_img,
            "solution_image_url": sol_img,
            "passage_text": passage_text,
            "passage_text_hi": p_hi,
            "table_en_json": table_en_json,
            "table_hi_json": table_hi_json,
            "tables": row.get("tables") if isinstance(row.get("tables"), list) else None,
            "figures": row.get("figures") if isinstance(row.get("figures"), list) else None,
            "numeric_answer": str(row.get("numeric_answer") or "").strip(),
            "numeric_tolerance": _resolve_float(row.get("numeric_tolerance"), 0.0),
            "math_enabled": math_on,
            "status": str(row.get("status") or "published").strip().lower(),
            "options": options,
            "tags": tags,
        }

    # Case 2: Legacy BSSC bilingual JSON format (q_en/en, q_hi/hi, opts_en, opts_hi, ans, sol_en/exp, sol_hi)
    if "opts_en" in row or "opts_hi" in row or "q_en" in row or "q_hi" in row:
        opts_en = row.get("opts_en") or []
        opts_hi = row.get("opts_hi") or []
        opts_img = row.get("opts_img") or []
        opts_svg = row.get("opts_svg") or []
        raw_ans = row.get("ans") or row.get("correct_options") or row.get("correct_key") or row.get("correct_answer")
        ans_keys = _parse_correct_keys(raw_ans) if raw_ans not in (None, "") else set()
        options = []
        max_len = max(len(opts_en), len(opts_hi), len(opts_img), len(opts_svg), 4)
        for i in range(max_len):
            key = chr(65 + i)
            te = str(opts_en[i]).strip() if i < len(opts_en) and opts_en[i] is not None else ""
            th = str(opts_hi[i]).strip() if i < len(opts_hi) and opts_hi[i] is not None else ""
            oimg = _resolve_media_or_svg(
                opts_img[i] if i < len(opts_img) and opts_img[i] else "",
                opts_svg[i] if i < len(opts_svg) and opts_svg[i] else "",
            )
            if not te and not th and not oimg:
                continue
            options.append({
                "option_key": key,
                "option_text_en": te,
                "option_text_hi": th,
                "image_url": oimg,
                "is_correct": key in ans_keys,
            })
        table_en_json = _normalize_table_json(row.get("table_en_json") or row.get("table_en") or row.get("table"))
        table_hi_json = _normalize_table_json(row.get("table_hi_json") or row.get("table_hi"))
        passage_text, _p_en, p_hi = _extract_passage_parts(row)
        tags = _parse_tags(row.get("tags"))
        exp_en, exp_hi = _route_explanations(
            row,
            en_keys=("sol_en", "exp_en", "explanation_en"),
            hi_keys=("sol_hi", "exp_hi", "explanation_hi"),
            single_key="exp",
        )
        exp_en, exp_hi, tags, _ = _apply_ai_explanation_tag(exp_en, exp_hi, tags, _extract_is_ai_flag(row))
        q_en = str(row.get("q_en") or row.get("en") or "").strip()
        q_hi = str(row.get("q_hi") or row.get("hi") or "").strip()
        pos_val = _resolve_float(
            row.get("pos_marks") if row.get("pos_marks") is not None else row.get("marks"),
            default_pos,
        )
        neg_val = _resolve_float(
            row.get("neg_marks") if row.get("neg_marks") is not None else row.get("negative_marks"),
            default_neg,
        )
        return {
            "question_type": _normalize_q_type(row.get("question_type"), len(ans_keys), has_table=bool(table_en_json)),
            "question_text_en": q_en,
            "question_text_hi": q_hi,
            "direction_text_en": dir_en,
            "direction_text_hi": dir_hi,
            "explanation_en": exp_en,
            "explanation_hi": exp_hi,
            "subject": str(row.get("subject") or sec_name or "General").strip() or "General",
            "section_name": sec_name,
            "sub_section_name": sub_sec_name,
            "topic": str(row.get("topic") or "").strip(),
            "chapter": str(row.get("chapter") or "").strip(),
            "difficulty": str(row.get("difficulty") or "medium").strip().lower(),
            "pos_marks": pos_val,
            "neg_marks": neg_val,
            "image_url": _resolve_media_or_svg(
                row.get("image_url") or row.get("img"),
                row.get("svg"),
                row.get("figure_svg"),
                row.get("diagram_svg"),
                row.get("image_svg"),
            ),
            "solution_image_url": _resolve_media_or_svg(
                row.get("solution_image_url") or row.get("sol_img"),
                row.get("solution_svg"),
            ),
            "passage_text": passage_text,
            "passage_text_hi": p_hi,
            "table_en_json": table_en_json,
            "table_hi_json": table_hi_json,
            "tables": row.get("tables") if isinstance(row.get("tables"), list) else None,
            "figures": row.get("figures") if isinstance(row.get("figures"), list) else None,
            "numeric_answer": str(row.get("numeric_answer") or "").strip(),
            "numeric_tolerance": _resolve_float(row.get("numeric_tolerance"), 0.0),
            "math_enabled": _has_latex_math(q_en, q_hi, exp_en, exp_hi, passage_text),
            "status": "published",
            "options": options,
            "tags": tags,
        }

    # Case 3: Flat CSV / Excel columns
    norm = {str(k).strip().lower(): v for k, v in row.items() if k is not None}
    corr_keys = _parse_correct_keys(
        norm.get("correct_options") or norm.get("correct_option") or norm.get("correct_key") or norm.get("correct_answer") or norm.get("correct") or norm.get("ans") or ""
    )
    options = []
    for letter in ("a", "b", "c", "d", "e", "f"):
        te = str(norm.get(f"option_{letter}") or norm.get(f"option_{letter}_en") or norm.get(letter) or "").strip()
        th = str(norm.get(f"option_{letter}_hi") or "").strip()
        oimg = str(norm.get(f"option_{letter}_image") or norm.get(f"option_{letter}_img") or "").strip()
        if not te and not th and not oimg:
            continue
        key = letter.upper()
        options.append({
            "option_key": key,
            "option_text_en": te,
            "option_text_hi": th,
            "image_url": oimg,
            "is_correct": key in corr_keys,
        })
    table_en_json = _normalize_table_json(norm.get("table_en_json") or norm.get("table_en") or norm.get("table"))
    table_hi_json = _normalize_table_json(norm.get("table_hi_json") or norm.get("table_hi"))
    passage_text, _p_en, p_hi = _extract_passage_parts(norm)
    tags = _parse_tags(norm.get("tags"))
    exp_en, exp_hi = _route_explanations(
        norm,
        en_keys=("explanation_en", "explanation"),
        hi_keys=("explanation_hi",),
        single_key="exp",
    )
    exp_en, exp_hi, tags, _ = _apply_ai_explanation_tag(exp_en, exp_hi, tags, _extract_is_ai_flag(norm))
    q_en = str(norm.get("question_text_en") or norm.get("question_text") or norm.get("question") or "").strip()
    q_hi = str(norm.get("question_text_hi") or "").strip()
    c_sec = str(norm.get("section_name") or norm.get("section") or norm.get("sec") or "").strip()
    c_sub_sec = str(norm.get("sub_section_name") or norm.get("sub_section") or norm.get("sub_sec") or "").strip()
    c_dir_en = str(norm.get("direction_text_en") or norm.get("direction_en") or norm.get("direction_text") or "").strip()
    c_dir_hi = str(norm.get("direction_text_hi") or norm.get("direction_hi") or "").strip()
    pos_val = _resolve_float(norm.get("pos_marks") if norm.get("pos_marks") not in (None, "") else norm.get("marks"), default_pos)
    neg_val = _resolve_float(norm.get("neg_marks") if norm.get("neg_marks") not in (None, "") else norm.get("negative_marks"), default_neg)
    return {
        "question_type": _normalize_q_type(norm.get("question_type"), len(corr_keys), has_table=bool(table_en_json)),
        "question_text_en": q_en,
        "question_text_hi": q_hi,
        "direction_text_en": c_dir_en,
        "direction_text_hi": c_dir_hi,
        "explanation_en": exp_en,
        "explanation_hi": exp_hi,
        "subject": str(norm.get("subject") or c_sec or "General").strip() or "General",
        "section_name": c_sec,
        "sub_section_name": c_sub_sec,
        "topic": str(norm.get("topic") or "").strip(),
        "chapter": str(norm.get("chapter") or "").strip(),
        "difficulty": str(norm.get("difficulty") or "medium").strip().lower(),
        "pos_marks": pos_val,
        "neg_marks": neg_val,
        "image_url": str(norm.get("image_url") or "").strip(),
        "solution_image_url": str(norm.get("solution_image_url") or "").strip(),
        "passage_text": passage_text,
        "passage_text_hi": p_hi,
        "table_en_json": table_en_json,
        "table_hi_json": table_hi_json,
        "numeric_answer": str(norm.get("numeric_answer") or "").strip(),
        "numeric_tolerance": _resolve_float(norm.get("numeric_tolerance"), 0.0),
        "math_enabled": (
            str(norm.get("math_enabled") or "0").strip().lower() in ("1", "true", "yes")
            or _has_latex_math(q_en, q_hi, exp_en, exp_hi, passage_text)
        ),
        "status": str(norm.get("status") or "published").strip().lower(),
        "options": options,
        "tags": tags,
    }


def _resolve_images_in_rows(rows: List[Any], images_map: Dict[str, str]) -> List[Dict[str, Any]]:
    """Resolve `images` map references across `img`, `sol_img`, `opts_img`, `options[i]`, and `figures[i]`."""
    out: List[Dict[str, Any]] = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        if not images_map:
            out.append(r)
            continue
        rc = dict(r)
        for src_k, dst_k in (("img", "image_url"), ("sol_img", "solution_image_url")):
            raw_ref = str(rc.get(src_k) or rc.get(dst_k) or "").strip()
            if raw_ref and raw_ref in images_map:
                rc[dst_k] = images_map[raw_ref]
            elif raw_ref and not rc.get(dst_k):
                rc[dst_k] = raw_ref
        if isinstance(rc.get("opts_img"), list):
            rc["opts_img"] = [images_map.get(str(x), str(x)) if x else "" for x in rc["opts_img"]]
        if isinstance(rc.get("options"), list):
            norm_opts = []
            for o in rc["options"]:
                if isinstance(o, dict):
                    oc = dict(o)
                    okey_img = str(oc.get("image_url") or oc.get("img") or "").strip()
                    if okey_img in images_map:
                        oc["image_url"] = images_map[okey_img]
                    elif okey_img and not oc.get("image_url"):
                        oc["image_url"] = okey_img
                    norm_opts.append(oc)
                else:
                    norm_opts.append(o)
            rc["options"] = norm_opts
        if isinstance(rc.get("figures"), list):
            norm_figs = []
            for fg in rc["figures"]:
                if isinstance(fg, dict):
                    fgc = dict(fg)
                    fk = str(fgc.get("image_url") or fgc.get("img") or fgc.get("key") or "").strip()
                    if fk in images_map:
                        fgc["image_url"] = images_map[fk]
                    elif fk and not fgc.get("image_url"):
                        fgc["image_url"] = fk
                    norm_figs.append(fgc)
            rc["figures"] = norm_figs
        out.append(rc)
    return out


def _build_normalized_figures(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Build a deduplicated normalized figures list for a preview or staged question."""
    figs: List[Dict[str, Any]] = []
    seen: set[Tuple[str, str, str]] = set()

    def _add(role: str, opt_key: str, url: str, cap_en: str = "", cap_hi: str = "") -> None:
        u = str(url or "").strip()
        if not u:
            return
        r_norm = str(role or "question").strip().lower()
        ok_norm = str(opt_key or "").strip().upper()
        dedup_k = (r_norm, ok_norm, u)
        if dedup_k in seen:
            return
        seen.add(dedup_k)
        figs.append({
            "figure_role": r_norm,
            "option_key": ok_norm,
            "image_url": u,
            "caption": cap_en or cap_hi,
            "caption_en": cap_en,
            "caption_hi": cap_hi,
        })

    if isinstance(payload.get("figures"), list):
        for fg in payload["figures"]:
            if isinstance(fg, dict):
                _add(
                    str(fg.get("figure_role") or fg.get("role") or "question"),
                    normalize_option_key(fg.get("option_key"), 0) if fg.get("option_key") else "",
                    _resolve_media_or_svg(
                        fg.get("image_url") or fg.get("data_uri") or fg.get("url"),
                        fg.get("svg"),
                        fg.get("figure_svg"),
                        fg.get("diagram_svg"),
                        fg.get("image_svg"),
                    ),
                    str(fg.get("caption_en") or fg.get("caption") or "").strip(),
                    str(fg.get("caption_hi") or "").strip(),
                )
    if payload.get("image_url"):
        _add("question", "", str(payload["image_url"]))
    if payload.get("solution_image_url"):
        _add("solution", "", str(payload["solution_image_url"]))
    for opt in (payload.get("options") or []):
        if isinstance(opt, dict) and opt.get("image_url"):
            _add("option", str(opt.get("option_key") or ""), str(opt["image_url"]))
    return figs


def _normalize_sections_meta(
    raw_sections: Any,
    preview_questions: List[Dict[str, Any]],
    default_pos: float,
    default_neg: float,
) -> List[Dict[str, Any]]:
    """Normalize explicit sections (flat or nested sub_sections) or auto-derive from question section_name/sub_section_name."""
    out: List[Dict[str, Any]] = []
    seen_keys: set[Tuple[str, str]] = set()

    def _add_sec(
        name: str,
        *,
        part_label: str = "",
        parent_section_name: str = "",
        subject: str = "",
        duration_sec: int = 0,
        pos_marks: Optional[float] = None,
        neg_marks: Optional[float] = None,
        is_bilingual: bool = True,
    ) -> None:
        clean_name = str(name or "").strip()[:120]
        if not clean_name:
            return
        parent_clean = str(parent_section_name or "").strip()[:120]
        key = (parent_clean.lower(), clean_name.lower())
        if key in seen_keys:
            return
        seen_keys.add(key)
        out.append({
            "name": clean_name,
            "part_label": str(part_label or "").strip()[:40],
            "parent_section_name": parent_clean,
            "subject": str(subject or clean_name).strip()[:100],
            "duration_sec": max(0, int(duration_sec or 0)),
            "pos_marks": float(pos_marks) if pos_marks is not None else default_pos,
            "neg_marks": float(neg_marks) if neg_marks is not None else default_neg,
            "is_bilingual": bool(is_bilingual),
            "question_count": 0,
        })

    if isinstance(raw_sections, list):
        for s in raw_sections:
            if not isinstance(s, dict):
                continue
            s_name = str(s.get("name") or s.get("title") or "").strip()
            if not s_name:
                continue
            dur_s = int(s.get("duration_sec") or 0)
            if dur_s <= 0 and s.get("duration_mins"):
                dur_s = max(0, int(s.get("duration_mins") or 0) * 60)
            is_bi = True if s.get("is_bilingual") is None else bool(s.get("is_bilingual"))
            _add_sec(
                s_name,
                part_label=str(s.get("part_label") or ""),
                parent_section_name=str(s.get("parent_section_name") or ""),
                subject=str(s.get("subject") or s_name),
                duration_sec=dur_s,
                pos_marks=s.get("pos_marks"),
                neg_marks=s.get("neg_marks"),
                is_bilingual=is_bi,
            )
            subs = s.get("sub_sections") or s.get("subsections") or []
            if isinstance(subs, list):
                for sub in subs:
                    if not isinstance(sub, dict):
                        continue
                    sub_name = str(sub.get("name") or sub.get("title") or "").strip()
                    if not sub_name:
                        continue
                    sdur = int(sub.get("duration_sec") or 0)
                    if sdur <= 0 and sub.get("duration_mins"):
                        sdur = max(0, int(sub.get("duration_mins") or 0) * 60)
                    sub_bi = is_bi if sub.get("is_bilingual") is None else bool(sub.get("is_bilingual"))
                    _add_sec(
                        sub_name,
                        part_label=str(sub.get("part_label") or s.get("part_label") or ""),
                        parent_section_name=s_name,
                        subject=str(sub.get("subject") or sub_name),
                        duration_sec=sdur,
                        pos_marks=sub.get("pos_marks", s.get("pos_marks")),
                        neg_marks=sub.get("neg_marks", s.get("neg_marks")),
                        is_bilingual=sub_bi,
                    )

    # Auto-derive any missing sections/sub-sections referenced by questions and tally question counts
    direct_counts: Dict[Tuple[str, str], int] = {}
    for q in preview_questions:
        sn = str(q.get("section_name") or "").strip()
        sub = str(q.get("sub_section_name") or "").strip()
        if sn:
            _add_sec(sn, subject=sn)
            if sub:
                _add_sec(sub, parent_section_name=sn, subject=sub)
                direct_counts[(sn.lower(), sub.lower())] = direct_counts.get((sn.lower(), sub.lower()), 0) + 1
            else:
                direct_counts[("", sn.lower())] = direct_counts.get(("", sn.lower()), 0) + 1

    # Assign direct counts and roll up child counts into parents
    child_totals_by_parent: Dict[str, int] = {}
    for s in out:
        k = (s["parent_section_name"].lower(), s["name"].lower())
        s["question_count"] = direct_counts.get(k, 0)
        if s["parent_section_name"]:
            p_lc = s["parent_section_name"].lower()
            child_totals_by_parent[p_lc] = child_totals_by_parent.get(p_lc, 0) + s["question_count"]
    for s in out:
        if not s["parent_section_name"] and s["name"].lower() in child_totals_by_parent:
            s["question_count"] += child_totals_by_parent[s["name"].lower()]
    return out


def _validate_xlsx_archive(raw_b: bytes) -> Optional[str]:
    """Validate an .xlsx ZIP archive against zip-bombs before opening with openpyxl."""
    import zipfile
    if not raw_b.startswith(b"PK\x03\x04"):
        return "Invalid Excel (.xlsx) signature."
    try:
        with zipfile.ZipFile(io.BytesIO(raw_b)) as zf:
            infos = zf.infolist()
            if len(infos) > 500:
                return "Excel archive contains too many entries."
            total_uncompressed = 0
            for zi in infos:
                total_uncompressed += zi.file_size
                if zi.compress_size > 0 and (zi.file_size / zi.compress_size) > 100:
                    return "Excel archive rejected (suspicious compression ratio)."
                if total_uncompressed > 50 * 1024 * 1024:
                    return "Excel archive exceeds safe uncompressed size limit (50 MB)."
    except Exception:
        return "Invalid or corrupted Excel (.xlsx) archive."
    return None


def parse_paper_for_preview(
    raw_bytes_or_text: Union[bytes, str],
    filename: str = "",
    fmt: str = "",
) -> Dict[str, Any]:
    """Zero-DB-write parser for staged mock test import (JSON, HTML-embedded JSON, Markdown JSON, CSV, XLSX).

    Returns `{ok, paper_meta, questions, warnings, stats, filename}` without touching SQLite.
    """
    clean_fname = os.path.basename(str(filename or "").strip())[:140]
    fname_lc = clean_fname.lower()
    fmt_lc = str(fmt or "").strip().lower()
    warnings: List[str] = []

    raw_rows: List[Any] = []
    meta_src: Dict[str, Any] = {}
    images_map: Dict[str, str] = {}
    parsed_obj: Any = None

    # 1. Dispatch by format/extension
    if (isinstance(raw_bytes_or_text, (bytes, bytearray)) and (fname_lc.endswith(".xlsx") or fmt_lc == "xlsx")):
        raw_b = bytes(raw_bytes_or_text)
        zip_err = _validate_xlsx_archive(raw_b)
        if zip_err:
            return {"ok": False, "error": zip_err, "paper_meta": {}, "questions": [], "warnings": []}
        try:
            import openpyxl
        except ImportError:
            return {"ok": False, "error": "openpyxl is not installed on this server.", "paper_meta": {}, "questions": [], "warnings": []}
        try:
            wb = openpyxl.load_workbook(io.BytesIO(raw_b), read_only=True, data_only=True)
            ws = wb.active
            rows_iter = ws.iter_rows(values_only=True)
            headers = [str(h or "").strip() for h in next(rows_iter, ())]
            for vals in rows_iter:
                if not vals or not any(v is not None and str(v).strip() for v in vals):
                    continue
                if len(raw_rows) >= 2000:
                    warnings.append("Row limit reached: only the first 2,000 rows were parsed.")
                    break
                raw_rows.append({headers[i]: ("" if vals[i] is None else vals[i]) for i in range(min(len(headers), len(vals)))})
            wb.close()
        except Exception as exc:
            return {"ok": False, "error": f"Failed to read Excel file: {exc}", "paper_meta": {}, "questions": [], "warnings": []}
    else:
        text = (
            raw_bytes_or_text.decode("utf-8", errors="replace")
            if isinstance(raw_bytes_or_text, (bytes, bytearray))
            else str(raw_bytes_or_text or "")
        )
        stripped = text.lstrip("\ufeff").strip()
        if not stripped:
            return {"ok": False, "error": "Empty import payload.", "paper_meta": {}, "questions": [], "warnings": []}

        is_csv = fname_lc.endswith(".csv") or fmt_lc == "csv"
        if not is_csv and stripped[0] not in "{[<" and "```" not in stripped and "\n" in stripped and "," in stripped.splitlines()[0]:
            is_csv = True

        if is_csv:
            reader = csv.DictReader(io.StringIO(stripped))
            raw_rows = [dict(r) for r in reader if any(str(v or "").strip() for v in r.values())]
        else:
            parsed_obj, err = extract_json_from_text_or_html(stripped)
            if err or parsed_obj is None:
                return {"ok": False, "error": err or "Invalid JSON.", "paper_meta": {}, "questions": [], "warnings": []}
            if isinstance(parsed_obj, list):
                raw_rows = parsed_obj
            elif isinstance(parsed_obj, dict):
                raw_rows = parsed_obj.get("questions") or []
                if isinstance(parsed_obj.get("images"), dict):
                    images_map = {str(k): str(v) for k, v in parsed_obj["images"].items() if v}
                # Merge top-level -> exam -> paper_meta (later keys win)
                meta_src = {k: v for k, v in parsed_obj.items() if k not in ("questions", "images")}
                if isinstance(parsed_obj.get("exam"), dict):
                    meta_src.update(parsed_obj["exam"])
                if isinstance(parsed_obj.get("paper_meta"), dict):
                    meta_src.update(parsed_obj["paper_meta"])
            else:
                return {
                    "ok": False,
                    "error": "JSON must be a list or an object with a 'questions' list.",
                    "paper_meta": {},
                    "questions": [],
                    "warnings": [],
                }

    if not isinstance(raw_rows, list) or not raw_rows:
        return {"ok": False, "error": "No questions found in the uploaded file or payload.", "paper_meta": {}, "questions": [], "warnings": []}

    # 2. Resolve images lookup map across rows
    resolved_rows = _resolve_images_in_rows(raw_rows, images_map)

    # 3. Normalize paper_meta
    stem = re.sub(r"[_\-]+", " ", os.path.splitext(clean_fname)[0]).strip() if clean_fname else ""
    title = " ".join(str(meta_src.get("title") or stem or "Imported Mock Test").strip().split())[:180]
    subtitle = str(meta_src.get("subtitle") or meta_src.get("description") or "").strip()[:1000]
    exam_cat = str(
        meta_src.get("exam_category") or meta_src.get("category_code") or meta_src.get("category") or ""
    ).strip()
    raw_cat_id = meta_src.get("category_id")
    cat_id: Optional[int] = int(raw_cat_id) if str(raw_cat_id or "").isdigit() and int(raw_cat_id) > 0 else None
    subject = str(meta_src.get("subject") or exam_cat or "General").strip()[:100] or "General"
    test_type = str(meta_src.get("test_type") or "full_length").strip().lower()
    if test_type not in VALID_TEST_TYPES:
        test_type = "full_length"

    raw_dur = meta_src.get("duration_mins")
    if raw_dur is None:
        raw_dur = meta_src.get("duration_minutes")
    if raw_dur is None and meta_src.get("duration_sec"):
        try:
            raw_dur = max(1, int(meta_src["duration_sec"]) // 60)
        except Exception:
            raw_dur = 60
    try:
        duration_mins = max(1, min(1440, int(raw_dur if raw_dur is not None else 60)))
    except Exception:
        duration_mins = 60

    pos_marks = _resolve_float(
        meta_src.get("pos_marks") if meta_src.get("pos_marks") is not None else meta_src.get("default_pos_marks"),
        4.0,
    )
    neg_marks = _resolve_float(
        meta_src.get("neg_marks") if meta_src.get("neg_marks") is not None else meta_src.get("default_neg_marks"),
        1.0,
    )
    passing_marks = max(0.0, _resolve_float(meta_src.get("passing_marks"), 0.0))
    raw_lang = str(meta_src.get("default_lang") or meta_src.get("language") or "en").strip().lower()
    default_lang = "hi" if raw_lang == "hi" else "en"
    instructions = str(meta_src.get("instructions") or "").strip()[:4000]
    instructions_hi = str(meta_src.get("instructions_hi") or "").strip()[:4000]
    strict_section_order = bool(meta_src.get("strict_section_order", False))
    syllabus_val = meta_src.get("syllabus")
    if syllabus_val is None and meta_src.get("syllabus_json"):
        try:
            syllabus_val = json.loads(meta_src["syllabus_json"]) if isinstance(meta_src["syllabus_json"], str) else meta_src["syllabus_json"]
        except Exception:
            syllabus_val = meta_src["syllabus_json"]

    # 4. Normalize each question into preview shape (NEVER silently drop fixable questions!)
    preview_questions: List[Dict[str, Any]] = []
    table_count = 0
    figure_count = 0
    passage_count = 0
    ai_explanation_count = 0

    for idx, raw_q in enumerate(resolved_rows, start=1):
        payload = _row_to_question_payload(raw_q, default_pos=pos_marks, default_neg=neg_marks)
        opts = payload.get("options") or []
        correct_keys = [str(o["option_key"]).upper() for o in opts if o.get("is_correct")]
        q_type = payload["question_type"]

        # Non-destructive validation warnings so admin can fix in staged editor
        if not payload["question_text_en"] and not payload["question_text_hi"] and not payload["image_url"]:
            warnings.append(f"Q{idx}: Missing question text.")
        if q_type not in ("numerical", "integer", "fill_blank"):
            min_o = 2 if q_type == "true_false" else 4
            if len(opts) < min_o:
                warnings.append(f"Q{idx}: Has {len(opts)} option(s); {q_type} requires at least {min_o}.")
            if not correct_keys:
                warnings.append(f"Q{idx}: Missing correct answer key.")

        t_en_obj = _normalize_table_obj(payload.get("table_en_json"))
        t_hi_obj = _normalize_table_obj(payload.get("table_hi_json"))
        if t_en_obj or t_hi_obj:
            table_count += 1
        figs = _build_normalized_figures(payload)
        if figs:
            figure_count += len(figs)

        p_combined, p_en, p_hi = _extract_passage_parts(payload)
        if p_combined:
            passage_count += 1

        tag_lc = {str(t).lower() for t in (payload.get("tags") or [])}
        if (
            "ai generated" in tag_lc
            or "[ai generated]" in str(payload.get("explanation_en") or "").lower()
            or "[ai generated]" in str(payload.get("explanation_hi") or "").lower()
        ):
            ai_explanation_count += 1

        preview_questions.append({
            "temp_id": f"q_{idx}",
            "question_number": idx,
            "question_type": q_type,
            "question_text_en": payload["question_text_en"],
            "question_text_hi": payload["question_text_hi"],
            "direction_text_en": payload.get("direction_text_en", ""),
            "direction_text_hi": payload.get("direction_text_hi", ""),
            "section_name": payload.get("section_name", ""),
            "sub_section_name": payload.get("sub_section_name", ""),
            "subject": payload["subject"],
            "topic": payload["topic"],
            "chapter": payload["chapter"],
            "difficulty": payload["difficulty"],
            "pos_marks": payload["pos_marks"],
            "neg_marks": payload["neg_marks"],
            "options": opts,
            "correct_key": ",".join(correct_keys),
            "correct_options": correct_keys,
            "explanation_en": payload["explanation_en"],
            "explanation_hi": payload["explanation_hi"],
            "passage_en": p_en,
            "passage_hi": p_hi,
            "passage_text": p_combined,
            "table_en": t_en_obj,
            "table_hi": t_hi_obj,
            "image_url": payload.get("image_url", ""),
            "solution_image_url": payload.get("solution_image_url", ""),
            "figures": figs,
            "tags": payload.get("tags") or [],
            "math_enabled": bool(payload.get("math_enabled")),
            "numeric_answer": payload.get("numeric_answer", ""),
            "numeric_tolerance": payload.get("numeric_tolerance", 0.0),
        })

    # 5. Normalize sections & derive ui_mode
    sections = _normalize_sections_meta(meta_src.get("sections"), preview_questions, pos_marks, neg_marks)
    raw_ui_mode = str(meta_src.get("ui_mode") or "").strip().lower()
    if raw_ui_mode in VALID_UI_MODES:
        ui_mode = raw_ui_mode
    elif any(
        int(s.get("duration_sec") or 0) > 0 or bool(s.get("parent_section_name")) or bool(s.get("part_label"))
        for s in sections
    ):
        ui_mode = "multi_section"
    else:
        ui_mode = "standard"

    paper_meta: Dict[str, Any] = {
        "title": title,
        "subtitle": subtitle,
        "exam_category": exam_cat,
        "category_id": cat_id,
        "subject": subject,
        "test_type": test_type,
        "ui_mode": ui_mode,
        "strict_section_order": strict_section_order,
        "duration_mins": duration_mins,
        "pos_marks": pos_marks,
        "neg_marks": neg_marks,
        "default_pos_marks": pos_marks,
        "default_neg_marks": neg_marks,
        "passing_marks": passing_marks,
        "default_lang": default_lang,
        "instructions": instructions,
        "instructions_hi": instructions_hi,
        "syllabus": syllabus_val,
        "sections": sections,
    }
    return {
        "ok": True,
        "filename": clean_fname,
        "paper_meta": paper_meta,
        "questions": preview_questions,
        "warnings": warnings,
        "stats": {
            "total_questions": len(preview_questions),
            "section_count": len(sections),
            "table_count": table_count,
            "figure_count": figure_count,
            "passage_count": passage_count,
            "ai_explanation_count": ai_explanation_count,
        },
    }


def normalize_staged_question(
    q: Dict[str, Any],
    default_pos: float = 4.0,
    default_neg: float = 1.0,
) -> Dict[str, Any]:
    """Normalize a staged preview question (or raw question dict) into an `insert_question_in_conn` payload."""
    if not isinstance(q, dict):
        return {}
    qc = dict(q)
    # If admin edited `correct_key` in preview UI, sync it onto `options[i]["is_correct"]`
    if "correct_key" in qc and qc.get("correct_key") not in (None, "") and isinstance(qc.get("options"), list):
        ck_set = _parse_correct_keys(qc["correct_key"])
        if ck_set:
            new_opts = []
            for idx, opt in enumerate(qc["options"], start=1):
                if isinstance(opt, dict):
                    oc = dict(opt)
                    k = normalize_option_key(oc.get("option_key") or oc.get("key"), idx)
                    oc["option_key"] = k
                    oc["is_correct"] = k in ck_set
                    new_opts.append(oc)
                else:
                    new_opts.append(opt)
            qc["options"] = new_opts
    # Keep explicit passage_en / passage_hi edits authoritative over stale passage_text
    if "passage_en" in qc or "passage_hi" in qc:
        pe = str(qc.get("passage_en") or "").strip()
        ph = str(qc.get("passage_hi") or "").strip()
        if pe or ph:
            qc["passage_text"] = f"{pe} ||| {ph}" if (pe and ph) else (pe or ph)
            qc["passage_text_hi"] = ph
    payload = _row_to_question_payload(qc, default_pos=default_pos, default_neg=default_neg)
    if qc.get("figures") and isinstance(qc["figures"], list):
        payload["figures"] = qc["figures"]
    return payload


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
    images_map: Dict[str, str] = {}
    if isinstance(parsed, dict):
        rows = parsed.get("questions") or []
        if isinstance(parsed.get("images"), dict):
            images_map = {str(k): str(v) for k, v in parsed["images"].items() if v}
        if isinstance(parsed.get("paper_meta"), dict):
            paper_meta = dict(parsed["paper_meta"])
        elif parsed.get("title"):
            paper_meta = {
                "title": parsed.get("title"),
                "subject": parsed.get("subject") or parsed.get("exam_category") or "General",
                "exam_category": parsed.get("exam_category") or parsed.get("category") or "",
                "duration_mins": parsed.get("duration_mins", 60),
                "default_pos_marks": parsed.get("pos_marks") if parsed.get("pos_marks") is not None else parsed.get("default_pos_marks", 4.0),
                "default_neg_marks": parsed.get("neg_marks") if parsed.get("neg_marks") is not None else parsed.get("default_neg_marks", 1.0),
            }
        if images_map:
            rows = _resolve_images_in_rows(rows, images_map)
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
    import zipfile
    try:
        with zipfile.ZipFile(io.BytesIO(xlsx_bytes), "r") as zf:
            infos = zf.infolist()
            if len(infos) > 500:
                raise ValueError("Excel archive contains too many entries.")
            total_uncompressed = sum(i.file_size for i in infos)
            total_compressed = max(1, sum(i.compress_size for i in infos))
            if total_uncompressed > 50 * 1024 * 1024:
                raise ValueError("Excel archive uncompressed size exceeds 50 MB limit.")
            if (total_uncompressed / total_compressed) > 100 and total_uncompressed > 2 * 1024 * 1024:
                raise ValueError("Excel archive compression ratio exceeds safe limit.")
    except ValueError as exc:
        return {
            "imported_count": 0,
            "failed_count": 1,
            "created_ids": [],
            "ai_explanation_count": 0,
            "table_count": 0,
            "passage_count": 0,
            "paper_meta": {},
            "errors": [{"row": 0, "error": str(exc)}],
        }
    except Exception:
        return {
            "imported_count": 0,
            "failed_count": 1,
            "created_ids": [],
            "ai_explanation_count": 0,
            "table_count": 0,
            "passage_count": 0,
            "paper_meta": {},
            "errors": [{"row": 0, "error": "Invalid or corrupted .xlsx archive."}],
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
        owner_role=filters.get("owner_role", ""),
        owner_id=filters.get("owner_id"),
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
        owner_role=filters.get("owner_role", ""),
        owner_id=filters.get("owner_id"),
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
    from app.services.portal_helpers import csv_safe as _csv_safe
    for q in res["items"]:
        opt_map = {o["option_key"]: o["option_text_en"] or o["option_text_hi"] for o in q.get("options") or []}
        writer.writerow({
            "id": q["id"],
            "question_type": _csv_safe(q["question_type"]),
            "subject": _csv_safe(q["subject"]),
            "topic": _csv_safe(q["topic"]),
            "chapter": _csv_safe(q["chapter"]),
            "difficulty": _csv_safe(q["difficulty"]),
            "pos_marks": q["pos_marks"],
            "neg_marks": q["neg_marks"],
            "question_text_en": _csv_safe(q["question_text_en"]),
            "question_text_hi": _csv_safe(q["question_text_hi"]),
            "option_a": _csv_safe(opt_map.get("A", "")),
            "option_b": _csv_safe(opt_map.get("B", "")),
            "option_c": _csv_safe(opt_map.get("C", "")),
            "option_d": _csv_safe(opt_map.get("D", "")),
            "option_e": _csv_safe(opt_map.get("E", "")),
            "correct_options": _csv_safe(",".join(q.get("correct_options") or [])),
            "explanation_en": _csv_safe(q.get("explanation_en", "")),
            "explanation_hi": _csv_safe(q.get("explanation_hi", "")),
            "passage_text": _csv_safe(q.get("passage_text", "")),
            "table_en_json": _csv_safe(q.get("table_en_json", "")),
            "table_hi_json": _csv_safe(q.get("table_hi_json", "")),
            "math_enabled": q.get("math_enabled", 0),
            "tags": _csv_safe(",".join(q.get("tags") or [])),
            "status": q["status"],
        })
    return buf.getvalue()
