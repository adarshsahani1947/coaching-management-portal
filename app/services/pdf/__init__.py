"""
AS Institute Portal — Centralized ReportLab PDF Document Engine (`app/services/pdf`)
"""

from app.services.pdf.styles import (
    PDF_COLORS,
    get_font_names,
    get_pdf_styles,
    register_unicode_fonts,
)
from app.services.pdf.pdf_reports_service import (
    build_admin_summary_report_pdf,
    build_admission_form_pdf,
    build_attendance_report_pdf,
    build_batch_report_pdf,
    build_certificate_pdf,
    build_fee_receipt_pdf,
    build_notice_pdf,
    build_payment_statement_pdf,
    build_privacy_data_export_pdf,
    build_question_paper_pdf,
    build_result_marksheet_pdf,
    build_student_report_pdf,
    build_teacher_report_pdf,
    store_private_pdf,
)

__all__ = [
    "PDF_COLORS",
    "get_font_names",
    "get_pdf_styles",
    "register_unicode_fonts",
    "build_admission_form_pdf",
    "build_fee_receipt_pdf",
    "build_payment_statement_pdf",
    "build_attendance_report_pdf",
    "build_question_paper_pdf",
    "build_result_marksheet_pdf",
    "build_student_report_pdf",
    "build_teacher_report_pdf",
    "build_batch_report_pdf",
    "build_certificate_pdf",
    "build_notice_pdf",
    "build_admin_summary_report_pdf",
    "build_privacy_data_export_pdf",
    "store_private_pdf",
]
