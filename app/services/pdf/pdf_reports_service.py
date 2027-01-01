"""
AS Institute Portal — ReportLab Unified Document Generators
(`app/services/pdf/documents.py`)

Covers all 13 required document categories using ReportLab with:
  - Automatic A4 pagination & repeated table headers (`repeatRows=1`)
  - Hindi & English Unicode support via installed/bundled TTF fonts
  - INR lakh/crore grouping & Indian date formatting (`DD/MM/YYYY`)
  - Masked Aadhaar / optional identity document display
  - Safe private storage outside `static/` with non-PII UUID filenames
"""

from __future__ import annotations

import io
import os
import secrets
from typing import Any, Dict, List, Optional, Sequence, Tuple

from reportlab.lib import colors
from reportlab.lib.units import mm
from reportlab.platypus import (
    Paragraph,
    Spacer,
    Table,
    TableStyle,
)

from app.core.validators.identity import get_id_type_label, mask_identity_number
from app.services.localization_service import format_indian_date, format_inr
from app.services.pdf.styles import (
    PDF_COLORS,
    build_institute_doc_template,
    get_font_names,
    get_pdf_styles,
    safe_pdf_text,
)


def _resolve_logo(cfg: Dict[str, Any], base_dir: Optional[str] = None) -> Optional[str]:
    rel = str(cfg.get("LOGO_PATH") or "image/logo.jpg").strip().lstrip("/").replace("\\", "/")
    roots = [r for r in (base_dir, os.getcwd()) if r]
    for root in roots:
        for static_root in (os.path.join(root, "app", "static"), os.path.join(root, "static")):
            real_root = os.path.realpath(static_root)
            cand = os.path.realpath(os.path.join(static_root, rel))
            if (cand == real_root or cand.startswith(real_root + os.sep)) and os.path.isfile(cand):
                return cand
    return None


def _kv_table(pairs: Sequence[Tuple[str, Any]], col_widths: Tuple[float, float] = (54 * mm, 128 * mm)) -> Table:
    st = get_pdf_styles()
    rows = []
    for k, v in pairs:
        rows.append([
            Paragraph(safe_pdf_text(k), st["ASCellBold"]),
            Paragraph(safe_pdf_text(v if v not in (None, "") else "-"), st["ASCell"]),
        ])
    t = Table(rows, colWidths=list(col_widths), hAlign="LEFT")
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (0, -1), PDF_COLORS["bg_tint"]),
        ("GRID", (0, 0), (-1, -1), 0.4, PDF_COLORS["border_subtle"]),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
    ]))
    return t


def _data_table(
    headers: Sequence[str],
    data_rows: Sequence[Sequence[Any]],
    col_widths: Optional[Sequence[float]] = None,
    right_align_cols: Sequence[int] = (),
) -> Table:
    st = get_pdf_styles()
    reg, bold, _ = get_font_names()
    table_data: List[List[Any]] = [[Paragraph(safe_pdf_text(h), st["ASCellHead"]) for h in headers]]
    for row in data_rows:
        cells = []
        for idx, cell in enumerate(row):
            style = st["ASCellRight"] if idx in right_align_cols else st["ASCell"]
            cells.append(Paragraph(safe_pdf_text(cell if cell is not None else "-"), style))
        table_data.append(cells)

    if len(table_data) == 1:
        table_data.append([Paragraph("No records available.", st["ASMuted"])] + [""] * (len(headers) - 1))

    t = Table(table_data, colWidths=list(col_widths) if col_widths else None, repeatRows=1, hAlign="LEFT")
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), PDF_COLORS["primary_dark"]),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), bold),
        ("FONTNAME", (0, 1), (-1, -1), reg),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, PDF_COLORS["zebra"]]),
        ("GRID", (0, 0), (-1, -1), 0.35, PDF_COLORS["border_subtle"]),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("LEFTPADDING", (0, 0), (-1, -1), 5),
        ("RIGHTPADDING", (0, 0), (-1, -1), 5),
    ]))
    return t


def _render_pdf(
    story: List[Any],
    *,
    doc_title: str,
    cfg: Dict[str, Any],
    ref_no: str = "",
    session_label: str = "",
    is_landscape: bool = False,
    office_copy: bool = False,
    watermark: str = "",
    base_dir: Optional[str] = None,
) -> bytes:
    buf = io.BytesIO()
    doc = build_institute_doc_template(
        buf,
        doc_title=doc_title,
        cfg=cfg,
        ref_no=ref_no,
        session_label=session_label,
        logo_path=_resolve_logo(cfg, base_dir),
        is_landscape=is_landscape,
        office_copy=office_copy,
        watermark=watermark,
    )
    doc.build(story)
    return buf.getvalue()


