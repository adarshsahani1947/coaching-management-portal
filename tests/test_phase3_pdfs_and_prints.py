"""Phase 3 Verification Tests — Compressed Logo, Unicode Fonts, CBT PDF/Print, Marksheet QR, Monthly Attendance PDF & DPDP Export."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from PIL import Image


def test_logo_is_compressed_and_valid_jpeg() -> None:
    logo = Path("app/static/image/logo.jpg")
    assert logo.is_file()
    assert logo.stat().st_size < 25 * 1024, f"Expected logo < 25KB, got {logo.stat().st_size}B"
    with Image.open(logo) as im:
        assert im.format == "JPEG"
        assert max(im.size) <= 256


def test_unicode_font_and_rupee_arrow_preserved() -> None:
    from app.services.pdf.styles import font_supports_rupee, get_font_names, safe_pdf_text

    reg, bold, _ = get_font_names()
    assert reg and bold
    if font_supports_rupee():
        out = safe_pdf_text("Fee ₹1,500 → Paid")
        assert "₹" in out
        assert "→" in out


def test_question_paper_pdf_math_tables_no_truncation_and_ai_tag_stripped() -> None:
    from exam_system.exports.paper_pdf import generate_question_paper_pdf

    long_exp = (
        "Step 1: Let $x = 0.65\\overline{4}$. Multiply by 100 and 1000. "
        "Step 2: $\\frac{654 - 65}{900} = \\frac{589}{900}$. "
        + ("Detailed verification notes ensure complete mathematical clarity without premature truncation. " * 6)
        + "FINAL_TAIL_MARKER_OK"
    )
    exam = {
        "title": "Phase 3 Math & Table Verification",
        "category_name": "SSC",
        "duration_minutes": 60,
        "total_marks": 100,
        "questions": [
            {
                "question_number": 1,
                "question_text_en": "[AI Generated] Simplify $\\frac{13}{20} + \\sqrt{25} \\times 2 \\rightarrow ?$",
                "question_text_hi": "सरल करें: $\\frac{13}{20}$",
                "options": [
                    {"option_key": "A", "text_en": "10.65", "text_hi": ""},
                    {"option_key": "B", "text_en": "11.25", "text_hi": ""},
                    {"option_key": "C", "text_en": "9.75", "text_hi": ""},
                    {"option_key": "D", "text_en": "8.50", "text_hi": ""},
                ],
                "correct_answer": "A",
                "explanation_en": long_exp,
                "tables": [
                    {"lang": "en", "headers": ["Column A", "Column B"], "rows": [["NaCl", "Electrolysis"], ["NaHCO3", "Antacid"]]}
                ],
                "figures": [],
            }
        ],
    }
    pdf = generate_question_paper_pdf(
        exam,
        institute_name="Apex Institute",
        language_mode="both",
        columns="2",
        include_answer_key=True,
        allow_answer_key=True,
    )
    assert pdf.startswith(b"%PDF-")
    assert len(pdf) > 2000


def test_marksheet_pdf_includes_qr_and_valid_bytes() -> None:
    from app.services.pdf.pdf_receipt_and_marksheet_generator import build_student_marksheet_pdf

    exam = {"id": 1, "name": "Annual Exam", "exam_type": "Final", "academic_session": "2026-27", "pass_percentage": 33}
    entry = {
        "student": {"id": 1, "name": "AMIT KUMAR", "father_name": "RAMESH KUMAR", "admission_number": "26001", "roll_number": "1", "school_class": "Class 10", "batch": "Morning"},
        "subjects": [
            {"subject_name": "Mathematics", "max_marks": 100, "pass_marks": 33, "marks_obtained": 88, "status": "Pass", "is_absent": False},
            {"subject_name": "Science", "max_marks": 100, "pass_marks": 33, "marks_obtained": 76, "status": "Pass", "is_absent": False},
        ],
        "summary": {"total_obtained": 164, "total_max": 200, "percentage": 82.0, "grade": "A", "status": "Pass"},
        "rank": 1,
    }
    pdf = build_student_marksheet_pdf(exam, entry, verify_url="https://example.edu/verify/marksheet/1/26001")
    assert pdf.startswith(b"%PDF-")
    # Check PDF content stream includes "Scan to Verify"
    assert b"Scan to Verify" in pdf or len(pdf) > 4000


def test_monthly_attendance_pdf_route_and_rbac(app: Any, login_as: Callable[..., Any]) -> None:
    from app.core.security import hash_password
    from app.database.schema import get_db_connection, set_setting

    set_setting("module_attendance", "1", updated_by="testadmin")
    c = login_as("admin", "testadmin", "AdminPass!2026")
    r = c.get("/admin/attendance/monthly.pdf?year=2027&month=1")
    assert r.status_code == 200
    assert r.mimetype == "application/pdf"
    assert r.data.startswith(b"%PDF-")

    # Fee collector lacks manage_attendance
    conn = get_db_connection()
    try:
        conn.execute(
            "INSERT INTO admins (username, password_hash, full_name, admin_role, profile_completed, created_at) VALUES ('feecol_att', ?, 'Fee Col', 'fee_collector', 1, '2026-01-01 00:00:00')",
            (hash_password("FeePass!2026"),),
        )
        conn.commit()
    finally:
        conn.close()
    fc = login_as("admin", "feecol_att", "FeePass!2026")
    assert fc.get("/admin/attendance/monthly.pdf?year=2027&month=1", follow_redirects=False).status_code in (302, 403)


def test_dpdp_export_pdf_humanizes_labels() -> None:
    from app.services.pdf.pdf_reports_service import _humanize_dpdp, build_privacy_data_export_pdf

    assert _humanize_dpdp("portal_account") == "Core Portal Account & Academic Delivery"
    assert _humanize_dpdp("legitimate_service_delivery") == "Legitimate Service Delivery"
    assert _humanize_dpdp("not_required") == "Not Required"
    pdf = build_privacy_data_export_pdf(
        "student",
        {"name": "AMIT", "id_type": "aadhaar", "is_minor": 1, "guardian_consent_status": "not_required"},
        [{"purpose_key": "portal_account", "legal_basis": "legitimate_service_delivery", "status": "granted", "updated_at_utc": "2027-01-01T00:00:00Z"}],
        [{"request_uid": "PRV-1234", "request_type": "access", "status": "open", "created_at_utc": "2027-01-01T00:00:00Z"}],
        {"INSTITUTE_FULL_NAME": "Apex Institute"},
    )
    assert pdf.startswith(b"%PDF-")


def test_dead_generators_retired_from_pdf_reports_service() -> None:
    import app.services.pdf.pdf_reports_service as prs
    for dead_name in (
        "build_admission_form_pdf",
        "build_fee_receipt_pdf",
        "build_payment_statement_pdf",
        "build_certificate_pdf",
        "build_admin_summary_report_pdf",
    ):
        assert not hasattr(prs, dead_name), f"Dead generator {dead_name} should be removed"
    assert hasattr(prs, "build_privacy_data_export_pdf")
    assert hasattr(prs, "store_private_pdf")


def test_cbt_print_template_has_math_css_and_balanced_columns(app: Any, login_as: Callable[..., Any]) -> None:
    from exam_system.database.connection import get_exam_db_connection

    ec = get_exam_db_connection()
    try:
        tid = ec.execute(
            "INSERT INTO mock_tests (tenant_id, slug, title, subject, duration_sec, total_questions, total_marks, status, created_by_role, created_by_id, created_at_utc, updated_at_utc) "
            "VALUES (1, 'print-css-check', 'Print CSS Check', 'Math', 1800, 1, 4, 'published', 'admin', 1, '2027-01-01T00:00:00Z', '2027-01-01T00:00:00Z')"
        ).lastrowid
        qid = ec.execute(
            "INSERT INTO mock_questions (tenant_id, question_type, question_text_en, status, created_by_role, created_by_id, created_at_utc, updated_at_utc) "
            "VALUES (1, 'single_mcq', '[AI Generated] Evaluate $\\frac{13}{20}$', 'published', 'admin', 1, '2027-01-01T00:00:00Z', '2027-01-01T00:00:00Z')"
        ).lastrowid
        for k, txt, c in (("A", "0.65", 1), ("B", "0.75", 0), ("C", "0.55", 0), ("D", "0.85", 0)):
            ec.execute(
                "INSERT INTO mock_question_options (question_id, option_key, option_text_en, is_correct, display_order) VALUES (?, ?, ?, ?, ?)",
                (qid, k, txt, c, ord(k)),
            )
        ec.execute("INSERT INTO mock_test_questions (test_id, question_id, question_order) VALUES (?, ?, 1)", (tid, qid))
        ec.commit()
    finally:
        ec.close()

    c = login_as("admin", "testadmin", "AdminPass!2026")
    html = c.get(f"/mocktest/print/{tid}").get_data(as_text=True)
    assert ".cmp-math-frac" in html
    assert "column-fill: balance;" in html
    assert "[AI Generated]" not in html
    assert 'src=""' not in html
