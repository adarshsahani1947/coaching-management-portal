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
from typing import Any, Dict, List

import re as _re

_SAFE_IMG_URL_RE = _re.compile(
    r"^(https://[^\s\"'<>]+|/[^\s\"'<>]+|data:image/(?:png|jpeg|jpg|webp|gif|svg\+xml);base64,[A-Za-z0-9+/=]+)$",
    _re.I,
)


def sanitize_media_url(raw: Any) -> str:
    """Allow only safe image URLs (https://, relative /, or base64 data:image/*)."""
    s = str(raw or "").strip()
    if not s or len(s) > 4_000_000:
        return ""
    if _SAFE_IMG_URL_RE.match(s):
        return s
    return ""


def _svg_to_safe_data_uri(raw_svg: Any) -> str:
    """Convert inline SVG markup into a safe base64 data URI (strips scripts, foreignObject, event handlers, external hrefs)."""
    import base64
    s = str(raw_svg or "").strip()
    if not s or "<svg" not in s.lower():
        return ""
    s = _re.sub(r"<script\b[^>]*>.*?</script>", "", s, flags=_re.I | _re.S)
    s = _re.sub(r"<foreignObject\b[^>]*>.*?</foreignObject>", "", s, flags=_re.I | _re.S)
    s = _re.sub(r"\son[a-z]+\s*=\s*(['\"]).*?\1", "", s, flags=_re.I | _re.S)
    s = _re.sub(r"\son[a-z]+\s*=\s*[^\s>]+", "", s, flags=_re.I)
    s = _re.sub(r"\b(?:xlink:)?href\s*=\s*(['\"])\s*(?:javascript:|https?:|//).*?\1", "", s, flags=_re.I | _re.S)
    s = _re.sub(r"javascript\s*:", "", s, flags=_re.I)
    m_svg = _re.search(r"<svg\b[^>]*>", s, flags=_re.I)
    if m_svg:
        tag = m_svg.group(0)
        new_tag = tag
        if not _re.search(r"\bpreserveAspectRatio\s*=", new_tag, flags=_re.I):
            new_tag = new_tag[:-1] + ' preserveAspectRatio="xMidYMid meet">'
        has_w = bool(_re.search(r"\swidth\s*=", new_tag, flags=_re.I))
        has_h = bool(_re.search(r"\sheight\s*=", new_tag, flags=_re.I))
        if not (has_w and has_h):
            m_vb = _re.search(r'viewBox\s*=\s*["\']?\s*[-\d.]+\s+[-\d.]+\s+([\d.]+)\s+([\d.]+)', new_tag, flags=_re.I)
            if m_vb:
                vw, vh = float(m_vb.group(1) or 120), float(m_vb.group(2) or 120)
                if vw > 0 and vh > 0:
                    scale = max(1.0, 180.0 / max(vw, vh))
                    iw, ih = int(round(vw * scale)), int(round(vh * scale))
                    attrs = ("" if has_w else f' width="{iw}"') + ("" if has_h else f' height="{ih}"')
                    new_tag = new_tag[:-1] + attrs + ">"
        if new_tag != tag:
            s = s[: m_svg.start()] + new_tag + s[m_svg.end() :]
    encoded = base64.b64encode(s.encode("utf-8")).decode("ascii")
    return f"data:image/svg+xml;base64,{encoded}"


def _normalize_opt_key(raw_key: Any, idx: int = 1) -> str:
    """Normalize option keys to uppercase letters (A, B, C, D...); converts numeric 1..26 -> A..Z."""
    s = str(raw_key if raw_key is not None else "").strip().upper().strip("()[]{}.:- ")
    if s.isdigit():
        num = int(s)
        if 1 <= num <= 26:
            return chr(64 + num)
    if s:
        return s[:8]
    return chr(64 + idx) if 1 <= idx <= 26 else f"OPT{idx}"


def _resolve_media_url(raw_url: Any, *svg_candidates: Any) -> str:
    raw_s = str(raw_url or "").strip()
    if raw_s.lower().startswith("<svg"):
        return _svg_to_safe_data_uri(raw_s)
    safe = sanitize_media_url(raw_s)
    if safe:
        return safe
    for cand in svg_candidates:
        if cand and "<svg" in str(cand).lower():
            return _svg_to_safe_data_uri(cand)
    return ""