def store_private_pdf(pdf_bytes: bytes, private_dir: str, prefix: str = "doc") -> Tuple[str, str]:
    """
    Persist a private PDF outside public static directories using a non-PII UUID filename.
    Returns `(filename, absolute_path)`.
    """
    os.makedirs(private_dir, exist_ok=True)
    safe_prefix = "".join(ch for ch in prefix.lower() if ch.isalnum() or ch == "_")[:20] or "doc"
    fname = f"{safe_prefix}_{secrets.token_hex(12)}.pdf"
    fpath = os.path.join(private_dir, fname)
    with open(fpath, "wb") as fh:
        fh.write(pdf_bytes)
    return fname, fpath


# 1. Admission Form PDF
def build_admission_form_pdf(student: Dict[str, Any], cfg: Dict[str, Any], *, is_self: bool = False, base_dir: Optional[str] = None) -> bytes:
    from app.services.portal_helpers import safe_student_contact
    st = get_pdf_styles()
    adm_no = str(student.get("admission_number") or "PENDING")
    id_type_label = get_id_type_label(student.get("id_type"))
    masked_id = mask_identity_number(student.get("national_id_plain") or student.get("national_id") or "")
    safe_phone = safe_student_contact(student, "phone", is_self=is_self)
    safe_email = safe_student_contact(student, "email", is_self=is_self)
    story = [
        Paragraph("STUDENT ADMISSION & ENROLLMENT FORM", st["ASDocType"]),
        Paragraph("Note: Aadhaar is strictly optional. Alternative valid identity documents are accepted.", st["ASMuted"]),
        Spacer(1, 3 * mm),
        _kv_table([
            ("Admission Number", adm_no),
            ("Academic Session", student.get("academic_session") or cfg.get("DEFAULT_ACADEMIC_SESSION", "")),
            ("Full Name", student.get("name")),
            ("Father's / Guardian Name", student.get("father_name")),
            ("Mother's Name", student.get("mother_name")),
            ("Date of Birth", format_indian_date(student.get("dob"))),
            ("Gender", student.get("gender")),
            ("Class / Course", student.get("school_class")),
            ("Batch / Stream", f"{student.get('batch') or '-'} / {student.get('stream') or '-'}"),
            ("Mobile Number", safe_phone),
            ("Email Address", safe_email),
            ("Optional Identity Document", f"{id_type_label}: {masked_id}" if masked_id else "Not Provided (Optional)"),
            ("Address", ", ".join(p for p in [student.get("address_line"), student.get("post_office"), student.get("city_block"), student.get("district"), student.get("state"), student.get("postal_code")] if p)),
            ("Admission Date", format_indian_date(student.get("admission_date"))),
            ("Consent Status", "Recorded per DPDP Privacy Notice" if student.get("consent_recorded") else "Pending review / Guardian consent if under 18"),
        ]),
        Spacer(1, 10 * mm),
        Table(
            [["Student / Guardian Signature", "", "Authorized Admissions Officer"]],
            colWidths=[65 * mm, 52 * mm, 65 * mm],
            style=TableStyle([
                ("LINEABOVE", (0, 0), (0, 0), 0.7, PDF_COLORS["text"]),
                ("LINEABOVE", (2, 0), (2, 0), 0.7, PDF_COLORS["text"]),
                ("ALIGN", (0, 0), (-1, 0), "CENTER"),
                ("TOPPADDING", (0, 0), (-1, 0), 5),
                ("FONTNAME", (0, 0), (-1, 0), get_font_names()[1]),
                ("FONTSIZE", (0, 0), (-1, 0), 8),
            ]),
        ),
    ]
    return _render_pdf(
        story,
        doc_title="Student Admission Form",
        cfg=cfg,
        ref_no=f"ADM-{adm_no}",
        session_label=str(student.get("academic_session") or ""),
        base_dir=base_dir,
    )


