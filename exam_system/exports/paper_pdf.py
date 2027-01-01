"""
Adaptive Printable Question Paper PDF Generator (`exam_system/exports/paper_pdf.py`).

Pure-Python ReportLab engine (PythonAnywhere-friendly — zero Pango/Cairo C-libs):
  - Supports Hindi-only (`hi`), English-only (`en`), and Bilingual (`both`).
  - Adaptive 1, 2, 3, or 4 column A4 layout with institute logo header banner.
  - Converts LaTeX ($...$, \\frac, \\sqrt, \\overline, ^, _, Greek/math symbols) & \\n
    into safe ReportLab Paragraph XML.
  - Strips raw [AI Generated] tags cleanly.
  - Renders attached question figures (local safe files) and tables inline.
  - Never truncates explanations mid-word; paginates long explanations cleanly.
  - Student papers NEVER include `correct_answer` or explanations.
  - Authorized Admin/Teacher requests may optionally append an Answer Key & Explanations.
"""

from __future__ import annotations

import io
import json
import os
import re
from typing import Any, Dict, List, Optional

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import (
    BaseDocTemplate,
    Frame,
    FrameBreak,
    Image as RLImage,
    KeepTogether,
    NextPageTemplate,
    PageBreak,
    PageTemplate,
    Paragraph,
    Spacer,
    Table,
    TableStyle,
)

from app.services.pdf.styles import get_font_names, safe_pdf_text

_AI_TAG_RE = re.compile(r"\s*[\[\(]\s*AI[\s\-]?Generated\s*[\]\)]\s*", re.IGNORECASE)

_LATEX_SYMBOLS: Dict[str, str] = {
    "\\alpha": "α", "\\beta": "β", "\\gamma": "γ", "\\delta": "δ",
    "\\Delta": "Δ", "\\epsilon": "ε", "\\theta": "θ", "\\Theta": "Θ",
    "\\lambda": "λ", "\\mu": "μ", "\\pi": "π", "\\sigma": "σ",
    "\\Sigma": "Σ", "\\phi": "φ", "\\omega": "ω", "\\Omega": "Ω",
    "\\pm": "±", "\\mp": "∓", "\\times": "×", "\\div": "÷", "\\cdot": "·",
    "\\leq": "≤", "\\le": "≤", "\\geq": "≥", "\\ge": "≥",
    "\\neq": "≠", "\\ne": "≠", "\\approx": "≈", "\\equiv": "≡",
    "\\infty": "∞", "\\deg": "°", "\\circ": "°", "\\degree": "°", "\\angle": "∠",
    "\\triangle": "△", "\\perp": "⊥", "\\parallel": "∥", "\\sim": "∼",
    "\\therefore": "∴", "\\because": "∵", "\\in": "∈", "\\notin": "∉",
    "\\subset": "⊂", "\\cup": "∪", "\\cap": "∩",
    "\\rightarrow": "→", "\\to": "→", "\\Rightarrow": "⇒", "\\implies": "⇒",
    "\\Leftarrow": "⇐", "\\leftrightarrow": "↔", "\\Leftrightarrow": "⇔", "\\iff": "⇔",
    "\\dots": "…", "\\ldots": "…", "\\cdots": "⋯", "\\vdots": "⋮",
    "\\sum": "∑", "\\prod": "∏", "\\int": "∫", "\\partial": "∂",
    "\\sqrt": "√", "\\%": "%", "\\rupee": "₹",
    "\\left": "", "\\right": "",
    "\\,": " ", "\\;": " ", "\\quad": "  ", "\\qquad": "   ", "\\ ": " ",
}


def _clean_ai_markers(text: Any) -> str:
    return _AI_TAG_RE.sub(" ", str(text or "")).strip()


def _read_braced(s: str, start_idx: int) -> Optional[tuple[str, int]]:
    if start_idx >= len(s) or s[start_idx] != "{":
        return None
    depth = 0
    for i in range(start_idx, len(s)):
        if s[i] == "{":
            depth += 1
        elif s[i] == "}":
            depth -= 1
            if depth == 0:
                return s[start_idx + 1 : i], i + 1
    return None


