"""
AS Institute Portal — ReportLab Document Generators (`app/services/pdf/pdf_reports_service.py`)

Active generators retained for production (unused legacy generators retired in Phase 3):
  - `build_privacy_data_export_pdf` (DPDP Act 2023 Access / Portability PDF)
  - `store_private_pdf` (safe UUID storage outside public `static/`)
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

from app.core.validators.identity import mask_identity_number
from app.services.localization_service import format_indian_date
from app.services.pdf.styles import (
    PDF_COLORS,
    build_institute_doc_template,
    get_font_names,
    get_pdf_styles,
    safe_pdf_text,
)

_DPDP_VALUE_MAP: Dict[str, str] = {
    "portal_account": "Core Portal Account & Academic Delivery",
    "optional_identity_doc": "Optional Identity Document Retention",
    "sms_email_alerts": "Attendance, Fee & Exam Alerts",
    "analytics_improvement": "Academic Progress Analytics",
    "minor_educational_processing": "Guardian-Authorized Minor Processing",
    "legitimate_service_delivery": "Legitimate Service Delivery",
    "verifiable_parental_consent": "Verifiable Parental Consent",
    "not_required": "Not Required",
    "not_set": "Not Set",
    "aadhaar": "Aadhaar Card",
    "pan": "PAN Card",
    "voter_id": "Voter ID",
    "passport": "Passport",
    "driving_license": "Driving License",
    "school_id": "School ID",
}


def _humanize_dpdp(val: Any) -> str:
    if val is None or val == "":
        return "-"
    raw = str(val).strip()
    low = raw.lower()
    if low in _DPDP_VALUE_MAP:
        return _DPDP_VALUE_MAP[low]
    if "_" in raw and " " not in raw and "@" not in raw:
        return raw.replace("_", " ").title()
    if low in ("granted", "withdrawn", "open", "closed", "resolved", "rejected", "in_review", "access", "correction", "erasure", "portability", "grievance", "active", "inactive", "pending"):
        return raw.replace("_", " ").title()
    return raw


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


def _kv_table(pairs: Sequence[Tuple[str, Any]], col_widths: Tuple[float, float] = (58 * mm, 124 * mm)) -> Table:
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
) -> Table:
    st = get_pdf_styles()
    reg, bold, _ = get_font_names()
    table_data: List[List[Any]] = [[Paragraph(safe_pdf_text(h), st["ASCellHead"]) for h in headers]]
    for row in data_rows:
        table_data.append([Paragraph(safe_pdf_text(cell if cell not in (None, "") else "-"), st["ASCell"]) for cell in row])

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
    base_dir: Optional[str] = None,
) -> bytes:
    buf = io.BytesIO()
    doc = build_institute_doc_template(
        buf,
        doc_title=doc_title,
        cfg=cfg,
        ref_no=ref_no,
        logo_path=_resolve_logo(cfg, base_dir),
    )
    doc.build(story)
    return buf.getvalue()


def store_private_pdf(pdf_bytes: bytes, private_dir: str, prefix: str = "doc") -> Tuple[str, str]:
    """Persist a private PDF outside public static directories using a non-PII UUID filename."""
    os.makedirs(private_dir, exist_ok=True)
    safe_prefix = "".join(ch for ch in prefix.lower() if ch.isalnum() or ch == "_")[:20] or "doc"
    fname = f"{safe_prefix}_{secrets.token_hex(12)}.pdf"
    fpath = os.path.join(private_dir, fname)
    with open(fpath, "wb") as fh:
        fh.write(pdf_bytes)
    return fname, fpath


def build_privacy_data_export_pdf(
    user_role: str,
    user_profile: Dict[str, Any],
    consents: Sequence[Dict[str, Any]],
    requests_log: Sequence[Dict[str, Any]],
    cfg: Dict[str, Any],
    *,
    base_dir: Optional[str] = None,
) -> bytes:
    """DPDP Act 2023 Personal Data Export Summary PDF with fully humanized labels & values."""
    st = get_pdf_styles()
    profile_pairs = []
    for k, v in user_profile.items():
        if k in ("password_hash", "active_session_token", "token_hash", "mfa_secret_enc", "mfa_recovery_hashes"):
            continue
        if "national_id" in k or "aadhaar" in k:
            v = mask_identity_number(str(v or "")) or "Not Provided"
        elif k == "is_minor":
            v = "Yes" if str(v).strip().lower() in ("1", "true", "yes") else "No"
        elif k in ("id_type", "guardian_consent_status", "status"):
            v = _humanize_dpdp(v)
        elif k == "dob":
            v = format_indian_date(v) if v else "-"
        label = k.replace("_", " ").title().replace("Dob", "Date of Birth").replace("Id ", "ID ")
        profile_pairs.append((label, v))

    c_rows = [
        [
            _humanize_dpdp(c.get("purpose_key")),
            _humanize_dpdp(c.get("legal_basis")) if c.get("legal_basis") else str(c.get("policy_version") or "-"),
            _humanize_dpdp(c.get("status")),
            format_indian_date(c.get("updated_at_utc"), with_time=True),
        ]
        for c in consents
    ]
    r_rows = [
        [
            r.get("request_uid") or "-",
            _humanize_dpdp(r.get("request_type")),
            _humanize_dpdp(r.get("status")),
            format_indian_date(r.get("created_at_utc"), with_time=True),
        ]
        for r in requests_log
    ]
    story = [
        Paragraph("PERSONAL DATA EXPORT SUMMARY (DPDP ACT 2023)", st["ASDocType"]),
        Paragraph(
            "Generated in response to an authenticated Data Principal access request. Sensitive authentication secrets and full national ID numbers are redacted.",
            st["ASMuted"],
        ),
        Spacer(1, 3 * mm),
        Paragraph(f"Account Role: {safe_pdf_text(user_role.replace('_', ' ').title())}", st["ASSection"]),
        _kv_table(profile_pairs or [("Profile", "No profile attributes stored")]),
        Spacer(1, 4 * mm),
        Paragraph("Consent Records", st["ASSection"]),
        _data_table(["Purpose", "Legal Basis", "Status", "Updated"], c_rows, col_widths=[62 * mm, 44 * mm, 26 * mm, 50 * mm]),
        Spacer(1, 4 * mm),
        Paragraph("Privacy & Grievance Requests", st["ASSection"]),
        _data_table(["Reference", "Request Type", "Status", "Submitted"], r_rows, col_widths=[44 * mm, 44 * mm, 36 * mm, 58 * mm]),
    ]
    return _render_pdf(
        story,
        doc_title="DPDP Personal Data Export",
        cfg=cfg,
        ref_no=f"DSAR-{safe_pdf_text(user_role.upper())}",
        base_dir=base_dir,
    )