# 2. Fee Receipt PDF (Candidate Copy / Office Copy)
def build_fee_receipt_pdf(fee: Dict[str, Any], cfg: Dict[str, Any], *, office_copy: bool = False, base_dir: Optional[str] = None) -> bytes:
    st = get_pdf_styles()
    copy_label = "OFFICE COPY — DIGITAL ARCHIVE" if office_copy else "CANDIDATE COPY — OFFICIAL FEE RECEIPT"
    tuition = float(fee.get("tuition_fee") or fee.get("amount") or 0.0)
    bus = float(fee.get("bus_fee") or 0.0)
    total = float(fee.get("combined_total") or fee.get("amount") or (tuition + bus))
    raw_period = str(fee.get("covered_months") or fee.get("month_year") or "-")
    months = [m.strip() for m in raw_period.split(",") if m.strip()] or [raw_period]
    is_lumpsum = bool(fee.get("is_lumpsum")) and len(months) > 1
    comp_rows: List[List[str]] = []
    if len(months) <= 1:
        comp_rows.append([f"Tuition / Course Fee ({months[0]})", format_inr(tuition)])
    elif is_lumpsum:
        comp_rows.append(["Tuition / Course Fee (Combined Lumpsum)\n" + "\n".join(f"  - {m}" for m in months), f"{format_inr(tuition)}\n(Combined Lumpsum — {len(months)} Mos)"])
    else:
        month_items = fee.get("month_items")
        if isinstance(month_items, list) and len(month_items) == len(months):
            for it in month_items:
                comp_rows.append([f"{it.get('month_year', '-')} — Tuition Fee", format_inr(it.get("tuition_fee") or it.get("amount") or 0)])
        else:
            comp_rows.append(["Tuition / Course Fee\n" + "\n".join(f"  - {m}" for m in months), format_inr(tuition)])
    if bus > 0:
        comp_rows.append(["Transport / Bus Fee" + (" (Combined Lumpsum)" if is_lumpsum else ""), format_inr(bus)])
    comp_rows.append(["Total Received" + (" (Combined Lumpsum)" if is_lumpsum else ""), format_inr(total)])

    story = [
        Paragraph(copy_label, st["ASDocType"]),
        _kv_table([
            ("Receipt Number", fee.get("receipt_no") or f"RCPT-{fee.get('id', '')}"),
            ("Verification Token", fee.get("verify_token") or "-"),
            ("Student Name", fee.get("student_name") or fee.get("name")),
            ("Admission No / Roll No", f"{fee.get('admission_number') or '-'} / {fee.get('roll_number') or '-'}"),
            ("Class / Batch", f"{fee.get('school_class') or '-'} / {fee.get('batch') or '-'}"),
            ("Fee Period(s)", "\n".join(months) if len(months) > 1 else months[0]),
            ("Payment Date", format_indian_date(fee.get("payment_date"))),
            ("Payment Mode", fee.get("payment_mode") or "Cash"),
            ("Collected By", fee.get("updated_by") or fee.get("collected_by_role") or "Accounts"),
            ("Status", fee.get("status") or "Paid"),
        ]),
        Spacer(1, 4 * mm),
        _data_table(
            ["Fee Component", "Amount (INR)"],
            comp_rows,
            col_widths=[122 * mm, 60 * mm],
            right_align_cols=(1,),
        ),
        Spacer(1, 4 * mm),
        Paragraph("Notes: " + safe_pdf_text(fee.get("notes") or "Thank you for your payment. Keep this receipt for your records."), st["ASMuted"]),
    ]
    return _render_pdf(
        story,
        doc_title=copy_label,
        cfg=cfg,
        ref_no=str(fee.get("receipt_no") or fee.get("id") or ""),
        session_label=str(fee.get("academic_session") or ""),
        office_copy=office_copy,
        watermark="OFFICE ARCHIVE" if office_copy else "",
        base_dir=base_dir,
    )


