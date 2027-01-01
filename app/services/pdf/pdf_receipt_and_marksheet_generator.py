"""
Coaching Management Portal — Sky-Blue Paper-Saving A4 PDF Engine (`core/pdf_engine.py`)
Pure-Python zero-dependency A4 PDF generator (works identically on Windows & PythonAnywhere):
  1. Candidate Copy A4 Print (`build_candidate_receipts_pdf`):
       - Prints ONLY Candidate Copy (never mixes Office Copy on the same A4 sheet).
       - Supports 1-per-A4 (`1up`), 2-per-A4 (`2up`), and 3-per-A4 (`3up`) layouts for BOTH
         single receipts and batch multi-receipt A4 packing with razor-sharp alignment and
         zero text/QR collisions.
       - Embeds institute logo, localized currency code/prefix, tuition + transport breakdown,
         collector attribution, and a scannable vector QR code (`/verify/receipt/<token>`).
  2. Separate Digital Office Copy (`build_office_copy_pdf`, `archive_office_copy_pdf`,
     `build_office_archive_zip`):
       - Generates a dedicated `OFFICE COPY - DIGITAL ARCHIVE` PDF for every fee transaction
         saved cleanly on disk under `storage/office_receipts/<YYYY-MM>/<receipt>_office.pdf`.
       - Bulk ZIP export by month / date range for safe local office archiving.
  3. Official Student Marksheet / Progress Report A4 PDF (`build_student_marksheet_pdf`).
  4. Multi-Page Attendance Register A4 PDF (`build_attendance_register_pdf`) — zero row cap.
"""

from __future__ import annotations

import io
import os
import re
import zipfile
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from app.config.settings import BASE_DIR, PHOTOS_DIR, get_institute_config, now_in_timezone
from app.database.schema import get_setting
from app.services.qr_generator import pdf_qr_draw_ops

# Sky-Blue Brand Palette (RGB 0..1)
_SKY_DARK = "0.01 0.35 0.56"      # #03598f
_SKY_PRIMARY = "0.01 0.52 0.78"   # #0284c7
_SKY_LIGHT_BG = "0.94 0.98 1.00"  # #f0f9ff
_SKY_BORDER = "0.73 0.90 0.99"    # #bae6fd
_SKY_ACCENT = "0.73 0.90 0.99"    # light sky text on dark banner
_OFFICE_DARK = "0.10 0.21 0.36"   # slate navy for office archive
_OFFICE_ACCENT = "0.99 0.82 0.38" # amber gold tag on office archive
_TEXT_DARK = "0.06 0.13 0.22"
_TEXT_MUTED = "0.36 0.45 0.55"
_GREEN_BG = "0.91 0.99 0.95"
_GREEN_BORDER = "0.09 0.64 0.34"
_GREEN_TEXT = "0.06 0.44 0.24"
_RED_TEXT = "0.78 0.13 0.15"
_AMBER_TEXT = "0.74 0.45 0.04"


def _pdf_escape(text: Any) -> str:
    s = str(text if text is not None else "")
    s = (
        s.replace("₹", "INR ")
        .replace("€", "EUR ")
        .replace("£", "GBP ")
        .replace("—", "-")
        .replace("–", "-")
        .replace("•", "|")
        .replace("✓", "OK")
    )
    return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _trunc(text: Any, max_len: int) -> str:
    s = str(text if text is not None else "").strip()
    if len(s) <= max_len:
        return s
    return s[: max(1, max_len - 2)].rstrip() + ".."


def _load_image_as_jpeg(abs_path: str) -> Optional[Tuple[bytes, int, int]]:
    """Load a JPG/PNG/WEBP image as RGB JPEG bytes + (width, height) for PDF embedding."""
    if not abs_path or not os.path.isfile(abs_path):
        return None
    try:
        with open(abs_path, "rb") as fh:
            data = fh.read()
        if data.startswith(b"\xff\xd8"):
            i = 2
            while i + 9 < len(data):
                if data[i] != 0xFF:
                    break
                marker = data[i + 1]
                if marker in (0xC0, 0xC1, 0xC2):
                    h = (data[i + 5] << 8) | data[i + 6]
                    w = (data[i + 7] << 8) | data[i + 8]
                    return data, w, h
                seg_len = (data[i + 2] << 8) | data[i + 3]
                if seg_len < 2:
                    break
                i += 2 + seg_len
        from PIL import Image
        im = Image.open(io.BytesIO(data))
        if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
            bg = Image.new("RGB", im.size, (255, 255, 255))
            im_rgba = im.convert("RGBA")
            bg.paste(im_rgba, mask=im_rgba.split()[-1])
            im = bg
        else:
            im = im.convert("RGB")
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=92)
        return buf.getvalue(), im.width, im.height
    except Exception:
        return None


def _load_logo_jpeg(cfg: Dict[str, Any]) -> Optional[Tuple[bytes, int, int]]:
    logo_rel = (cfg.get("LOGO_PATH") or "image/logo.jpg").strip().lstrip("/").replace("\\", "/")
    static_root = os.path.realpath(os.path.join(BASE_DIR, "app", "static"))
    cand = os.path.realpath(os.path.join(static_root, logo_rel))
    if not (cand == static_root or cand.startswith(static_root + os.sep)):
        return None
    return _load_image_as_jpeg(cand)


def _load_principal_signature_jpeg() -> Optional[Tuple[bytes, int, int]]:
    """
    Load uploaded Principal signature image from settings (`principal_signature_path`).
    Used STRICTLY on Admit Cards, Exam Marksheets/Results, and Student ID Cards.
    """
    try:
        fname = (get_setting("principal_signature_path", "") or "").strip()
    except Exception:
        fname = ""
    if not fname:
        return None
    cand = os.path.join(PHOTOS_DIR, os.path.basename(fname))
    return _load_image_as_jpeg(cand)


def _load_collector_signature_jpeg(fee_row: Dict[str, Any]) -> Optional[Tuple[bytes, int, int]]:
    """
    Load ONLY the fee submitter/collector's own uploaded signature image (`collector_signature_path`).
    NEVER falls back to Principal Signature; if missing, returns None so a blank signature space is drawn.
    """
    fname = str(fee_row.get("collector_signature_path") or "").strip()
    if not fname:
        return None
    cand = os.path.join(PHOTOS_DIR, os.path.basename(fname))
    return _load_image_as_jpeg(cand)