REUSABLE_AI_PROMPT = """You are converting an uploaded competitive examination PDF question paper into clean, complete JSON for Coaching Management Portal.

Return ONLY valid UTF-8 JSON (no markdown commentary outside the JSON block) matching this schema:
{
  "exam": {
    "title": "Exam Title",
    "category": "BIHAR_DAROGA",
    "duration_minutes": 120,
    "total_marks": 200,
    "language": "both"
  },
  "questions": [
    {
      "question_number": 1,
      "question_type": "single_mcq",
      "question_text": "Exact question text",
      "question_text_en": "English question text (if available)",
      "question_text_hi": "Hindi question text (if available)",
      "passage_en": "Optional shared paragraph / comprehension / essay / DI text (empty string if none)",
      "passage_hi": "Optional Hindi paragraph / essay text (empty string if none)",
      "table_en": {
        "headers": ["List I", "List II"],
        "rows": [["A. Item 1", "1. Match X"]]
      },
      "table_hi": {
        "headers": ["सूची I", "सूची II"],
        "rows": [["A. मद 1", "1. मिलान X"]]
      },
      "svg": "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 120 120' preserveAspectRatio='xMidYMid meet'>...</svg>",
      "images": [
        {"svg": "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 120 120' preserveAspectRatio='xMidYMid meet'>...</svg>", "url": "ONLY_IF_SVG_NOT_POSSIBLE_data:image/png;base64,...", "caption": "Figure caption if diagram/chart exists"}
      ],
      "options": [
        {"key": "A", "text": "Option A", "text_en": "Option A", "text_hi": "विकल्प A", "svg": "", "is_correct": false},
        {"key": "B", "text": "Option B", "text_en": "Option B", "text_hi": "विकल्प B", "svg": "", "is_correct": true},
        {"key": "C", "text": "Option C", "text_en": "Option C", "text_hi": "विकल्प C", "svg": "", "is_correct": false},
        {"key": "D", "text": "Option D", "text_en": "Option D", "text_hi": "विकल्प D", "svg": "", "is_correct": false}
      ],
      "correct_answer": "B",
      "answer_source": "pdf",
      "answer_ai_generated": false,
      "explanation": "Exact explanation from PDF, OR [AI Generated] concise step-by-step explanation if missing in PDF.",
      "explanation_en": "English explanation",
      "explanation_hi": "Hindi explanation",
      "explanation_source": "pdf",
      "explanation_ai_generated": false,
      "subject": "General Knowledge",
      "topic": "",
      "difficulty": "medium",
      "language": "both",
      "marks": 2,
      "negative_marks": 0.2,
      "tags": []
    }
  ]
}

STRICT RULES:
1. COMPLETENESS: Convert EVERY SINGLE question from the uploaded PDF sequentially starting from Question 1. Never skip, summarize, or truncate questions.
2. LANGUAGES & MATH: Preserve Hindi Unicode (Devanagari) and mathematical notation (LaTeX in `$...$`, escape backslashes properly for JSON like `\\\\frac`).
3. TABLES: If a question contains a Match-the-Following list or data table, include it in `table_en` / `table_hi` as `{ "headers": [...], "rows": [[...], ...] }`. Omit or set `null` if no table exists.
4. PASSAGES / PARAGRAPHS / ESSAYS: If a question or group of questions includes a reading passage, comprehension paragraph, essay, case study, or puzzle text, copy the FULL exact text into `passage_en` / `passage_hi` on every linked question.
5. DIAGRAMS, FIGURES & SCREENSHOTS (ANALYZE FIRST → REDRAW FRESH SVG → FALLBACK PROPERLY ADJUSTED SCREENSHOT):
   - STEP A — ALWAYS analyze every diagram/figure in the PDF first and REDRAW it as a fresh, razor-sharp, self-contained inline SVG (`"svg": "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 W H' preserveAspectRatio='xMidYMid meet'>...</svg>"`) whenever it can be represented with vector geometry (embedded figures, mirror/water images, paper folding/cutting, Venn diagrams, dice/cubes, series, clocks, direction paths, angles/triangles/circles, bar/pie/line charts, graphs, flowcharts, schematics, and geometric reasoning).
   - SVG ALIGNMENT QUALITY: Use a tight balanced `viewBox` with uniform ~4–8% padding around the artwork (NO empty side whitespace, NO off-center drift). Use crisp uniform strokes (`stroke='#0f172a'`, `stroke-width='2'`, `fill='none'` unless shaded/filled in PDF), match every angle, line intersection, arrow, shading, and label faithfully. For option diagrams A, B, C, D, give ALL four options the exact same square `viewBox` (e.g. `viewBox='0 0 120 120'`) with centered artwork so the 2×2 grid looks symmetrical and crystal clear. Never include `<script>`, `<foreignObject>`, or external URLs inside SVG.
   - STEP B — FALLBACK TO CROPPED SCREENSHOT ONLY WHEN REDRAWING AS SVG IS NOT POSSIBLE (e.g. real photographs, intricate geographic maps, textured/halftone scans, or complex shaded illustrations):
     * Tightly crop to the exact bounding box of THAT figure only — zero neighbor text, zero question number/option label baked inside, zero stray borders from adjacent options.
     * Deskew/straighten, boost contrast cleanly onto a pure white background, center the artwork with uniform 4–6% white margin on all four sides, and normalize A, B, C, D option crops to the exact same canvas size & aspect ratio before encoding as `data:image/png;base64,...`.
   - SEPARATION: NEVER bundle options A, B, C, D inside the stem/question figure! Put ONLY the stem figure on the question (`"svg"` or `"image_url"` / `"images"`), and put EACH option's diagram inside its own option object (`"svg"` preferred, or fallback `"image_url"`). Include a clear `caption` describing the figure too.
6. ANSWERS RULE:
   - If the PDF contains an answer key or marked answer, use it verbatim and set `"answer_source": "pdf"`, `"answer_ai_generated": false`.
   - If the PDF does NOT contain the answer, determine the best correct answer yourself, mark `"answer_source": "ai_generated"`, `"answer_ai_generated": true`, and include `"AI Generated"` in `"tags"`.
7. EXPLANATIONS RULE:
   - If the PDF contains an explanation/solution, keep it faithfully and set `"explanation_source": "pdf"`, `"explanation_ai_generated": false`.
   - If the PDF does NOT contain an explanation, generate a clear concise explanation, prefix it with `"[AI Generated] "`, set `"explanation_source": "ai_generated"`, `"explanation_ai_generated": true`, and include `"AI Generated"` in `"tags"`.
8. OPTIONS (STRICTLY A, B, C, D... — NEVER 1, 2, 3, 4):
   - Always label option keys as uppercase letters `"A"`, `"B"`, `"C"`, `"D"` (and `"E"`, etc. if present) — even if the source PDF prints `(1), (2), (3), (4)` or `(a), (b), (c), (d)`.
   - Set `"correct_answer"` using the letter key (e.g. `"B"`) and set `"is_correct": true` on every correct option (`"question_type": "multi_mcq"` when multiple options are correct).
9. Output valid UTF-8 JSON only.
"""