# 3. Payment Statement PDF
def build_payment_statement_pdf(student: Dict[str, Any], fees: Sequence[Dict[str, Any]], cfg: Dict[str, Any], *, base_dir: Optional[str] = None) -> bytes:
    st = get_pdf_styles()
    total_paid = sum(float(f.get("amount") or 0.0) for f in fees if str(f.get("status", "")).lower() == "paid")
    rows = [
        [
            f.get("receipt_no") or "-",
            f.get("month_year") or "-",
            format_indian_date(f.get("payment_date")),
            f.get("payment_mode") or "-",
            f.get("status") or "-",
            format_inr(f.get("amount") or 0),
        ]
        for f in fees
    ]
    story = [
        Paragraph("STUDENT FEE & PAYMENT STATEMENT", st["ASDocType"]),
        _kv_table([
            ("Student", f"{student.get('name', '-')} ({student.get('admission_number') or '-'})"),
            ("Class / Batch", f"{student.get('school_class') or '-'} / {student.get('batch') or '-'}"),
            ("Monthly Tuition Fee", format_inr(student.get("monthly_fee") or 0)),
            ("Total Paid (Listed Entries)", format_inr(total_paid)),
        ]),
        Spacer(1, 4 * mm),
        _data_table(
            ["Receipt No", "Period", "Date", "Mode", "Status", "Amount"],
            rows,
            col_widths=[34 * mm, 32 * mm, 26 * mm, 26 * mm, 24 * mm, 40 * mm],
            right_align_cols=(5,),
        ),
    ]
    return _render_pdf(
        story,
        doc_title="Student Payment Statement",
        cfg=cfg,
        ref_no=f"STMT-{student.get('admission_number') or student.get('id', '')}",
        session_label=str(student.get("academic_session") or ""),
        base_dir=base_dir,
    )


# 4. Attendance Report PDF (Landscape A4 with repeated header rows)
def build_attendance_report_pdf(title: str, records: Sequence[Dict[str, Any]], cfg: Dict[str, Any], *, session_label: str = "", base_dir: Optional[str] = None) -> bytes:
    st = get_pdf_styles()
    rows = [
        [
            str(i + 1),
            r.get("admission_number") or "-",
            r.get("name") or r.get("student_name") or "-",
            r.get("school_class") or "-",
            format_indian_date(r.get("att_date")),
            r.get("status") or "-",
            r.get("marked_by_teacher") or r.get("remark") or "-",
        ]
        for i, r in enumerate(records)
    ]
    story = [
        Paragraph(safe_pdf_text(title or "Attendance Report"), st["ASDocType"]),
        _data_table(
            ["#", "Adm No", "Student Name", "Class", "Date", "Status", "Marked By / Remark"],
            rows,
            col_widths=[12 * mm, 30 * mm, 64 * mm, 28 * mm, 26 * mm, 24 * mm, 85 * mm],
        ),
    ]
    return _render_pdf(story, doc_title=title or "Attendance Report", cfg=cfg, session_label=session_label, is_landscape=True, base_dir=base_dir)


# 5. Examination Question Paper PDF
def build_question_paper_pdf(test: Dict[str, Any], questions: Sequence[Dict[str, Any]], cfg: Dict[str, Any], *, base_dir: Optional[str] = None) -> bytes:
    st = get_pdf_styles()
    story = [
        Paragraph(safe_pdf_text(test.get("title") or "Examination Question Paper"), st["ASDocType"]),
        _kv_table([
            ("Exam Category", test.get("exam_category") or test.get("test_type") or "Competitive"),
            ("Duration", f"{test.get('duration_mins') or 60} Minutes"),
            ("Total Questions", str(len(questions))),
            ("Marking Scheme", f"+{test.get('pos_marks', 4)} Correct / -{test.get('neg_marks', 1)} Incorrect"),
        ]),
        Spacer(1, 4 * mm),
    ]
    for idx, q in enumerate(questions, 1):
        q_text = q.get("question_text_en") or q.get("question_en") or q.get("text") or ""
        q_hi = q.get("question_text_hi") or q.get("question_hi") or ""
        story.append(Paragraph(f"<b>Q{idx}.</b> {safe_pdf_text(q_text)}", st["ASBody"]))
        if q_hi:
            story.append(Paragraph(safe_pdf_text(q_hi), st["ASMuted"]))
        opts = q.get("options") or []
        if isinstance(opts, list):
            for o_idx, o in enumerate(opts, start=1):
                if isinstance(o, dict):
                    raw_ok = str(o.get("option_key") or o.get("key") or "").strip().upper().strip("()[]{}.:- ")
                    ok = chr(64 + int(raw_ok)) if (raw_ok.isdigit() and 1 <= int(raw_ok) <= 26) else (raw_ok or chr(64 + o_idx))
                    ot = o.get("option_text_en") or o.get("text_en") or o.get("text") or ""
                    story.append(Paragraph(f"&nbsp;&nbsp;&nbsp;({safe_pdf_text(ok)}) {safe_pdf_text(ot)}", st["ASCell"]))
                else:
                    ok = chr(64 + o_idx) if o_idx <= 26 else f"OPT{o_idx}"
                    story.append(Paragraph(f"&nbsp;&nbsp;&nbsp;({ok}) {safe_pdf_text(o)}", st["ASCell"]))
        story.append(Spacer(1, 2.5 * mm))
    return _render_pdf(story, doc_title="Examination Question Paper", cfg=cfg, ref_no=f"QP-{test.get('id', '')}", base_dir=base_dir)


