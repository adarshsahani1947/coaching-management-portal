"""
Adaptive Printable Question Paper PDF Generator (`exam_system/exports/paper_pdf.py`).

Features:
  - Supports Hindi-only (`hi`), English-only (`en`), and Bilingual (`both`).
  - Adaptive 1, 2, 3, or 4 column A4 layout (automatically falling back to 1-column
    for long/mathematical questions when `columns="auto"`).
  - Never splits a question stem from its options (`KeepTogether`).
  - Uses ReportLab Unicode fonts (`mangal.ttf` / system Devanagari TTF discovery).
  - Student papers NEVER include `correct_answer` or explanations.
  - Authorized Admin/Teacher requests may optionally append an Answer Key page.
"""

from __future__ import annotations

import io
from typing import Any, Dict, List

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import (
    BaseDocTemplate,
    Frame,
    FrameBreak,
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


def _option_letter(raw_key: Any, idx: int = 1) -> str:
    """Normalize option keys to uppercase letters (A, B, C, D...); converts numeric 1..26 -> A..Z."""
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
        "title": ParagraphStyle("QPTitle", fontName=bold_font, fontSize=13, leading=16, alignment=1, textColor=colors.HexColor("#0f172a")),
        "sub": ParagraphStyle("QPSub", fontName=reg_font, fontSize=8.5, leading=11, alignment=1, textColor=colors.HexColor("#475569")),
        "meta": ParagraphStyle("QPMeta", fontName=bold_font, fontSize=8.2, leading=10.5, textColor=colors.HexColor("#1e293b")),
        "q": ParagraphStyle("QPQ", fontName=bold_font, fontSize=8.5, leading=11.2, spaceAfter=1.8, textColor=colors.HexColor("#0f172a")),
        "q_split": ParagraphStyle("QPQSplit", fontName=bold_font, fontSize=8.5, leading=11.2, spaceAfter=1.8, keepWithNext=True, textColor=colors.HexColor("#0f172a")),
        "opt": ParagraphStyle("QPOpt", fontName=reg_font, fontSize=8.1, leading=10.5, leftIndent=8, textColor=colors.HexColor("#1e293b")),
        "ans": ParagraphStyle("QPAns", fontName=reg_font, fontSize=8.0, leading=10.2, textColor=colors.HexColor("#0f172a")),
        "ak_hdr": ParagraphStyle("QPAKHdr", fontName=bold_font, fontSize=7.4, leading=9.2, alignment=1, textColor=colors.white),
        "ak_sub": ParagraphStyle("QPAKSub", fontName=bold_font, fontSize=7.0, leading=8.8, alignment=1, textColor=colors.white),
        "ak_q": ParagraphStyle("QPAKQ", fontName=bold_font, fontSize=7.6, leading=9.4, alignment=1, textColor=colors.HexColor("#0f172a")),
        "ak_a": ParagraphStyle("QPAKA", fontName=bold_font, fontSize=7.8, leading=9.6, alignment=1, textColor=colors.HexColor("#0f172a")),
        "sec_lbl": ParagraphStyle("QPSecLbl", fontName=bold_font, fontSize=9.5, leading=12, spaceBefore=6, spaceAfter=4, textColor=colors.HexColor("#0f172a")),
    }


def _question_text_for_mode(q: Dict[str, Any], mode: str) -> str:
    en = (q.get("question_text_en") or "").strip()
    hi = (q.get("question_text_hi") or "").strip()
    if mode == "hi":
        return hi or en
    if mode == "en":
        return en or hi
    if en and hi and en != hi:
        return f"{en}\n{hi}"
    return en or hi


