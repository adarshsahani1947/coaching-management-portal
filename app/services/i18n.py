"""
AS Institute Platform — Externalized Localization (English / Hindi),
Indian Date & INR Formatting (`app/services/i18n.py`)
"""

from __future__ import annotations

import json
import os
from datetime import date, datetime
from typing import Any, Dict, Optional

SUPPORTED_LANGS = ("en", "hi")
_TRANS_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "translations")
_CACHE: Dict[str, Dict[str, str]] = {}


def _load_locale_file(lang: str) -> Dict[str, str]:
    lc = lang if lang in SUPPORTED_LANGS else "en"
    if lc in _CACHE:
        return _CACHE[lc]
    fp = os.path.join(_TRANS_DIR, f"{lc}.json")
    data: Dict[str, str] = {}
    if os.path.isfile(fp):
        with open(fp, "r", encoding="utf-8") as fh:
            raw = json.load(fh)
            if isinstance(raw, dict):
                data = {str(k): str(v) for k, v in raw.items()}
    _CACHE[lc] = data
    return data


def reload_translations() -> None:
    """Clear in-memory translation cache."""
    _CACHE.clear()


def verify_translation_parity() -> Dict[str, Any]:
    """Check that all supported locale JSON files contain identical key sets."""
    en = _load_locale_file("en")
    hi = _load_locale_file("hi")
    missing_in_hi = sorted(set(en) - set(hi))
    missing_in_en = sorted(set(hi) - set(en))
    return {
        "ok": not missing_in_hi and not missing_in_en and len(en) > 0,
        "en_count": len(en),
        "hi_count": len(hi),
        "missing_in_hi": missing_in_hi,
        "missing_in_en": missing_in_en,
    }


def normalize_lang(raw: Optional[str]) -> str:
    code = (raw or "en").strip().lower()[:2]
    return code if code in SUPPORTED_LANGS else "en"


def translate(key: str, lang: str = "en", default: Optional[str] = None) -> str:
    lc = normalize_lang(lang)
    loc = _load_locale_file(lc)
    if key in loc:
        return loc[key]
    en = _load_locale_file("en")
    if key in en:
        return en[key]
    return default if default is not None else key


def format_inr(amount: Any, *, include_symbol: bool = True, decimals: int = 2) -> str:
    """Format numeric amount using Indian lakh/crore grouping (e.g., ₹1,23,456.00)."""
    try:
        val = float(amount or 0.0)
    except (TypeError, ValueError):
        val = 0.0
    neg = val < 0
    val = abs(val)
    formatted = f"{val:.{decimals}f}"
    if "." in formatted:
        int_part, frac_part = formatted.split(".", 1)
    else:
        int_part, frac_part = formatted, ""
    if len(int_part) > 3:
        last3 = int_part[-3:]
        rest = int_part[:-3]
        groups = []
        while len(rest) > 2:
            groups.insert(0, rest[-2:])
            rest = rest[:-2]
        if rest:
            groups.insert(0, rest)
        int_part = ",".join(groups) + "," + last3
    out = f"{int_part}.{frac_part}" if decimals > 0 else int_part
    prefix = ("-" if neg else "") + ("₹" if include_symbol else "")
    return f"{prefix}{out}"


def format_indian_date(raw: Any, *, with_time: bool = False) -> str:
    """Format ISO date/datetime strings as `DD/MM/YYYY` (or `DD/MM/YYYY hh:mm AM/PM`)."""
    if raw is None or raw == "":
        return "-"
    if isinstance(raw, datetime):
        return raw.strftime("%d/%m/%Y %I:%M %p" if with_time else "%d/%m/%Y")
    if isinstance(raw, date):
        return raw.strftime("%d/%m/%Y")
    s = str(raw).strip()
    for fmt in ("%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(s[:19] if len(s) >= 19 and "T" in fmt else s[: len(fmt) + 2], fmt)
            return dt.strftime("%d/%m/%Y %I:%M %p" if (with_time and "%H" in fmt) else "%d/%m/%Y")
        except ValueError:
            continue
    return s