# 6. Result / Marksheet PDF
def build_result_marksheet_pdf(student: Dict[str, Any], exam: Dict[str, Any], marks: Sequence[Dict[str, Any]], cfg: Dict[str, Any], *, base_dir: Optional[str] = None) -> bytes:
    st = get_pdf_styles()
    total_obt = sum(float(m.get("marks_obtained") or 0.0) for m in marks)
    total_max = sum(float(m.get("max_marks") or 0.0) for m in marks)
    pct = (total_obt / total_max * 100.0) if total_max > 0 else 0.0
    pass_pct = float(exam.get("pass_percentage") or cfg.get("PASS_PERCENTAGE", 33.0))
    status = "PASS" if pct >= pass_pct else "NEEDS IMPROVEMENT"
    rows = [
        [
            m.get("subject_name") or "-",
            f"{float(m.get('max_marks') or 0):.1f}",
            "AB" if str(m.get("attendance_status", "")).lower() == "absent" else f"{float(m.get('marks_obtained') or 0):.1f}",
            m.get("grade") or "-",
            m.get("remark") or "-",
        ]
        for m in marks
    ]
    story = [
        Paragraph("OFFICIAL EXAMINATION MARKSHEET / PROGRESS REPORT", st["ASDocType"]),
        _kv_table([
            ("Student Name", student.get("name")),
            ("Admission / Roll No", f"{student.get('admission_number') or '-'} / {student.get('roll_number') or '-'}"),
            ("Class / Batch", f"{student.get('school_class') or '-'} / {student.get('batch') or '-'}"),
            ("Examination", exam.get("name")),
            ("Exam Date", format_indian_date(exam.get("exam_date"))),
            ("Result Summary", f"{total_obt:.1f} / {total_max:.1f}  ({pct:.2f}%)  —  {status}"),
        ]),
        Spacer(1, 4 * mm),
        _data_table(
            ["Subject", "Max Marks", "Obtained", "Grade", "Remarks"],
            rows,
            col_widths=[62 * mm, 26 * mm, 26 * mm, 24 * mm, 44 * mm],
            right_align_cols=(1, 2),
        ),
    ]
    return _render_pdf(
        story,
        doc_title="Official Examination Marksheet",
        cfg=cfg,
        ref_no=f"RES-{exam.get('id', '')}-{student.get('id', '')}",
        session_label=str(exam.get("academic_session") or ""),
        base_dir=base_dir,
    )


# 7. Student Comprehensive Report PDF
def build_student_report_pdf(student: Dict[str, Any], summary: Dict[str, Any], cfg: Dict[str, Any], *, base_dir: Optional[str] = None) -> bytes:
    st = get_pdf_styles()
    story = [
        Paragraph("STUDENT ACADEMIC & CONDUCT REPORT", st["ASDocType"]),
        _kv_table([
            ("Student Name", student.get("name")),
            ("Admission / Roll No", f"{student.get('admission_number') or '-'} / {student.get('roll_number') or '-'}"),
            ("Class / Batch", f"{student.get('school_class') or '-'} / {student.get('batch') or '-'}"),
            ("Attendance Percentage", f"{summary.get('attendance_pct', 0)}% ({summary.get('present_days', 0)}/{summary.get('total_days', 0)} days)"),
            ("Total Fee Paid", format_inr(summary.get("total_fee_paid", 0))),
            ("Pending Fee Estimate", format_inr(summary.get("pending_fee", 0))),
            ("Mock Tests Attempted", str(summary.get("mock_tests_attempted", 0))),
            ("Average Test Accuracy", f"{summary.get('avg_accuracy', 0)}%"),
        ]),
    ]
    return _render_pdf(story, doc_title="Student Progress Report", cfg=cfg, ref_no=f"SR-{student.get('id', '')}", base_dir=base_dir)