def _convert_latex_to_xml(raw: str, depth: int = 0) -> str:
    if depth > 16:
        return safe_pdf_text(raw)
    if depth == 0:
        raw = re.sub(r"\^\s*\{\s*\\(?:circ|deg|degree)\s*\}|\^\s*\\(?:circ|deg|degree)\b", "°", raw)
    out: List[str] = []
    i = 0
    n = len(raw)
    while i < n:
        if raw.startswith("\\frac", i):
            j = i + 5
            while j < n and raw[j] == " ":
                j += 1
            num = _read_braced(raw, j)
            if num:
                k = num[1]
                while k < n and raw[k] == " ":
                    k += 1
                den = _read_braced(raw, k)
                if den:
                    n_xml = _convert_latex_to_xml(num[0], depth + 1)
                    d_xml = _convert_latex_to_xml(den[0], depth + 1)
                    if len(num[0]) <= 3 and len(den[0]) <= 3:
                        out.append(f"{n_xml}/{d_xml}")
                    else:
                        out.append(f"({n_xml})/({d_xml})")
                    i = den[1]
                    continue
        if raw.startswith("\\sqrt", i):
            sj = i + 5
            root_xml = ""
            if sj < n and raw[sj] == "[":
                cb = raw.find("]", sj)
                if cb != -1:
                    root_xml = f"<sup>{_convert_latex_to_xml(raw[sj + 1 : cb], depth + 1)}</sup>"
                    sj = cb + 1
            while sj < n and raw[sj] == " ":
                sj += 1
            rad = _read_braced(raw, sj)
            if rad:
                out.append(f"{root_xml}√({_convert_latex_to_xml(rad[0], depth + 1)})")
                i = rad[1]
                continue
        if raw.startswith("\\overline", i):
            ob = _read_braced(raw, i + 9)
            if ob:
                inner = _convert_latex_to_xml(ob[0], depth + 1)
                # Combine macrons cleanly or wrap in overbar notation supported universally
                out.append("".join(f"{ch}\u0304" if ch.isalnum() else ch for ch in inner) if "<" not in inner and len(inner) <= 4 else f"({inner})̄")
                i = ob[1]
                continue
        for cmd, bold_wrap in (("\\mathbf", True), ("\\textbf", True), ("\\mathrm", False), ("\\text", False)):
            if raw.startswith(cmd, i):
                tb = _read_braced(raw, i + len(cmd))
                if tb:
                    inner = safe_pdf_text(tb[0])
                    out.append(f"<b>{inner}</b>" if bold_wrap else inner)
                    i = tb[1]
                    break
        else:
            if raw[i] in ("^", "_"):
                tag = "sup" if raw[i] == "^" else "sub"
                ni = i + 1
                if ni < n and raw[ni] == "{":
                    grp = _read_braced(raw, ni)
                    if grp:
                        out.append(f"<{tag}>{_convert_latex_to_xml(grp[0], depth + 1)}</{tag}>")
                        i = grp[1]
                        continue
                elif ni < n:
                    out.append(f"<{tag}>{safe_pdf_text(raw[ni])}</{tag}>")
                    i = ni + 1
                    continue
            if raw[i] == "\\":
                m = re.match(r"^\\[A-Za-z%,; ]+", raw[i:])
                if m:
                    tok = m.group(0)
                    # Check exact match first, then prefix word (e.g. "\times 2")
                    cmd_word = re.match(r"^\\[A-Za-z]+", tok)
                    key = tok if tok in _LATEX_SYMBOLS else (cmd_word.group(0) if cmd_word and cmd_word.group(0) in _LATEX_SYMBOLS else tok[:2])
                    if key in _LATEX_SYMBOLS:
                        out.append(safe_pdf_text(_LATEX_SYMBOLS[key]))
                        i += len(key)
                        continue
                    out.append(safe_pdf_text(tok[1:]))
                    i += len(tok)
                    continue
            if raw[i] in ("{", "}"):
                i += 1
                continue
            out.append(safe_pdf_text(raw[i]))
            i += 1
    return "".join(out)