def _option_text_for_mode(o: Dict[str, Any], mode: str) -> str:
    en = (o.get("text_en") or "").strip()
    hi = (o.get("text_hi") or "").strip()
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
    """Render Answer Key column-wise (1-10 in col 1, 11-20 in col 2, 21-30 in col 3, ...)."""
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
    language_mode: str = "both",
    columns: str | int = "auto",
    split_questions: bool = True,
    answer_key_rows: int = 10,
    include_answer_key: bool = False,
    allow_answer_key: bool = False,
) -> bytes:
    """
    Build a printable A4 question paper PDF and return raw PDF bytes.

    Features:
      - 1-column / 2-column / auto layout starting immediately below the page-1 header.
      - `split_questions=True` lets the last question in a column split cleanly between options
        (keeping stem + first option together via `keepWithNext`) to fill the whole page.
      - Column-wise Answer Key (1-10 in column 1, 11-20 in column 2, ...).

    Security invariant: `include_answer_key` is ONLY honored when `allow_answer_key=True`
    (verified Admin/Teacher role on the server).
    """
    mode = language_mode if language_mode in ("en", "hi", "both") else "both"
    show_key = bool(include_answer_key and allow_answer_key)
    questions = list(exam.get("questions") or [])
    num_cols = _choose_column_count(questions, columns)

    reg_font, bold_font, _ = get_font_names()
    st = _make_styles(reg_font, bold_font)

    page_w, page_h = A4
    margin_x = 10 * mm
    margin_top = 11 * mm
    margin_bot = 12 * mm
    usable_w = page_w - 2 * margin_x
    usable_h = page_h - margin_top - margin_bot
    gap = 4.5 * mm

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
            cw = (usable_w - gap * (num_cols - 1)) / num_cols
            top_y = page_h - margin_top
            if doc.page == 1:
                top_y = margin_bot + p1_col_h
            for i in range(1, num_cols):
                rx = margin_x + i * cw + (i - 0.5) * gap
                canvas.line(rx, margin_bot, rx, top_y)
            canvas.restoreState()

    # Build header flowables first so we can measure exact height for page-1 multi-column frames
    header_items: List[Any] = [
        Paragraph(safe_pdf_text(institute_name), st["title"]),
        Paragraph(safe_pdf_text(exam.get("title") or "Examination Question Paper"), st["sub"]),
        Spacer(1, 2.5 * mm),
    ]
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
        header_items.append(Paragraph(safe_pdf_text(f"Instructions: {instr}"), st["sub"]))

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

    col_w = (usable_w - gap * (num_cols - 1)) / num_cols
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
        Frame(
            margin_x + i * (col_w + gap),
            margin_bot,
            col_w,
            p1_col_h,
            leftPadding=0,
            rightPadding=0,
            topPadding=0,
            bottomPadding=0,
            id=f"p1_col_{i}",
        )
        for i in range(num_cols)
    ]
    multi_frames = [
        Frame(
            margin_x + i * (col_w + gap),
            margin_bot,
            col_w,
            usable_h,
            leftPadding=0,
            rightPadding=0,
            topPadding=0,
            bottomPadding=0,
            id=f"col_{i}",
        )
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
        q_text = _question_text_for_mode(q, mode).replace("\n", "<br/>")
        q_style = st["q_split"] if split_questions else st["q"]
        q_para = Paragraph(safe_pdf_text(f"Q{qn}. ") + safe_pdf_text(q_text).replace("&lt;br/&gt;", "<br/>"), q_style)
        opt_paras: List[Any] = []
        for o_idx, o in enumerate(q.get("options") or [], start=1):
            ok = _option_letter(o.get("option_key"), o_idx)
            ot = _option_text_for_mode(o, mode)
            opt_paras.append(Paragraph(safe_pdf_text(f"({ok}) {ot}"), st["opt"]))
        if split_questions:
            story.append(q_para)
            story.extend(opt_paras)
            story.append(Spacer(1, 2.6 * mm))
        else:
            story.append(KeepTogether([q_para, *opt_paras, Spacer(1, 3.0 * mm)]))

    if show_key and questions:
        story.append(NextPageTemplate("single"))
        story.append(PageBreak())
        ak_rows_val = max(5, min(25, int(answer_key_rows or 10)))
        story.append(Paragraph(safe_pdf_text("ANSWER KEY (Authorized Staff Copy)"), st["title"]))
        story.append(Paragraph(safe_pdf_text(f"{len(questions)} Questions  •  Column-wise (1–{ak_rows_val}, {ak_rows_val + 1}–{ak_rows_val * 2}, …)"), st["sub"]))
        story.append(Spacer(1, 3.5 * mm))
        story.extend(_build_column_answer_key_bands(questions, usable_w, st, rows_per_col=ak_rows_val, cols_per_band=5))

        # Explanations table below the column-wise answer key when explanations exist
        exp_rows = []
        for idx, q in enumerate(questions, start=1):
            exp = ((q.get("explanation_hi") if mode == "hi" else q.get("explanation_en")) or q.get("explanation_en") or q.get("explanation_hi") or "").strip()
            if exp and exp != "-":
                qn = q.get("question_number") or idx
                ans = _format_answer_letters(q.get("correct_answer"))
                exp_rows.append([
                    Paragraph(safe_pdf_text(str(qn)), st["ans"]),
                    Paragraph(safe_pdf_text(ans), st["ans"]),
                    Paragraph(safe_pdf_text(exp[:280]), st["ans"]),
                ])
        if exp_rows:
            story.append(Paragraph(safe_pdf_text("EXPLANATIONS"), st["sec_lbl"]))
            hdr_left = ParagraphStyle("QPExpHdrL", parent=st["ak_sub"], alignment=0, fontSize=7.8, leading=9.8)
            hdr_row = [[Paragraph(safe_pdf_text("Q#"), st["ak_sub"]), Paragraph(safe_pdf_text("Ans"), st["ak_sub"]), Paragraph(safe_pdf_text("Explanation"), hdr_left)]]
            exp_tbl = Table(hdr_row + exp_rows, colWidths=[14 * mm, 16 * mm, usable_w - 30 * mm], repeatRows=1)
            exp_tbl.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0f172a")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#cbd5e1")),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
                ("TOPPADDING", (0, 0), (-1, -1), 2.5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5),
            ]))
            story.append(exp_tbl)

    doc.build(story)
    return buf.getvalue()
