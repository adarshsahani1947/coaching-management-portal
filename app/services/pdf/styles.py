"""
AS Institute Portal — ReportLab Typography, Unicode Hindi/English Fonts & Chrome
(`app/services/pdf/styles.py`)
"""

from __future__ import annotations

import os
from datetime import datetime
from typing import Any, Dict, Optional, Tuple

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle, StyleSheet1, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import BaseDocTemplate, Frame, PageTemplate

PDF_COLORS = {
    "primary": colors.HexColor("#0284c7"),
    "primary_dark": colors.HexColor("#0c4a6e"),
    "primary_mid": colors.HexColor("#0369a1"),
    "primary_soft": colors.HexColor("#e0f2fe"),
    "bg_tint": colors.HexColor("#f0f9ff"),
    "secondary": colors.HexColor("#0f766e"),
    "border": colors.HexColor("#bae6fd"),
    "border_subtle": colors.HexColor("#cbd5e1"),
    "text": colors.HexColor("#0f172a"),
    "muted": colors.HexColor("#475569"),
    "success": colors.HexColor("#15803d"),
    "success_bg": colors.HexColor("#dcfce7"),
    "danger": colors.HexColor("#b91c1c"),
    "danger_bg": colors.HexColor("#fee2e2"),
    "warning": colors.HexColor("#b45309"),
    "warning_bg": colors.HexColor("#fef3c7"),
    "office_navy": colors.HexColor("#0f172a"),
    "office_gold": colors.HexColor("#f59e0b"),
    "white": colors.white,
    "zebra": colors.HexColor("#f8fafc"),
}

_FONT_REGISTERED = False
_FONT_REGULAR = "Helvetica"
_FONT_BOLD = "Helvetica-Bold"
_FONT_HAS_DEVANAGARI = False
_FONT_HAS_RUPEE = False

_PROJECT_FONTS_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "static", "fonts")

# Entries: (reg_path, bold_path, is_deva, reg_subfont, bold_subfont)
_UNICODE_FONT_CANDIDATES: Tuple[Tuple[str, str, bool, Optional[int], Optional[int]], ...] = (
    # Optional bundled project fonts (ideal for PythonAnywhere / zero-system-font hosts)
    (os.path.join(_PROJECT_FONTS_DIR, "NotoSansDevanagari-Regular.ttf"), os.path.join(_PROJECT_FONTS_DIR, "NotoSansDevanagari-Bold.ttf"), True, None, None),
    (os.path.join(_PROJECT_FONTS_DIR, "DejaVuSans.ttf"), os.path.join(_PROJECT_FONTS_DIR, "DejaVuSans-Bold.ttf"), False, None, None),
    # Linux / PythonAnywhere system fonts
    ("/usr/share/fonts/truetype/noto/NotoSansDevanagari-Regular.ttf", "/usr/share/fonts/truetype/noto/NotoSansDevanagari-Bold.ttf", True, None, None),
    ("/usr/share/fonts/truetype/freefont/FreeSans.ttf", "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf", True, None, None),
    ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", False, None, None),
    # Windows Hindi/Devanagari + Latin + ₹/→ pairs
    (r"C:\Windows\Fonts\Nirmala.ttc", r"C:\Windows\Fonts\Nirmala.ttc", True, 0, 1),
    (r"C:\Windows\Fonts\mangal.ttf", r"C:\Windows\Fonts\mangalb.ttf", True, None, None),
    (r"C:\Windows\Fonts\utsaah.ttf", r"C:\Windows\Fonts\utsaahb.ttf", True, None, None),
    (r"C:\Windows\Fonts\kokila.ttf", r"C:\Windows\Fonts\kokilab.ttf", True, None, None),
    (r"C:\Windows\Fonts\arial.ttf", r"C:\Windows\Fonts\arialbd.ttf", False, None, None),
)


def _make_ttfont(font_name: str, path: str, subfont_index: Optional[int] = None) -> TTFont:
    if subfont_index is not None:
        return TTFont(font_name, path, subfontIndex=subfont_index)
    return TTFont(font_name, path)