def _assemble_pdf(
    page_streams: List[bytes],
    logo_jpeg: Optional[Tuple[bytes, int, int]] = None,
    sig_jpeg: Optional[Tuple[bytes, int, int]] = None,
    extra_sigs: Optional[Dict[str, Tuple[bytes, int, int]]] = None,
) -> bytes:
    """Assemble a valid multi-page A4 portrait (595 x 842 pt) PDF 1.4 byte buffer."""
    objects: List[bytes] = []

    def add_obj(body: bytes) -> int:
        objects.append(body)
        return len(objects)

    catalog_id = add_obj(b"")  # placeholder 1
    pages_id = add_obj(b"")    # placeholder 2
    f1_id = add_obj(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    f2_id = add_obj(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>")

    xobjs: List[str] = []
    if logo_jpeg:
        raw_jpg, w, h = logo_jpeg
        im1_id = add_obj(
            f"<< /Type /XObject /Subtype /Image /Width {w} /Height {h} /ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode /Length {len(raw_jpg)} >>\nstream\n".encode("latin-1")
            + raw_jpg
            + b"\nendstream"
        )
        xobjs.append(f"/Im1 {im1_id} 0 R")
    if sig_jpeg:
        s_jpg, sw, sh = sig_jpeg
        im2_id = add_obj(
            f"<< /Type /XObject /Subtype /Image /Width {sw} /Height {sh} /ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode /Length {len(s_jpg)} >>\nstream\n".encode("latin-1")
            + s_jpg
            + b"\nendstream"
        )
        xobjs.append(f"/Im2 {im2_id} 0 R")
    if extra_sigs:
        for sig_name, (s_jpg, sw, sh) in extra_sigs.items():
            sid = add_obj(
                f"<< /Type /XObject /Subtype /Image /Width {sw} /Height {sh} /ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode /Length {len(s_jpg)} >>\nstream\n".encode("latin-1")
                + s_jpg
                + b"\nendstream"
            )
            xobjs.append(f"/{sig_name} {sid} 0 R")

    res_xobj = f" /XObject << {' '.join(xobjs)} >>" if xobjs else ""
    resources = f"<< /Font << /F1 {f1_id} 0 R /F2 {f2_id} 0 R >>{res_xobj} >>"

    page_ids: List[int] = []
    for stream in page_streams:
        content_id = add_obj(
            f"<< /Length {len(stream)} >>\nstream\n".encode("latin-1") + stream + b"\nendstream"
        )
        pid = add_obj(
            f"<< /Type /Page /Parent {pages_id} 0 R /MediaBox [0 0 595 842] /Resources {resources} /Contents {content_id} 0 R >>".encode("latin-1")
        )
        page_ids.append(pid)

    kids_str = " ".join(f"{pid} 0 R" for pid in page_ids)
    objects[catalog_id - 1] = f"<< /Type /Catalog /Pages {pages_id} 0 R >>".encode("latin-1")
    objects[pages_id - 1] = f"<< /Type /Pages /Kids [{kids_str}] /Count {len(page_ids)} >>".encode("latin-1")

    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets: List[int] = [0]
    for idx, obj in enumerate(objects, start=1):
        offsets.append(len(out))
        out.extend(f"{idx} 0 obj\n".encode("latin-1"))
        out.extend(obj)
        out.extend(b"\nendobj\n")

    xref_pos = len(out)
    out.extend(f"xref\n0 {len(objects) + 1}\n".encode("latin-1"))
    out.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("latin-1"))
    out.extend(
        f"trailer\n<< /Size {len(objects) + 1} /Root {catalog_id} 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("latin-1")
    )
    return bytes(out)


def _currency_prefix(cfg: Dict[str, Any]) -> str:
    return (cfg.get("CURRENCY_PDF_PREFIX") or cfg.get("CURRENCY_CODE") or "INR").strip()


def _contact_line(cfg: Dict[str, Any]) -> str:
    parts = [
        (cfg.get("INSTITUTE_ADDRESS") or cfg.get("INSTITUTE_LOCATION") or "").strip(),
        f"Ph: {cfg.get('INSTITUTE_PHONE')}" if cfg.get("INSTITUTE_PHONE") else "",
        f"Email: {cfg.get('INSTITUTE_EMAIL')}" if cfg.get("INSTITUTE_EMAIL") else "",
    ]
    return " | ".join(p for p in parts if p) or cfg.get("SUITE_NAME", "Coaching Management Portal")


_MONTH_ABBR = {
    "january": "Jan", "february": "Feb", "march": "Mar", "april": "Apr",
    "may": "May", "june": "Jun", "july": "Jul", "august": "Aug",
    "september": "Sep", "october": "Oct", "november": "Nov", "december": "Dec",
}


def _short_month_label(m: str) -> str:
    parts = str(m or "").strip().split()
    if len(parts) == 2:
        abbr = _MONTH_ABBR.get(parts[0].lower(), parts[0][:3].title())
        return f"{abbr} {parts[1]}"
    return str(m or "").strip()


def _parse_receipt_months(fee_row: Dict[str, Any]) -> List[str]:
    linked = fee_row.get("linked_months")
    if isinstance(linked, list) and linked:
        out = [str(x).strip() for x in linked if str(x).strip()]
        if out:
            return out
    raw = str(fee_row.get("covered_months") or fee_row.get("month_year") or "").strip()
    if not raw:
        return ["-"]
    parts = [p.strip() for p in raw.split(",") if p.strip()]
    return parts or [raw]


def _format_period_summary(months: List[str]) -> str:
    if not months:
        return "-"
    if len(months) == 1:
        return months[0]
    shorts = [_short_month_label(m) for m in months]
    if len(months) == 2:
        p0, p1 = shorts[0].split(), shorts[1].split()
        if len(p0) == 2 and len(p1) == 2 and p0[1] == p1[1]:
            return f"{p0[0]} & {p1[0]} {p0[1]} (2 Mos)"
        return f"{shorts[0]} & {shorts[1]} (2 Mos)"
    first_p = shorts[0].split()
    last_p = shorts[-1].split()
    if len(first_p) == 2 and len(last_p) == 2 and first_p[1] == last_p[1]:
        return f"{first_p[0]} - {last_p[0]} {first_p[1]} ({len(months)} Mos)"
    return f"{shorts[0]} - {shorts[-1]} ({len(months)} Mos)"


def _detect_is_lumpsum(fee_row: Dict[str, Any], months: List[str]) -> bool:
    if len(months) <= 1:
        return False
    if "is_lumpsum" in fee_row:
        return bool(fee_row.get("is_lumpsum"))
    notes_low = str(fee_row.get("notes") or "").lower()
    if "lump" in notes_low or "combined" in notes_low:
        return True
    items = fee_row.get("month_items")
    if isinstance(items, list) and len(items) > 1:
        amts = [float(it.get("amount") or 0.0) for it in items]
        if any(abs(a - round(a)) >= 0.01 for a in amts):
            return True
    return False


def _build_particular_rows(
    fee_row: Dict[str, Any],
    cur: str,
    *,
    is_3up: bool = False,
) -> Tuple[str, List[Tuple[str, str, bool, bool]]]:
    """
    Build structured Fee Particulars rows: `(left_text, right_text, is_sub_line, right_is_muted)`.
    - Multi-month periods are ALWAYS split cleanly onto multiple lines (zero single-line clipping).
    - Combined Lumpsum receipts display the total on the right with clear `(Combined Lumpsum)` label.
    - Standard per-month multi-month receipts itemize each month with its per-month amount on the right.
    """
    months = _parse_receipt_months(fee_row)
    period_summary = _format_period_summary(months)
    is_lumpsum = _detect_is_lumpsum(fee_row, months)

    total_amt = float(fee_row.get("amount") or 0.0)
    bus_amt = float(fee_row.get("bus_fee") or 0.0)
    tuition_amt = float(fee_row.get("tuition_fee") or 0.0)
    other_amt = float(fee_row.get("other_fee") or 0.0)
    if tuition_amt <= 0:
        tuition_amt = max(0.0, total_amt - bus_amt - other_amt)
    elif other_amt <= 0 and (total_amt - tuition_amt - bus_amt) >= 0.01:
        other_amt = round(total_amt - tuition_amt - bus_amt, 2)

    rows: List[Tuple[str, str, bool, bool]] = []
    item_num = 1

    if len(months) <= 1:
        m_lbl = months[0] if months else "-"
        rows.append((f"{item_num}. Tuition / Academic Fee ({m_lbl})", f"{cur} {tuition_amt:,.2f}", False, False))
        item_num += 1
        if bus_amt > 0:
            rows.append((f"{item_num}. Transport / Bus Fee ({m_lbl})", f"{cur} {bus_amt:,.2f}", False, False))
            item_num += 1
    elif is_lumpsum:
        rows.append((f"{item_num}. Tuition / Academic Fee", f"{cur} {tuition_amt:,.2f}", False, False))
        item_num += 1
        max_single = 3 if is_3up else 5
        if len(months) <= max_single:
            for idx, m in enumerate(months):
                right_tag = f"({len(months)} Months Total)" if idx == 0 else ""
                rows.append((f"     - {m}", right_tag, True, True))
        elif is_3up and len(months) > 8:
            # 3-up card has compact height: NEVER silently truncate months — show full range + compact summary
            rows.append((f"     - Period: {period_summary}", f"({len(months)} Months Total)", True, True))
            rows.append((f"     - First: {_short_month_label(months[0])}  |  Last: {_short_month_label(months[-1])}", "", True, True))
            rows.append((f"     - Includes all {len(months)} consecutive/selected months", "", True, True))
        elif is_3up:
            # 4..8 months on 3-up: pack 3 months per line so every month fits cleanly
            for i in range(0, len(months), 3):
                grp = months[i : i + 3]
                grp_lbl = " | ".join(_short_month_label(x) for x in grp)
                right_tag = f"({len(months)} Months Total)" if i == 0 else ""
                rows.append((f"     - {grp_lbl}", right_tag, True, True))
        else:
            # 6..24+ months on 1-up/2-up: neat 2-months-per-line layout (or 3-per-line when >16)
            step = 3 if len(months) > 16 else 2
            for i in range(0, len(months), step):
                pair = months[i : i + step]
                pair_lbl = "  |  ".join(_short_month_label(x) for x in pair)
                right_tag = f"({len(months)} Months Total)" if i == 0 else ""
                rows.append((f"     - {pair_lbl}", right_tag, True, True))
        if bus_amt > 0:
            rows.append((f"{item_num}. Transport / Bus Fee ({len(months)} Mos)", f"{cur} {bus_amt:,.2f}", False, False))
            item_num += 1
    else:
        month_items = fee_row.get("month_items")
        max_itemized = 3 if is_3up else 6
        if isinstance(month_items, list) and len(month_items) == len(months) and len(month_items) <= max_itemized:
            for m_it in month_items:
                m_lbl = str(m_it.get("month_year") or "-")
                m_t = float(m_it.get("tuition_fee") or 0.0)
                m_b = float(m_it.get("bus_fee") or 0.0)
                m_tot = float(m_it.get("amount") or (m_t + m_b))
                desc = f"{item_num}. {m_lbl} - Tuition + Bus Fee" if (m_t > 0 and m_b > 0) else (
                    f"{item_num}. {m_lbl} - Bus Fee" if (m_b > 0 and m_t <= 0) else f"{item_num}. {m_lbl} - Tuition Fee"
                )
                rows.append((desc, f"{cur} {m_tot:,.2f}", False, False))
                item_num += 1
        elif is_3up and len(months) > 8:
            rows.append((f"{item_num}. Tuition / Academic Fee ({len(months)} Months)", f"{cur} {tuition_amt:,.2f}", False, False))
            item_num += 1
            rows.append((f"     - Period: {period_summary}", f"({len(months)} Months)", True, True))
            rows.append((f"     - First: {_short_month_label(months[0])}  |  Last: {_short_month_label(months[-1])}", "", True, True))
            if bus_amt > 0:
                rows.append((f"{item_num}. Transport / Bus Fee ({len(months)} Months)", f"{cur} {bus_amt:,.2f}", False, False))
                item_num += 1
        else:
            rows.append((f"{item_num}. Tuition / Academic Fee ({len(months)} Months)", f"{cur} {tuition_amt:,.2f}", False, False))
            item_num += 1
            step = 3 if (is_3up or len(months) > 16) else 2
            for i in range(0, len(months), step):
                pair = months[i : i + step]
                pair_lbl = "  |  ".join(_short_month_label(x) for x in pair)
                right_tag = f"({len(months)} Months)" if i == 0 else ""
                rows.append((f"     - {pair_lbl}", right_tag, True, True))
            if bus_amt > 0:
                rows.append((f"{item_num}. Transport / Bus Fee ({len(months)} Months)", f"{cur} {bus_amt:,.2f}", False, False))
                item_num += 1

    if other_amt > 0:
        rows.append((f"{item_num}. Other / Misc Charges", f"{cur} {other_amt:,.2f}", False, False))
    return period_summary, rows


def _fit_box_dims(orig_w: int, orig_h: int, max_w: float, max_h: float) -> Tuple[float, float]:
    ow = max(1.0, float(orig_w or 1))
    oh = max(1.0, float(orig_h or 1))
    scale = min(max_w / ow, max_h / oh)
    return round(ow * scale, 2), round(oh * scale, 2)


def _estimate_receipt_card_height(fee_row: Dict[str, Any], *, is_3up: bool = False) -> float:
    """Compute a snug, content-hugging card height that cleanly fits multiline month rows without overflow."""
    if is_3up:
        return 250.0
    _, rows = _build_particular_rows(fee_row, "INR", is_3up=False)
    notes = str(fee_row.get("notes") or "").strip()

    content_h = 0.0
    for _, _, is_sub, _ in rows:
        content_h += 11.2 if is_sub else 14.2
    if notes:
        content_h += 11.5
    else:
        content_h += 11.0  # verification footer hint

    # Banner(44) + strip(2.5) + meta(19) + info_pad(8) + info(53) + body_pad(8) + body_zone + bot_pad(8) + footer(34)
    hdr_h, bot_pad = 17.0, 8.0
    tot_h, gap_tot = 22.0, 6.0
    min_box_h = hdr_h + content_h + bot_pad
    qr_box_h = 66.0 + 22.0  # 88pt
    body_zone = max(qr_box_h, min_box_h + gap_tot + tot_h)
    card_h = 44.0 + 2.5 + 19.0 + 8.0 + 53.0 + 8.0 + body_zone + 8.0 + 34.0
    return round(min(386.0, card_h), 1)


def _draw_receipt_card(
    fee_row: Dict[str, Any],
    cfg: Dict[str, Any],
    y_top: float,
    card_height: float,
    copy_banner: str,
    verify_url: str,
    has_logo: bool,
    generated_at: datetime,
    is_office: bool = False,
    has_sig: bool = False,
    sig_xobj_name: str = "Im2",
    logo_dims: Optional[Tuple[int, int]] = None,
    sig_dims: Optional[Tuple[int, int]] = None,
) -> List[str]:
    """
    Draw a cleanly aligned Sky-Blue branded receipt card inside [y_top - card_height, y_top].
    Splits multi-month periods cleanly onto multiple lines, displays Combined Lumpsum status
    explicitly in the right Amount column, and preserves collector signature & logo aspect ratios.
    """
    is_3up = card_height < 260.0
    y_bot = y_top - card_height
    x_left = 28.0
    card_w = 539.0
    x_right = x_left + card_w  # 567.0

    banner_h = 38.0 if is_3up else 44.0
    text_x = 74.0 if has_logo else 38.0
    inst_title = (cfg.get("INSTITUTE_FULL_NAME") or cfg.get("INSTITUTE_NAME") or "INSTITUTE PORTAL").upper()
    contact_str = _contact_line(cfg)
    cur = _currency_prefix(cfg)

    rec_no = str(fee_row.get("receipt_no") or f"FEE-{fee_row.get('id', '')}")
    period_summary, particular_rows = _build_particular_rows(fee_row, cur, is_3up=is_3up)
    pay_dt = str(fee_row.get("payment_date") or generated_at.strftime("%Y-%m-%d"))[:10]
    stu_name = str(fee_row.get("name") or fee_row.get("student_name") or "-")
    father = str(fee_row.get("father_name") or "-")
    cls_str = str(fee_row.get("school_class") or "-")
    batch_str = str(fee_row.get("batch") or "-")
    adm_no = str(fee_row.get("admission_number") or "-")
    roll_no = str(fee_row.get("roll_number") or "-")
    mode_str = str(fee_row.get("payment_mode") or "Cash")
    rec_by = str(fee_row.get("updated_by") or "Administration")
    notes = str(fee_row.get("notes") or "").strip()
    total_amt = float(fee_row.get("amount") or 0.0)

    header_rgb = _OFFICE_DARK if is_office else _SKY_DARK
    accent_rgb = _OFFICE_ACCENT if is_office else _SKY_ACCENT
    border_rgb = _OFFICE_DARK if is_office else _SKY_PRIMARY

    ops: List[str] = [
        f"1 1 1 rg {x_left:.1f} {y_bot:.1f} {card_w:.1f} {card_height:.1f} re f",
        f"1.1 w {border_rgb} RG {x_left:.1f} {y_bot:.1f} {card_w:.1f} {card_height:.1f} re S",
        f"{header_rgb} rg {x_left:.1f} {y_top - banner_h:.1f} {card_w:.1f} {banner_h:.1f} re f",
        f"{_SKY_PRIMARY} rg {x_left:.1f} {y_top - banner_h - 2.5:.1f} {card_w:.1f} 2.5 re f",
    ]
    if has_logo:
        l_sz = 26.0 if is_3up else 32.0
        ly = y_top - banner_h + (banner_h - l_sz) / 2.0
        ops.append(f"1 1 1 rg 36 {ly:.1f} {l_sz:.1f} {l_sz:.1f} re f")
        if logo_dims:
            lw, lh = _fit_box_dims(logo_dims[0], logo_dims[1], l_sz - 2.0, l_sz - 2.0)
            lx = 36.0 + (l_sz - lw) / 2.0
            ly_img = ly + (l_sz - lh) / 2.0
            ops.append(f"q {lw:.1f} 0 0 {lh:.1f} {lx:.1f} {ly_img:.1f} cm /Im1 Do Q")
        else:
            ops.append(f"q {l_sz - 2:.1f} 0 0 {l_sz - 2:.1f} 37 {ly + 1:.1f} cm /Im1 Do Q")
        text_x = 36.0 + l_sz + 10.0

    title_sz = 10.0 if is_3up else 11.4
    ops.extend([
        f"1 1 1 rg BT /F2 {title_sz} Tf {text_x:.1f} {y_top - (14.5 if is_3up else 16.0):.1f} Td ({_pdf_escape(_trunc(inst_title, 56))}) Tj ET",
        f"0.86 0.95 1 rg BT /F1 {6.8 if is_3up else 7.2} Tf {text_x:.1f} {y_top - (24.5 if is_3up else 27.0):.1f} Td ({_pdf_escape(_trunc(contact_str, 114))}) Tj ET",
        f"{accent_rgb} rg BT /F2 {6.9 if is_3up else 7.4} Tf {text_x:.1f} {y_top - banner_h + (3.8 if is_3up else 5.2):.1f} Td ({_pdf_escape(copy_banner)}) Tj ET",
    ])

    # Meta strip directly under banner (compact Period summary — zero ugly clipping)
    meta_h = 17.0 if is_3up else 19.0
    meta_y = y_top - banner_h - 2.5 - meta_h
    meta_f = 7.3 if is_3up else 7.8
    meta_ty = meta_y + (meta_h - meta_f) / 2.0 + 1.0
    ops.extend([
        f"{_SKY_LIGHT_BG} rg {x_left + 0.6:.1f} {meta_y:.1f} {card_w - 1.2:.1f} {meta_h:.1f} re f",
        f"{_SKY_DARK} rg BT /F2 {meta_f} Tf 36 {meta_ty:.1f} Td (Receipt No: {_pdf_escape(_trunc(rec_no, 30))}) Tj ET",
        f"{_SKY_DARK} rg BT /F2 {meta_f} Tf 256 {meta_ty:.1f} Td (Period: {_pdf_escape(_trunc(period_summary, 34))}) Tj ET",
        f"{_SKY_DARK} rg BT /F2 {meta_f} Tf 466 {meta_ty:.1f} Td (Date: {_pdf_escape(pay_dt)}) Tj ET",
        f"0.6 w {_SKY_BORDER} RG {x_left:.1f} {meta_y:.1f} m {x_right:.1f} {meta_y:.1f} l S",
    ])

    # Right column QR block geometry
    qr_size = 52.0 if is_3up else 66.0
    qr_pad = 5.0 if is_3up else 6.0
    qr_box_w = qr_size + qr_pad * 2.0
    qr_box_x = x_right - qr_box_w - 10.0
    left_area_right = qr_box_x - 10.0

    # Student details grid
    info_pad_top = 6.0 if is_3up else 8.0
    row_step = 13.0 if is_3up else 15.0
    info_h = (row_step * 3.0) + 8.0
    info_top = meta_y - info_pad_top
    info_bot = info_top - info_h
    f_sz = 7.6 if is_3up else 8.3

    ops.extend([
        f"0.98 0.99 1.00 rg 36 {info_bot:.1f} {card_w - 16:.1f} {info_h:.1f} re f",
        f"0.5 w {_SKY_BORDER} RG 36 {info_bot:.1f} {card_w - 16:.1f} {info_h:.1f} re S",
    ])

    col1_lbl, col1_val = 44.0, 102.0
    col2_lbl, col2_val = 312.0, 384.0
    ry = info_top - (11.5 if is_3up else 13.0)
    stu_disp = _trunc(stu_name, 34)
    ops.extend([
        f"{_TEXT_MUTED} rg BT /F2 {f_sz} Tf {col1_lbl:.1f} {ry:.1f} Td (Student) Tj ET",
        f"{_TEXT_DARK} rg BT /F2 {f_sz} Tf {col1_val:.1f} {ry:.1f} Td (: {_pdf_escape(stu_disp)}) Tj ET",
        f"{_TEXT_MUTED} rg BT /F2 {f_sz} Tf {col2_lbl:.1f} {ry:.1f} Td (Adm / Roll) Tj ET",
        f"{_TEXT_DARK} rg BT /F1 {f_sz} Tf {col2_val:.1f} {ry:.1f} Td (: {_pdf_escape(_trunc(adm_no, 12))} / {_pdf_escape(_trunc(roll_no, 8))}) Tj ET",
    ])
    ry -= row_step
    ops.extend([
        f"{_TEXT_MUTED} rg BT /F2 {f_sz} Tf {col1_lbl:.1f} {ry:.1f} Td (Guardian) Tj ET",
        f"{_TEXT_DARK} rg BT /F1 {f_sz} Tf {col1_val:.1f} {ry:.1f} Td (: {_pdf_escape(_trunc(father, 30))}) Tj ET",
        f"{_TEXT_MUTED} rg BT /F2 {f_sz} Tf {col2_lbl:.1f} {ry:.1f} Td (Class / Batch) Tj ET",
        f"{_TEXT_DARK} rg BT /F1 {f_sz} Tf {col2_val:.1f} {ry:.1f} Td (: {_pdf_escape(_trunc(cls_str, 12))} / {_pdf_escape(_trunc(batch_str, 10))}) Tj ET",
    ])
    ry -= row_step
    raw_phone = str(fee_row.get("phone") or "").strip()
    if raw_phone:
        from app.services.portal_helpers import mask_phone_value
        safe_mob = mask_phone_value(raw_phone, str(fee_row.get("gender") or ""))
        mode_mob_str = f"{mode_str} | Mob: {safe_mob}" if safe_mob else mode_str
    else:
        mode_mob_str = mode_str
    ops.extend([
        f"{_TEXT_MUTED} rg BT /F2 {f_sz} Tf {col1_lbl:.1f} {ry:.1f} Td (Pay / Mob) Tj ET",
        f"{_TEXT_DARK} rg BT /F1 {f_sz} Tf {col1_val:.1f} {ry:.1f} Td (: {_pdf_escape(_trunc(mode_mob_str, 30))}) Tj ET",
        f"{_TEXT_MUTED} rg BT /F2 {f_sz} Tf {col2_lbl:.1f} {ry:.1f} Td (Received By) Tj ET",
        f"{_TEXT_DARK} rg BT /F1 {f_sz} Tf {col2_val:.1f} {ry:.1f} Td (: {_pdf_escape(_trunc(rec_by, 20))}) Tj ET",
    ])

    # Lower Body Zone: Left = Multiline Particulars Table + Total Paid Bar; Right = QR Verification Card
    footer_h = 28.0 if is_3up else 34.0
    body_top = info_bot - (7.0 if is_3up else 8.0)
    body_bot = y_bot + footer_h + (6.0 if is_3up else 8.0)
    body_h = max(62.0, body_top - body_bot)

    tbl_x = 36.0
    tbl_w = left_area_right - tbl_x
    tot_h = 19.0 if is_3up else 22.0
    gap_tot = 5.0 if is_3up else 6.0
    box_h = max(38.0, body_h - tot_h - gap_tot)
    box_y = body_top - box_h
    hdr_h = 15.0 if is_3up else 17.0
    amt_col_x = tbl_x + tbl_w - (94.0 if is_3up else 104.0)

    ops.extend([
        f"{_SKY_LIGHT_BG} rg {tbl_x:.1f} {box_y + box_h - hdr_h:.1f} {tbl_w:.1f} {hdr_h:.1f} re f",
        f"0.7 w {_SKY_BORDER} RG {tbl_x:.1f} {box_y:.1f} {tbl_w:.1f} {box_h:.1f} re S",
        f"0.5 w {_SKY_BORDER} RG {tbl_x:.1f} {box_y + box_h - hdr_h:.1f} m {tbl_x + tbl_w:.1f} {box_y + box_h - hdr_h:.1f} l S",
        f"{_SKY_DARK} rg BT /F2 {7.5 if is_3up else 8.2} Tf {tbl_x + 8:.1f} {box_y + box_h - hdr_h + (4.5 if is_3up else 5.2):.1f} Td (Fee Particulars) Tj ET",
        f"{_SKY_DARK} rg BT /F2 {7.5 if is_3up else 8.2} Tf {amt_col_x:.1f} {box_y + box_h - hdr_h + (4.5 if is_3up else 5.2):.1f} Td (Amount ({_pdf_escape(cur)})) Tj ET",
    ])

    ly_cur = box_y + box_h - hdr_h - (10.0 if is_3up else 11.5)
    main_f = 7.5 if is_3up else 8.2
    sub_f = 6.8 if is_3up else 7.4
    main_step = 11.5 if is_3up else 14.2
    sub_step = 9.6 if is_3up else 11.2

    for row_idx, (left_txt, right_txt, is_sub, right_muted) in enumerate(particular_rows):
        remaining = len(particular_rows) - row_idx
        step_here = sub_step if is_sub else main_step
        if remaining > 1 and (ly_cur - step_here) < (box_y + 7.0):
            ops.append(
                f"{_TEXT_MUTED} rg BT /F1 {sub_f:.1f} Tf {tbl_x + 8:.1f} {ly_cur:.1f} Td (... +{remaining} more item(s) — see full ledger) Tj ET"
            )
            ly_cur -= sub_step
            break
        if ly_cur < box_y + 7.0:
            ops.append(
                f"{_TEXT_MUTED} rg BT /F1 {sub_f:.1f} Tf {tbl_x + 8:.1f} {box_y + 5.0:.1f} Td (... +{remaining} more item(s)) Tj ET"
            )
            break
        lf = sub_f if is_sub else main_f
        l_rgb = _TEXT_MUTED if is_sub else _TEXT_DARK
        l_font = "/F1"
        ops.append(
            f"{l_rgb} rg BT {l_font} {lf:.1f} Tf {tbl_x + 8:.1f} {ly_cur:.1f} Td ({_pdf_escape(_trunc(left_txt, 58))}) Tj ET"
        )
        if right_txt:
            r_rgb = _SKY_DARK if right_muted else _GREEN_TEXT
            r_font = "/F1" if right_muted else "/F2"
            rf = (sub_f - 0.1) if right_muted else main_f
            ops.append(
                f"{r_rgb} rg BT {r_font} {rf:.1f} Tf {amt_col_x:.1f} {ly_cur:.1f} Td ({_pdf_escape(_trunc(right_txt, 22))}) Tj ET"
            )
        ly_cur -= step_here

    if notes and (ly_cur > box_y + 4.5):
        ops.append(
            f"{_TEXT_MUTED} rg BT /F1 {6.6 if is_3up else 7.2} Tf {tbl_x + 8:.1f} {ly_cur:.1f} Td (Remarks: {_pdf_escape(_trunc(notes, 60))}) Tj ET"
        )
    elif not is_3up and (ly_cur > box_y + 5.5):
        ops.append(
            f"{_TEXT_MUTED} rg BT /F1 7.0 Tf {tbl_x + 8:.1f} {box_y + 5.5:.1f} Td (Confirmed & digitally archived. Scan QR to verify online.) Tj ET"
        )

    # Total Paid strip
    tot_y = box_y - gap_tot - tot_h
    tot_f = 8.4 if is_3up else 9.2
    paid_badge = f"[PAID | {_trunc(mode_str, 12)}]"
    badge_x = amt_col_x - 20.0
    ops.extend([
        f"{_GREEN_BG} rg {tbl_x:.1f} {tot_y:.1f} {tbl_w:.1f} {tot_h:.1f} re f",
        f"0.8 w {_GREEN_BORDER} RG {tbl_x:.1f} {tot_y:.1f} {tbl_w:.1f} {tot_h:.1f} re S",
        f"{_GREEN_TEXT} rg BT /F2 {tot_f} Tf {tbl_x + 8:.1f} {tot_y + (tot_h - tot_f) / 2.0 + 1.0:.1f} Td (TOTAL PAID: {_pdf_escape(cur)} {total_amt:,.2f}) Tj ET",
        f"{_GREEN_TEXT} rg BT /F2 {tot_f - 1.0:.1f} Tf {badge_x:.1f} {tot_y + (tot_h - tot_f) / 2.0 + 1.0:.1f} Td ({_pdf_escape(paid_badge)}) Tj ET",
    ])

    # Right-side Framed QR Verification Box
    qr_box_h = qr_size + 22.0
    qr_box_y = tot_y + max(0.0, (body_top - tot_y - qr_box_h) / 2.0)
    qr_x = qr_box_x + qr_pad
    qr_y = qr_box_y + 15.0
    ops.extend([
        f"1 1 1 rg {qr_box_x:.1f} {qr_box_y:.1f} {qr_box_w:.1f} {qr_box_h:.1f} re f",
        f"0.6 w {_SKY_BORDER} RG {qr_box_x:.1f} {qr_box_y:.1f} {qr_box_w:.1f} {qr_box_h:.1f} re S",
    ])
    ops.extend(pdf_qr_draw_ops(verify_url, qr_x, qr_y, qr_size))
    ops.append(
        f"{_SKY_DARK} rg BT /F2 {6.3 if is_3up else 6.8} Tf {qr_box_x + (qr_box_w - (46 if is_3up else 50)) / 2.0:.1f} {qr_box_y + 4.5:.1f} Td (Scan to Verify) Tj ET"
    )

    # Footer separator + Timestamp + Aspect-Ratio-Preserved Fee Collector Signature
    foot_line_y = y_bot + footer_h
    gen_str = generated_at.strftime("%d %b %Y %I:%M %p")
    sig_line_y = y_bot + (12.5 if is_3up else 14.0)
    ops.extend([
        f"0.5 w {_SKY_BORDER} RG 36 {foot_line_y:.1f} m {x_right - 8:.1f} {foot_line_y:.1f} l S",
        f"{_TEXT_MUTED} rg BT /F1 {6.5 if is_3up else 7.0} Tf 36 {y_bot + (6.2 if is_3up else 7.5):.1f} Td (Generated: {_pdf_escape(gen_str)} | {_pdf_escape(cfg.get('SUITE_NAME', 'Coaching Management Portal'))}) Tj ET",
        f"0.6 w {_TEXT_MUTED} RG 410 {sig_line_y:.1f} m 550 {sig_line_y:.1f} l S",
        f"{_TEXT_DARK} rg BT /F2 {6.9 if is_3up else 7.4} Tf 422 {y_bot + (4.5 if is_3up else 5.2):.1f} Td (Received By / Collector Sign) Tj ET",
    ])
    if has_sig:
        max_sw = 68.0 if is_3up else 86.0
        max_sh = 13.5 if is_3up else 18.0
        if sig_dims:
            sw, sh = _fit_box_dims(sig_dims[0], sig_dims[1], max_sw, max_sh)
        else:
            sw, sh = (56.0 if is_3up else 72.0), (11.0 if is_3up else 14.0)
        sx = 480.0 - (sw / 2.0)
        ops.append(f"q {sw:.1f} 0 0 {sh:.1f} {sx:.1f} {sig_line_y + 1.2:.1f} cm /{sig_xobj_name} Do Q")
    return ops


def build_candidate_receipts_pdf(
    fee_rows: List[Dict[str, Any]],
    verify_urls: List[str],
    layout: str = "2up",
    cfg: Optional[Dict[str, Any]] = None,
    generated_at: Optional[datetime] = None,
) -> bytes:
    """
    Build a neatly aligned Sky-Blue Student/Candidate-Copy A4 PDF.
      - 1-up prints compactly in the top half of A4 with a tear/cut line.
      - Uses ONLY the fee collector's own uploaded signature (aspect-ratio preserved);
        leaves a clean blank signature space if collector has not uploaded one.
    """
    info = cfg or get_institute_config()
    now_dt = generated_at or now_in_timezone()
    logo_jpeg = _load_logo_jpeg(info)
    logo_dims = (logo_jpeg[1], logo_jpeg[2]) if logo_jpeg else None
    has_logo = logo_jpeg is not None
    # Embed each distinct collector signature separately so batch prints never drop later collectors' signatures
    sig_map: Dict[str, Tuple[str, Tuple[bytes, int, int]]] = {}
    extra_sigs: Dict[str, Tuple[bytes, int, int]] = {}
    for fr in fee_rows:
        sp = str(fr.get("collector_signature_path") or "").strip()
        if not sp or sp in sig_map:
            continue
        loaded = _load_collector_signature_jpeg(fr)
        if loaded is not None:
            xname = f"Sig{len(sig_map)}"
            sig_map[sp] = (xname, loaded)
            extra_sigs[xname] = loaded
    lay = str(layout or "2up").strip().lower()

    if lay in ("1", "1up"):
        per_page = 1
    elif lay in ("3", "3up"):
        per_page = 3
    else:
        per_page = 2
    banner_tag = "STUDENT COPY  |  OFFICIAL FEE RECEIPT"

    page_streams: List[bytes] = []
    for start in range(0, max(1, len(fee_rows)), per_page):
        chunk = fee_rows[start : start + per_page]
        urls = verify_urls[start : start + per_page]
        ops: List[str] = []

        if per_page == 1:
            row, v_url = chunk[0], urls[0]
            c_h = _estimate_receipt_card_height(row, is_3up=False)
            y_top = 820.0
            row_sig = str(row.get("collector_signature_path") or "").strip()
            sig_entry = sig_map.get(row_sig)
            ops.extend(
                _draw_receipt_card(
                    fee_row=row,
                    cfg=info,
                    y_top=y_top,
                    card_height=c_h,
                    copy_banner=banner_tag,
                    verify_url=v_url,
                    has_logo=has_logo,
                    generated_at=now_dt,
                    is_office=False,
                    has_sig=bool(sig_entry),
                    sig_xobj_name=(sig_entry[0] if sig_entry else "Im2"),
                    logo_dims=logo_dims,
                    sig_dims=((sig_entry[1][1], sig_entry[1][2]) if sig_entry else None),
                )
            )
        elif per_page == 3:
            slot_tops = [824.0, 550.0, 276.0]
            card_h = 250.0
            cut_ys = [562.0, 288.0]
            for idx, (row, v_url) in enumerate(zip(chunk, urls)):
                row_sig = str(row.get("collector_signature_path") or "").strip()
                sig_entry = sig_map.get(row_sig)
                ops.extend(
                    _draw_receipt_card(
                        fee_row=row,
                        cfg=info,
                        y_top=slot_tops[idx],
                        card_height=card_h,
                        copy_banner=banner_tag,
                        verify_url=v_url,
                        has_logo=has_logo,
                        generated_at=now_dt,
                        is_office=False,
                        has_sig=bool(sig_entry),
                        sig_xobj_name=(sig_entry[0] if sig_entry else "Im2"),
                        logo_dims=logo_dims,
                        sig_dims=((sig_entry[1][1], sig_entry[1][2]) if sig_entry else None),
                    )
                )
                if idx < len(cut_ys) and idx < len(chunk) - 1:
                    cy = cut_ys[idx]
                    ops.extend([
                        f"0.7 w [5 4] 0 d 0.50 0.60 0.70 RG 28 {cy:.1f} m 567 {cy:.1f} l S [] 0 d",
                        f"0.42 0.52 0.62 rg BT /F1 6.8 Tf 268 {cy - 8.5:.1f} Td (--- Cut Here ---) Tj ET",
                    ])
        else:
            slot_tops = [820.0, 404.0]
            for idx, (row, v_url) in enumerate(zip(chunk, urls)):
                c_h = _estimate_receipt_card_height(row, is_3up=False)
                row_sig = str(row.get("collector_signature_path") or "").strip()
                sig_entry = sig_map.get(row_sig)
                ops.extend(
                    _draw_receipt_card(
                        fee_row=row,
                        cfg=info,
                        y_top=slot_tops[idx],
                        card_height=c_h,
                        copy_banner=banner_tag,
                        verify_url=v_url,
                        has_logo=has_logo,
                        generated_at=now_dt,
                        is_office=False,
                        has_sig=bool(sig_entry),
                        sig_xobj_name=(sig_entry[0] if sig_entry else "Im2"),
                        logo_dims=logo_dims,
                        sig_dims=((sig_entry[1][1], sig_entry[1][2]) if sig_entry else None),
                    )
                )
                if idx == 0 and len(chunk) > 1:
                    cy = 421.0
                    ops.extend([
                        f"0.7 w [5 4] 0 d 0.50 0.60 0.70 RG 28 {cy:.1f} m 567 {cy:.1f} l S [] 0 d",
                        f"0.42 0.52 0.62 rg BT /F1 7.0 Tf 268 {cy - 8.5:.1f} Td (--- Cut Here ---) Tj ET",
                    ])

        page_streams.append("\n".join(ops).encode("latin-1", errors="replace"))

    return _assemble_pdf(page_streams, logo_jpeg=logo_jpeg, extra_sigs=extra_sigs or None)


def build_combined_student_and_office_pdf(
    fee_row: Dict[str, Any],
    verify_url: str,
    cfg: Optional[Dict[str, Any]] = None,
    generated_at: Optional[datetime] = None,
) -> bytes:
    """
    Build a single A4 page containing BOTH:
      - Top half: STUDENT COPY (official fee receipt)
      - Bottom half: OFFICE COPY (accounting copy)
    """
    info = cfg or get_institute_config()
    now_dt = generated_at or now_in_timezone()
    logo_jpeg = _load_logo_jpeg(info)
    logo_dims = (logo_jpeg[1], logo_jpeg[2]) if logo_jpeg else None
    sig_jpeg = _load_collector_signature_jpeg(fee_row)
    sig_dims = (sig_jpeg[1], sig_jpeg[2]) if sig_jpeg else None
    has_logo = logo_jpeg is not None
    has_sig = sig_jpeg is not None
    c_h = _estimate_receipt_card_height(fee_row, is_3up=False)

    ops: List[str] = []
    ops.extend(
        _draw_receipt_card(
            fee_row=fee_row,
            cfg=info,
            y_top=820.0,
            card_height=c_h,
            copy_banner="STUDENT COPY  |  OFFICIAL FEE RECEIPT",
            verify_url=verify_url,
            has_logo=has_logo,
            generated_at=now_dt,
            is_office=False,
            has_sig=has_sig,
            logo_dims=logo_dims,
            sig_dims=sig_dims,
        )
    )
    ops.extend([
        "0.7 w [5 4] 0 d 0.50 0.60 0.70 RG 28 421.0 m 567 421.0 l S [] 0 d",
        "0.42 0.52 0.62 rg BT /F1 7.0 Tf 268 412.5 Td (--- Cut Here ---) Tj ET",
    ])
    ops.extend(
        _draw_receipt_card(
            fee_row=fee_row,
            cfg=info,
            y_top=404.0,
            card_height=c_h,
            copy_banner="OFFICE COPY  |  INSTITUTE RECORD",
            verify_url=verify_url,
            has_logo=has_logo,
            generated_at=now_dt,
            is_office=True,
            has_sig=has_sig,
            logo_dims=logo_dims,
            sig_dims=sig_dims,
        )
    )
    return _assemble_pdf(["\n".join(ops).encode("latin-1", errors="replace")], logo_jpeg=logo_jpeg, sig_jpeg=sig_jpeg)


def build_office_copy_pdf(
    fee_row: Dict[str, Any],
    verify_url: str,
    cfg: Optional[Dict[str, Any]] = None,
    generated_at: Optional[datetime] = None,
) -> bytes:
    """Build a dedicated `OFFICE COPY` PDF on demand directly from SQLite."""
    info = cfg or get_institute_config()
    now_dt = generated_at or now_in_timezone()
    logo_jpeg = _load_logo_jpeg(info)
    logo_dims = (logo_jpeg[1], logo_jpeg[2]) if logo_jpeg else None
    sig_jpeg = _load_collector_signature_jpeg(fee_row)
    sig_dims = (sig_jpeg[1], sig_jpeg[2]) if sig_jpeg else None
    c_h = _estimate_receipt_card_height(fee_row, is_3up=False)
    y_top = 820.0
    y_bot = y_top - c_h
    ops = _draw_receipt_card(
        fee_row=fee_row,
        cfg=info,
        y_top=y_top,
        card_height=c_h,
        copy_banner="OFFICE COPY  |  INSTITUTE RECORD",
        verify_url=verify_url,
        has_logo=(logo_jpeg is not None),
        generated_at=now_dt,
        is_office=True,
        has_sig=(sig_jpeg is not None),
        logo_dims=logo_dims,
        sig_dims=sig_dims,
    )
    meta_box_h = 50.0
    meta_box_y = y_bot - 8.0 - meta_box_h
    cut_y = meta_box_y - 12.0
    ops.extend([
        f"{_SKY_LIGHT_BG} rg 28 {meta_box_y:.1f} 539 {meta_box_h:.1f} re f",
        f"0.7 w {_SKY_BORDER} RG 28 {meta_box_y:.1f} 539 {meta_box_h:.1f} re S",
        f"{_OFFICE_DARK} rg BT /F2 8.2 Tf 38 {meta_box_y + 34.0:.1f} Td (OFFICE RECORD METADATA) Tj ET",
        f"{_TEXT_DARK} rg BT /F1 7.6 Tf 38 {meta_box_y + 20.5:.1f} Td (Verify URL: {_pdf_escape(_trunc(verify_url, 88))}) Tj ET",
        f"{_TEXT_MUTED} rg BT /F1 7.4 Tf 38 {meta_box_y + 8.0:.1f} Td (Generated At: {_pdf_escape(now_dt.strftime('%Y-%m-%d %H:%M:%S'))} | Fee ID: #{fee_row.get('id', '')} | Receipt: {_pdf_escape(fee_row.get('receipt_no') or '')}) Tj ET",
        f"0.7 w [5 4] 0 d 0.50 0.60 0.70 RG 28 {cut_y:.1f} m 567 {cut_y:.1f} l S [] 0 d",
        f"0.42 0.52 0.62 rg BT /F1 7.0 Tf 268 {cut_y - 9.0:.1f} Td (--- Cut Here ---) Tj ET",
    ])
    return _assemble_pdf(["\n".join(ops).encode("latin-1", errors="replace")], logo_jpeg=logo_jpeg, sig_jpeg=sig_jpeg)


def archive_office_copy_pdf(
    fee_row: Dict[str, Any],
    verify_url: str,
    cfg: Optional[Dict[str, Any]] = None,
) -> str:
    """Retained for backwards API compatibility; office copies are now generated on demand from DB."""
    return ""


def build_office_archive_zip(
    fee_rows: List[Dict[str, Any]],
    base_verify_url: str,
    cfg: Optional[Dict[str, Any]] = None,
) -> Tuple[bytes, str]:
    """Generate Office Copy PDFs dynamically from DB rows (deduped by receipt_no) into an in-memory ZIP."""
    info = cfg or get_institute_config()
    buf = io.BytesIO()
    seen_rcpts = set()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for row in fee_rows:
            rcpt_key = str(row.get("receipt_no") or f"FEE_{row.get('id', 0)}").strip()
            if rcpt_key in seen_rcpts:
                continue
            seen_rcpts.add(rcpt_key)
            token = str(row.get("verify_token") or "")
            v_url = f"{base_verify_url.rstrip('/')}/verify/receipt/{token}" if token else base_verify_url
            safe_rcpt = re.sub(r"[^A-Za-z0-9_.-]", "_", rcpt_key)
            pdf_data = build_office_copy_pdf(row, v_url, cfg=info)
            zf.writestr(f"{safe_rcpt}_office.pdf", pdf_data)
    stamp = now_in_timezone().strftime("%Y%m%d_%H%M")
    return buf.getvalue(), f"office_receipts_archive_{stamp}.zip"


def build_student_marksheet_pdf(
    exam: Dict[str, Any],
    entry: Dict[str, Any],
    cfg: Optional[Dict[str, Any]] = None,
    admit_card: Optional[Dict[str, Any]] = None,
    generated_at: Optional[datetime] = None,
    verify_url: str = "",
) -> bytes:
    """
    Build an official Sky-Blue A4 Student Progress Marksheet PDF for on-demand download
    from the Student Portal and Exam Results Console.
    """
    info = cfg or get_institute_config()
    now_dt = generated_at or now_in_timezone()
    logo_jpeg = _load_logo_jpeg(info)
    sig_jpeg = _load_principal_signature_jpeg()
    has_logo = logo_jpeg is not None
    has_sig = sig_jpeg is not None

    stu = entry.get("student") or {}
    subjects = entry.get("subjects") or []
    summary = entry.get("summary") or {}
    rank = entry.get("rank", "-")
    inst_title = (info.get("INSTITUTE_FULL_NAME") or info.get("INSTITUTE_NAME") or "INSTITUTE PORTAL").upper()
    contact_str = _contact_line(info)

    ops: List[str] = [
        # Full page double border
        f"1.2 w {_SKY_PRIMARY} RG 24 24 547 794 re S",
        f"0.4 w {_SKY_BORDER} RG 29 29 537 784 re S",
        # Top Sky-Blue Header Banner
        f"{_SKY_DARK} rg 29 742 537 71 re f",
        f"{_SKY_PRIMARY} rg 29 738 537 4 re f",
    ]
    text_x = 42.0
    if has_logo:
        ops.append("1 1 1 rg 40 754 46 46 re f")
        ops.append("q 44 0 0 44 41 755 cm /Im1 Do Q")
        text_x = 98.0

    ops.extend([
        f"1 1 1 rg BT /F2 14.0 Tf {text_x:.1f} 790 Td ({_pdf_escape(_trunc(inst_title, 48))}) Tj ET",
        f"0.86 0.95 1 rg BT /F1 8.0 Tf {text_x:.1f} 773 Td ({_pdf_escape(_trunc(contact_str, 108))}) Tj ET",
        f"{_SKY_ACCENT} rg BT /F2 10.0 Tf {text_x:.1f} 753 Td (OFFICIAL STATEMENT OF MARKS / PROGRESS REPORT) Tj ET",
    ])

    # Exam Title Banner
    exam_bar = f"{exam.get('name', 'Examination')}  |  Type: {exam.get('exam_type', 'Term')}  |  Session: {exam.get('academic_session', '-')}"
    ops.extend([
        f"{_SKY_LIGHT_BG} rg 40 704 515 24 re f",
        f"0.7 w {_SKY_BORDER} RG 40 704 515 24 re S",
        f"{_SKY_DARK} rg BT /F2 10.0 Tf 50 712 Td ({_pdf_escape(_trunc(exam_bar, 82))}) Tj ET",
    ])

    # Student Profile Card
    ops.extend([
        "0.99 0.995 1 rg 40 618 515 76 re f",
        f"0.6 w {_SKY_BORDER} RG 40 618 515 76 re S",
    ])
    exam_roll = (admit_card or {}).get("exam_roll_number") or stu.get("roll_number") or "-"
    p_rows = [
        ("Student Name", str(stu.get("name") or "-"), "Exam Roll No", str(exam_roll)),
        ("Father / Guardian", str(stu.get("father_name") or "-"), "Admission No", str(stu.get("admission_number") or "-")),
        ("Class / Batch", f"{stu.get('school_class') or '-'} / {stu.get('batch') or '-'}", "Class Roll No", str(stu.get("roll_number") or "-")),
    ]
    py = 676.0
    for l1, v1, l2, v2 in p_rows:
        ops.extend([
            f"{_TEXT_MUTED} rg BT /F2 8.6 Tf 50 {py:.1f} Td ({_pdf_escape(l1)}) Tj ET",
            f"{_TEXT_DARK} rg BT /F2 8.8 Tf 142 {py:.1f} Td (: {_pdf_escape(_trunc(v1, 28))}) Tj ET",
            f"{_TEXT_MUTED} rg BT /F2 8.6 Tf 335 {py:.1f} Td ({_pdf_escape(l2)}) Tj ET",
            f"{_TEXT_DARK} rg BT /F1 8.8 Tf 415 {py:.1f} Td (: {_pdf_escape(_trunc(v2, 22))}) Tj ET",
        ])
        py -= 20.0

    # Marks Table Header
    ty = 580.0
    ops.extend([
        f"{_SKY_DARK} rg 40 {ty:.1f} 515 24 re f",
        f"1 1 1 rg BT /F2 8.8 Tf 48 {ty + 8:.1f} Td (#) Tj ET",
        f"1 1 1 rg BT /F2 8.8 Tf 76 {ty + 8:.1f} Td (Subject) Tj ET",
        f"1 1 1 rg BT /F2 8.8 Tf 285 {ty + 8:.1f} Td (Max Marks) Tj ET",
        f"1 1 1 rg BT /F2 8.8 Tf 355 {ty + 8:.1f} Td (Pass Marks) Tj ET",
        f"1 1 1 rg BT /F2 8.8 Tf 428 {ty + 8:.1f} Td (Obtained) Tj ET",
        f"1 1 1 rg BT /F2 8.8 Tf 496 {ty + 8:.1f} Td (Status) Tj ET",
    ])

    row_h = 22.0 if len(subjects) <= 16 else max(15.5, 352.0 / min(len(subjects), 22))
    cur_y = ty - row_h
    for idx, sub in enumerate(subjects[:22], start=1):
        bg = "0.97 0.99 1.00" if idx % 2 == 0 else "1 1 1"
        st_lbl = str(sub.get("status") or "-")
        st_color = _GREEN_TEXT if st_lbl == "Pass" else (_RED_TEXT if st_lbl in ("Fail", "Absent") else _AMBER_TEXT)
        obt_str = "ABSENT" if sub.get("is_absent") else (f"{float(sub['marks_obtained']):g}" if sub.get("marks_obtained") is not None else "-")
        ops.extend([
            f"{bg} rg 40 {cur_y:.1f} 515 {row_h:.1f} re f",
            f"0.4 w {_SKY_BORDER} RG 40 {cur_y:.1f} 515 {row_h:.1f} re S",
            f"{_TEXT_DARK} rg BT /F1 8.6 Tf 48 {cur_y + 7:.1f} Td ({idx}) Tj ET",
            f"{_TEXT_DARK} rg BT /F2 8.6 Tf 76 {cur_y + 7:.1f} Td ({_pdf_escape(_trunc(sub.get('subject_name') or '-', 34))}) Tj ET",
            f"{_TEXT_DARK} rg BT /F1 8.6 Tf 298 {cur_y + 7:.1f} Td ({float(sub.get('max_marks') or 0):g}) Tj ET",
            f"{_TEXT_DARK} rg BT /F1 8.6 Tf 368 {cur_y + 7:.1f} Td ({float(sub.get('pass_marks') or 0):g}) Tj ET",
            f"{_TEXT_DARK} rg BT /F2 8.8 Tf 436 {cur_y + 7:.1f} Td ({_pdf_escape(obt_str)}) Tj ET",
            f"{st_color} rg BT /F2 8.6 Tf 496 {cur_y + 7:.1f} Td ({_pdf_escape(st_lbl)}) Tj ET",
        ])
        cur_y -= row_h

    # Summary Box
    sum_y = max(140.0, cur_y - 76.0)
    res_status = str(summary.get("status") or "Pending")
    is_pass = res_status == "Pass"
    s_bg = _GREEN_BG if is_pass else "1.00 0.95 0.95"
    s_bd = _GREEN_BORDER if is_pass else _RED_TEXT
    s_tx = _GREEN_TEXT if is_pass else _RED_TEXT

    ops.extend([
        f"{s_bg} rg 40 {sum_y:.1f} 515 62 re f",
        f"0.9 w {s_bd} RG 40 {sum_y:.1f} 515 62 re S",
        f"{_TEXT_DARK} rg BT /F2 9.5 Tf 52 {sum_y + 39:.1f} Td (Total Marks: {summary.get('total_obtained', 0):g} / {summary.get('total_max', 0):g}) Tj ET",
        f"{_TEXT_DARK} rg BT /F2 9.5 Tf 245 {sum_y + 39:.1f} Td (Percentage: {summary.get('percentage', 0)}%) Tj ET",
        f"{_TEXT_DARK} rg BT /F2 9.5 Tf 410 {sum_y + 39:.1f} Td (Grade: {_pdf_escape(summary.get('grade', '-'))}) Tj ET",
        f"{s_tx} rg BT /F2 10.5 Tf 52 {sum_y + 15:.1f} Td (FINAL RESULT: {_pdf_escape(res_status.upper())}) Tj ET",
        f"{_SKY_DARK} rg BT /F2 9.5 Tf 245 {sum_y + 15:.1f} Td (Class Rank: #{_pdf_escape(rank)}) Tj ET",
        f"{_TEXT_MUTED} rg BT /F1 8.0 Tf 410 {sum_y + 15:.1f} Td (Pass Criteria: {exam.get('pass_percentage', 33):g}%) Tj ET",
    ])

    # Signatories, Verification QR & Footer (embeds uploaded Principal Signature Image when configured)
    qr_payload = (verify_url or "").strip() or (
        f"MARKSHEET|{exam.get('id', '')}|{stu.get('admission_number') or stu.get('id', '')}|"
        f"{summary.get('total_obtained', 0):g}/{summary.get('total_max', 0):g}|{res_status.upper()}"
    )
    qr_ops = pdf_qr_draw_ops(qr_payload, x=496.0, y=148.0, size_pt=46.0)
    ops.extend([
        f"0.6 w {_TEXT_MUTED} RG 55 88 m 195 88 l S",
        f"{_TEXT_DARK} rg BT /F2 8.2 Tf 88 76 Td (Class Teacher) Tj ET",
        f"0.6 w {_TEXT_MUTED} RG 232 88 m 368 88 l S",
        f"{_TEXT_DARK} rg BT /F2 8.2 Tf 264 76 Td (Exam Controller) Tj ET",
        f"0.6 w {_TEXT_MUTED} RG 405 88 m 542 88 l S",
        f"{_TEXT_DARK} rg BT /F2 8.2 Tf 436 76 Td (Principal / Director) Tj ET",
        f"{_TEXT_MUTED} rg BT /F1 7.2 Tf 42 42 Td (Generated: {_pdf_escape(now_dt.strftime('%d %b %Y %I:%M %p'))} | Official Digital Marksheet - {_pdf_escape(info.get('SUITE_NAME', 'Coaching Management Portal'))}) Tj ET",
        "1 1 1 rg 492 144 54 54 re f",
        f"0.5 w {_SKY_BORDER} RG 492 144 54 54 re S",
        *qr_ops,
        f"{_TEXT_MUTED} rg BT /F2 6.2 Tf 496 136 Td (Scan to Verify) Tj ET",
    ])
    if has_sig:
        ops.append("q 112 0 0 34 418 91 cm /Im2 Do Q")
    return _assemble_pdf(["\n".join(ops).encode("latin-1", errors="replace")], logo_jpeg=logo_jpeg, sig_jpeg=sig_jpeg)


def build_attendance_register_pdf(
    att_date: str,
    school_class: str,
    batch: str,
    students: List[Dict[str, Any]],
    att_map: Dict[int, str],
    cfg: Optional[Dict[str, Any]] = None,
) -> bytes:
    """
    Redesigned branded Sky-Blue multi-page A4 Daily Attendance Register PDF:
      - Logo + Institute Name + About/Tagline & Address in crisp Sky-Blue top header
      - Removes redundant Serial (#) column & redundant Class/Batch column when class is in banner
      - Larger readable 10pt typography & higher-contrast white / light-sky zebra striping
      - Preserves Green (Present), Red (Absent), Amber (Leave) status colors + Principal signature
    """
    info = cfg or get_institute_config()
    logo_jpeg = _load_logo_jpeg(info)
    has_logo = logo_jpeg is not None

    inst_title = (info.get("INSTITUTE_FULL_NAME") or info.get("INSTITUTE_NAME") or "INSTITUTE PORTAL").upper()
    about_line = (info.get("INSTITUTE_TAGLINE") or info.get("ABOUT_TEXT") or "").strip()
    contact_line = _contact_line(info)
    show_class_col = not bool((school_class or "").strip())
    banner_meta = f"DAILY ATTENDANCE REGISTER  |  Date: {att_date}  |  Class: {school_class or 'All Classes'}  |  Batch: {batch or 'All Batches'}"

    p_cnt = a_cnt = l_cnt = u_cnt = 0
    for st in students:
        st_val = att_map.get(int(st["id"]), "Not Marked")
        if st_val == "Present":
            p_cnt += 1
        elif st_val == "Absent":
            a_cnt += 1
        elif st_val == "Leave":
            l_cnt += 1
        else:
            u_cnt += 1

    per_page = 25
    row_h = 24.0
    total_pages = max(1, (len(students) + per_page - 1) // per_page)
    page_streams: List[bytes] = []

    for page_idx in range(total_pages):
        chunk = students[page_idx * per_page : (page_idx + 1) * per_page]
        text_x = 92.0 if has_logo else 38.0
        ops: List[str] = [
            f"0.8 w {_SKY_PRIMARY} RG 24 24 547 794 re S",
            f"{_SKY_DARK} rg 24 750 547 68 re f",
            f"{_SKY_PRIMARY} rg 24 746 547 4 re f",
        ]
        if has_logo:
            ops.append("1 1 1 rg 34 759 48 48 re f")
            ops.append("q 46 0 0 46 35 760 cm /Im1 Do Q")

        ops.extend([
            f"1 1 1 rg BT /F2 13.5 Tf {text_x:.1f} 798 Td ({_pdf_escape(_trunc(inst_title, 48))}) Tj ET",
            f"{_SKY_ACCENT} rg BT /F2 8.4 Tf {text_x:.1f} 782 Td ({_pdf_escape(_trunc(about_line or 'Excellence in Academic & Career Mentorship', 82))}) Tj ET",
            f"0.90 0.96 1 rg BT /F1 7.8 Tf {text_x:.1f} 766 Td ({_pdf_escape(_trunc(contact_line, 98))}) Tj ET",
            "0.89 0.95 1.00 rg 24 720 547 24 re f",
            f"0.7 w {_SKY_BORDER} RG 24 720 547 24 re S",
            f"{_SKY_DARK} rg BT /F2 9.4 Tf 36 729 Td ({_pdf_escape(_trunc(banner_meta, 112))}) Tj ET",
            f"{_SKY_PRIMARY} rg 28 692 539 24 re f",
            "1 1 1 rg BT /F2 10.2 Tf 38 700.5 Td (Roll) Tj ET",
            "1 1 1 rg BT /F2 10.2 Tf 96 700.5 Td (Student Name) Tj ET",
        ])
        if show_class_col:
            ops.extend([
                "1 1 1 rg BT /F2 10.2 Tf 310 700.5 Td (Class / Batch) Tj ET",
                "1 1 1 rg BT /F2 10.2 Tf 420 700.5 Td (Adm No) Tj ET",
                "1 1 1 rg BT /F2 10.2 Tf 498 700.5 Td (Status) Tj ET",
            ])
        else:
            ops.extend([
                "1 1 1 rg BT /F2 10.2 Tf 378 700.5 Td (Admission No) Tj ET",
                "1 1 1 rg BT /F2 10.2 Tf 492 700.5 Td (Status) Tj ET",
            ])

        y_top = 692.0
        for row_idx, st in enumerate(chunk):
            y_row_bot = y_top - row_h
            y_txt = y_row_bot + 8.0
            sid = int(st["id"])
            status = att_map.get(sid, "Not Marked")
            st_col = _GREEN_TEXT if status == "Present" else (_RED_TEXT if status == "Absent" else (_AMBER_TEXT if status == "Leave" else _TEXT_MUTED))

            if row_idx % 2 == 1:
                ops.append(f"0.90 0.95 0.99 rg 28 {y_row_bot:.1f} 539 {row_h:.1f} re f")
            else:
                ops.append(f"1.00 1.00 1.00 rg 28 {y_row_bot:.1f} 539 {row_h:.1f} re f")
            ops.append(f"0.5 w 0.72 0.82 0.90 RG 28 {y_row_bot:.1f} m 567 {y_row_bot:.1f} l S")

            ops.extend([
                f"{_TEXT_DARK} rg BT /F2 10.4 Tf 38 {y_txt:.1f} Td ({_pdf_escape(_trunc(st.get('roll_number') or '-', 6))}) Tj ET",
                f"{_TEXT_DARK} rg BT /F1 10.6 Tf 96 {y_txt:.1f} Td ({_pdf_escape(_trunc(st.get('name') or '', 28 if show_class_col else 38))}) Tj ET",
            ])
            if show_class_col:
                ops.extend([
                    f"{_TEXT_MUTED} rg BT /F1 9.6 Tf 310 {y_txt:.1f} Td ({_pdf_escape(_trunc(st.get('school_class') or '-', 12))} / {_pdf_escape(_trunc(st.get('batch') or '-', 8))}) Tj ET",
                    f"{_TEXT_DARK} rg BT /F1 10.0 Tf 420 {y_txt:.1f} Td ({_pdf_escape(_trunc(st.get('admission_number') or '-', 12))}) Tj ET",
                    f"{st_col} rg BT /F2 10.5 Tf 498 {y_txt:.1f} Td ({_pdf_escape(status)}) Tj ET",
                ])
            else:
                ops.extend([
                    f"{_TEXT_DARK} rg BT /F1 10.2 Tf 378 {y_txt:.1f} Td ({_pdf_escape(_trunc(st.get('admission_number') or '-', 14))}) Tj ET",
                    f"{st_col} rg BT /F2 10.6 Tf 492 {y_txt:.1f} Td ({_pdf_escape(status)}) Tj ET",
                ])
            y_top = y_row_bot

        ops.extend([
            f"0.8 w {_SKY_BORDER} RG 28 60 m 567 60 l S",
            f"{_SKY_DARK} rg BT /F2 9.0 Tf 34 40 Td (Summary: Present={p_cnt}  |  Absent={a_cnt}  |  Leave={l_cnt}  |  Unmarked={u_cnt}  |  Total={len(students)}) Tj ET",
            f"{_TEXT_MUTED} rg BT /F2 8.6 Tf 504 40 Td (Page {page_idx + 1} of {total_pages}) Tj ET",
        ])
        page_streams.append("\n".join(ops).encode("latin-1", errors="replace"))

    return _assemble_pdf(page_streams, logo_jpeg=logo_jpeg)


def build_monthly_attendance_matrix_pdf(
    matrix: Dict[str, Any],
    cfg: Optional[Dict[str, Any]] = None,
    *,
    cls_filter: str = "",
    batch_filter: str = "",
) -> bytes:
    """
    Build a crisp Landscape A4 Monthly Attendance Matrix PDF using pure-Python ReportLab.
    Automatically paginates with repeated header rows and color-coded P/A/L day cells.
    """
    from reportlab.lib import colors
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, Spacer, Table, TableStyle
    from app.services.pdf.styles import (
        PDF_COLORS,
        build_institute_doc_template,
        get_font_names,
        get_pdf_styles,
        safe_pdf_text,
    )

    info = cfg or get_institute_config()
    st = get_pdf_styles()
    reg_font, bold_font, _ = get_font_names()

    logo_rel = str(info.get("LOGO_PATH") or "image/logo.jpg").strip().lstrip("/").replace("\\", "/")
    logo_cand = os.path.join(BASE_DIR, "app", "static", logo_rel)
    logo_path = logo_cand if os.path.isfile(logo_cand) else None

    rows = list(matrix.get("rows") or [])
    days = list(matrix.get("days") or [])
    is_whole_year = bool(matrix.get("is_whole_year"))
    month_label = str(matrix.get("month_label") or "Attendance Report")
    scope_txt = "  •  ".join(p for p in [f"Class: {cls_filter}" if cls_filter else "All Classes", f"Batch: {batch_filter}" if batch_filter else "All Batches"] if p)

    usable_w = 269.0 * mm  # A4 landscape (297mm) - 2*14mm margins
    if is_whole_year or not days:
        headers = ["#", "Adm No", "Roll", "Student Name", "Class / Batch", "Present", "Absent", "Leave", "Marked", "Attendance %"]
        col_widths = [10 * mm, 24 * mm, 16 * mm, 76 * mm, 41 * mm, 20 * mm, 20 * mm, 20 * mm, 20 * mm, 22 * mm]
        data_rows = [headers]
        for idx, r in enumerate(rows, start=1):
            data_rows.append([
                str(idx),
                str(r.get("admission_number") or "-"),
                str(r.get("roll_number") or "-"),
                str(r.get("name") or "-")[:34],
                f"{r.get('school_class') or '-'}/{r.get('batch') or '-'}"[:20],
                str(r.get("present", 0)),
                str(r.get("absent", 0)),
                str(r.get("leave", 0)),
                str(r.get("total", 0)),
                f"{r.get('pct', 0)}%",
            ])
        day_col_start = -1
    else:
        fixed_left = 68.0 * mm
        fixed_right = 34.0 * mm
        day_w = (usable_w - fixed_left - fixed_right) / float(max(1, len(days)))
        headers = ["#", "Adm", "Student Name"] + [str(d) for d in days] + ["P", "A", "L", "%"]
        col_widths = [8 * mm, 16 * mm, 44 * mm] + [day_w] * len(days) + [8 * mm, 8 * mm, 8 * mm, 10 * mm]
        data_rows = [headers]
        day_col_start = 3
        for idx, r in enumerate(rows, start=1):
            dc = r.get("day_codes") or {}
            day_cells = [str(dc.get(d) or dc.get(str(d)) or "")[:1].upper() for d in days]
            data_rows.append(
                [
                    str(idx),
                    str(r.get("admission_number") or "-")[:9],
                    str(r.get("name") or "-")[:24],
                ]
                + day_cells
                + [
                    str(r.get("present", 0)),
                    str(r.get("absent", 0)),
                    str(r.get("leave", 0)),
                    f"{r.get('pct', 0):.0f}%",
                ]
            )

    if len(data_rows) == 1:
        data_rows.append(["No student attendance records found for this filter."] + [""] * (len(headers) - 1))

    tbl = Table(data_rows, colWidths=col_widths, repeatRows=1, splitByRow=1)
    style_cmds: List[Any] = [
        ("BACKGROUND", (0, 0), (-1, 0), PDF_COLORS["primary_dark"]),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), bold_font),
        ("FONTNAME", (0, 1), (-1, -1), reg_font),
        ("FONTSIZE", (0, 0), (-1, 0), 6.2 if day_col_start >= 0 else 7.6),
        ("FONTSIZE", (0, 1), (-1, -1), 5.8 if day_col_start >= 0 else 7.4),
        ("ALIGN", (0, 0), (-1, 0), "CENTER"),
        ("ALIGN", (0, 1), (1, -1), "CENTER"),
        ("ALIGN", (3, 1), (-1, -1), "CENTER"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("GRID", (0, 0), (-1, -1), 0.3, PDF_COLORS["border_subtle"]),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, PDF_COLORS["zebra"]]),
        ("TOPPADDING", (0, 0), (-1, -1), 2.5 if day_col_start >= 0 else 3.5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5 if day_col_start >= 0 else 3.5),
        ("LEFTPADDING", (0, 0), (-1, -1), 1.5 if day_col_start >= 0 else 3.5),
        ("RIGHTPADDING", (0, 0), (-1, -1), 1.5 if day_col_start >= 0 else 3.5),
    ]
    if len(rows) == 0:
        style_cmds.append(("SPAN", (0, 1), (-1, 1)))
    elif day_col_start >= 0:
        for r_i in range(1, len(data_rows)):
            for c_i in range(day_col_start, day_col_start + len(days)):
                code = data_rows[r_i][c_i]
                if code == "P":
                    style_cmds.append(("BACKGROUND", (c_i, r_i), (c_i, r_i), PDF_COLORS["success_bg"]))
                    style_cmds.append(("TEXTCOLOR", (c_i, r_i), (c_i, r_i), PDF_COLORS["success"]))
                elif code == "A":
                    style_cmds.append(("BACKGROUND", (c_i, r_i), (c_i, r_i), PDF_COLORS["danger_bg"]))
                    style_cmds.append(("TEXTCOLOR", (c_i, r_i), (c_i, r_i), PDF_COLORS["danger"]))
                elif code == "L":
                    style_cmds.append(("BACKGROUND", (c_i, r_i), (c_i, r_i), PDF_COLORS["warning_bg"]))
                    style_cmds.append(("TEXTCOLOR", (c_i, r_i), (c_i, r_i), PDF_COLORS["warning"]))
    tbl.setStyle(TableStyle(style_cmds))

    tot_p = sum(int(r.get("present") or 0) for r in rows)
    tot_a = sum(int(r.get("absent") or 0) for r in rows)
    tot_l = sum(int(r.get("leave") or 0) for r in rows)

    buf = io.BytesIO()
    doc = build_institute_doc_template(
        buf,
        doc_title=f"Monthly Attendance Matrix — {month_label}",
        cfg=info,
        session_label=str(info.get("DEFAULT_ACADEMIC_SESSION") or ""),
        logo_path=logo_path,
        is_landscape=True,
    )
    story: List[Any] = [
        Paragraph(safe_pdf_text(f"{month_label}  |  {scope_txt}  |  {len(rows)} Student(s)"), st["ASBodyBold"]),
        Paragraph(safe_pdf_text(f"Summary Totals: Present = {tot_p}  •  Absent = {tot_a}  •  Leave = {tot_l}  •  Legend: P=Present, A=Absent, L=Leave"), st["ASMuted"]),
        Spacer(1, 3 * mm),
        tbl,
    ]
    doc.build(story)
    return buf.getvalue()