def _normalize_table(raw: Any) -> Dict[str, Any] | None:
    if raw is None or raw == "" or raw == {}:
        return None
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except Exception:
            return None
    if not isinstance(raw, dict):
        return None
    headers = [str(h or "").strip() for h in (raw.get("headers") or []) if str(h or "").strip()]
    rows: List[List[str]] = []
    for r in (raw.get("rows") or []):
        if isinstance(r, list):
            rows.append([str(c or "").strip() for c in r])
    if not headers and not rows:
        return None
    return {"headers": headers, "rows": rows}


def _normalize_images(q: Dict[str, Any]) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    raw_single = _resolve_media_url(
        q.get("image_url") or q.get("img") or "",
        q.get("svg"),
        q.get("figure_svg"),
        q.get("diagram_svg"),
        q.get("image_svg"),
    )
    if raw_single:
        out.append({"url": raw_single, "caption": str(q.get("image_caption") or "").strip()})
    for key in ("images", "figures"):
        arr = q.get(key)
        if not isinstance(arr, list):
            continue
        for item in arr[:8]:
            if isinstance(item, str):
                u = _resolve_media_url(item)
                if u:
                    out.append({"url": u, "caption": ""})
            elif isinstance(item, dict):
                role = str(item.get("figure_role") or item.get("role") or "question").strip().lower()
                if role == "option":
                    continue
                u = _resolve_media_url(
                    item.get("url") or item.get("src") or item.get("image_url") or item.get("figure_src") or "",
                    item.get("svg"),
                    item.get("figure_svg"),
                    item.get("diagram_svg"),
                    item.get("image_svg"),
                )
                cap = str(item.get("caption") or item.get("alt") or item.get("description") or "").strip()[:300]
                if u or cap:
                    out.append({"url": u, "caption": cap})
    return out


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
    Validate structured AI-converted examination JSON (accepts both `exam` and `paper_meta` schemas).

    Preserves tables, passages/paragraphs/essays, safe images, pre-selected correct options,
    and AI-generated answer/explanation flags for full HTML review before saving as Draft.
    """
    errors: List[str] = []
    warnings: List[str] = []

    if isinstance(raw_json, str):
        cleaned = raw_json.strip()
        fence = _re.search(r"```(?:json)?\s*([\s\S]*?)```", cleaned, _re.I)
        if fence:
            cleaned = fence.group(1).strip()
        try:
            payload = json.loads(cleaned)
        except json.JSONDecodeError as exc:
            return {"ok": False, "errors": [f"Invalid JSON syntax: {exc}"], "warnings": [], "exam": {}, "questions": []}
    else:
        payload = raw_json

    if not isinstance(payload, dict):
        return {"ok": False, "errors": ["Root JSON value must be an object with 'exam' (or 'paper_meta') and 'questions'."], "warnings": [], "exam": {}, "questions": []}

    exam = payload.get("exam") if isinstance(payload.get("exam"), dict) else payload.get("paper_meta")
    if not isinstance(exam, dict):
        warnings.append("Missing 'exam' metadata object — using default paper metadata.")
        exam = {"title": "Imported Question Paper", "duration_minutes": 60, "language": "both"}
    else:
        if not str(exam.get("title") or "").strip():
            errors.append("'exam.title' is required.")
        dur_raw = exam.get("duration_minutes") if exam.get("duration_minutes") is not None else exam.get("duration_mins")
        if dur_raw is not None:
            try:
                dur = int(dur_raw)
                if dur <= 0:
                    warnings.append("'exam.duration_minutes' should be positive (defaulting to 60).")
            except (TypeError, ValueError):
                errors.append("'exam.duration_minutes' must be an integer.")
        if exam.get("total_marks") is not None:
            try:
                tm = float(exam.get("total_marks") or 0)
                if tm <= 0:
                    warnings.append("'exam.total_marks' should be positive.")
            except (TypeError, ValueError):
                errors.append("'exam.total_marks' must be a number.")

    exam_lang = str(exam.get("language") or "both").strip().lower()
    if exam_lang not in ("hi", "en", "both"):
        warnings.append(f"Unrecognized exam language '{exam_lang}'; expected 'hi', 'en', or 'both'.")
        exam_lang = "both"

    default_pos = float(exam.get("default_pos_marks") if exam.get("default_pos_marks") is not None else 1.0)
    default_neg = float(exam.get("default_neg_marks") if exam.get("default_neg_marks") is not None else 0.0)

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

        q_text_en = str(q.get("question_text_en") or "").strip()
        q_text_hi = str(q.get("question_text_hi") or "").strip()
        q_text = str(q.get("question_text") or q_text_en or q_text_hi or "").strip()
        images = _normalize_images(q)
        if not q_text and not images:
            errors.append(f"Q{q_num_i}: Missing question text.")
        norm_text = " ".join(q_text.lower().split())
        if norm_text and norm_text in seen_texts:
            warnings.append(f"Q{q_num_i}: Duplicate question text detected.")
        if norm_text:
            seen_texts.add(norm_text)

        opts = q.get("options")
        clean_opts: List[Dict[str, Any]] = []
        opt_keys: set[str] = set()
        correct_keys_from_opts: List[str] = []
        if not isinstance(opts, list) or len(opts) < 2:
            errors.append(f"Q{q_num_i}: At least 2 options are required (typically A–D).")
        else:
            for o_idx, o in enumerate(opts, start=1):
                if not isinstance(o, dict):
                    errors.append(f"Q{q_num_i}: Each option must be an object with 'key' and 'text'.")
                    continue
                ok = _normalize_opt_key(o.get("key") or o.get("option_key"), o_idx)
                o_en = str(o.get("text_en") or o.get("option_text_en") or "").strip()
                o_hi = str(o.get("text_hi") or o.get("option_text_hi") or "").strip()
                ot = str(o.get("text") or o_en or o_hi or "").strip()
                o_img = _resolve_media_url(
                    o.get("image_url") or o.get("img") or "",
                    o.get("svg"),
                    o.get("figure_svg"),
                    o.get("diagram_svg"),
                    o.get("image_svg"),
                )
                if not ok or (not ot and not o_img):
                    errors.append(f"Q{q_num_i}: Option '{ok or '?'}' is missing key or text/diagram.")
                    continue
                if ok in opt_keys:
                    errors.append(f"Q{q_num_i}: Duplicate option key '{ok}'.")
                opt_keys.add(ok)
                is_c = bool(o.get("is_correct"))
                if is_c:
                    correct_keys_from_opts.append(ok)
                clean_opts.append({
                    "key": ok,
                    "option_key": ok,
                    "text": ot,
                    "text_en": o_en or ot,
                    "text_hi": o_hi,
                    "image_url": o_img,
                    "is_correct": is_c,
                })
            if len(clean_opts) < 4:
                warnings.append(f"Q{q_num_i}: Has {len(clean_opts)} option(s) (standard MCQ uses 4: A–D).")

        corr_raw = q.get("correct_answer")
        correct_keys: List[str] = []
        if isinstance(corr_raw, list):
            correct_keys = [_normalize_opt_key(c) for c in corr_raw if str(c).strip()]
        elif corr_raw not in (None, ""):
            correct_keys = [_normalize_opt_key(c) for c in str(corr_raw).split(",") if c.strip()]
        elif correct_keys_from_opts:
            correct_keys = list(correct_keys_from_opts)

        if not correct_keys:
            warnings.append(f"Q{q_num_i}: 'correct_answer' is null — verify manually before publishing.")
        else:
            for ck in correct_keys:
                if opt_keys and ck not in opt_keys:
                    errors.append(f"Q{q_num_i}: 'correct_answer' ('{ck}') is not among option keys {sorted(opt_keys)}.")
            for o in clean_opts:
                if o["key"] in correct_keys:
                    o["is_correct"] = True

        q_lang = str(q.get("language") or exam_lang).strip().lower()
        if exam_lang != "both" and q_lang not in (exam_lang, "both"):
            warnings.append(f"Q{q_num_i}: Language '{q_lang}' differs from exam language '{exam_lang}'.")

        raw_m = q.get("marks") if q.get("marks") is not None else q.get("pos_marks", default_pos)
        raw_n = q.get("negative_marks") if q.get("negative_marks") is not None else q.get("neg_marks", default_neg)
        try:
            marks = float(raw_m)
        except (TypeError, ValueError):
            marks = default_pos
            errors.append(f"Q{q_num_i}: 'marks' must be numeric.")
        try:
            neg = float(raw_n)
        except (TypeError, ValueError):
            neg = default_neg
            errors.append(f"Q{q_num_i}: 'negative_marks' must be numeric.")
        if marks <= 0:
            errors.append(f"Q{q_num_i}: 'marks' must be > 0.")
        if neg < 0:
            errors.append(f"Q{q_num_i}: 'negative_marks' cannot be negative.")

        passage_en = str(q.get("passage_en") or q.get("essay_en") or q.get("essay") or q.get("passage") or "").strip()
        passage_hi = str(q.get("passage_hi") or q.get("essay_hi") or "").strip()
        passage_text = str(q.get("passage_text") or "").strip()
        if not passage_text and (passage_en or passage_hi):
            passage_text = f"{passage_en} ||| {passage_hi}" if (passage_en and passage_hi) else (passage_en or passage_hi)

        table_en = _normalize_table(q.get("table_en") or q.get("table") or q.get("table_en_json"))
        table_hi = _normalize_table(q.get("table_hi") or q.get("table_hi_json"))
        sol_img = _resolve_media_url(q.get("solution_image_url") or q.get("sol_img") or "", q.get("solution_svg"))

        expl_en = str(q.get("explanation_en") or "").strip()
        expl_hi = str(q.get("explanation_hi") or "").strip()
        expl = str(q.get("explanation") or expl_en or expl_hi or "").strip()
        tags = [str(t).strip()[:40] for t in (q.get("tags") or []) if str(t).strip()] if isinstance(q.get("tags"), list) else []
        ans_src = str(q.get("answer_source") or "").strip().lower()
        expl_src = str(q.get("explanation_source") or "").strip().lower()
        ans_ai = bool(q.get("answer_ai_generated") or ans_src == "ai_generated")
        expl_ai = bool(
            q.get("explanation_ai_generated")
            or q.get("is_ai_generated")
            or expl_src == "ai_generated"
            or "[ai generated]" in expl.lower()
            or "[ai generated]" in expl_en.lower()
            or "[ai generated]" in expl_hi.lower()
            or any(t.lower() == "ai generated" for t in tags)
        )
        if ans_ai:
            warnings.append(f"Q{q_num_i}: Answer marked as [AI Generated] — please double-check before publishing.")
        if (ans_ai or expl_ai) and not any(t.lower() == "ai generated" for t in tags):
            tags.append("AI Generated")

        q_type = str(q.get("question_type") or ("multi_mcq" if len(correct_keys) > 1 else ("match_following" if (table_en or table_hi) else "single_mcq"))).strip().lower()
        normalized_questions.append({
            "question_number": q_num_i,
            "question_type": q_type,
            "question_text": q_text,
            "question_text_en": q_text_en or (q_text if q_lang != "hi" else ""),
            "question_text_hi": q_text_hi or (q_text if q_lang == "hi" else ""),
            "passage_en": passage_en,
            "passage_hi": passage_hi,
            "passage_text": passage_text,
            "table_en": table_en,
            "table_hi": table_hi,
            "table_en_json": json.dumps(table_en, ensure_ascii=False) if table_en else "",
            "table_hi_json": json.dumps(table_hi, ensure_ascii=False) if table_hi else "",
            "images": images,
            "image_url": images[0]["url"] if (images and images[0].get("url")) else "",
            "solution_image_url": sol_img,
            "options": clean_opts,
            "correct_answer": ",".join(correct_keys) if len(correct_keys) > 1 else (correct_keys[0] if correct_keys else None),
            "correct_keys": correct_keys,
            "answer_source": "ai_generated" if ans_ai else (ans_src or ("pdf" if correct_keys else "")),
            "answer_ai_generated": ans_ai,
            "explanation": expl,
            "explanation_en": expl_en or expl,
            "explanation_hi": expl_hi,
            "explanation_source": "ai_generated" if expl_ai else (expl_src or ("pdf" if expl else "")),
            "explanation_ai_generated": expl_ai,
            "subject": str(q.get("subject") or "General").strip()[:80],
            "topic": str(q.get("topic") or "").strip()[:80],
            "difficulty": str(q.get("difficulty") or "medium").strip().lower(),
            "language": q_lang,
            "math_enabled": bool(q.get("math_enabled")) or ("$" in q_text or "$" in expl),
            "marks": marks,
            "negative_marks": neg,
            "tags": tags,
        })

    dur_val = exam.get("duration_minutes") if exam.get("duration_minutes") is not None else exam.get("duration_mins")
    dur_mins = max(1, int(dur_val)) if str(dur_val or "").isdigit() else 60

    return {
        "ok": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "exam": {
            "title": str(exam.get("title") or "").strip(),
            "category": str(exam.get("category") or exam.get("subject") or "CUSTOM").strip().upper(),
            "subject": str(exam.get("subject") or "General").strip()[:100],
            "duration_minutes": dur_mins,
            "total_marks": float(exam.get("total_marks") or sum(q["marks"] for q in normalized_questions) or 100),
            "default_pos_marks": default_pos,
            "default_neg_marks": default_neg,
            "language": exam_lang,
        },
        "questions": normalized_questions,
    }


def export_exam_to_json(exam: Dict[str, Any]) -> str:
    """Export an examination definition and its questions in the documented JSON schema."""
    def _parse_tbl(raw: Any) -> Any:
        if not raw:
            return None
        try:
            return json.loads(raw) if isinstance(raw, str) else raw
        except Exception:
            return None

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
                "question_type": q.get("question_type") or "single_mcq",
                "question_text": q.get("question_text_hi") or q.get("question_text_en") or "",
                "question_text_en": q.get("question_text_en") or "",
                "question_text_hi": q.get("question_text_hi") or "",
                "passage_text": q.get("passage_text") or "",
                "table_en": _parse_tbl(q.get("table_en_json")),
                "table_hi": _parse_tbl(q.get("table_hi_json")),
                "image_url": q.get("image_url") or "",
                "solution_image_url": q.get("solution_image_url") or "",
                "options": [
                    {
                        "key": o["option_key"],
                        "text": o.get("text_hi") or o.get("text_en") or "",
                        "text_en": o.get("text_en") or "",
                        "text_hi": o.get("text_hi") or "",
                        "is_correct": bool(o.get("is_correct")),
                    }
                    for o in (q.get("options") or [])
                ],
                "correct_answer": q.get("correct_answer"),
                "explanation": q.get("explanation_hi") or q.get("explanation_en") or "",
                "explanation_en": q.get("explanation_en") or "",
                "explanation_hi": q.get("explanation_hi") or "",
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