def register_unicode_fonts() -> Tuple[str, str, bool]:
    """Register Unicode TTF/TTC fonts (preferring Devanagari-capable fonts for Hindi + English + ₹/→)."""
    global _FONT_REGISTERED, _FONT_REGULAR, _FONT_BOLD, _FONT_HAS_DEVANAGARI, _FONT_HAS_RUPEE
    if _FONT_REGISTERED:
        return _FONT_REGULAR, _FONT_BOLD, _FONT_HAS_DEVANAGARI

    for reg_path, bold_path, is_deva, reg_idx, bold_idx in _UNICODE_FONT_CANDIDATES:
        if os.path.isfile(reg_path):
            try:
                pdfmetrics.registerFont(_make_ttfont("ASUnicode", reg_path, reg_idx))
                if os.path.isfile(bold_path) and (bold_path != reg_path or bold_idx is not None):
                    try:
                        pdfmetrics.registerFont(_make_ttfont("ASUnicodeBold", bold_path, bold_idx))
                        _FONT_BOLD = "ASUnicodeBold"
                    except Exception:
                        _FONT_BOLD = "ASUnicode"
                else:
                    _FONT_BOLD = "ASUnicode"
                _FONT_REGULAR = "ASUnicode"
                _FONT_HAS_DEVANAGARI = is_deva
                _FONT_HAS_RUPEE = True
                pdfmetrics.registerFontFamily(
                    "ASUnicode",
                    normal=_FONT_REGULAR,
                    bold=_FONT_BOLD,
                    italic=_FONT_REGULAR,
                    boldItalic=_FONT_BOLD,
                )
                break
            except Exception:
                continue

    _FONT_REGISTERED = True
    return _FONT_REGULAR, _FONT_BOLD, _FONT_HAS_DEVANAGARI


def font_supports_rupee() -> bool:
    register_unicode_fonts()
    return _FONT_HAS_RUPEE


def get_font_names() -> Tuple[str, str, bool]:
    return register_unicode_fonts()


def get_pdf_styles() -> StyleSheet1:
    reg, bold, _ = register_unicode_fonts()
    styles = getSampleStyleSheet()
    custom = [
        ParagraphStyle("ASTitle", parent=styles["Title"], fontName=bold, fontSize=16, leading=20, textColor=PDF_COLORS["primary_dark"], alignment=TA_LEFT, spaceAfter=2),
        ParagraphStyle("ASDocType", parent=styles["Heading2"], fontName=bold, fontSize=12, leading=15, textColor=PDF_COLORS["primary_mid"], alignment=TA_LEFT, spaceBefore=6, spaceAfter=4),
        ParagraphStyle("ASSection", parent=styles["Heading3"], fontName=bold, fontSize=10, leading=13, textColor=PDF_COLORS["primary_dark"], spaceBefore=8, spaceAfter=3),
        ParagraphStyle("ASBody", parent=styles["Normal"], fontName=reg, fontSize=8.5, leading=12, textColor=PDF_COLORS["text"]),
        ParagraphStyle("ASBodyBold", parent=styles["Normal"], fontName=bold, fontSize=8.5, leading=12, textColor=PDF_COLORS["text"]),
        ParagraphStyle("ASMuted", parent=styles["Normal"], fontName=reg, fontSize=7.5, leading=10, textColor=PDF_COLORS["muted"]),
        ParagraphStyle("ASCell", parent=styles["Normal"], fontName=reg, fontSize=7.8, leading=10.5, textColor=PDF_COLORS["text"]),
        ParagraphStyle("ASCellBold", parent=styles["Normal"], fontName=bold, fontSize=7.8, leading=10.5, textColor=PDF_COLORS["text"]),
        ParagraphStyle("ASCellHead", parent=styles["Normal"], fontName=bold, fontSize=7.8, leading=10, textColor=PDF_COLORS["white"], alignment=TA_LEFT),
        ParagraphStyle("ASCellRight", parent=styles["Normal"], fontName=reg, fontSize=7.8, leading=10.5, textColor=PDF_COLORS["text"], alignment=TA_RIGHT),
        ParagraphStyle("ASCenter", parent=styles["Normal"], fontName=reg, fontSize=8.5, leading=12, textColor=PDF_COLORS["text"], alignment=TA_CENTER),
        ParagraphStyle("ASCenterBold", parent=styles["Normal"], fontName=bold, fontSize=11, leading=15, textColor=PDF_COLORS["primary_dark"], alignment=TA_CENTER),
        ParagraphStyle("ASCertName", parent=styles["Normal"], fontName=bold, fontSize=20, leading=26, textColor=PDF_COLORS["primary_dark"], alignment=TA_CENTER),
    ]
    for st in custom:
        if st.name in styles.byName:
            styles.byName[st.name] = st
        else:
            styles.add(st)
    return styles


def safe_pdf_text(val: Any) -> str:
    """Escape XML entities for ReportLab Paragraph while preserving Unicode Devanagari, ₹, and →."""
    s = str(val if val is not None else "")
    if not font_supports_rupee():
        s = s.replace("₹", "INR ").replace("→", "->").replace("⇒", "=>").replace("–", "-").replace("—", "-")
    s = (
        s.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )
    return s