# 8. Teacher Report PDF
def build_teacher_report_pdf(teacher: Dict[str, Any], stats: Dict[str, Any], cfg: Dict[str, Any], *, base_dir: Optional[str] = None) -> bytes:
    st = get_pdf_styles()
    story = [
        Paragraph("FACULTY SUMMARY & PERFORMANCE REPORT", st["ASDocType"]),
        _kv_table([
            ("Faculty Name", teacher.get("full_name")),
            ("Primary Subject", teacher.get("subject")),
            ("Qualification", teacher.get("qualification")),
            ("Status", teacher.get("status")),
            ("Joining Date", format_indian_date(teacher.get("joining_date"))),
            ("Assigned Classes", ", ".join(stats.get("assigned_classes") or []) or "-"),
            ("Attendance Days Present", str(stats.get("days_present", 0))),
            ("Total Payouts Recorded", format_inr(stats.get("total_payouts", 0))),
        ]),
    ]
    return _render_pdf(story, doc_title="Faculty Report", cfg=cfg, ref_no=f"TR-{teacher.get('id', '')}", base_dir=base_dir)


# 9. Batch Report PDF
def build_batch_report_pdf(batch_name: str, school_class: str, students: Sequence[Dict[str, Any]], cfg: Dict[str, Any], *, base_dir: Optional[str] = None) -> bytes:
    st = get_pdf_styles()
    rows = [
        [
            str(i + 1),
            s.get("admission_number") or "-",
            s.get("roll_number") or "-",
            s.get("name") or "-",
            s.get("status") or "Active",
            format_inr(s.get("monthly_fee") or 0),
        ]
        for i, s in enumerate(students)
    ]
    story = [
        Paragraph(f"BATCH ROSTER REPORT — {safe_pdf_text(school_class)} ({safe_pdf_text(batch_name)})", st["ASDocType"]),
        Paragraph(f"Total Enrolled Students: {len(students)}", st["ASBodyBold"]),
        Spacer(1, 3 * mm),
        _data_table(
            ["#", "Adm No", "Roll", "Student Name", "Status", "Monthly Fee"],
            rows,
            col_widths=[12 * mm, 32 * mm, 20 * mm, 66 * mm, 24 * mm, 28 * mm],
            right_align_cols=(5,),
        ),
    ]
    return _render_pdf(story, doc_title=f"Batch Report: {school_class} {batch_name}", cfg=cfg, base_dir=base_dir)


# 10. Certificate PDF
def build_certificate_pdf(recipient_name: str, cert_title: str, body_text: str, cert_no: str, cfg: Dict[str, Any], *, base_dir: Optional[str] = None) -> bytes:
    st = get_pdf_styles()
    story = [
        Spacer(1, 14 * mm),
        Paragraph("CERTIFICATE OF ACHIEVEMENT", st["ASCenterBold"]),
        Spacer(1, 4 * mm),
        Paragraph(safe_pdf_text(cert_title or "Academic Excellence"), st["ASCenter"]),
        Spacer(1, 10 * mm),
        Paragraph("This is proudly presented to", st["ASCenter"]),
        Spacer(1, 4 * mm),
        Paragraph(safe_pdf_text(recipient_name), st["ASCertName"]),
        Spacer(1, 8 * mm),
        Paragraph(safe_pdf_text(body_text), st["ASCenter"]),
        Spacer(1, 20 * mm),
        Table(
            [["Date of Issue", "", "Principal / Director"]],
            colWidths=[65 * mm, 52 * mm, 65 * mm],
            style=TableStyle([
                ("LINEABOVE", (0, 0), (0, 0), 0.7, PDF_COLORS["primary_dark"]),
                ("LINEABOVE", (2, 0), (2, 0), 0.7, PDF_COLORS["primary_dark"]),
                ("ALIGN", (0, 0), (-1, 0), "CENTER"),
                ("TOPPADDING", (0, 0), (-1, 0), 6),
                ("FONTNAME", (0, 0), (-1, 0), get_font_names()[1]),
                ("FONTSIZE", (0, 0), (-1, 0), 9),
            ]),
        ),
    ]
    return _render_pdf(story, doc_title="Official Certificate", cfg=cfg, ref_no=cert_no, is_landscape=True, base_dir=base_dir)