def _format_pdf_math_text(val: Any, *, strip_ai: bool = True) -> str:
    """Safely convert plain text, newlines, and $...$/$$...$$ LaTeX to ReportLab Paragraph XML."""
    s = _clean_ai_markers(val) if strip_ai else str(val or "")
    if not s:
        return ""
    # Normalize escaped literal newlines stored inside some imported questions (avoid colliding with \neq)
    s = s.replace("\r\n", "\n").replace("\\n", "\n") if "\\n" in s and not re.search(r"\\n(?:eq|e|ot|otin|u|abla)\b", s) else s.replace("\r\n", "\n")
    s = re.sub(r"\\n(?![A-Za-z])", "\n", s)
    if "$" not in s and "\\" not in s:
        return safe_pdf_text(s).replace("\n", "<br/>")
    if "$" not in s and "\\" in s:
        return _convert_latex_to_xml(s).replace("\n", "<br/>")
    parts: List[str] = []
    i = 0
    while i < len(s):
        d2 = s.find("$$", i)
        d1 = s.find("$", i)
        if d1 == -1 and d2 == -1:
            parts.append(safe_pdf_text(s[i:]).replace("\n", "<br/>"))
            break
        if d2 != -1 and d2 == d1:
            if d2 > i:
                parts.append(safe_pdf_text(s[i:d2]).replace("\n", "<br/>"))
            end2 = s.find("$$", d2 + 2)
            if end2 == -1:
                parts.append(safe_pdf_text(s[d2:]).replace("\n", "<br/>"))
                break
            parts.append(_convert_latex_to_xml(s[d2 + 2 : end2]))
            i = end2 + 2
        else:
            if d1 > i:
                parts.append(safe_pdf_text(s[i:d1]).replace("\n", "<br/>"))
            end1 = s.find("$", d1 + 1)
            if end1 == -1:
                parts.append(safe_pdf_text(s[d1:]).replace("\n", "<br/>"))
                break
            parts.append(_convert_latex_to_xml(s[d1 + 1 : end1]))
            i = end1 + 1
    return "".join(parts)


def _resolve_local_image_path(img_url: str) -> Optional[str]:
    """Safely resolve a local question figure URL to a readable file path (never fetches remote URLs)."""
    u = str(img_url or "").strip()
    if not u or u.lower().startswith(("http://", "https://", "javascript:", "data:")):
        return None
    u_clean = u.split("?", 1)[0].lstrip("/").replace("\\", "/")
    roots = [
        os.getcwd(),
        os.path.join(os.getcwd(), "app"),
        os.path.join(os.getcwd(), "app", "static"),
        os.path.join(os.getcwd(), "storage"),
        os.environ.get("EXAM_MEDIA_DIR", ""),
    ]
    candidates = [u_clean]
    if u_clean.startswith("static/"):
        candidates.append(u_clean[len("static/") :])
    if u_clean.startswith("mocktest/media/"):
        candidates.append(u_clean[len("mocktest/media/") :])
    for root in roots:
        if not root or not os.path.isdir(root):
            continue
        real_root = os.path.realpath(root)
        for rel in candidates:
            cand = os.path.realpath(os.path.join(root, rel))
            if (cand == real_root or cand.startswith(real_root + os.sep)) and os.path.isfile(cand):
                return cand
    return None


def _build_pdf_image(path: str, max_w: float, max_h: float = 42 * mm) -> Optional[RLImage]:
    try:
        from PIL import Image as PILImage
        with PILImage.open(path) as pim:
            ow, oh = pim.size
        if ow <= 0 or oh <= 0:
            return None
        scale = min(max_w / float(ow), max_h / float(oh), 1.0)
        return RLImage(path, width=ow * scale, height=oh * scale, hAlign="CENTER")
    except Exception:
        return None


def _extract_question_tables(q: Dict[str, Any], mode: str) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    rel_tables = list(q.get("tables") or [])
    if rel_tables:
        lang_key = "hi" if mode == "hi" else "en"
        chosen = [t for t in rel_tables if str(t.get("lang") or "en") == lang_key]
        if not chosen:
            chosen = [t for t in rel_tables if str(t.get("lang") or "en") == "en"] or rel_tables[:1]
        for t in chosen:
            if t.get("rows"):
                out.append({"headers": list(t.get("headers") or []), "rows": list(t.get("rows") or [])})
        return out
    raw_tbl = (q.get("table_hi_json") if mode == "hi" else q.get("table_en_json")) or q.get("table_en_json") or q.get("table_hi_json") or ""
    if raw_tbl:
        try:
            parsed = json.loads(raw_tbl) if isinstance(raw_tbl, str) else raw_tbl
            if isinstance(parsed, list) and parsed:
                out.append({"headers": [], "rows": parsed})
            elif isinstance(parsed, dict) and parsed.get("rows"):
                out.append({"headers": list(parsed.get("headers") or []), "rows": list(parsed.get("rows") or [])})
        except Exception:
            pass
    return out