def build_institute_doc_template(
    buf: Any,
    *,
    doc_title: str,
    cfg: Dict[str, Any],
    ref_no: str = "",
    session_label: str = "",
    issue_date: str = "",
    logo_path: Optional[str] = None,
    is_landscape: bool = False,
    office_copy: bool = False,
    watermark: str = "",
) -> BaseDocTemplate:
    """Create an A4 BaseDocTemplate with branded header, footer, logo, and page numbers."""
    pagesize = landscape(A4) if is_landscape else A4
    pw, ph = pagesize
    margin_x = 14 * mm
    header_h = 24 * mm
    footer_h = 13 * mm
    frame = Frame(
        margin_x,
        footer_h + 4 * mm,
        pw - 2 * margin_x,
        ph - header_h - footer_h - 8 * mm,
        leftPadding=0,
        rightPadding=0,
        topPadding=0,
        bottomPadding=0,
        id="main",
    )

    reg, bold, _ = register_unicode_fonts()
    inst_name = str(cfg.get("INSTITUTE_FULL_NAME") or cfg.get("INSTITUTE_NAME") or "Coaching Management Portal")
    contact_parts = [p for p in [cfg.get("INSTITUTE_ADDRESS"), cfg.get("INSTITUTE_PHONE"), cfg.get("INSTITUTE_EMAIL")] if str(p or "").strip()]
    contact_line = "  |  ".join(str(p).strip() for p in contact_parts)[:130]
    issued = issue_date or datetime.now().strftime("%d/%m/%Y %I:%M %p")
    bar_color = PDF_COLORS["office_navy"] if office_copy else PDF_COLORS["primary_dark"]
    accent_color = PDF_COLORS["office_gold"] if office_copy else PDF_COLORS["primary_soft"]

    def _draw_chrome(canvas: Any, doc: Any) -> None:
        canvas.saveState()
        # Optional subtle diagonal watermark
        if watermark:
            canvas.saveState()
            canvas.setFont(bold, 42)
            canvas.setFillColor(colors.Color(0.85, 0.90, 0.95, alpha=0.35))
            canvas.translate(pw / 2, ph / 2)
            canvas.rotate(32)
            canvas.drawCentredString(0, 0, watermark[:28])
            canvas.restoreState()

        # Header band
        canvas.setFillColor(bar_color)
        canvas.rect(0, ph - header_h, pw, header_h, stroke=0, fill=1)
        canvas.setFillColor(accent_color)
        canvas.rect(0, ph - header_h - 1.5 * mm, pw, 1.5 * mm, stroke=0, fill=1)

        text_x = margin_x
        if logo_path and os.path.isfile(logo_path):
            try:
                canvas.setFillColor(colors.white)
                canvas.roundRect(margin_x, ph - header_h + 3 * mm, 17 * mm, 17 * mm, 2 * mm, stroke=0, fill=1)
                canvas.drawImage(logo_path, margin_x + 1 * mm, ph - header_h + 4 * mm, width=15 * mm, height=15 * mm, preserveAspectRatio=True, mask="auto")
                text_x = margin_x + 21 * mm
            except Exception:
                pass

        canvas.setFillColor(colors.white)
        canvas.setFont(bold, 13.5)
        canvas.drawString(text_x, ph - 9.5 * mm, inst_name[:65])
        canvas.setFont(reg, 7.5)
        canvas.setFillColor(colors.HexColor("#e0f2fe"))
        canvas.drawString(text_x, ph - 14.5 * mm, contact_line or "Coaching Management Portal • Official Document")
        canvas.setFont(bold, 8.5)
        canvas.setFillColor(accent_color if office_copy else colors.white)
        canvas.drawString(text_x, ph - 20.5 * mm, doc_title[:75])

        # Right-side metadata block
        right_x = pw - margin_x
        canvas.setFont(bold, 7.5)
        canvas.setFillColor(colors.white)
        if ref_no:
            canvas.drawRightString(right_x, ph - 9 * mm, f"Ref: {ref_no}")
        canvas.setFont(reg, 7.2)
        canvas.setFillColor(colors.HexColor("#e0f2fe"))
        if session_label:
            canvas.drawRightString(right_x, ph - 14 * mm, f"Session: {session_label}")
        canvas.drawRightString(right_x, ph - 19 * mm, f"Issued: {issued}")

        # Footer divider + info
        canvas.setStrokeColor(PDF_COLORS["border_subtle"])
        canvas.setLineWidth(0.5)
        canvas.line(margin_x, footer_h, pw - margin_x, footer_h)
        canvas.setFillColor(PDF_COLORS["muted"])
        canvas.setFont(reg, 7)
        canvas.drawString(margin_x, footer_h - 4.5 * mm, f"{inst_name[:48]}  |  Computer-generated authorized document")
        canvas.drawRightString(right_x, footer_h - 4.5 * mm, f"Page {doc.page}")
        canvas.restoreState()

    doc = BaseDocTemplate(
        buf,
        pagesize=pagesize,
        leftMargin=margin_x,
        rightMargin=margin_x,
        topMargin=header_h + 4 * mm,
        bottomMargin=footer_h + 4 * mm,
        title=doc_title,
        author=inst_name,
    )
    doc.addPageTemplates([PageTemplate(id="branded", frames=[frame], onPage=_draw_chrome)])
    return doc