# 11. Official Notice / Circular PDF
def build_notice_pdf(notice: Dict[str, Any], cfg: Dict[str, Any], *, base_dir: Optional[str] = None) -> bytes:
    st = get_pdf_styles()
    story = [
        Paragraph("OFFICIAL NOTICE / CIRCULAR", st["ASDocType"]),
        _kv_table([
            ("Notice Title", notice.get("title")),
            ("Target Audience", str(notice.get("target_audience") or "all").upper()),
            ("Issued By", notice.get("created_by_name") or "Administration"),
            ("Published Date", format_indian_date(notice.get("created_at"), with_time=True)),
        ]),
        Spacer(1, 5 * mm),
        Paragraph(safe_pdf_text(notice.get("message") or notice.get("body") or ""), st["ASBody"]),
    ]
    return _render_pdf(story, doc_title="Official Notice", cfg=cfg, ref_no=f"NTC-{notice.get('id', '')}", base_dir=base_dir)


# 12. Administrative Summary Report PDF
def build_admin_summary_report_pdf(metrics: Dict[str, Any], cfg: Dict[str, Any], *, base_dir: Optional[str] = None) -> bytes:
    st = get_pdf_styles()
    pairs = [
        ("Active Students", metrics.get("active_students", 0)),
        ("Active Faculty", metrics.get("active_teachers", 0)),
        ("Linked Parents / Guardians", metrics.get("verified_parents", 0)),
        ("Pending Admissions", metrics.get("pending_admissions", 0)),
        ("Total Revenue Collected", format_inr(metrics.get("revenue_total", 0))),
        ("Pending Fees Estimate", format_inr(metrics.get("pending_fees", 0))),
        ("Active Examinations", metrics.get("active_exams", 0)),
        ("Enabled Feature Flags", metrics.get("enabled_features", 0)),
        ("Open Privacy / DSAR Requests", metrics.get("open_privacy_requests", 0)),
        ("Security Lockouts Active", metrics.get("active_lockouts", 0)),
    ]
    story = [
        Paragraph("ADMINISTRATIVE EXECUTIVE SUMMARY REPORT", st["ASDocType"]),
        _kv_table(pairs),
    ]
    return _render_pdf(story, doc_title="Administrative Summary Report", cfg=cfg, ref_no="ADMIN-RPT", base_dir=base_dir)


# 13. Privacy Personal Data Export PDF (DPDP Act 2023 Access Right)
def build_privacy_data_export_pdf(user_role: str, user_profile: Dict[str, Any], consents: Sequence[Dict[str, Any]], requests_log: Sequence[Dict[str, Any]], cfg: Dict[str, Any], *, base_dir: Optional[str] = None) -> bytes:
    st = get_pdf_styles()
    profile_pairs = []
    for k, v in user_profile.items():
        if k in ("password_hash", "active_session_token", "token_hash", "mfa_secret_enc", "mfa_recovery_hashes"):
            continue
        if "national_id" in k or "aadhaar" in k:
            v = mask_identity_number(str(v or "")) or "Not Provided"
        profile_pairs.append((k.replace("_", " ").title(), v))

    c_rows = [
        [c.get("purpose_key"), c.get("policy_version"), c.get("status"), format_indian_date(c.get("updated_at_utc"), with_time=True)]
        for c in consents
    ]
    r_rows = [
        [r.get("request_uid"), r.get("request_type"), r.get("status"), format_indian_date(r.get("created_at_utc"), with_time=True)]
        for r in requests_log
    ]
    story = [
        Paragraph("PERSONAL DATA EXPORT SUMMARY (DPDP ACT 2023)", st["ASDocType"]),
        Paragraph("Generated in response to an authenticated Data Principal access request. Sensitive authentication secrets and full national ID numbers are redacted.", st["ASMuted"]),
        Spacer(1, 3 * mm),
        Paragraph(f"Account Role: {safe_pdf_text(user_role.upper())}", st["ASSection"]),
        _kv_table(profile_pairs or [("Profile", "No profile attributes stored")]),
        Spacer(1, 4 * mm),
        Paragraph("Consent Records", st["ASSection"]),
        _data_table(["Purpose", "Policy Version", "Status", "Updated"], c_rows, col_widths=[56 * mm, 36 * mm, 32 * mm, 58 * mm]),
        Spacer(1, 4 * mm),
        Paragraph("Privacy & Grievance Requests", st["ASSection"]),
        _data_table(["Reference", "Type", "Status", "Submitted"], r_rows, col_widths=[44 * mm, 44 * mm, 36 * mm, 58 * mm]),
    ]
    return _render_pdf(story, doc_title="DPDP Personal Data Export", cfg=cfg, ref_no=f"DSAR-{safe_pdf_text(user_role.upper())}", base_dir=base_dir)