def _render_question_table(tbl_data: Dict[str, Any], max_w: float, st: Dict[str, ParagraphStyle]) -> Optional[Table]:
    hdrs = [h for h in (tbl_data.get("headers") or [])]
    rows = [r for r in (tbl_data.get("rows") or []) if isinstance(r, (list, tuple)) and r]
    if not rows:
        return None
    n_cols = max(len(hdrs), max(len(r) for r in rows))
    if n_cols <= 0:
        return None
    cw = max_w / float(n_cols)
    t_rows: List[List[Any]] = []
    has_hdr = any(str(h or "").strip() for h in hdrs)
    if has_hdr:
        t_rows.append([Paragraph(_format_pdf_math_text(h), st["tbl_hdr"]) for h in (hdrs + [""] * (n_cols - len(hdrs)))[:n_cols]])
    for r in rows:
        padded = list(r) + [""] * (n_cols - len(r))
        t_rows.append([Paragraph(_format_pdf_math_text(c), st["tbl_cell"]) for c in padded[:n_cols]])
    tbl = Table(t_rows, colWidths=[cw] * n_cols, repeatRows=1 if has_hdr else 0, splitByRow=1)
    style_cmds = [
        ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#94a3b8")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 2),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
        ("LEFTPADDING", (0, 0), (-1, -1), 3),
        ("RIGHTPADDING", (0, 0), (-1, -1), 3),
    ]
    if has_hdr:
        style_cmds.append(("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e2e8f0")))
    tbl.setStyle(TableStyle(style_cmds))
    return tbl


def _option_letter(raw_key: Any, idx: int = 1) -> str:
    s = str(raw_key if raw_key is not None else "").strip().upper().strip("()[]{}.:- ")
    if s.isdigit():
        num = int(s)
        if 1 <= num <= 26:
            return chr(64 + num)
    if s:
        return s[:8]
    return chr(64 + idx) if 1 <= idx <= 26 else f"OPT{idx}"


def _format_answer_letters(raw_ans: Any) -> str:
    if raw_ans is None or str(raw_ans).strip() == "":
        return "-"
    parts = [p.strip() for p in str(raw_ans).split(",") if p.strip()]
    if not parts:
        return "-"
    return ",".join(_option_letter(p) for p in parts)


def _choose_column_count(questions: List[Dict[str, Any]], requested: str | int = "auto") -> int:
    if isinstance(requested, int) and requested in (1, 2, 3, 4):
        return requested
    rs = str(requested or "auto").strip().lower()
    if rs in ("1", "2", "3", "4"):
        return int(rs)
    if not questions:
        return 2
    lengths = [len((q.get("question_text_en") or "") + (q.get("question_text_hi") or "")) for q in questions]
    avg_len = sum(lengths) / max(1, len(lengths))
    has_long = any(l > 260 for l in lengths)
    if has_long or avg_len > 220:
        return 1
    if avg_len < 75:
        return 3
    return 2


def _make_styles(reg_font: str, bold_font: str) -> Dict[str, ParagraphStyle]:
    return {
        "title": ParagraphStyle("QPTitle", fontName=bold_font, fontSize=12.5, leading=15.5, alignment=0, textColor=colors.HexColor("#0f172a")),
        "sub": ParagraphStyle("QPSub", fontName=reg_font, fontSize=8.3, leading=10.8, alignment=0, textColor=colors.HexColor("#475569")),
        "title_c": ParagraphStyle("QPTitleC", fontName=bold_font, fontSize=12.5, leading=15.5, alignment=1, textColor=colors.HexColor("#0f172a")),
        "sub_c": ParagraphStyle("QPSubC", fontName=reg_font, fontSize=8.3, leading=10.8, alignment=1, textColor=colors.HexColor("#475569")),
        "meta": ParagraphStyle("QPMeta", fontName=bold_font, fontSize=8.0, leading=10.2, textColor=colors.HexColor("#1e293b")),
        "q": ParagraphStyle("QPQ", fontName=bold_font, fontSize=8.4, leading=11.0, spaceAfter=1.8, textColor=colors.HexColor("#0f172a")),
        "q_split": ParagraphStyle("QPQSplit", fontName=bold_font, fontSize=8.4, leading=11.0, spaceAfter=1.8, keepWithNext=True, textColor=colors.HexColor("#0f172a")),
        "opt": ParagraphStyle("QPOpt", fontName=reg_font, fontSize=8.0, leading=10.3, leftIndent=8, textColor=colors.HexColor("#1e293b")),
        "ans": ParagraphStyle("QPAns", fontName=reg_font, fontSize=8.0, leading=10.6, textColor=colors.HexColor("#0f172a")),
        "ans_bold": ParagraphStyle("QPAnsB", fontName=bold_font, fontSize=8.0, leading=10.6, textColor=colors.HexColor("#0f172a"), keepWithNext=True),
        "tbl_hdr": ParagraphStyle("QPTblH", fontName=bold_font, fontSize=7.2, leading=9.0, textColor=colors.HexColor("#0f172a")),
        "tbl_cell": ParagraphStyle("QPTblC", fontName=reg_font, fontSize=7.2, leading=9.0, textColor=colors.HexColor("#1e293b")),
        "ak_hdr": ParagraphStyle("QPAKHdr", fontName=bold_font, fontSize=7.4, leading=9.2, alignment=1, textColor=colors.white),
        "ak_sub": ParagraphStyle("QPAKSub", fontName=bold_font, fontSize=7.0, leading=8.8, alignment=1, textColor=colors.white),
        "ak_q": ParagraphStyle("QPAKQ", fontName=bold_font, fontSize=7.6, leading=9.4, alignment=1, textColor=colors.HexColor("#0f172a")),
        "ak_a": ParagraphStyle("QPAKA", fontName=bold_font, fontSize=7.8, leading=9.6, alignment=1, textColor=colors.HexColor("#0f172a")),
        "sec_lbl": ParagraphStyle("QPSecLbl", fontName=bold_font, fontSize=9.5, leading=12, spaceBefore=6, spaceAfter=4, keepWithNext=True, textColor=colors.HexColor("#0f172a")),
    }


