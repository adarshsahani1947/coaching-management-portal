"""
AS Institute Portal — Identity & Optional Aadhaar Validators
(`app/core/validators/identity.py`)

Legal compliance (Aadhaar Act 2016, DPDP Act 2023):
  - Aadhaar is strictly OPTIONAL for ordinary admission and account registration.
  - Supports alternative identity documents (School ID, Birth Certificate, Ration
    Card, Passport, PAN, Voter ID, Driving License, or None/Skip).
  - No mandatory 12-digit enforcement unless the user explicitly selects Aadhaar
    AND voluntarily enters a value (and even then, allows blank/omission cleanly).
  - Never logs full ID numbers; masks display everywhere.
"""

from __future__ import annotations

import re
from typing import Dict, List, Optional, Tuple

ALLOWED_ID_TYPES: List[Tuple[str, str]] = [
    ("none", "Skip / Not Provided"),
    ("school_id", "School / College ID Card"),
    ("birth_cert", "Birth Certificate"),
    ("ration_card", "Ration Card"),
    ("passport", "Passport"),
    ("pan", "PAN Card"),
    ("voter_id", "Voter ID (EPIC)"),
    ("driving_license", "Driving License"),
    ("aadhaar_optional", "Aadhaar Card (Optional — Masked & Encrypted)"),
    ("other", "Other Government / Academic ID"),
]

ALLOWED_ID_TYPE_KEYS = {k for k, _ in ALLOWED_ID_TYPES}

_SAFE_ALNUM_ID_RE = re.compile(r"^[A-Za-z0-9\s\-/]{3,32}$")
_AADHAAR_VERHOEFF_D = (
    (0, 1, 2, 3, 4, 5, 6, 7, 8, 9),
    (1, 2, 3, 4, 0, 6, 7, 8, 9, 5),
    (2, 3, 4, 0, 1, 7, 8, 9, 5, 6),
    (3, 4, 0, 1, 2, 8, 9, 5, 6, 7),
    (4, 0, 1, 2, 3, 9, 5, 6, 7, 8),
    (5, 9, 8, 7, 6, 0, 4, 3, 2, 1),
    (6, 5, 9, 8, 7, 1, 0, 4, 3, 2),
    (7, 6, 5, 9, 8, 2, 1, 0, 4, 3),
    (8, 7, 6, 5, 9, 3, 2, 1, 0, 4),
    (9, 8, 7, 6, 5, 4, 3, 2, 1, 0),
)
_AADHAAR_VERHOEFF_P = (
    (0, 1, 2, 3, 4, 5, 6, 7, 8, 9),
    (1, 5, 7, 6, 2, 8, 3, 0, 9, 4),
    (5, 8, 0, 3, 7, 9, 6, 1, 4, 2),
    (8, 9, 1, 6, 0, 4, 3, 5, 2, 7),
    (9, 4, 5, 3, 1, 2, 6, 8, 7, 0),
    (4, 2, 8, 6, 5, 7, 3, 9, 0, 1),
    (2, 7, 9, 3, 8, 0, 6, 4, 1, 5),
    (7, 0, 4, 6, 9, 1, 3, 2, 5, 8),
)


def normalize_id_type(raw: Optional[str]) -> str:
    key = (raw or "none").strip().lower()
    if key in ("aadhaar", "aadhar", "uid"):
        return "aadhaar_optional"
    return key if key in ALLOWED_ID_TYPE_KEYS else "other"


