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
from typing import Any, Dict, List, Optional

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import (
    BaseDocTemplate,
    Frame,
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
        "meta": ParagraphStyle("QPMeta", fontName=bold_font, fontSize=8.5, leading=11, textColor=colors.HexColor("#1e293b")),
        "q": ParagraphStyle("QPQ", fontName=bold_font, fontSize=8.7, leading=11.5, spaceAfter=2, textColor=colors.HexColor("#0f172a")),
        "opt": ParagraphStyle("QPOpt", fontName=reg_font, fontSize=8.3, leading=10.8, leftIndent=8, textColor=colors.HexColor("#1e293b")),
        "ans": ParagraphStyle("QPAns", fontName=reg_font, fontSize=8.2, leading=10.8, textColor=colors.HexColor("#0f172a")),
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


def generate_question_paper_pdf(
    exam: Dict[str, Any],
    *,
    institute_name: str = "AS Institute",
    language_mode: str = "both",
    columns: str | int = "auto",
    include_answer_key: bool = False,
    allow_answer_key: bool = False,
) -> bytes:
    """
    Build a printable A4 question paper PDF and return raw PDF bytes.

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
    margin_x = 12 * mm
    margin_top = 14 * mm
    margin_bot = 14 * mm
    usable_w = page_w - 2 * margin_x
    usable_h = page_h - margin_top - margin_bot
    gap = 4.5 * mm

    def _draw_footer(canvas, doc):
        canvas.saveState()
        canvas.setFont(reg_font, 7.5)
        canvas.setFillColor(colors.HexColor("#64748b"))
        canvas.drawString(margin_x, 8 * mm, f"{institute_name} — {str(exam.get('title') or '')[:60]}")
        canvas.drawRightString(page_w - margin_x, 8 * mm, f"Page {doc.page}")
        canvas.restoreState()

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

    # Full-width first frame for header + instructions, then multi-column frames
    col_w = (usable_w - gap * (num_cols - 1)) / num_cols
    header_frame = Frame(margin_x, margin_bot, usable_w, usable_h, leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0, id="header_full")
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
        PageTemplate(id="single", frames=[header_frame], onPage=_draw_footer),
        PageTemplate(id="multi", frames=multi_frames, onPage=_draw_footer),
    ])

    story: List[Any] = [
        Paragraph(safe_pdf_text(institute_name), st["title"]),
        Paragraph(safe_pdf_text(exam.get("title") or "Examination Question Paper"), st["sub"]),
        Spacer(1, 3 * mm),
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
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("LEFTPADDING", (0, 0), (-1, -1), 5),
    ]))
    story.append(meta_table)

    instr = exam.get("instructions_hi") if mode == "hi" else exam.get("instructions_en")
    if instr:
        story.append(Spacer(1, 2 * mm))
        story.append(Paragraph(safe_pdf_text(f"Instructions: {instr}"), st["sub"]))

    story.append(Spacer(1, 4 * mm))
    if num_cols > 1:
        story.append(NextPageTemplate("multi"))

    for idx, q in enumerate(questions, start=1):
        qn = q.get("question_number") or idx
        q_text = _question_text_for_mode(q, mode).replace("\n", "<br/>")
        block: List[Any] = [
            Paragraph(safe_pdf_text(f"Q{qn}. ") + safe_pdf_text(q_text).replace("&lt;br/&gt;", "<br/>"), st["q"]),
        ]
        for o in q.get("options") or []:
            ok = str(o.get("option_key") or "").strip().upper()
            ot = _option_text_for_mode(o, mode)
            block.append(Paragraph(safe_pdf_text(f"({ok}) {ot}"), st["opt"]))
        block.append(Spacer(1, 3.2 * mm))
        story.append(KeepTogether(block))

    if show_key and questions:
        story.append(NextPageTemplate("single"))
        story.append(PageBreak())
        story.append(Paragraph(safe_pdf_text("ANSWER KEY & EXPLANATIONS (Authorized Staff Copy)"), st["title"]))
        story.append(Spacer(1, 3 * mm))
        rows = [[Paragraph(safe_pdf_text("Q#"), st["meta"]), Paragraph(safe_pdf_text("Ans"), st["meta"]), Paragraph(safe_pdf_text("Explanation"), st["meta"])]]
        for idx, q in enumerate(questions, start=1):
            qn = q.get("question_number") or idx
            ans = str(q.get("correct_answer") or "-").upper()
            exp = (q.get("explanation_hi") if mode == "hi" else q.get("explanation_en")) or q.get("explanation_en") or q.get("explanation_hi") or "-"
            rows.append([
                Paragraph(safe_pdf_text(str(qn)), st["ans"]),
                Paragraph(safe_pdf_text(ans), st["ans"]),
                Paragraph(safe_pdf_text(exp[:260]), st["ans"]),
            ])
        key_tbl = Table(rows, colWidths=[16 * mm, 18 * mm, usable_w - 34 * mm], repeatRows=1)
        key_tbl.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0f172a")),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#cbd5e1")),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
            ("TOPPADDING", (0, 0), (-1, -1), 3),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ]))
        story.append(key_tbl)

    doc.build(story)
    return buf.getvalue()