def _question_text_for_mode(q: Dict[str, Any], mode: str) -> str:
    en = _clean_ai_markers(q.get("question_text_en") or "")
    hi = _clean_ai_markers(q.get("question_text_hi") or "")
    if mode == "hi":
        return hi or en
    if mode == "en":
        return en or hi
    if en and hi and en != hi:
        return f"{en}\n{hi}"
    return en or hi


def _option_text_for_mode(o: Dict[str, Any], mode: str) -> str:
    en = _clean_ai_markers(o.get("text_en") or o.get("option_text_en") or "")
    hi = _clean_ai_markers(o.get("text_hi") or o.get("option_text_hi") or "")
    if mode == "hi":
        return hi or en
    if mode == "en":
        return en or hi
    if en and hi and en != hi:
        return f"{en} / {hi}"
    return en or hi


def _build_column_answer_key_bands(
    questions: List[Dict[str, Any]],
    usable_w: float,
    st: Dict[str, ParagraphStyle],
    *,
    rows_per_col: int = 10,
    cols_per_band: int = 5,
) -> List[Any]:
    per_col = max(5, min(25, int(rows_per_col or 10)))
    per_band = max(1, min(6, int(cols_per_band or 5)))
    entries: List[tuple[str, str]] = []
    for idx, q in enumerate(questions, start=1):
        qn = str(q.get("question_number") or idx)
        ans = _format_answer_letters(q.get("correct_answer"))
        entries.append((qn, ans))

    col_chunks = [entries[i : i + per_col] for i in range(0, len(entries), per_col)]
    col_gap = 3.5 * mm
    single_col_w = (usable_w - col_gap * (per_band - 1)) / per_band

    flowables: List[Any] = []
    for b_start in range(0, len(col_chunks), per_band):
        band_chunks = col_chunks[b_start : b_start + per_band]
        row_cells: List[Any] = []
        col_widths: List[float] = []
        for ci, chunk in enumerate(band_chunks):
            lbl = f"Q {chunk[0][0]}–{chunk[-1][0]}"
            sub_rows: List[List[Any]] = [
                [Paragraph(safe_pdf_text(lbl), st["ak_hdr"]), ""],
                [Paragraph(safe_pdf_text("Q"), st["ak_sub"]), Paragraph(safe_pdf_text("Ans"), st["ak_sub"])],
            ]
            for qn, ans in chunk:
                sub_rows.append([
                    Paragraph(safe_pdf_text(qn), st["ak_q"]),
                    Paragraph(safe_pdf_text(ans), st["ak_a"]),
                ])
            sub_tbl = Table(sub_rows, colWidths=[single_col_w * 0.42, single_col_w * 0.58], repeatRows=0)
            sub_tbl.setStyle(TableStyle([
                ("SPAN", (0, 0), (1, 0)),
                ("BACKGROUND", (0, 0), (1, 0), colors.HexColor("#0f172a")),
                ("BACKGROUND", (0, 1), (1, 1), colors.HexColor("#334155")),
                ("BACKGROUND", (0, 2), (0, -1), colors.HexColor("#f8fafc")),
                ("ROWBACKGROUNDS", (1, 2), (1, -1), [colors.white, colors.HexColor("#f1f5f9")]),
                ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#94a3b8")),
                ("TOPPADDING", (0, 0), (-1, -1), 2.2),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 2.2),
                ("LEFTPADDING", (0, 0), (-1, -1), 2),
                ("RIGHTPADDING", (0, 0), (-1, -1), 2),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ]))
            row_cells.append(sub_tbl)
            col_widths.append(single_col_w)
            if ci < per_band - 1:
                row_cells.append("")
                col_widths.append(col_gap)
        while len(row_cells) < per_band * 2 - 1:
            row_cells.append("")
            col_widths.append(single_col_w)
            if len(row_cells) < per_band * 2 - 1:
                row_cells.append("")
                col_widths.append(col_gap)
        band_tbl = Table([row_cells], colWidths=col_widths)
        band_tbl.setStyle(TableStyle([
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 0),
            ("RIGHTPADDING", (0, 0), (-1, -1), 0),
            ("TOPPADDING", (0, 0), (-1, -1), 0),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
        ]))
        flowables.append(KeepTogether([band_tbl, Spacer(1, 4.5 * mm)]))
    return flowables