def validate_optional_identity(
    raw_value: Optional[str],
    id_type: Optional[str] = "none",
    *,
    strict_aadhaar_length: bool = False,
) -> Tuple[str, str, Optional[str]]:
    """
    Validate an OPTIONAL identity document number.
    Returns `(normalized_id_type, normalized_value, error_message)`.
    NEVER fails when empty/absent! Supports alternative non-Aadhaar documents
    without imposing a 12-digit numeric requirement.
    """
    norm_type = normalize_id_type(id_type)
    val = str(raw_value or "").strip()
    if not val:
        return (norm_type if norm_type != "aadhaar_optional" else "none"), "", None

    # Auto-detect Aadhaar if caller didn't pass id_type and value is 12 digits
    compact = re.sub(r"[\s-]+", "", val)
    if norm_type in ("none", "other") and compact.isdigit() and len(compact) == 12:
        norm_type = "aadhaar_optional"

    if norm_type == "aadhaar_optional":
        if strict_aadhaar_length and (not compact.isdigit() or len(compact) != 12):
            return norm_type, "", "Optional Aadhaar must contain exactly 12 digits, or leave blank / choose another ID type."
        if compact.isdigit() and len(compact) == 12:
            return norm_type, compact, None
        # Allow voluntary alternative alphanumeric entry gracefully without hard blocking
        if _SAFE_ALNUM_ID_RE.match(val):
            return "other", val.upper(), None
        return norm_type, "", "Identity reference contains invalid characters (use letters, digits, spaces, or hyphens)."

    if not _SAFE_ALNUM_ID_RE.match(val):
        return norm_type, "", "Identity document number must be 3-32 alphanumeric characters (hyphens/slashes allowed)."
    return norm_type, val.upper(), None


def mask_identity_number(raw_value: Optional[str], id_type: str = "") -> str:
    """Always mask retained national/Aadhaar IDs showing at most the last 4 characters."""
    val = str(raw_value or "").strip()
    if not val:
        return ""
    compact = re.sub(r"[\s-]+", "", val)
    if len(compact) <= 4:
        return "*" * len(compact)
    tail = compact[-4:]
    if len(compact) == 12 and compact.isdigit():
        return f"XXXX XXXX {tail}"
    masked_len = max(4, len(compact) - 4)
    return f"{'X' * masked_len}{tail}"


def is_aadhaar_like(raw_value: Optional[str]) -> bool:
    compact = re.sub(r"[\s-]+", "", str(raw_value or ""))
    return bool(compact.isdigit() and len(compact) == 12)


def redact_aadhaar_from_text(text: Optional[str]) -> str:
    """Scrub any accidental 12-digit Aadhaar-like numbers from logs or AI context."""
    s = str(text or "")
    if not s:
        return ""
    return re.sub(r"\b\d{4}[\s-]?\d{4}[\s-]?\d{4}\b", "XXXX-XXXX-XXXX", s)


def get_id_type_label(key: Optional[str]) -> str:
    norm = normalize_id_type(key)
    for k, label in ALLOWED_ID_TYPES:
        if k == norm:
            return label
    return "Optional ID Document"


def id_type_options_dicts() -> List[Dict[str, str]]:
    return [{"value": k, "label": lbl} for k, lbl in ALLOWED_ID_TYPES]


def normalize_and_validate_dob(
    raw_value: Optional[str],
    *,
    required: bool = False,
    min_age_years: int = 3,
    max_age_years: int = 100,
    minor_threshold_years: int = 18,
) -> Tuple[str, bool, Optional[str]]:
    """
    Parse and validate a Date of Birth, returning `(iso_yyyy_mm_dd, is_minor, error_message)`.
    Accepts `YYYY-MM-DD`, `DD/MM/YYYY`, or `DD-MM-YYYY` and normalizes to ISO `YYYY-MM-DD`.
    """
    from datetime import date, datetime as _dt

    raw = str(raw_value or "").strip()
    if not raw:
        if required:
            return "", False, "Date of birth is required (YYYY-MM-DD)."
        return "", False, None

    parsed: Optional[date] = None
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y"):
        try:
            parsed = _dt.strptime(raw[:10], fmt).date()
            break
        except ValueError:
            continue
    if parsed is None:
        return "", False, "Invalid date of birth format. Use DD-MM-YYYY or YYYY-MM-DD."

    today = date.today()
    if parsed > today:
        return "", False, "Date of birth cannot be in the future."

    age = today.year - parsed.year - ((today.month, today.day) < (parsed.month, parsed.day))
    if age < min_age_years:
        return "", False, f"Date of birth indicates age under minimum ({min_age_years} years)."
    if age > max_age_years:
        return "", False, f"Date of birth exceeds maximum valid age ({max_age_years} years)."

    is_minor = age < minor_threshold_years
    return parsed.strftime("%Y-%m-%d"), is_minor, None