def generate_question_paper_pdf(
    exam: Dict[str, Any],
    *,
    institute_name: str = "Coaching Management Portal",
    logo_path: Optional[str] = None,
    language_mode: str = "both",
    columns: str | int = "auto",
    split_questions: bool = True,
    answer_key_rows: int = 10,
    include_answer_key: bool = False,
    allow_answer_key: bool = False,
) -> bytes:
    """
    Build a printable A4 question paper PDF and return raw PDF bytes.

    Security invariant: `include_answer_key` is ONLY honored when `allow_answer_key=True`.
    """
    mode = language_mode if language_mode in ("en", "hi", "both") else "both"
    show_key = bool(include_answer_key and allow_answer_key)
    questions = list(exam.get("questions") or [])
    num_cols = _choose_column_count(questions, columns)

    reg_font, bold_font, _ = get_font_names()
    st = _make_styles(reg_font, bold_font)

    # Resolve institute logo gracefully
    eff_logo = logo_path if (logo_path and os.path.isfile(logo_path)) else None
    if not eff_logo:
        cand = os.path.join(os.getcwd(), "app", "static", "image", "logo.jpg")
        if os.path.isfile(cand):
            eff_logo = cand

    page_w, page_h = A4
    margin_x = 10 * mm
    margin_top = 11 * mm
    margin_bot = 12 * mm
    usable_w = page_w - 2 * margin_x
    usable_h = page_h - margin_top - margin_bot
    gap = 4.5 * mm
    col_w = (usable_w - gap * (num_cols - 1)) / num_cols

    def _draw_footer(canvas, doc):
        canvas.saveState()
        canvas.setFont(reg_font, 7.5)
        canvas.setFillColor(colors.HexColor("#64748b"))
        canvas.drawString(margin_x, 7 * mm, f"{institute_name} — {str(exam.get('title') or '')[:60]}")
        canvas.drawRightString(page_w - margin_x, 7 * mm, f"Page {doc.page}")
        canvas.restoreState()

    def _draw_col_rules(canvas, doc):
        _draw_footer(canvas, doc)
        if num_cols > 1:
            canvas.saveState()
            canvas.setStrokeColor(colors.HexColor("#cbd5e1"))
            canvas.setLineWidth(0.45)
            top_y = page_h - margin_top
            if doc.page == 1:
                top_y = margin_bot + p1_col_h
            for i in range(1, num_cols):
                rx = margin_x + i * col_w + (i - 0.5) * gap
                canvas.line(rx, margin_bot, rx, top_y)
            canvas.restoreState()

    # Header Banner (with Institute Logo when available)
    header_items: List[Any] = []
    title_block = [
        Paragraph(_format_pdf_math_text(institute_name), st["title"] if eff_logo else st["title_c"]),
        Paragraph(_format_pdf_math_text(exam.get("title") or "Examination Question Paper"), st["sub"] if eff_logo else st["sub_c"]),
    ]
    if eff_logo:
        logo_img = _build_pdf_image(eff_logo, 14 * mm, 14 * mm)
        if logo_img is not None:
            banner = Table([[logo_img, title_block]], colWidths=[17 * mm, usable_w - 17 * mm])
            banner.setStyle(TableStyle([
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                ("TOPPADDING", (0, 0), (-1, -1), 0),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
            ]))
            header_items.append(banner)
        else:
            header_items.extend(title_block)
    else:
        header_items.extend(title_block)
    header_items.append(Spacer(1, 2.2 * mm))

    meta_table = Table(
        [[
            Paragraph(safe_pdf_text(f"Category: {exam.get('category_name') or exam.get('category_code') or 'General'}"), st["meta"]),
            Paragraph(safe_pdf_text(f"Duration: {exam.get('duration_minutes') or 60} min"), st["meta"]),
            Paragraph(safe_pdf_text(f"Questions: {len(questions)}"), st["meta"]),
            Paragraph(safe_pdf_text(f"Max Marks: {exam.get('total_marks') or 100}"), st["meta"]),
        ]],
        colWidths=[usable_w * 0.34, usable_w * 0.22, usable_w * 0.20, usable_w * 0.24],
    )
    meta_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#f1f5f9")),
        ("BOX", (0, 0), (-1, -1), 0.6, colors.HexColor("#94a3b8")),
        ("TOPPADDING", (0, 0), (-1, -1), 3.5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5),
        ("LEFTPADDING", (0, 0), (-1, -1), 5),
    ]))
    header_items.append(meta_table)

    instr = exam.get("instructions_hi") if mode == "hi" else exam.get("instructions_en")
    if instr:
        header_items.append(Spacer(1, 1.8 * mm))
        header_items.append(Paragraph(_format_pdf_math_text(f"Instructions: {instr}"), st["sub"]))

    hdr_h = sum(it.wrap(usable_w, usable_h)[1] for it in header_items) + 4.5 * mm
    hdr_h = min(hdr_h, usable_h * 0.35)
    p1_col_h = max(usable_h - hdr_h, 80 * mm)

    buf = io.BytesIO()
    doc = BaseDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=margin_x,
        rightMargin=margin_x,
        topMargin=margin_top,
        bottomMargin=margin_bot,
        title=str(exam.get("title") or "Question Paper"),
    )

    single_frame = Frame(margin_x, margin_bot, usable_w, usable_h, leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0, id="single_full")
    p1_header_frame = Frame(
        margin_x,
        margin_bot + p1_col_h,
        usable_w,
        hdr_h,
        leftPadding=0,
        rightPadding=0,
        topPadding=0,
        bottomPadding=0,
        id="p1_header",
    )
    p1_multi_frames = [
        Frame(margin_x + i * (col_w + gap), margin_bot, col_w, p1_col_h, leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0, id=f"p1_col_{i}")
        for i in range(num_cols)
    ]
    multi_frames = [
        Frame(margin_x + i * (col_w + gap), margin_bot, col_w, usable_h, leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0, id=f"col_{i}")
        for i in range(num_cols)
    ]
    doc.addPageTemplates([
        PageTemplate(id="first_multi" if num_cols > 1 else "first_single", frames=[p1_header_frame, *p1_multi_frames] if num_cols > 1 else [single_frame], onPage=_draw_col_rules if num_cols > 1 else _draw_footer),
        PageTemplate(id="multi", frames=multi_frames, onPage=_draw_col_rules),
        PageTemplate(id="single", frames=[single_frame], onPage=_draw_footer),
    ])

    story: List[Any] = list(header_items)
    if num_cols > 1:
        story.append(NextPageTemplate("multi"))
        story.append(FrameBreak())
    else:
        story.append(Spacer(1, 3 * mm))

    for idx, q in enumerate(questions, start=1):
        qn = q.get("question_number") or idx
        block_items: List[Any] = []
        has_large_media = False

        passage = _clean_ai_markers(q.get("passage_text_hi") if mode == "hi" else q.get("passage_text") or "")
        if passage:
            if "|||" in passage:
                pp = passage.split("|||")
                passage = (pp[1] if (mode == "hi" and len(pp) > 1 and pp[1].strip()) else pp[0]).strip()
            block_items.append(Paragraph(f"<i>{_format_pdf_math_text(passage)}</i>", st["sub"]))
            if len(passage) > 350:
                has_large_media = True

        q_text_xml = _format_pdf_math_text(_question_text_for_mode(q, mode))
        q_style = st["q_split"] if (split_questions or has_large_media) else st["q"]
        block_items.append(Paragraph(safe_pdf_text(f"Q{qn}. ") + q_text_xml, q_style))

        # Render embedded tables
        for tbl_d in _extract_question_tables(q, mode):
            t_flow = _render_question_table(tbl_d, col_w - 2 * mm, st)
            if t_flow is not None:
                block_items.append(Spacer(1, 1.2 * mm))
                block_items.append(t_flow)
                block_items.append(Spacer(1, 1.2 * mm))
                has_large_media = True

        # Render embedded stem figures (safe local path only)
        seen_imgs: set[str] = set()
        raw_imgs: List[str] = []
        if q.get("image_url"):
            raw_imgs.append(str(q["image_url"]).strip())
        for fig in (q.get("figures") or []):
            if str(fig.get("figure_role") or "question").lower() in ("question", "stem", "diagram", "passage") and fig.get("image_url"):
                raw_imgs.append(str(fig["image_url"]).strip())
        for img_u in raw_imgs:
            if not img_u or img_u in seen_imgs:
                continue
            seen_imgs.add(img_u)
            local_p = _resolve_local_image_path(img_u)
            if local_p:
                im_flow = _build_pdf_image(local_p, col_w - 4 * mm, 42 * mm)
                if im_flow is not None:
                    block_items.append(Spacer(1, 1.2 * mm))
                    block_items.append(im_flow)
                    block_items.append(Spacer(1, 1.2 * mm))
                    has_large_media = True

        # Options
        for o_idx, o in enumerate(q.get("options") or [], start=1):
            ok = _option_letter(o.get("option_key"), o_idx)
            ot_xml = _format_pdf_math_text(_option_text_for_mode(o, mode))
            block_items.append(Paragraph(safe_pdf_text(f"({ok}) ") + ot_xml, st["opt"]))

        block_items.append(Spacer(1, 2.8 * mm))

        # Safe KeepTogether: avoid LayoutError on oversized media/table questions
        if not split_questions and not has_large_media:
            story.append(KeepTogether(block_items))
        else:
            story.extend(block_items)

    if show_key and questions:
        story.append(NextPageTemplate("single"))
        story.append(PageBreak())
        ak_rows_val = max(5, min(25, int(answer_key_rows or 10)))
        story.append(Paragraph(safe_pdf_text("ANSWER KEY (Authorized Staff Copy)"), st["title_c"]))
        story.append(Paragraph(safe_pdf_text(f"{len(questions)} Questions  •  Column-wise (1–{ak_rows_val}, {ak_rows_val + 1}–{ak_rows_val * 2}, …)"), st["sub_c"]))
        story.append(Spacer(1, 3.5 * mm))
        story.extend(_build_column_answer_key_bands(questions, usable_w, st, rows_per_col=ak_rows_val, cols_per_band=5))

        # Full, untruncated Explanations (table for concise entries, flowables for very long ones)
        exp_entries: List[tuple[str, str, str]] = []
        for idx, q in enumerate(questions, start=1):
            raw_exp = (q.get("explanation_hi") if mode == "hi" else q.get("explanation_en")) or q.get("explanation_en") or q.get("explanation_hi") or ""
            cleaned_exp = _clean_ai_markers(raw_exp)
            if cleaned_exp and cleaned_exp != "-":
                qn = str(q.get("question_number") or idx)
                ans = _format_answer_letters(q.get("correct_answer"))
                exp_entries.append((qn, ans, cleaned_exp))

        if exp_entries:
            story.append(Paragraph(safe_pdf_text("EXPLANATIONS"), st["sec_lbl"]))
            hdr_left = ParagraphStyle("QPExpHdrL", parent=st["ak_sub"], alignment=0, fontSize=7.8, leading=9.8)
            short_rows: List[List[Any]] = []
            long_items: List[tuple[str, str, str]] = []
            for qn, ans, txt in exp_entries:
                if len(txt) > 800:
                    long_items.append((qn, ans, txt))
                else:
                    short_rows.append([
                        Paragraph(safe_pdf_text(qn), st["ans"]),
                        Paragraph(safe_pdf_text(ans), st["ans"]),
                        Paragraph(_format_pdf_math_text(txt), st["ans"]),
                    ])
            if short_rows:
                hdr_row = [[Paragraph(safe_pdf_text("Q#"), st["ak_sub"]), Paragraph(safe_pdf_text("Ans"), st["ak_sub"]), Paragraph(safe_pdf_text("Explanation"), hdr_left)]]
                exp_tbl = Table(hdr_row + short_rows, colWidths=[14 * mm, 16 * mm, usable_w - 30 * mm], repeatRows=1, splitByRow=1)
                exp_tbl.setStyle(TableStyle([
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0f172a")),
                    ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                    ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#cbd5e1")),
                    ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("TOPPADDING", (0, 0), (-1, -1), 2.5),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5),
                ]))
                story.append(exp_tbl)
            for qn, ans, txt in long_items:
                story.append(Spacer(1, 2.5 * mm))
                story.append(Paragraph(safe_pdf_text(f"Q{qn} (Ans: {ans}):"), st["ans_bold"]))
                story.append(Paragraph(_format_pdf_math_text(txt), st["ans"]))

    doc.build(story)
    return buf.getvalue()
