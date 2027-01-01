"""
Coaching Management Portal — Unified Domain Services (`core/services.py`)
Single source of truth shared by Web routes and `/api/v1/` REST endpoints:
  - Validators, fuzzy search, pagination, upload validation
  - Admission number, class roll number, and PURE-INTEGER Admit Card Exam Roll Number
    (derived strictly from exam_year + admission_number, zero alphabets!)
  - Fee collection with automatic Digital Office Copy PDF archiving
  - Exam scheduling -> Admit Card release -> Attendance-coupled marks entry
    (Teacher hard-locked on Absent; Admin audited override in `marks_audit_log`)
  - Academic Year Promotion Wizard
  - Rotating access/error/app loggers
"""

from __future__ import annotations

import calendar
import difflib
import json
import logging
import os
import random
import re
import secrets as py_secrets
import threading
import time
import traceback
import uuid
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from typing import Any, Dict, List, Optional, Sequence, Tuple

from werkzeug.utils import secure_filename

from app.config.settings import (
    LOGS_DIR,
    PHOTOS_DIR,
    get_default_academic_session,
    get_institute_config,
    now_in_timezone,
)
from app.database.schema import get_db_connection, get_db_path
from app.core.security import generate_verify_token, validate_file_magic_bytes

MONTH_NAMES: List[str] = [
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
]

ALLOWED_PHOTO_EXTS = {".jpg", ".jpeg", ".png", ".webp"}
ALLOWED_DOC_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".pdf"}
MAX_PHOTO_BYTES = 1024 * 1024
MAX_DOC_BYTES = 1536 * 1024

LOG_FILES: Dict[str, str] = {
    "access": os.path.join(LOGS_DIR, "access.log"),
    "error": os.path.join(LOGS_DIR, "error.log"),
    "app": os.path.join(LOGS_DIR, "app.log"),
}


def _make_logger(name: str, filepath: str, level: int = logging.INFO) -> logging.Logger:
    os.makedirs(os.path.dirname(filepath), exist_ok=True)
    lgr = logging.getLogger(name)
    lgr.setLevel(level)
    lgr.propagate = False
    abs_fp = os.path.abspath(filepath)
    if not any(isinstance(h, RotatingFileHandler) and getattr(h, "baseFilename", "") == abs_fp for h in lgr.handlers):
        h = RotatingFileHandler(filepath, maxBytes=2 * 1024 * 1024, backupCount=5, encoding="utf-8")
        h.setFormatter(logging.Formatter("%(asctime)s | %(levelname)s | %(message)s", "%Y-%m-%d %H:%M:%S"))
        lgr.addHandler(h)
    return lgr


access_logger = _make_logger("as_access_log", LOG_FILES["access"], logging.INFO)
error_logger = _make_logger("as_error_log", LOG_FILES["error"], logging.WARNING)
app_logger = _make_logger("as_app_log", LOG_FILES["app"], logging.INFO)


def log_access(method: str, path: str, status_code: int, elapsed_ms: float, role: str, ip: str) -> None:
    try:
        access_logger.info("%s %s -> %s (%.1fms) role=%s ip=%s", method, path, status_code, elapsed_ms, role or "guest", ip or "-")
        if status_code >= 500:
            error_logger.error("HTTP %s on %s %s role=%s ip=%s", status_code, method, path, role or "guest", ip or "-")
    except Exception:
        pass


def log_exception(err: Exception, method: str, path: str, ip: str) -> None:
    try:
        error_logger.error("UNHANDLED EXCEPTION %s %s (ip=%s): %r\n%s", method, path, ip or "-", err, traceback.format_exc())
    except Exception:
        pass


def log_app(message: str, level: str = "info") -> None:
    try:
        getattr(app_logger, level.lower(), app_logger.info)(message)
    except Exception:
        pass

def log_structured_event(
    event_type: str,
    actor_role: str = "guest",
    actor_id: Any = None,
    details: Optional[Dict[str, Any]] = None,
    level: str = "info",
) -> None:
    """Append a structured JSON-line security/audit event to `storage/logs/security.jsonl`."""
    try:
        log_file = os.path.join(LOGS_DIR, "security.jsonl")
        # Simple size-bounded rotation (2 MB) compatible with PythonAnywhere Free
        if os.path.isfile(log_file) and os.path.getsize(log_file) > 2 * 1024 * 1024:
            backup = log_file + ".1"
            if os.path.isfile(backup):
                os.remove(backup)
            os.replace(log_file, backup)
        payload = {
            "ts_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "level": str(level or "info").lower(),
            "event": str(event_type or "event"),
            "actor_role": str(actor_role or "guest"),
            "actor_id": actor_id,
            "details": details or {},
        }
        with open(log_file, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(payload, ensure_ascii=False, default=str) + "\n")
    except Exception:
        pass



# ------------------------------------------------------------------------------
# Basic Validators & Sanitizers
# ------------------------------------------------------------------------------
def digits_only(val: Any) -> str:
    return "".join(ch for ch in str(val or "") if ch.isdigit())


def safe_float(val: Any, default: float = 0.0) -> float:
    import math
    try:
        s = str(val if val is not None else "").strip()
        if s == "":
            return default
        fv = float(s)
        return fv if math.isfinite(fv) else default
    except (TypeError, ValueError, OverflowError):
        return default


def normalize_mobile_10(raw: Any, required: bool = False) -> Tuple[str, Optional[str]]:
    """
    Global mobile normalizer:
      Accepts `+91XXXXXXXXXX`, `0XXXXXXXXXX`, `+<CC>XXXXXXXXXX`, `00<CC>XXXXXXXXXX`,
      formatted numbers with spaces/hyphens, or plain 10-digit numbers.
      Always validates and returns ONLY the canonical 10-digit subscriber number for DB storage.
    """
    cleaned = str(raw or "").strip()
    if not cleaned:
        return ("", "Mobile number is required.") if required else ("", None)
    # Reject alphabetic characters
    if re.search(r"[A-Za-z]", cleaned):
        return "", "Mobile number cannot contain letters."
    d = digits_only(cleaned)
    if len(d) == 10:
        return d, None
    if len(d) == 11 and d.startswith("0"):
        return d[1:], None
    if len(d) == 12 and d.startswith("91"):
        return d[2:], None
    if cleaned.startswith(("+", "00")) and 11 <= len(d) <= 15:
        return d[-10:], None
    if 11 <= len(d) <= 15:
        return d[-10:], None
    return "", "Enter a valid 10-digit mobile number (optional country code like +91 or leading 0 is allowed)."


def validate_phone(raw: Any, required: bool = False) -> Tuple[str, Optional[str]]:
    return normalize_mobile_10(raw, required=required)


def validate_aadhaar_12(raw: Any, required: bool = False) -> Tuple[str, Optional[str]]:
    """
    Backward-compatible OPTIONAL Aadhaar / Identity validator.
    Legal compliance: Aadhaar is NEVER required for ordinary admission or registration.
    Accepts blank cleanly, accepts 12-digit optional Aadhaar, OR alternative alphanumeric
    ID numbers without forcing a 12-digit requirement.
    """
    from app.core.validators.identity import validate_optional_identity
    cleaned = str(raw or "").strip()
    if not cleaned:
        return "", None
    _, norm_val, err = validate_optional_identity(cleaned, "none", strict_aadhaar_length=False)
    return norm_val, err


def format_aadhaar_grouped(raw: Any) -> str:
    """Format a 12-digit Aadhaar / National ID (decrypting if stored encrypted) into grouped format."""
    from app.core.encryption_service import decrypt_sensitive, is_encrypted_value
    val = decrypt_sensitive(str(raw or "")) if is_encrypted_value(str(raw or "")) else str(raw or "")
    s = val.strip()
    if not s:
        return ""
    d = digits_only(s)
    if len(d) == 12 and d == re.sub(r"[\s-]+", "", s):
        return f"{d[0:4]} {d[4:8]} {d[8:12]}"
    # Handle masked values like ********1234 -> **** **** 1234
    compact = re.sub(r"\s+", "", s)
    if len(compact) == 12:
        return f"{compact[0:4]} {compact[4:8]} {compact[8:12]}"
    if len(d) > 4 and d == re.sub(r"[\s-]+", "", s):
        return " ".join(d[i : i + 4] for i in range(0, len(d), 4))
    return s


format_aadhaar_444 = format_aadhaar_grouped


def format_mobile_10(raw: Any) -> str:
    """Format any phone string to canonical 10-digit mobile for display."""
    norm, _ = normalize_mobile_10(raw, required=False)
    return norm or str(raw or "").strip()


def csv_safe(val: Any) -> str:
    """Prevent CSV / Excel formula injection by quoting cells starting with formula triggers."""
    s = str(val if val is not None else "")
    stripped = s.lstrip(" ")
    if s and (s[0] in ("=", "+", "-", "@", "\t", "\r", "\n") or (stripped and stripped[0] in ("=", "+", "-", "@"))):
        return "'" + s
    return s


# ------------------------------------------------------------------------------
# Female Candidate Privacy Masking (Strict Enforcement Across All Views)
# ------------------------------------------------------------------------------
def is_female_record(record: Any) -> bool:
    """Return True if a student/person record has Female gender."""
    if not record:
        return False
    g = ""
    if isinstance(record, dict):
        g = str(record.get("gender") or record.get("gender_snapshot") or "").strip().lower()
    else:
        try:
            g = str(record["gender"] or "").strip().lower()
        except Exception:
            g = ""
    return g in ("female", "f", "girl", "woman")


def _is_female_gender_str(gender: Any) -> bool:
    return str(gender or "").strip().lower() in ("female", "f", "girl", "woman")


def mask_phone_value(phone: Any, gender: Any = None) -> str:
    raw, _ = normalize_mobile_10(phone, required=False)
    s = raw or str(phone or "").strip()
    if not s:
        return "" if gender is not None else "-"
    if gender is not None and not _is_female_gender_str(gender):
        return s
    if len(s) <= 4:
        return "*" * len(s)
    return ("*" * (len(s) - 4)) + s[-4:]


def mask_email_value(email: Any, gender: Any = None) -> str:
    s = str(email or "").strip()
    if not s:
        return "" if gender is not None else "-"
    if gender is not None and not _is_female_gender_str(gender):
        return s
    if "@" not in s:
        return mask_sensitive(s, 3)
    local, dom = s.split("@", 1)
    if len(local) <= 1:
        return f"*@{dom}"
    return f"{local[0]}{'*' * min(5, max(2, len(local) - 1))}@{dom}"


def mask_aadhaar_value(nid: Any, gender: Any = None) -> str:
    raw = str(nid or "").strip()
    if not raw:
        return "" if gender is not None else "-"
    from app.core.encryption_service import decrypt_sensitive, is_encrypted_value
    if is_encrypted_value(raw):
        raw = decrypt_sensitive(raw, purpose="pii")
    s = digits_only(raw)
    if not s:
        return "" if gender is not None else "-"
    if len(s) >= 4:
        return f"**** **** {s[-4:]}"
    return "**** **** ****"


def safe_whatsapp_phone(phone_or_rec: Any, record: Any = None) -> str:
    """
    Return a canonical 10-digit WhatsApp phone ONLY for non-female records.
    Returns empty string ('') for Female students or already-masked numbers so
    a female student's mobile number is NEVER prefilled in WhatsApp links or DOM.
    """
    target_rec = record if record is not None else phone_or_rec
    if is_female_record(target_rec):
        return ""
    if isinstance(phone_or_rec, dict) or hasattr(phone_or_rec, "keys"):
        try:
            raw = str(phone_or_rec["phone"] or "").strip()
        except Exception:
            raw = ""
    else:
        raw = str(phone_or_rec or "").strip()
    if not raw or "*" in raw:
        return ""
    norm, _ = normalize_mobile_10(raw, required=False)
    return norm or ""


def safe_student_contact(
    record: Any,
    field: Optional[str] = None,
    *,
    is_self: bool = False,
    allow_reveal: bool = False,
    allow_unmasked: bool = False,
) -> Any:
    """
    Centralized Female Privacy Masking policy:
      - Female candidates' phone, email, and Aadhaar/national_id are ALWAYS masked everywhere
        for Admins, Teachers, and other Students.
      - Unmasked ONLY for: (1) the Student herself (`is_self=True`), OR
        (2) Admin via the dedicated audited Dashboard Search View button (`allow_reveal=True`).
      - When `field` is None, returns a dict `{phone, email, national_id}`.
    """
    unmask = is_self or allow_reveal or allow_unmasked
    if field is None:
        return {
            "phone": safe_student_contact(record, "phone", is_self=unmask),
            "email": safe_student_contact(record, "email", is_self=unmask),
            "national_id": safe_student_contact(record, "national_id", is_self=unmask),
        }

    val = ""
    if isinstance(record, dict):
        val = str(record.get(field) or "").strip()
    elif record is not None:
        try:
            val = str(record[field] or "").strip()
        except Exception:
            val = ""
    if not val:
        return "-"

    must_mask = is_female_record(record) and not unmask
    if field in ("phone", "emergency_phone", "mobile"):
        if must_mask:
            return mask_phone_value(val)
        norm, _ = normalize_mobile_10(val, required=False)
        return norm or val
    if field == "email":
        return mask_email_value(val) if must_mask else val
    if field == "national_id":
        return format_aadhaar_grouped(val) if unmask else mask_aadhaar_value(val)
    return val


def save_validated_upload(
    file_storage: Any,
    prefix: str,
    allowed_exts: set,
    max_bytes: int,
    label: str = "File",
    dest_dir: str = PHOTOS_DIR,
) -> Tuple[str, Optional[str]]:
    if not file_storage or not getattr(file_storage, "filename", ""):
        return "", None
    raw_name = secure_filename(file_storage.filename)
    ext = os.path.splitext(raw_name)[1].lower()
    if ext not in allowed_exts:
        return "", f"{label} must be one of: {', '.join(sorted(allowed_exts))}."
    data = file_storage.read()
    if not data:
        return "", f"{label} is empty."
    if len(data) > max_bytes:
        return "", f"{label} exceeds maximum size of {max_bytes // 1024} KB."
    if not validate_file_magic_bytes(data, ext):
        return "", f"{label} file content does not match a valid {ext.upper().lstrip('.')} file."
    if ext in (".jpg", ".jpeg", ".png", ".webp"):
        from app.core.security import sanitize_and_reencode_image

        cleaned, img_err = sanitize_and_reencode_image(data, ext)
        if img_err or not cleaned:
            return "", img_err or f"{label} could not be processed safely."
        data = cleaned
    os.makedirs(dest_dir, exist_ok=True)
    safe_prefix = re.sub(r"[^a-zA-Z0-9_-]", "_", prefix)[:32] or "upload"
    fname = f"{safe_prefix}_{uuid.uuid4().hex[:8]}{ext}"
    with open(os.path.join(dest_dir, fname), "wb") as fh:
        fh.write(data)
    return fname, None


# ------------------------------------------------------------------------------
# 5-Minute In-Memory Cached Typo-Tolerant Search & 15-Record Pagination Engine
# ------------------------------------------------------------------------------
SEARCH_CACHE_TTL_SEC = 300.0  # 5 minutes
DEFAULT_PAGE_SIZE = 15
ALLOWED_PER_PAGE_OPTIONS: Tuple[int, ...] = (10, 15, 25, 50, 100)
MAX_PER_PAGE_CUSTOM = 500
PER_PAGE_COOKIE_NAME = "cmp_per_page"

# Canonical student ordering: Class -> Batch (Morning -> Day -> Afternoon -> Evening -> Night -> A-Z) -> Numeric Roll No -> Name
STUDENT_BATCH_ROLL_ORDER_SQL = (
    "school_class ASC, "
    "CASE LOWER(TRIM(COALESCE(batch, ''))) "
    "WHEN 'morning' THEN 1 "
    "WHEN 'day' THEN 2 "
    "WHEN 'afternoon' THEN 3 "
    "WHEN 'evening' THEN 4 "
    "WHEN 'night' THEN 5 "
    "WHEN '' THEN 99 "
    "ELSE 50 END ASC, "
    "LOWER(TRIM(COALESCE(batch, ''))) ASC, "
    "CASE WHEN TRIM(COALESCE(roll_number, '')) GLOB '[0-9]*' THEN 0 ELSE 1 END ASC, "
    "CAST(NULLIF(TRIM(COALESCE(roll_number, '')), '') AS INTEGER) ASC, "
    "LOWER(TRIM(COALESCE(name, ''))) ASC, id ASC"
)


def _clamp_per_page(val: int) -> int:
    return max(5, min(MAX_PER_PAGE_CUSTOM, int(val)))


def resolve_per_page(args: Any, default: int = DEFAULT_PAGE_SIZE) -> int:
    """
    Safely parse `per_page` / `limit` from request args (5..500, presets + custom) and
    persist the user's chosen page size across reloads/visits via Flask session & cookie.
    """
    raw = None
    if args is not None and hasattr(args, "get"):
        raw = args.get("per_page")
        if raw in (None, ""):
            raw = args.get("limit")

    try:
        from flask import g, has_request_context, request, session
        in_req = has_request_context()
    except ImportError:
        in_req = False

    if raw not in (None, ""):
        try:
            val = _clamp_per_page(int(str(raw).strip()))
        except (TypeError, ValueError):
            val = int(default)
        if in_req:
            session["_pref_per_page"] = val
            g._set_per_page_cookie = val
        return val

    if in_req:
        saved = session.get("_pref_per_page")
        if saved in (None, ""):
            saved = request.cookies.get(PER_PAGE_COOKIE_NAME)
        if saved not in (None, ""):
            try:
                val = _clamp_per_page(int(str(saved).strip()))
                session["_pref_per_page"] = val
                return val
            except (TypeError, ValueError):
                pass
    return int(default)
_SEARCH_CACHE_MAX_ENTRIES = 500
_SEARCH_CACHE_LOCK = threading.Lock()
_SEARCH_SNAPSHOTS: Dict[str, Dict[str, Any]] = {}
_SEARCH_KEY_INDEX: Dict[Tuple[Any, ...], str] = {}
_STUDENT_INDEX_CACHE: Dict[str, Dict[str, Any]] = {}
_SEARCH_CACHE_STATS: Dict[str, int] = {"hits": 0, "misses": 0, "invalidations": 0}


def _prune_search_cache_locked(now_ts: float) -> None:
    expired_sids = [sid for sid, entry in _SEARCH_SNAPSHOTS.items() if float(entry.get("expires_at", 0)) <= now_ts]
    for sid in expired_sids:
        entry = _SEARCH_SNAPSHOTS.pop(sid, None)
        if entry and entry.get("cache_key") in _SEARCH_KEY_INDEX:
            if _SEARCH_KEY_INDEX.get(entry["cache_key"]) == sid:
                _SEARCH_KEY_INDEX.pop(entry["cache_key"], None)
    if len(_SEARCH_SNAPSHOTS) > _SEARCH_CACHE_MAX_ENTRIES:
        ordered = sorted(_SEARCH_SNAPSHOTS.items(), key=lambda kv: float(kv[1].get("last_used", 0)))
        for sid, entry in ordered[: len(_SEARCH_SNAPSHOTS) - _SEARCH_CACHE_MAX_ENTRIES]:
            _SEARCH_SNAPSHOTS.pop(sid, None)
            ck = entry.get("cache_key")
            if ck in _SEARCH_KEY_INDEX and _SEARCH_KEY_INDEX.get(ck) == sid:
                _SEARCH_KEY_INDEX.pop(ck, None)
    expired_idx = [k for k, v in _STUDENT_INDEX_CACHE.items() if float(v.get("expires_at", 0)) <= now_ts]
    for k in expired_idx:
        _STUDENT_INDEX_CACHE.pop(k, None)


def invalidate_search_cache(db_path: Optional[str] = None) -> int:
    """Clear 5-minute cached search snapshots & student index (called on writes or from Coder Console)."""
    with _SEARCH_CACHE_LOCK:
        cleared = len(_SEARCH_SNAPSHOTS) + len(_STUDENT_INDEX_CACHE)
        if db_path:
            target = os.path.abspath(db_path)
            _STUDENT_INDEX_CACHE.pop(target, None)
            drop_sids = [sid for sid, e in _SEARCH_SNAPSHOTS.items() if e.get("db_path") in (target, "")]
            for sid in drop_sids:
                e = _SEARCH_SNAPSHOTS.pop(sid, None)
                if e and e.get("cache_key") in _SEARCH_KEY_INDEX:
                    _SEARCH_KEY_INDEX.pop(e["cache_key"], None)
        else:
            _SEARCH_SNAPSHOTS.clear()
            _SEARCH_KEY_INDEX.clear()
            _STUDENT_INDEX_CACHE.clear()
        _SEARCH_CACHE_STATS["invalidations"] += 1
        return cleared


def get_search_cache_stats() -> Dict[str, Any]:
    now_ts = time.time()
    with _SEARCH_CACHE_LOCK:
        _prune_search_cache_locked(now_ts)
        active_snaps = len(_SEARCH_SNAPSHOTS)
        idx_rows = sum(len(v.get("rows", [])) for v in _STUDENT_INDEX_CACHE.values())
        total_reqs = _SEARCH_CACHE_STATS["hits"] + _SEARCH_CACHE_STATS["misses"]
        hit_rate = round((_SEARCH_CACHE_STATS["hits"] * 100.0 / total_reqs), 1) if total_reqs else 0.0
        return {
            "ttl_seconds": int(SEARCH_CACHE_TTL_SEC),
            "ttl_sec": int(SEARCH_CACHE_TTL_SEC),
            "active_snapshots": active_snaps,
            "entries": active_snaps,
            "indexed_student_rows": idx_rows,
            "hits": _SEARCH_CACHE_STATS["hits"],
            "misses": _SEARCH_CACHE_STATS["misses"],
            "hit_rate_pct": hit_rate,
            "invalidations": _SEARCH_CACHE_STATS["invalidations"],
        }


def build_page_numbers(page: int, total_pages: int, window: int = 2) -> List[Any]:
    """Build compact sliding page numbers with `'...'` gaps for `<< < 1 2 3 .. > >>` navigation."""
    tp = max(1, int(total_pages))
    cur = max(1, min(tp, int(page)))
    if tp <= 7:
        return list(range(1, tp + 1))
    pages: List[Any] = [1]
    left = max(2, cur - window)
    right = min(tp - 1, cur + window)
    if left > 2:
        pages.append("...")
    pages.extend(range(left, right + 1))
    if right < tp - 1:
        pages.append("...")
    pages.append(tp)
    return pages


def _fuzzy_fold(s: str) -> str:
    """Fold repeated letters and common phonetic spelling variants (Indian English/Hindi)."""
    if not s:
        return ""
    out = s.lower()
    # Collapse vowel/consonant digraphs & phonetic equivalents
    for src, dst in (
        ("ph", "f"),
        ("bh", "b"),
        ("dh", "d"),
        ("gh", "g"),
        ("kh", "k"),
        ("th", "t"),
        ("sh", "s"),
        ("ch", "c"),
        ("ck", "k"),
        ("qu", "k"),
        ("ee", "i"),
        ("oo", "u"),
        ("aa", "a"),
        ("ai", "e"),
        ("v", "w"),
        ("z", "j"),
        ("q", "k"),
        ("x", "ks"),
        ("y", "i"),
    ):
        out = out.replace(src, dst)
    # Collapse consecutive repeated characters (e.g. "hhh" -> "h", "rahhul" -> "rahul")
    out = re.sub(r"(.)\1+", r"\1", out)
    return out


def _damerau_distance(a: str, b: str, max_dist: int = 3) -> int:
    """Bounded optimal string alignment distance (handles insertions, deletions, subs, transpositions)."""
    la, lb = len(a), len(b)
    if abs(la - lb) > max_dist:
        return max_dist + 1
    if a == b:
        return 0
    if la == 0:
        return lb
    if lb == 0:
        return la
    prev_prev = list(range(lb + 1))
    prev = list(range(lb + 1))
    for i in range(1, la + 1):
        curr = [i] + [0] * lb
        row_min = curr[0]
        ai = a[i - 1]
        for j in range(1, lb + 1):
            cost = 0 if ai == b[j - 1] else 1
            val = min(
                prev[j] + 1,       # deletion
                curr[j - 1] + 1,   # insertion
                prev[j - 1] + cost # substitution
            )
            if i > 1 and j > 1 and ai == b[j - 2] and a[i - 2] == b[j - 1]:
                val = min(val, prev_prev[j - 2] + 1)  # transposition
            curr[j] = val
            if val < row_min:
                row_min = val
        if row_min > max_dist:
            return max_dist + 1
        prev_prev, prev = prev, curr
    return prev[lb]


def _is_subsequence(needle: str, haystack: str) -> bool:
    it = iter(haystack)
    return all(ch in it for ch in needle)


def _bigram_dice(a: str, b: str) -> float:
    if len(a) < 2 or len(b) < 2:
        return 0.0
    ba = {a[i : i + 2] for i in range(len(a) - 1)}
    bb = {b[i : i + 2] for i in range(len(b) - 1)}
    if not ba or not bb:
        return 0.0
    return (2.0 * len(ba & bb)) / (len(ba) + len(bb))


def _typo_match_score(query_lower: str, query_tokens: List[str], field_values: Sequence[str]) -> float:
    """
    Fast multi-tier typo-tolerant fuzzy matcher optimized for up to 50,000+ records.
    Scoring tiers (strictly descending so best matches always appear at the top):
      100.0        : Exact field match
      93.0 - 97.5  : Full-field prefix match (closer length ranks higher)
      88.0 - 92.5  : Token prefix match (earlier/closer token ranks higher)
      80.0 - 86.5  : Exact substring match (earlier/closer match ranks higher)
      66.0 - 85.0  : Damerau-Levenshtein transposition/typo & SequenceMatcher match
      56.0 - 78.0  : Phonetic / repeat-collapsed fuzzy match (e.g. "rahhul" -> "Rahul", "sahni" -> "Sahani")
      42.0 - 58.0  : Multi-token partial, ordered subsequence, or bigram overlap fallback
      32.0 - 46.0  : Repeated single-char fallback (e.g. "hhh" -> names starting with/containing "h")
    """
    q = (query_lower or "").strip().lower()
    if not q:
        return 0.0
    best = 0.0
    combined_parts: List[str] = []
    q_len = len(q)
    q_collapsed = re.sub(r"(.)\1+", r"\1", q)
    q_fold = _fuzzy_fold(q)
    is_repeated_single = (len(q_collapsed) == 1 and q_len >= 2)
    single_ch = q_collapsed if is_repeated_single else ""
    q_alnum = re.sub(r"[^a-z0-9\u0900-\u097f]+", "", q)

    for f_idx, raw_v in enumerate(field_values):
        val = (raw_v or "").strip().lower()
        if not val:
            continue
        combined_parts.append(val)
        # Mild priority nudge for primary identity fields (name / admission / roll)
        field_bonus = 0.6 if f_idx == 0 else (0.3 if f_idx in (1, 3, 4) else 0.0)

        if q == val:
            return round(100.0 + field_bonus * 0.1, 3)

        if val.startswith(q):
            len_pen = min(4.0, (len(val) - q_len) * 0.18)
            cand = 97.5 - len_pen + field_bonus
            if cand > best:
                best = cand
            continue

        pos = val.find(q)
        if pos != -1:
            tokens_tmp = re.split(r"[\s_\-\.\/]+", val)
            tok_pref = next((ti for ti, tk in enumerate(tokens_tmp) if tk.startswith(q)), -1)
            if tok_pref >= 0:
                len_pen = min(3.5, (len(tokens_tmp[tok_pref]) - q_len) * 0.2)
                cand = 92.2 - min(1.5, tok_pref * 0.4) - len_pen + field_bonus
            else:
                pos_pen = min(4.0, pos * 0.22)
                cand = 86.2 - pos_pen + field_bonus
            if cand > best:
                best = cand
            continue

        # Normalized alphanumeric match (handles spaces/dashes in phone, admission no, etc.)
        if q_alnum and len(q_alnum) >= 2:
            v_alnum = re.sub(r"[^a-z0-9\u0900-\u097f]+", "", val)
            if v_alnum == q_alnum:
                cand = 98.5 + field_bonus
                if cand > best:
                    best = cand
                continue
            if v_alnum.startswith(q_alnum):
                cand = 94.0 - min(3.5, (len(v_alnum) - len(q_alnum)) * 0.15) + field_bonus
                if cand > best:
                    best = cand
                continue
            if len(q_alnum) >= 3 and q_alnum in v_alnum:
                cand = 83.5 - min(3.0, v_alnum.find(q_alnum) * 0.2) + field_bonus
                if cand > best:
                    best = cand

        # Repeated single-letter query (e.g. "hhh"): match primary char with sensible ranking
        if is_repeated_single:
            ch_count = val.count(single_ch)
            if ch_count > 0:
                tokens_tmp = [tk for tk in re.split(r"[\s_\-\.\/]+", val) if tk]
                starts_tok = any(tk.startswith(single_ch) for tk in tokens_tmp)
                if val.startswith(single_ch):
                    cand = 45.0 + min(3.5, ch_count * 0.9) + field_bonus
                elif starts_tok:
                    cand = 40.0 + min(3.5, ch_count * 0.9) + field_bonus
                else:
                    cand = 32.0 + min(4.0, ch_count * 1.1) + field_bonus
                if cand > best:
                    best = cand
            continue

        # Token-level fuzzy matching (transpositions, missing/extra chars, phonetic)
        tokens = [tk for tk in re.split(r"[\s_\-\.\/]+", val) if tk]
        for ti, tok in enumerate(tokens):
            tok_pen = min(1.5, ti * 0.35)
            # Repeat-collapsed & phonetic match
            tok_col = re.sub(r"(.)\1+", r"\1", tok)
            if len(q_collapsed) >= 2:
                if tok_col == q_collapsed:
                    cand = 83.0 - tok_pen + field_bonus
                    if cand > best:
                        best = cand
                    continue
                if tok_col.startswith(q_collapsed):
                    cand = 76.5 - tok_pen - min(3.0, (len(tok_col) - len(q_collapsed)) * 0.3) + field_bonus
                    if cand > best:
                        best = cand
                elif len(q_collapsed) >= 3 and q_collapsed in tok_col:
                    cand = 68.0 - tok_pen + field_bonus
                    if cand > best:
                        best = cand

            if len(q_fold) >= 2:
                tok_fold = _fuzzy_fold(tok)
                if tok_fold == q_fold:
                    cand = 80.5 - tok_pen + field_bonus
                    if cand > best:
                        best = cand
                    continue
                if tok_fold.startswith(q_fold):
                    cand = 73.0 - tok_pen - min(3.0, (len(tok_fold) - len(q_fold)) * 0.35) + field_bonus
                    if cand > best:
                        best = cand
                elif len(q_fold) >= 3 and abs(len(tok_fold) - len(q_fold)) <= 2:
                    fd = _damerau_distance(q_fold, tok_fold, max_dist=2 if len(q_fold) >= 4 else 1)
                    if fd <= (2 if len(q_fold) >= 4 else 1):
                        cand = (76.0 - fd * 8.0) - tok_pen + field_bonus
                        if cand > best:
                            best = cand

            # Damerau-Levenshtein & SequenceMatcher on raw token
            if q_len >= 3:
                max_ed = 1 if q_len <= 4 else (2 if q_len <= 8 else 3)
                if abs(len(tok) - q_len) <= max_ed:
                    ed = _damerau_distance(q, tok, max_dist=max_ed)
                    if ed <= max_ed:
                        sim = 1.0 - (ed / max(len(tok), q_len))
                        cand = 64.0 + sim * 22.0 - tok_pen + field_bonus
                        if cand > best:
                            best = cand
                if len(tok) > q_len:
                    for w_len in (q_len, q_len + 1):
                        win = tok[:w_len]
                        ed_w = _damerau_distance(q, win, max_dist=1 if q_len <= 5 else 2)
                        if ed_w <= (1 if q_len <= 5 else 2):
                            cand = 70.0 + (1.0 - ed_w / max(w_len, q_len)) * 15.0 - tok_pen + field_bonus
                            if cand > best:
                                best = cand
                if best < 66.0 and abs(len(tok) - q_len) <= 3:
                    ratio = difflib.SequenceMatcher(None, q, tok).ratio() * 100.0
                    if ratio >= 62.0:
                        cand = ratio * 0.85 - tok_pen + field_bonus
                        if cand > best:
                            best = cand

            # Ordered subsequence / bigram overlap fallback for heavier typos
            if best < 58.0 and q_len >= 3:
                if _is_subsequence(q_collapsed, tok_col):
                    density = len(q_collapsed) / max(len(tok_col), 1)
                    if density >= 0.55:
                        cand = 44.0 + density * 14.0 - tok_pen + field_bonus
                        if cand > best:
                            best = cand
                else:
                    dice = _bigram_dice(q_fold or q, _fuzzy_fold(tok) or tok)
                    if dice >= 0.38:
                        cand = 40.0 + dice * 24.0 - tok_pen + field_bonus
                        if cand > best:
                            best = cand

        # Whole-field SequenceMatcher fallback (handles missing space, e.g. "aaravsahani")
        if best < 66.0 and q_len >= 4 and len(val) > q_len:
            win = val[: q_len + 2]
            w_ratio = difflib.SequenceMatcher(None, q, win).ratio() * 100.0
            if w_ratio >= 66.0:
                cand = w_ratio * 0.86 + field_bonus
                if cand > best:
                    best = cand
        if best < 62.0 and q_len >= 3 and abs(len(val) - q_len) <= max(4, q_len // 2):
            ratio = difflib.SequenceMatcher(None, q, val).ratio() * 100.0
            if ratio >= 62.0:
                cand = ratio * 0.82 + field_bonus
                if cand > best:
                    best = cand

    # Multi-token query scoring (e.g. "arav shni" matching name + father_name/class)
    if len(query_tokens) > 1 and combined_parts:
        joined = " ".join(combined_parts)
        j_words = [w for w in re.split(r"[\s_\-\.\/]+", joined) if w]
        j_folded = [_fuzzy_fold(w) for w in j_words]
        tok_scores: List[float] = []
        matched = 0
        for qt in query_tokens:
            if qt in joined:
                matched += 1
                tok_scores.append(1.0)
                continue
            qtf = _fuzzy_fold(qt)
            found_sim = 0.0
            for wi, w in enumerate(j_words):
                if len(qt) >= 2 and (w.startswith(qt) or j_folded[wi].startswith(qtf)):
                    found_sim = max(found_sim, 0.9)
                elif len(qt) >= 3 and abs(len(w) - len(qt)) <= 2:
                    ed = _damerau_distance(qt, w, max_dist=1 if len(qt) <= 5 else 2)
                    if ed <= (1 if len(qt) <= 5 else 2):
                        found_sim = max(found_sim, 1.0 - ed / max(len(w), len(qt)))
                    elif _fuzzy_fold(w) == qtf:
                        found_sim = max(found_sim, 0.88)
                    else:
                        r = difflib.SequenceMatcher(None, qt, w).ratio()
                        if r >= 0.65:
                            found_sim = max(found_sim, r * 0.9)
            if found_sim > 0.0:
                matched += 1
                tok_scores.append(found_sim)
        if matched == len(query_tokens):
            avg_sim = sum(tok_scores) / len(tok_scores)
            best = max(best, 82.0 + avg_sim * 11.0)
        elif matched > 0:
            avg_sim = sum(tok_scores) / len(query_tokens)
            best = max(best, 48.0 + avg_sim * 30.0)

    return round(best, 3)


def _load_student_index_cached(conn: Any, db_key: str) -> List[Dict[str, Any]]:
    now_ts = time.time()
    with _SEARCH_CACHE_LOCK:
        entry = _STUDENT_INDEX_CACHE.get(db_key)
        if entry and float(entry.get("expires_at", 0)) > now_ts:
            return entry["rows"]

    rows = [
        dict(r)
        for r in conn.execute(
            f"""
            SELECT id, name, name_hi, username, admission_number, roll_number, father_name, father_name_hi,
                   phone, email, school_class, batch, gender, status
            FROM students
            ORDER BY {STUDENT_BATCH_ROLL_ORDER_SQL}
            """  # nosec B608
        ).fetchall()
    ]
    with _SEARCH_CACHE_LOCK:
        _STUDENT_INDEX_CACHE[db_key] = {"rows": rows, "expires_at": now_ts + SEARCH_CACHE_TTL_SEC}
    return rows


def search_students_cached(
    conn: Any,
    *,
    query: str = "",
    school_class: str = "",
    batch: str = "",
    status: str = "",
    gender: str = "",
    page: int = 1,
    per_page: int = DEFAULT_PAGE_SIZE,
    search_id: str = "",
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Production 50,000-student capable search & pagination engine:
      - Blank query: direct SQL `COUNT(*)` + `LIMIT ? OFFSET ?` ordered by Class -> Batch -> Roll No.
      - Typo-tolerant query: caches ranked student ID list in memory for 5 minutes (`300s`)
        under `search_id` and `(db_key, filters, query)`.
    """
    per = max(1, min(MAX_PER_PAGE_CUSTOM, int(per_page or DEFAULT_PAGE_SIZE)))
    req_page = max(1, int(page or 1))
    q_norm = (query or "").strip().lower()
    cls_norm = (school_class or "").strip().lower()
    bch_norm = (batch or "").strip().lower()
    st_norm = (status or "").strip().lower()
    gen_norm = (gender or "").strip().lower()
    if gen_norm in ("both", "all"):
        gen_norm = ""
    if st_norm in ("all", ""):
        st_norm = ""

    db_key = os.path.abspath(db_path or get_db_path())

    # 1. Fast direct SQL path when no search query & no cached search_id
    if not q_norm and not search_id:
        where: List[str] = []
        params: List[Any] = []
        if cls_norm:
            where.append("LOWER(TRIM(COALESCE(school_class,''))) = ?")
            params.append(cls_norm)
        if bch_norm:
            where.append("LOWER(TRIM(COALESCE(batch,''))) = ?")
            params.append(bch_norm)
        if st_norm:
            where.append("LOWER(TRIM(COALESCE(status,'Active'))) = ?")
            params.append(st_norm)
        if gen_norm:
            where.append("LOWER(TRIM(COALESCE(gender,''))) = ?")
            params.append(gen_norm)
        where_sql = (" WHERE " + " AND ".join(where)) if where else ""
        total = int(conn.execute(f"SELECT COUNT(*) FROM students{where_sql}", params).fetchone()[0])  # nosec B608
        total_pages = max(1, (total + per - 1) // per)
        cur = max(1, min(total_pages, req_page))
        offset = (cur - 1) * per
        items = [
            dict(r)
            for r in conn.execute(
                f"""
                SELECT * FROM students{where_sql}
                ORDER BY {STUDENT_BATCH_ROLL_ORDER_SQL}
                LIMIT ? OFFSET ?
                """,  # nosec B608
                (*params, per, offset),
            ).fetchall()
        ]
        return {
            "items": items,
            "page": cur,
            "per_page": per,
            "per_page_options": list(ALLOWED_PER_PAGE_OPTIONS),
            "total": total,
            "total_pages": total_pages,
            "has_prev": cur > 1,
            "has_next": cur < total_pages,
            "first_page": 1,
            "last_page": total_pages,
            "page_numbers": build_page_numbers(cur, total_pages),
            "start_index": (offset + 1) if total > 0 else 0,
            "end_index": min(total, offset + len(items)),
            "search_id": "",
            "from_cache": False,
            "cache_ttl_sec": 0,
        }

    # 2. Cached typo-search path (5-minute TTL)
    cache_key = ("students_v2", db_key, cls_norm, bch_norm, st_norm, gen_norm, q_norm)
    now_ts = time.time()
    matched_ids: Optional[List[int]] = None
    active_sid = ""
    from_cache = False
    ttl_rem = int(SEARCH_CACHE_TTL_SEC)

    with _SEARCH_CACHE_LOCK:
        _prune_search_cache_locked(now_ts)
        snap = None
        if search_id and search_id in _SEARCH_SNAPSHOTS:
            cand = _SEARCH_SNAPSHOTS[search_id]
            if cand.get("cache_key") == cache_key and float(cand.get("expires_at", 0)) > now_ts:
                snap = cand
                active_sid = search_id
        if snap is None and cache_key in _SEARCH_KEY_INDEX:
            existing_sid = _SEARCH_KEY_INDEX[cache_key]
            cand = _SEARCH_SNAPSHOTS.get(existing_sid)
            if cand and float(cand.get("expires_at", 0)) > now_ts:
                snap = cand
                active_sid = existing_sid
        if snap is not None:
            snap["last_used"] = now_ts
            snap["hits"] = int(snap.get("hits", 0)) + 1
            _SEARCH_CACHE_STATS["hits"] += 1
            matched_ids = snap["ids"]
            from_cache = True
            ttl_rem = max(1, int(float(snap["expires_at"]) - now_ts))

    if matched_ids is None:
        index_rows = _load_student_index_cached(conn, db_key)
        q_tokens = [t for t in re.split(r"\s+", q_norm) if t]
        scored: List[Tuple[float, str, int]] = []
        for r in index_rows:
            if cls_norm and str(r.get("school_class") or "").strip().lower() != cls_norm:
                continue
            if bch_norm and str(r.get("batch") or "").strip().lower() != bch_norm:
                continue
            if st_norm and str(r.get("status") or "Active").strip().lower() != st_norm:
                continue
            if gen_norm and str(r.get("gender") or "").strip().lower() != gen_norm:
                continue
            if not q_norm:
                scored.append((100.0, str(r.get("name") or ""), int(r["id"])))
            else:
                sc = _typo_match_score(
                    q_norm,
                    q_tokens,
                    (
                        str(r.get("name") or ""),
                        str(r.get("name_hi") or ""),
                        str(r.get("username") or ""),
                        str(r.get("admission_number") or ""),
                        str(r.get("roll_number") or ""),
                        str(r.get("father_name") or ""),
                        str(r.get("father_name_hi") or ""),
                        str(r.get("phone") or ""),
                        str(r.get("email") or ""),
                        str(r.get("school_class") or ""),
                        str(r.get("batch") or ""),
                    ),
                )
                if sc > 0:
                    scored.append((sc, str(r.get("name") or "").lower(), int(r["id"])))
        scored.sort(key=lambda x: (-x[0], x[1], x[2]))
        matched_ids = [x[2] for x in scored]
        active_sid = f"sr_{py_secrets.token_urlsafe(8)}"
        with _SEARCH_CACHE_LOCK:
            _SEARCH_CACHE_STATS["misses"] += 1
            _SEARCH_SNAPSHOTS[active_sid] = {
                "ids": matched_ids,
                "cache_key": cache_key,
                "db_path": db_key,
                "query": q_norm,
                "created_at": now_ts,
                "last_used": now_ts,
                "expires_at": now_ts + SEARCH_CACHE_TTL_SEC,
                "hits": 0,
            }
            _SEARCH_KEY_INDEX[cache_key] = active_sid

    total = len(matched_ids)
    total_pages = max(1, (total + per - 1) // per)
    cur = max(1, min(total_pages, req_page))
    offset = (cur - 1) * per
    page_ids = matched_ids[offset : offset + per]

    items: List[Dict[str, Any]] = []
    if page_ids:
        ph = ",".join("?" for _ in page_ids)
        rows_by_id = {
            int(r["id"]): dict(r)
            for r in conn.execute(f"SELECT * FROM students WHERE id IN ({ph})", page_ids).fetchall()
        }
        items = [rows_by_id[sid] for sid in page_ids if sid in rows_by_id]

    return {
        "items": items,
        "page": cur,
        "per_page": per,
        "per_page_options": list(ALLOWED_PER_PAGE_OPTIONS),
        "total": total,
        "total_pages": total_pages,
        "has_prev": cur > 1,
        "has_next": cur < total_pages,
        "first_page": 1,
        "last_page": total_pages,
        "page_numbers": build_page_numbers(cur, total_pages),
        "start_index": (offset + 1) if total > 0 else 0,
        "end_index": min(total, offset + len(items)),
        "search_id": active_sid,
        "from_cache": from_cache,
        "cache_ttl_sec": ttl_rem,
    }


def search_rows_cached(
    scope: str,
    rows: Sequence[Any],
    *,
    query: str = "",
    fields: Sequence[str] = ("name", "full_name", "username", "phone", "email"),
    page: int = 1,
    per_page: int = DEFAULT_PAGE_SIZE,
    search_id: str = "",
    id_key: str = "id",
) -> Dict[str, Any]:
    """Generic 5-minute cached typo-search + 15-record pagination for teachers, fees, logs, admit cards, etc."""
    q_norm = (query or "").strip().lower()
    per = max(1, min(MAX_PER_PAGE_CUSTOM, int(per_page or DEFAULT_PAGE_SIZE)))
    req_page = max(1, int(page or 1))
    all_items = [dict(r) if not isinstance(r, dict) else r for r in rows]

    if not q_norm:
        pg = paginate_items(all_items, page=req_page, per_page=per)
        pg["search_id"] = ""
        pg["from_cache"] = False
        pg["cache_ttl_sec"] = 0
        return pg

    db_key = os.path.abspath(get_db_path())
    cache_key = (scope, db_key, len(all_items), q_norm)
    now_ts = time.time()
    by_id = {r.get(id_key, idx): r for idx, r in enumerate(all_items)}
    matched_keys: Optional[List[Any]] = None
    active_sid = ""
    from_cache = False
    ttl_rem = int(SEARCH_CACHE_TTL_SEC)

    with _SEARCH_CACHE_LOCK:
        _prune_search_cache_locked(now_ts)
        snap = None
        if search_id and search_id in _SEARCH_SNAPSHOTS:
            cand = _SEARCH_SNAPSHOTS[search_id]
            if cand.get("cache_key") == cache_key and float(cand.get("expires_at", 0)) > now_ts:
                snap = cand
                active_sid = search_id
        if snap is None and cache_key in _SEARCH_KEY_INDEX:
            esid = _SEARCH_KEY_INDEX[cache_key]
            cand = _SEARCH_SNAPSHOTS.get(esid)
            if cand and float(cand.get("expires_at", 0)) > now_ts:
                snap = cand
                active_sid = esid
        if snap is not None:
            snap["last_used"] = now_ts
            snap["hits"] = int(snap.get("hits", 0)) + 1
            _SEARCH_CACHE_STATS["hits"] += 1
            matched_keys = snap["ids"]
            from_cache = True
            ttl_rem = max(1, int(float(snap["expires_at"]) - now_ts))

    if matched_keys is None:
        q_tokens = [t for t in re.split(r"\s+", q_norm) if t]
        scored: List[Tuple[float, str, Any]] = []
        for idx, item in enumerate(all_items):
            sc = _typo_match_score(q_norm, q_tokens, [str(item.get(f) or "") for f in fields])
            if sc > 0:
                scored.append((sc, str(item.get("name") or item.get("full_name") or "").lower(), item.get(id_key, idx)))
        scored.sort(key=lambda x: (-x[0], x[1]))
        matched_keys = [x[2] for x in scored]
        active_sid = f"sr_{py_secrets.token_urlsafe(8)}"
        with _SEARCH_CACHE_LOCK:
            _SEARCH_CACHE_STATS["misses"] += 1
            _SEARCH_SNAPSHOTS[active_sid] = {
                "ids": matched_keys,
                "cache_key": cache_key,
                "db_path": db_key,
                "query": q_norm,
                "created_at": now_ts,
                "last_used": now_ts,
                "expires_at": now_ts + SEARCH_CACHE_TTL_SEC,
                "hits": 0,
            }
            _SEARCH_KEY_INDEX[cache_key] = active_sid

    filtered_items = [by_id[k] for k in matched_keys if k in by_id]
    pg = paginate_items(filtered_items, page=req_page, per_page=per)
    pg["search_id"] = active_sid
    pg["from_cache"] = from_cache
    pg["cache_ttl_sec"] = ttl_rem
    return pg


def mask_sensitive(val: Any, show_last: int = 4) -> str:
    s = str(val or "").strip()
    if not s:
        return ""
    if len(s) <= show_last:
        return "*" * len(s)
    return ("*" * (len(s) - show_last)) + s[-show_last:]


def fuzzy_search_rows(
    rows: Sequence[Any],
    query: str,
    fields: Sequence[str] = ("name", "username", "admission_number", "roll_number", "father_name", "phone", "school_class", "batch"),
    limit: Optional[int] = None,
) -> List[Dict[str, Any]]:
    q = (query or "").strip().lower()
    items = [dict(r) if not isinstance(r, dict) else r for r in rows]
    if not q:
        return items[:limit] if limit else items
    q_tokens = [t for t in re.split(r"\s+", q) if t]
    scored: List[Tuple[float, Dict[str, Any]]] = []
    for item in items:
        best = _typo_match_score(q, q_tokens, [str(item.get(f) or "") for f in fields])
        if best > 0:
            scored.append((best, item))
    scored.sort(key=lambda x: (-x[0], str(x[1].get("name") or x[1].get("full_name") or "")))
    out = [x[1] for x in scored]
    return out[:limit] if limit else out


def paginate_items(items: Sequence[Any], page: int = 1, per_page: int = DEFAULT_PAGE_SIZE) -> Dict[str, Any]:
    total = len(items)
    per = max(1, min(MAX_PER_PAGE_CUSTOM, int(per_page or DEFAULT_PAGE_SIZE)))
    total_pages = max(1, (total + per - 1) // per)
    cur = max(1, min(total_pages, int(page or 1)))
    start = (cur - 1) * per
    sliced = list(items[start : start + per])
    return {
        "items": sliced,
        "page": cur,
        "per_page": per,
        "per_page_options": list(ALLOWED_PER_PAGE_OPTIONS),
        "total": total,
        "total_pages": total_pages,
        "has_prev": cur > 1,
        "has_next": cur < total_pages,
        "first_page": 1,
        "last_page": total_pages,
        "page_numbers": build_page_numbers(cur, total_pages),
        "start_index": (start + 1) if total > 0 else 0,
        "end_index": min(total, start + len(sliced)),
        "search_id": "",
        "from_cache": False,
        "cache_ttl_sec": 0,
    }


# ------------------------------------------------------------------------------
# Admission Number, Roll Number & PURE-INTEGER Admit Card Exam Roll Number
# ------------------------------------------------------------------------------
def get_session_year_prefix(academic_session: Optional[str] = None) -> str:
    sess = (academic_session or "").strip() or get_default_academic_session()
    m = re.match(r"^(\d{4})", sess)
    if m:
        return m.group(1)[-2:]
    return str(now_in_timezone().year)[-2:]


def generate_next_admission_number(conn: Any, academic_session: Optional[str] = None) -> str:
    """Preview the next unique 5-digit TEXT admission number (00001-99999)."""
    from app.services.admission_numbers import peek_next_admission_number
    return peek_next_admission_number(conn, tenant_id=1)


def check_admission_number_available(
    conn: Any,
    admission_number: Any,
    exclude_student_id: Optional[int] = None,
) -> Tuple[bool, str]:
    """Validate 5-digit format and uniqueness without leaking existing student names."""
    from app.services.admission_numbers import validate_admission_number
    adm, err = validate_admission_number(admission_number, required=True)
    if err:
        return False, err
    sql = "SELECT id FROM students WHERE TRIM(COALESCE(admission_number,'')) = ?"
    params: List[Any] = [adm]
    if exclude_student_id:
        sql += " AND id != ?"
        params.append(int(exclude_student_id))
    hit = conn.execute(sql + " LIMIT 1", params).fetchone()
    if hit:
        return False, "This admission number is already assigned."
    pend_hit = conn.execute(
        "SELECT id FROM pending_registrations WHERE status='Pending' AND TRIM(COALESCE(admission_number,'')) = ? LIMIT 1",
        (adm,),
    ).fetchone()
    if pend_hit:
        return False, "This admission number is already reserved by a pending application."
    return True, f"Admission number '{adm}' is available."


def check_roll_number_available(
    conn: Any,
    school_class: str,
    batch: str,
    roll_number: Any,
    exclude_student_id: Optional[int] = None,
) -> Tuple[bool, str]:
    """Enforce unique roll number per Class + Section/Batch across active students."""
    cls = (school_class or "").strip()
    bch = (batch or "").strip()
    rn = str(roll_number or "").strip()
    if not rn:
        return False, "Roll number cannot be blank."
    if not cls:
        return True, f"Roll number '{rn}' is available."
    sql = """
        SELECT id, name FROM students
        WHERE COALESCE(status, 'Active') = 'Active'
          AND LOWER(TRIM(COALESCE(school_class, ''))) = LOWER(?)
          AND LOWER(TRIM(COALESCE(batch, ''))) = LOWER(?)
          AND LOWER(TRIM(COALESCE(roll_number, ''))) = LOWER(?)
    """
    params: List[Any] = [cls, bch, rn]
    if exclude_student_id:
        sql += " AND id != ?"
        params.append(int(exclude_student_id))
    hit = conn.execute(sql + " LIMIT 1", params).fetchone()
    if hit:
        sec_lbl = f"{cls} / {bch}" if bch else cls
        return False, f"Roll number '{rn}' is already assigned to {hit['name']} in {sec_lbl}."
    return True, f"Roll number '{rn}' is available."


def generate_next_roll_number(conn: Any, school_class: str, batch: str = "", exclude_student_id: Optional[int] = None) -> str:
    cls = (school_class or "").strip()
    bch = (batch or "").strip()
    if not cls:
        return "1"
    sql = """
        SELECT roll_number FROM students
        WHERE COALESCE(status, 'Active') = 'Active'
          AND LOWER(TRIM(COALESCE(school_class,''))) = LOWER(?)
          AND LOWER(TRIM(COALESCE(batch,''))) = LOWER(?)
    """
    params: List[Any] = [cls, bch]
    if exclude_student_id:
        sql += " AND id != ?"
        params.append(int(exclude_student_id))
    mx = 0
    used_str = set()
    for r in conn.execute(sql, params).fetchall():
        rn = str(r["roll_number"] or "").strip()
        if rn:
            used_str.add(rn.lower())
        if rn.isdigit():
            mx = max(mx, int(rn))
    nxt = mx + 1
    while str(nxt) in used_str:
        nxt += 1
    return str(nxt)


def reorder_class_rolls_alphabetically(conn: Any, school_class: str, batch: str = "") -> int:
    """
    Re-assign sequential unique roll numbers (1..N) in alphabetical order of student name
    for the target Class + Section/Batch. Intended strictly for April Academic Promotion.
    """
    cls = (school_class or "").strip()
    bch = (batch or "").strip()
    if not cls:
        return 0
    rows = conn.execute(
        """
        SELECT id FROM students
        WHERE COALESCE(status, 'Active') = 'Active'
          AND LOWER(TRIM(COALESCE(school_class,''))) = LOWER(?)
          AND LOWER(TRIM(COALESCE(batch,''))) = LOWER(?)
        ORDER BY LOWER(TRIM(COALESCE(name,''))) ASC, id ASC
        """,
        (cls, bch),
    ).fetchall()
    now_str = now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")
    for idx, r in enumerate(rows, start=1):
        conn.execute("UPDATE students SET roll_number = ?, updated_at = ? WHERE id = ?", (str(idx), now_str, int(r["id"])))
    return len(rows)


def _extract_exam_year_4(conn: Any, exam_row: Dict[str, Any]) -> str:
    """Resolve 4-digit exam year from subject schedule dates, exam date, session, or current year."""
    sub_dt = conn.execute(
        "SELECT MIN(exam_date) AS d FROM exam_subjects WHERE exam_id = ? AND TRIM(COALESCE(exam_date, '')) != ''",
        (int(exam_row["id"]),),
    ).fetchone()
    candidates = [
        (sub_dt["d"] if sub_dt else ""),
        exam_row.get("exam_date") or "",
        exam_row.get("academic_session") or "",
    ]
    for c in candidates:
        m = re.search(r"(20\d{2}|19\d{2})", str(c or ""))
        if m:
            return m.group(1)
    return str(now_in_timezone().year)


def generate_exam_roll_number(conn: Any, exam_row: Dict[str, Any], student_row: Dict[str, Any]) -> str:
    """
    Generate a UNIQUE, PURE-INTEGER (digits ONLY, ZERO alphabets) Admit Card Exam Roll Number
    strictly from `exam_year` + `admission_number`.
      Example: exam_year=2026, admission_number=26001 -> "202626001"
      On multi-exam collision in same year: "20260226001" (exam_year + exam_id + admission_number)
    """
    year4 = _extract_exam_year_4(conn, exam_row)
    adm_digits = digits_only(student_row.get("admission_number"))
    if not adm_digits:
        adm_digits = f"{int(student_row['id']):05d}"

    base_candidate = f"{year4}{adm_digits}"
    if not conn.execute("SELECT 1 FROM exam_admit_cards WHERE exam_roll_number = ?", (base_candidate,)).fetchone():
        return base_candidate

    exam_id = int(exam_row["id"])
    second_candidate = f"{year4}{exam_id:02d}{adm_digits}"
    if not conn.execute("SELECT 1 FROM exam_admit_cards WHERE exam_roll_number = ?", (second_candidate,)).fetchone():
        return second_candidate

    seq = 1
    while True:
        cand = f"{year4}{exam_id:02d}{adm_digits}{seq}"
        if not conn.execute("SELECT 1 FROM exam_admit_cards WHERE exam_roll_number = ?", (cand,)).fetchone():
            return cand
        seq += 1


# ------------------------------------------------------------------------------
# Fee Collection Service (Candidate Receipt + Auto Digital Office Copy Archive)
# ------------------------------------------------------------------------------
def _lookup_collector_signature(conn: Any, role: str, actor_id: int) -> str:
    """Return ONLY the fee submitter's own uploaded signature filename (never Principal fallback)."""
    r = (role or "").strip().lower()
    uid = int(actor_id or 0)
    if not uid:
        return ""
    tbl = "teachers" if r == "teacher" else ("admins" if r == "admin" else "")
    if not tbl:
        return ""
    try:
        row = conn.execute(f"SELECT signature_path FROM {tbl} WHERE id = ?", (uid,)).fetchone()
        return str(row["signature_path"] or "").strip() if row else ""
    except Exception:
        return ""


def get_fee_row_with_student(conn: Any, fee_id: int) -> Optional[Dict[str, Any]]:
    row = conn.execute(
        """
        SELECT f.*, s.name, s.username, s.father_name, s.school_class, s.batch,
               s.roll_number, s.admission_number, s.phone, s.email, s.gender,
               s.monthly_fee AS student_monthly_fee, s.bus_monthly_fee AS student_bus_monthly_fee
        FROM fees f
        JOIN students s ON s.id = f.student_id
        WHERE f.id = ?
        """,
        (int(fee_id),),
    ).fetchone()
    if not row:
        return None
    d = dict(row)
    d["is_female"] = is_female_record(d)
    # Consolidate linked rows if this receipt belongs to a combined multi-month payment
    grp = str(d.get("receipt_group_id") or "").strip()
    rcpt = str(d.get("receipt_no") or "").strip()
    siblings = []
    if grp:
        siblings = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM fees WHERE student_id = ? AND receipt_group_id = ? AND status = 'Paid' ORDER BY id ASC",
                (int(d["student_id"]), grp),
            ).fetchall()
        ]
    elif rcpt:
        siblings = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM fees WHERE student_id = ? AND receipt_no = ? AND status = 'Paid' ORDER BY id ASC",
                (int(d["student_id"]), rcpt),
            ).fetchall()
        ]
    if len(siblings) > 1:
        months_list = [str(s.get("month_year") or "").strip() for s in siblings if s.get("month_year")]
        month_items = [
            {
                "fee_id": int(s["id"]),
                "month_year": str(s.get("month_year") or "").strip(),
                "tuition_fee": round(float(s.get("tuition_fee") or 0.0), 2),
                "bus_fee": round(float(s.get("bus_fee") or 0.0), 2),
                "amount": round(float(s.get("amount") or 0.0), 2),
            }
            for s in siblings
            if s.get("month_year")
        ]
        d["covered_months"] = ", ".join(months_list)
        d["month_year"] = d["covered_months"]
        d["amount"] = round(sum(float(s.get("amount") or 0.0) for s in siblings), 2)
        d["tuition_fee"] = round(sum(float(s.get("tuition_fee") or 0.0) for s in siblings), 2)
        d["bus_fee"] = round(sum(float(s.get("bus_fee") or 0.0) for s in siblings), 2)
        d["combined_total"] = d["amount"]
        d["linked_months"] = months_list
        d["month_items"] = month_items

        # Determine whether this multi-month payment was a Combined Lumpsum:
        # 1. Explicit `is_lumpsum=1` stored on any sibling row, OR
        # 2. Historical receipts: fractional allocation (e.g. 1000/3 = 333.33, 333.33, 333.34),
        #    notes mentioning lumpsum/combined, or total tuition differing from student's monthly_fee * N.
        explicit_lump = any(int(s.get("is_lumpsum") or 0) == 1 for s in siblings)
        notes_low = str(d.get("notes") or "").lower()
        row_amts = [float(s.get("amount") or 0.0) for s in siblings]
        has_fractional_split = any(abs(a - round(a)) >= 0.01 for a in row_amts)
        stu_m_fee = float(d.get("student_monthly_fee") or 0.0)
        differs_from_standard = (
            stu_m_fee > 0.0
            and float(d["tuition_fee"]) > 0.0
            and abs(float(d["tuition_fee"]) - (stu_m_fee * len(siblings))) >= 1.0
        )
        d["is_lumpsum"] = bool(
            explicit_lump
            or ("lump" in notes_low)
            or ("combined" in notes_low)
            or has_fractional_split
            or differs_from_standard
        )
    else:
        cov = str(d.get("covered_months") or "").strip()
        d["linked_months"] = [x.strip() for x in cov.split(",") if x.strip()] if cov else [str(d.get("month_year") or "")]
        d["month_items"] = [
            {
                "month_year": str(d.get("month_year") or "").strip(),
                "tuition_fee": round(float(d.get("tuition_fee") or 0.0), 2),
                "bus_fee": round(float(d.get("bus_fee") or 0.0), 2),
                "amount": round(float(d.get("amount") or 0.0), 2),
            }
        ]
        d["is_lumpsum"] = bool(int(d.get("is_lumpsum") or 0) == 1 and len(d["linked_months"]) > 1)
        if not d.get("combined_total"):
            d["combined_total"] = float(d.get("amount") or 0.0)

    d["collector_signature_path"] = _lookup_collector_signature(
        conn,
        str(d.get("collected_by_role") or d.get("updated_by_role") or ""),
        int(d.get("collected_by_id") or 0),
    )
    return d


_RECEIPT_STOP_WORDS = {"of", "and", "the", "for", "in", "at", "by", "to", "a", "an"}
_RECEIPT_GENERIC_SUFFIXES = {
    "campus", "institute", "institution", "academy", "classes", "class",
    "coaching", "school", "college", "centre", "center", "portal", "hub",
    "tutorials", "tutorial", "study", "point", "public", "high", "senior",
    "secondary", "group", "education", "educational", "learning",
}


def derive_institute_receipt_prefix(institute_name: str) -> str:
    """
    Derive an informative uppercase acronym prefix from an institute name:
      - 'KM Campus' / 'KM Campus, Banwaripur' -> 'KM'
      - 'Gyan Sanchar Sansthan' -> 'GSS'
      - 'A.S. Coaching Classes' -> 'AS'
      - 'Bright Future Academy' -> 'BFA'
    """
    raw = str(institute_name or "").strip()
    if not raw:
        return "RCP"
    # Strip trailing city/location after comma or separator dash
    primary = re.split(r"[,|—–\-]", raw, maxsplit=1)[0].strip() or raw
    # Merge dotted initials like 'A.S.' or 'K.M.' into 'AS' / 'KM' without swallowing the next word
    normalized = re.sub(
        r"\b(?:[A-Za-z]\.\s*){2,}",
        lambda m: re.sub(r"[^A-Za-z]", "", m.group(0)) + " ",
        primary,
    ).replace(".", " ")
    words = [w for w in re.findall(r"[A-Za-z0-9]+", normalized) if w]
    if not words:
        return "RCP"

    # Case 1: Single word (e.g. 'KM' or 'Vidya')
    if len(words) == 1:
        return words[0].upper()[:4]

    # Case 2: Short initialism followed solely by generic institution suffix words
    # e.g. 'KM Campus' -> 'KM', 'AS Coaching Classes' -> 'AS', 'DPS Public School' -> 'DPS'
    first = words[0]
    rest = words[1:]
    if 2 <= len(first) <= 4 and all(w.lower() in _RECEIPT_GENERIC_SUFFIXES for w in rest):
        if first.isupper() or len(first) <= 3 or not re.search(r"[aeiouAEIOU]", first):
            return first.upper()

    # Case 3: Multi-word institute name -> initials of significant words (e.g. 'Gyan Sanchar Sansthan' -> 'GSS')
    sig = [w for w in words if w.lower() not in _RECEIPT_STOP_WORDS] or words
    initials = "".join(w[0].upper() for w in sig if w)
    if len(initials) >= 2:
        return initials[:4]
    return words[0].upper()[:4]


def generate_next_receipt_number(
    conn: Any,
    cfg: Dict[str, Any],
    *,
    pay_dt: str = "",
    now: Optional[datetime] = None,
) -> str:
    """
    Generate a clean, sequential daily receipt number in `<PREFIX>-<YYMMDD>-<NNN>` format
    (e.g. `KM-270101-001`, `GSS-270101-001`), incrementing sequentially per day without collisions.
    """
    inst_name = str(cfg.get("INSTITUTE_NAME") or cfg.get("INSTITUTE_FULL_NAME") or "AS").strip()
    prefix = derive_institute_receipt_prefix(inst_name)

    dt_clean = str(pay_dt or "").strip()[:10]
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", dt_clean):
        yymmdd = dt_clean[2:4] + dt_clean[5:7] + dt_clean[8:10]
    else:
        ref_now = now or now_in_timezone()
        yymmdd = ref_now.strftime("%y%m%d")

    base_tag = f"{prefix}-{yymmdd}-"
    rows = conn.execute(
        "SELECT DISTINCT receipt_no FROM fees WHERE receipt_no LIKE ?",
        (f"{base_tag}%",),
    ).fetchall()
    max_seq = 0
    for r in rows:
        rcpt = str(r["receipt_no"] or "")
        tail = rcpt[len(base_tag):]
        if tail.isdigit():
            max_seq = max(max_seq, int(tail))

    seq = max_seq + 1
    while True:
        cand = f"{base_tag}{seq:03d}"
        exists = conn.execute("SELECT 1 FROM fees WHERE receipt_no = ? LIMIT 1", (cand,)).fetchone()
        if not exists:
            return cand
        seq += 1


def collect_fee_payment(
    conn: Any,
    *,
    student_id: int,
    month_years: List[str],
    tuition_fee: float,
    bus_fee: float = 0.0,
    combined_mode: bool = False,
    payment_mode: str = "Cash",
    payment_date: Optional[str] = None,
    receipt_no: str = "",
    notes: str = "",
    actor_name: str = "Admin",
    actor_role: str = "Admin",
    actor_id: Optional[int] = None,
    base_url: str = "",
    teacher_id: Optional[int] = None,
) -> Tuple[bool, str, List[Dict[str, Any]]]:
    """
    Record single or combined multi-month (including cross-year, e.g. Dec 2026 + Jan 2027)
    fee payments linked under ONE single unified Receipt Number & Verification Token.
    - When `combined_mode=True` (or multiple months submitted with a combined lump sum):
      `tuition_fee` and `bus_fee` represent the COMBINED TOTAL across all selected months
      and are allocated cleanly across the linked monthly rows so ledger totals remain exact.
    - When `combined_mode=False`: `tuition_fee` & `bus_fee` are per-month amounts, still
      linked under ONE single consolidated receipt covering all selected months.
    - Office copy PDFs are NO LONGER written to disk; all copies (Student / Both / Office)
      are generated dynamically on demand directly from SQLite.
    """
    now = now_in_timezone()
    now_str = now.strftime("%Y-%m-%d %H:%M:%S")
    pay_dt = (payment_date or now.strftime("%Y-%m-%d")).strip()[:10]
    periods = list(dict.fromkeys(p.strip() for p in month_years if p and p.strip()))
    if not student_id or not periods:
        return False, "Select a valid student and at least one fee period.", []

    tuition_in = max(0.0, safe_float(tuition_fee, 0.0))
    bus_in = max(0.0, safe_float(bus_fee, 0.0))
    n_months = len(periods)

    if combined_mode:
        combined_tuition = round(tuition_in, 2)
        combined_bus = round(bus_in, 2)
    else:
        combined_tuition = round(tuition_in * n_months, 2)
        combined_bus = round(bus_in * n_months, 2)

    combined_total = round(combined_tuition + combined_bus, 2)
    if combined_total <= 0:
        return False, "Fee amount must be greater than zero.", []

    stu = conn.execute("SELECT * FROM students WHERE id = ?", (int(student_id),)).fetchone()
    if not stu:
        return False, "Student not found.", []

    cfg = get_institute_config()
    custom_rcpt = (receipt_no or "").strip()
    if custom_rcpt:
        clash = conn.execute(
            "SELECT student_id FROM fees WHERE receipt_no = ? AND student_id != ? LIMIT 1",
            (custom_rcpt, int(student_id)),
        ).fetchone()
        if clash:
            return False, f"Receipt number '{custom_rcpt}' is already assigned to another student.", []
        single_rcpt = custom_rcpt
    else:
        single_rcpt = generate_next_receipt_number(conn, cfg, pay_dt=pay_dt, now=now)
    group_id = f"GRP-{single_rcpt}"
    covered_str = ", ".join(periods)
    is_lumpsum_flag = 1 if (combined_mode and n_months > 1) else 0
    coll_role = "teacher" if (teacher_id or str(actor_role).lower() == "teacher") else "admin"
    coll_id = int(teacher_id or actor_id or 0)

    # Split combined total across N linked month rows cleanly so sum(rows) == combined_total
    per_t = round(combined_tuition / n_months, 2)
    per_b = round(combined_bus / n_months, 2)

    first_fee_id: Optional[int] = None
    shared_v_tok = ""
    fee_ids: List[int] = []

    for idx, period in enumerate(periods):
        if idx == n_months - 1:
            row_t = round(combined_tuition - per_t * (n_months - 1), 2)
            row_b = round(combined_bus - per_b * (n_months - 1), 2)
        else:
            row_t = per_t
            row_b = per_b
        row_amt = round(row_t + row_b, 2)

        existing = conn.execute(
            "SELECT id, verify_token FROM fees WHERE student_id = ? AND month_year = ?",
            (int(student_id), period),
        ).fetchone()
        if existing:
            fee_id = int(existing["id"])
            if not shared_v_tok:
                shared_v_tok = existing["verify_token"] or generate_verify_token("RCP", fee_id)
            conn.execute(
                """
                UPDATE fees
                SET amount = ?, tuition_fee = ?, bus_fee = ?, status = 'Paid',
                    payment_date = ?, receipt_no = ?, receipt_group_id = ?,
                    covered_months = ?, combined_total = ?, is_lumpsum = ?, verify_token = ?,
                    office_pdf_path = '', payment_mode = ?, notes = ?,
                    updated_by = ?, updated_by_role = ?,
                    collected_by_role = ?, collected_by_id = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    row_amt, row_t, row_b, pay_dt, single_rcpt, group_id,
                    covered_str, combined_total, is_lumpsum_flag, shared_v_tok, payment_mode,
                    notes[:200], actor_name, actor_role, coll_role, coll_id, now_str, fee_id,
                ),
            )
        else:
            cur = conn.execute(
                """
                INSERT INTO fees (
                    student_id, month_year, amount, tuition_fee, bus_fee, status,
                    payment_date, receipt_no, receipt_group_id, covered_months, combined_total, is_lumpsum,
                    verify_token, office_pdf_path, payment_mode, notes,
                    updated_by, updated_by_role, collected_by_role, collected_by_id,
                    updated_at, created_at
                ) VALUES (?, ?, ?, ?, ?, 'Paid', ?, ?, ?, ?, ?, ?, ?, '', ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(student_id), period, row_amt, row_t, row_b, pay_dt,
                    single_rcpt, group_id, covered_str, combined_total, is_lumpsum_flag,
                    shared_v_tok, payment_mode, notes[:200],
                    actor_name, actor_role, coll_role, coll_id, now_str, now_str,
                ),
            )
            fee_id = int(cur.lastrowid)
            if not shared_v_tok:
                shared_v_tok = generate_verify_token("RCP", fee_id)
            conn.execute("UPDATE fees SET verify_token = ? WHERE id = ?", (shared_v_tok, fee_id))

        if first_fee_id is None:
            first_fee_id = fee_id
        fee_ids.append(fee_id)

    # Ensure every linked row has the exact same shared verify_token
    if shared_v_tok and fee_ids:
        ph = ",".join("?" for _ in fee_ids)
        conn.execute(f"UPDATE fees SET verify_token = ? WHERE id IN ({ph})", (shared_v_tok, *fee_ids))

    if teacher_id:
        conn.execute(
            "INSERT INTO teacher_activity_log (teacher_id, action_type, detail, created_at) VALUES (?, 'COLLECT_FEE', ?, ?)",
            (int(teacher_id), f"Collected combined {cfg.get('CURRENCY_SYMBOL', '₹')}{combined_total:,.2f} (Receipt {single_rcpt}) for {stu['name']} ({covered_str})", now_str),
        )
    conn.commit()
    consolidated = get_fee_row_with_student(conn, first_fee_id) if first_fee_id else None
    created_rows = [consolidated] if consolidated else []
    sym = cfg.get("CURRENCY_SYMBOL", "₹")
    return (
        True,
        f"Recorded {sym}{combined_total:,.2f} under single Receipt #{single_rcpt} for {stu['name']} ({covered_str}) via {payment_mode}.",
        created_rows,
    )


def get_student_fee_period_status(conn: Any, student_id: int) -> Optional[Dict[str, Any]]:
    """
    Return a student's fee status & paid amounts keyed by `month_year` (e.g. 'January 2027')
    so the Fee Collection / Update workspace immediately shows already-paid months and amounts.
    """
    stu = conn.execute(
        "SELECT id, name, monthly_fee, COALESCE(bus_monthly_fee, 0) AS bus_monthly_fee, admission_date FROM students WHERE id = ?",
        (int(student_id),),
    ).fetchone()
    if not stu:
        return None
    rows = conn.execute(
        """
        SELECT id, month_year, amount, tuition_fee, bus_fee, status, payment_mode,
               payment_date, receipt_no, notes, is_lumpsum, combined_total, covered_months
        FROM fees
        WHERE student_id = ?
        ORDER BY id DESC
        """,
        (int(student_id),),
    ).fetchall()
    periods: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        my = str(r["month_year"] or "").strip()
        if not my or my in periods:
            continue
        amt = float(r["amount"] or 0.0)
        t_fee = float(r["tuition_fee"] or 0.0)
        b_fee = float(r["bus_fee"] or 0.0)
        if t_fee == 0.0 and b_fee == 0.0 and amt > 0.0:
            t_fee = amt
        periods[my] = {
            "fee_id": int(r["id"]),
            "month_year": my,
            "status": str(r["status"] or "Unpaid"),
            "amount": round(amt, 2),
            "tuition_fee": round(t_fee, 2),
            "bus_fee": round(b_fee, 2),
            "payment_mode": str(r["payment_mode"] or "Cash"),
            "payment_date": str(r["payment_date"] or "")[:10],
            "receipt_no": str(r["receipt_no"] or ""),
            "notes": str(r["notes"] or ""),
            "is_lumpsum": int(r["is_lumpsum"] or 0),
            "combined_total": round(float(r["combined_total"] or amt), 2),
            "covered_months": str(r["covered_months"] or my),
        }
    return {
        "ok": True,
        "student_id": int(stu["id"]),
        "name": str(stu["name"] or ""),
        "monthly_fee": round(float(stu["monthly_fee"] or 0.0), 2),
        "bus_monthly_fee": round(float(stu["bus_monthly_fee"] or 0.0), 2),
        "admission_date": str(stu["admission_date"] or "")[:10],
        "periods": periods,
    }


# ------------------------------------------------------------------------------
# Exam Scheduling, Admit Card Release & Attendance-Coupled Marks Entry
# ------------------------------------------------------------------------------
def ensure_student_admit_card(
    conn: Any,
    exam_row: Dict[str, Any],
    student_row: Dict[str, Any],
    seat_no: str = "",
    room_no: str = "",
    issued_by: str = "Admin",
) -> Dict[str, Any]:
    """Create or fetch an Admit Card with pure-integer Exam Roll Number & Verification Token."""
    exam_id = int(exam_row["id"])
    student_id = int(student_row["id"])
    existing = conn.execute(
        "SELECT * FROM exam_admit_cards WHERE exam_id = ? AND student_id = ?",
        (exam_id, student_id),
    ).fetchone()
    if existing:
        ex_d = dict(existing)
        if (seat_no and seat_no != ex_d.get("seat_no")) or (room_no and room_no != ex_d.get("room_no")):
            conn.execute(
                "UPDATE exam_admit_cards SET seat_no = ?, room_no = ? WHERE id = ?",
                (seat_no or ex_d.get("seat_no", ""), room_no or ex_d.get("room_no", ""), ex_d["id"]),
            )
            ex_d["seat_no"] = seat_no or ex_d.get("seat_no", "")
            ex_d["room_no"] = room_no or ex_d.get("room_no", "")
        return ex_d

    exam_roll = generate_exam_roll_number(conn, exam_row, student_row)
    verify_token = generate_verify_token("ADM", exam_id * 100000 + student_id)
    while conn.execute("SELECT 1 FROM exam_admit_cards WHERE verify_token = ?", (verify_token,)).fetchone():
        verify_token = generate_verify_token("ADM", exam_id * 100000 + student_id)
    now_str = now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")
    conn.execute(
        """
        INSERT INTO exam_admit_cards (exam_id, student_id, exam_roll_number, verify_token, seat_no, room_no, issued_by, issued_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (exam_id, student_id, exam_roll, verify_token, seat_no.strip(), room_no.strip(), issued_by, now_str),
    )
    row = conn.execute(
        "SELECT * FROM exam_admit_cards WHERE exam_id = ? AND student_id = ?",
        (exam_id, student_id),
    ).fetchone()
    return dict(row)


def parse_exam_target_classes(exam_row: Dict[str, Any]) -> List[str]:
    """Return list of target classes for an exam (supports multi-class `target_classes` + legacy `target_class`)."""
    raw_multi = str(exam_row.get("target_classes") or "").strip()
    raw_single = str(exam_row.get("target_class") or "").strip()
    classes: List[str] = []
    for chunk in (raw_multi + "," + raw_single).split(","):
        c = chunk.strip()
        if c and c.lower() not in {x.lower() for x in classes}:
            classes.append(c)
    return classes


def get_exam_eligible_students(
    conn: Any,
    exam_row: Dict[str, Any],
    school_class: str = "",
    batch: str = "",
) -> List[Dict[str, Any]]:
    """Fetch active students eligible for an exam across single or multiple target classes."""
    sql = "SELECT * FROM students WHERE COALESCE(status, 'Active') = 'Active'"
    params: List[Any] = []
    if school_class and school_class.strip():
        sql += " AND LOWER(TRIM(COALESCE(school_class,''))) = LOWER(?)"
        params.append(school_class.strip())
    else:
        target_cls_list = parse_exam_target_classes(exam_row)
        if target_cls_list:
            ph = ",".join("LOWER(?)" for _ in target_cls_list)
            sql += f" AND LOWER(TRIM(COALESCE(school_class,''))) IN ({ph})"
            params.extend(target_cls_list)
    eff_batch = (batch or exam_row.get("target_batch") or "").strip()
    if eff_batch:
        sql += " AND LOWER(TRIM(COALESCE(batch,''))) = LOWER(?)"
        params.append(eff_batch)
    sql += f" ORDER BY {STUDENT_BATCH_ROLL_ORDER_SQL}"
    return [dict(r) for r in conn.execute(sql, params).fetchall()]


def generate_seating_exam_roll_number(
    conn: Any,
    exam_row: Dict[str, Any],
    room_seq: int,
    seat_seq: int,
    used_rolls: set,
) -> str:
    """
    Generate a UNIQUE, PURE-NUMERIC Exam Roll Number derived directly from the seating plan:
      Format: YY + ExamID(2) + RoomSeq(2) + SeatSeq(3)  (e.g. '260101001', '260102001')
    Zero alphabets; gives each room a clean continuous roll range for notice boards.
    """
    year4 = _extract_exam_year_4(conn, exam_row)
    yy = year4[-2:]
    exam_id = int(exam_row["id"])
    base = f"{yy}{exam_id:02d}{int(room_seq):02d}{int(seat_seq):03d}"
    if base not in used_rolls and not conn.execute(
        "SELECT 1 FROM exam_admit_cards WHERE exam_roll_number = ? AND exam_id != ?",
        (base, exam_id),
    ).fetchone():
        used_rolls.add(base)
        return base
    suffix = 1
    while True:
        cand = f"{base}{suffix}"
        if cand not in used_rolls and not conn.execute(
            "SELECT 1 FROM exam_admit_cards WHERE exam_roll_number = ? AND exam_id != ?",
            (cand, exam_id),
        ).fetchone():
            used_rolls.add(cand)
            return cand
        suffix += 1


SEATING_MODE_LABELS: Dict[str, str] = {
    "checkerboard_2d": "2D Checkerboard Anti-Cheating (Side-by-Side + Front/Back)",
    "mix_classes_interleaved": "Anti-Adjacent Side-by-Side (Different Class on Bench)",
    "batch_anti_adjacent": "Anti-Friends (Separate Same Batch & Close Roll Nos)",
    "class_seat_line_same_col": "Vertical Class Lines (Different Class Side-by-Side)",
    "class_bench_col_line": "Whole Bench Column Per Class (Front-to-Back)",
    "class_row_bands": "Alternating Horizontal Rows by Class",
    "zigzag_snake_shuffled": "Zig-Zag / Serpentine Room Shuffle",
    "alternate_empty_seats": "Spaced / Staggered Seating (Skip Alternate Seats)",
    "fully_random": "Fully Random Global Shuffle",
    "class_grouped_shuffled": "Shuffled Within Random Class Order",
}

GENDER_POLICY_LABELS: Dict[str, str] = {
    "mixed_gender": "Mixed Gender",
    "same_gender_benches": "Same-Gender Benches (No Mixed Bench)",
    "separate_columns_same_room": "Separate Left / Right Columns (Girls Left, Boys Right)",
    "separate_rows_same_room": "Separate Alternating Rows",
    "female_separate_rooms": "Separate Female Room(s)",
}

ROLL_ORDER_LABELS: Dict[str, str] = {
    "col_line_serial": "Front-to-Back Seat-Line Serial (Left Line -> Right Line -> Next Column)",
    "class_wise_col_serial": "Class-Wise Continuous Serial (Front-to-Back Per Class)",
    "row_bench_serial": "Row-by-Row Horizontal Serial (Left -> Right Across Benches)",
}


def _parse_seat_slot_index(seat_no: Any) -> int:
    """Extract numeric bench slot (1, 2, 3...) from seat labels like 'R1C2-S2'."""
    m = re.search(r"-S(\d+)\s*$", str(seat_no or "").strip(), re.IGNORECASE)
    return int(m.group(1)) if m else 1


def _parse_numeric_roll(raw: Any) -> Optional[int]:
    """Parse integer roll number if present for roll-distance anti-friends checks."""
    s = str(raw or "").strip()
    m = re.search(r"\d+", s)
    return int(m.group(0)) if m else None


def _shuffle_pool_by_class_policy(
    students: List[Dict[str, Any]],
    class_mixing: str,
    rng: random.Random,
) -> List[Dict[str, Any]]:
    """
    Randomly permute students according to class mixing policy.
    GUARANTEE: Never ordered purely by admission_number, name, or roll_number.
    """
    if len(students) <= 1:
        return list(students)

    pool = list(students)
    mode = (class_mixing or "mix_classes_interleaved").strip().lower()

    if mode == "fully_random":
        rng.shuffle(pool)
        return pool

    by_cls: Dict[str, List[Dict[str, Any]]] = {}
    for st in pool:
        k = (st.get("school_class") or "General").strip() or "General"
        by_cls.setdefault(k, []).append(st)
    for bucket in by_cls.values():
        rng.shuffle(bucket)

    cls_keys = list(by_cls.keys())
    rng.shuffle(cls_keys)

    if mode == "class_grouped_shuffled":
        out: List[Dict[str, Any]] = []
        for ck in cls_keys:
            out.extend(by_cls[ck])
        return out

    # Default / interleaved: anti-adjacent round-robin across randomly ordered class buckets
    out = []
    last_cls = None
    while any(by_cls.values()):
        non_empty = [ck for ck, b in by_cls.items() if b]
        alt = [ck for ck in non_empty if ck != last_cls]
        candidates = alt if alt else non_empty
        candidates.sort(key=lambda ck: (-len(by_cls[ck]), rng.random()))
        picked = candidates[0]
        out.append(by_cls[picked].pop())
        last_cls = picked
    return out


def generate_exam_seating_plan(
    conn: Any,
    exam_id: int,
    *,
    gender_policy: str = "mixed_gender",
    class_mixing: str = "mix_classes_interleaved",
    roll_order: str = "col_line_serial",
    shuffle_seed: str = "",
    selected_room_ids: Optional[List[int]] = None,
    class_line_order: Optional[List[str]] = None,
    actor_name: str = "Admin",
) -> Tuple[bool, str, Dict[str, Any]]:
    """
    Randomized Multi-Class & Gender-Controlled Exam Seating Plan Generator.
    Models real exam benches where S1, S2, S3 sit SIDE BY SIDE horizontally facing the board.
    Supports 10 randomization modes (including 2D Checkerboard, Anti-Friends Batch/Roll
    Separation, Zig-Zag Serpentine, Spaced Staggered, Vertical Class Lines, Row Bands,
    Anti-Adjacent Side-by-Side, and Pure Cryptographic Random), 5 gender policies
    (Mixed, Same-Gender Benches, Separate Left/Right Columns, Separate Rows, Separate Rooms),
    and 3 roll numbering sequences (`col_line_serial`, `class_wise_col_serial`, `row_bench_serial`).
    Assigns every eligible student a Room + Bench (Row, Col, Side-by-Side Seat Slot) and a
    UNIQUE PURE-NUMERIC Exam Roll Number (`YY + ExamID(2) + RoomSeq(2) + SeatSeq(3)`).
    """
    exam = conn.execute("SELECT * FROM exams WHERE id = ?", (int(exam_id),)).fetchone()
    if not exam:
        return False, "Exam not found.", {}
    exam_d = dict(exam)

    if selected_room_ids is not None:
        sel_set = {int(x) for x in selected_room_ids if int(x) > 0}
        all_r = conn.execute("SELECT id FROM exam_rooms WHERE exam_id = ?", (int(exam_id),)).fetchall()
        for rr in all_r:
            rid = int(rr["id"])
            conn.execute(
                "UPDATE exam_rooms SET include_in_shuffle = ? WHERE id = ?",
                (1 if rid in sel_set else 0, rid),
            )

    rooms = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM exam_rooms WHERE exam_id = ? AND COALESCE(include_in_shuffle, 1) = 1 ORDER BY sort_order ASC, id ASC",
            (int(exam_id),),
        ).fetchall()
    ]
    if not rooms:
        return False, "Select or configure at least one exam room (included in shuffle) before generating the seating plan.", {}

    students = get_exam_eligible_students(conn, exam_d)
    if not students:
        return False, "No active eligible students found for this exam's target class(es).", {}

    def _room_effective_cap(r: Dict[str, Any]) -> int:
        br = max(1, int(r.get("bench_rows") or 6))
        bc = max(1, int(r.get("bench_cols") or 5))
        spb = max(1, min(4, int(r.get("seats_per_bench") or 1)))
        raw_cap = int(r.get("capacity") or 0)
        geom_cap = br * bc * spb
        return max(1, min(raw_cap, geom_cap) if raw_cap > 0 else geom_cap)

    total_cap = sum(_room_effective_cap(r) for r in rooms)
    if total_cap < len(students):
        return (
            False,
            f"Insufficient seating capacity: {len(students)} eligible students require at least {len(students)} seats, but the {len(rooms)} selected shuffle room(s) only hold {total_cap}. Add/select another room or increase rows/cols/seats-per-bench.",
            {},
        )

    seed_str = (shuffle_seed or "").strip() or py_secrets.token_hex(6)
    rng = random.Random(seed_str)
    g_pol = (gender_policy or "mixed_gender").strip().lower()
    c_pol = (class_mixing or "mix_classes_interleaved").strip().lower()
    r_ord = (roll_order or "col_line_serial").strip().lower()
    if r_ord not in ROLL_ORDER_LABELS:
        r_ord = "col_line_serial"

    def _is_female(st: Dict[str, Any]) -> bool:
        return str(st.get("gender") or "").strip().lower() in ("female", "f", "girl", "woman")

    def _cls_key(st: Dict[str, Any]) -> str:
        return (str(st.get("school_class") or "General")).strip() or "General"

    def _batch_key(st: Dict[str, Any]) -> str:
        return (str(st.get("batch") or "")).strip().lower()

    female_pool = _shuffle_pool_by_class_policy([s for s in students if _is_female(s)], c_pol, rng)
    other_pool = _shuffle_pool_by_class_policy([s for s in students if not _is_female(s)], c_pol, rng)
    combined_pool = _shuffle_pool_by_class_policy(students, c_pol, rng)

    room_slots: List[Dict[str, Any]] = []
    for idx, rm in enumerate(rooms, start=1):
        b_rows = max(1, int(rm.get("bench_rows") or 6))
        b_cols = max(1, int(rm.get("bench_cols") or 5))
        spb = max(1, min(4, int(rm.get("seats_per_bench") or 1)))
        cap = _room_effective_cap(rm)
        if b_rows * b_cols * spb < cap:
            b_rows = (cap + (b_cols * spb) - 1) // (b_cols * spb)
        room_slots.append({
            "room": rm,
            "room_seq": idx,
            "rows": b_rows,
            "cols": b_cols,
            "spb": spb,
            "cap": cap,
            "rule": str(rm.get("gender_rule") or "mixed").strip().lower(),
            "seats": [],  # list of (bench_row, bench_col, seat_on_bench, student_dict)
        })

    def _ordered_classes_for(buckets: Dict[str, List[Dict[str, Any]]]) -> List[str]:
        requested = [str(c or "").strip() for c in (class_line_order or []) if str(c or "").strip()]
        ordered: List[str] = []
        seen = set()
        for rc in requested:
            for bk in buckets.keys():
                if bk.lower() == rc.lower() and bk not in seen:
                    ordered.append(bk)
                    seen.add(bk)
        rem = [bk for bk in buckets.keys() if bk not in seen]
        rem.sort(key=lambda x: (-len(buckets[x]), x.lower()))
        ordered.extend(rem)
        return ordered

    def _build_positions(
        rs: Dict[str, Any],
        mode: str,
        *,
        allowed_rows: Optional[set] = None,
        allowed_cols: Optional[set] = None,
        allowed_benches: Optional[List[Tuple[int, int]]] = None,
    ) -> List[Tuple[int, int, int]]:
        rows_list = [r for r in range(1, rs["rows"] + 1) if allowed_rows is None or r in allowed_rows]
        cols_list = [c for c in range(1, rs["cols"] + 1) if allowed_cols is None or c in allowed_cols]
        spb = rs["spb"]

        if allowed_benches is not None:
            benches = list(allowed_benches)
            if mode == "alternate_empty_seats" and spb > 1:
                p1 = [(r, c, ((r + c) % spb) + 1) for r, c in benches]
                p2 = [
                    (r, c, sb)
                    for r, c in benches
                    for sb in range(1, spb + 1)
                    if sb != (((r + c) % spb) + 1)
                ]
                return p1 + p2
            return [(r, c, sb) for r, c in benches for sb in range(1, spb + 1)]

        if mode == "zigzag_snake_shuffled":
            pos: List[Tuple[int, int, int]] = []
            for idx_r, r_i in enumerate(rows_list):
                c_seq = cols_list if (idx_r % 2 == 0) else list(reversed(cols_list))
                sb_seq = list(range(1, spb + 1)) if (idx_r % 2 == 0) else list(range(spb, 0, -1))
                for c_i in c_seq:
                    for sb_i in sb_seq:
                        pos.append((r_i, c_i, sb_i))
            return pos

        if mode == "alternate_empty_seats":
            # Spread 1 student per bench diagonally first (leaving side-by-side gap), then backfill remaining seats
            p1: List[Tuple[int, int, int]] = []
            p2: List[Tuple[int, int, int]] = []
            for r_i in rows_list:
                for c_i in cols_list:
                    primary_sb = ((r_i + c_i) % spb) + 1
                    p1.append((r_i, c_i, primary_sb))
                    for sb_i in range(1, spb + 1):
                        if sb_i != primary_sb:
                            p2.append((r_i, c_i, sb_i))
            return p1 + p2

        return [
            (r_i, c_i, sb_i)
            for r_i in rows_list
            for c_i in cols_list
            for sb_i in range(1, spb + 1)
        ]

    def _fill_room_smart(
        rs: Dict[str, Any],
        pool_list: List[Dict[str, Any]],
        mode: str,
        *,
        allowed_rows: Optional[set] = None,
        allowed_cols: Optional[set] = None,
        allowed_benches: Optional[List[Tuple[int, int]]] = None,
    ) -> List[Dict[str, Any]]:
        """
        Core 2D bench-aware seating allocator for a room (or sub-region of a room).
        Handles all 10 randomization modes while treating (r, c, 1..spb) as side-by-side bench-mates.
        Returns leftover unplaced students.
        """
        if not pool_list or len(rs["seats"]) >= rs["cap"]:
            return list(pool_list)

        occ = {(r_i, c_i, sb_i) for r_i, c_i, sb_i, _ in rs["seats"]}
        placed_map: Dict[Tuple[int, int, int], Dict[str, Any]] = {
            (r_i, c_i, sb_i): st for r_i, c_i, sb_i, st in rs["seats"]
        }
        spb = rs["spb"]

        # 1) Vertical class-line modes (same class front-to-back, different class side-by-side)
        if mode in ("class_seat_line_same_col", "class_bench_col_line") and allowed_benches is None:
            whole_col = (mode == "class_bench_col_line")
            buckets: Dict[str, List[Dict[str, Any]]] = {}
            for st in pool_list:
                buckets.setdefault(_cls_key(st), []).append(st)
            for b in buckets.values():
                rng.shuffle(b)
            ordered_classes = _ordered_classes_for(buckets)
            if not ordered_classes:
                return list(pool_list)

            rows_list = [r for r in range(1, rs["rows"] + 1) if allowed_rows is None or r in allowed_rows]
            cols_list = [c for c in range(1, rs["cols"] + 1) if allowed_cols is None or c in allowed_cols]

            def _pop_cls(pref: str) -> Optional[Dict[str, Any]]:
                if buckets.get(pref):
                    return buckets[pref].pop()
                non_empty = [ck for ck in ordered_classes if buckets.get(ck)]
                if not non_empty:
                    return None
                non_empty.sort(key=lambda ck: -len(buckets[ck]))
                return buckets[non_empty[0]].pop()

            if whole_col:
                for idx_c, c_i in enumerate(cols_list):
                    line_cls = ordered_classes[idx_c % len(ordered_classes)]
                    if not buckets.get(line_cls):
                        alt = [ck for ck in ordered_classes if buckets.get(ck)]
                        if not alt:
                            break
                        line_cls = max(alt, key=lambda ck: len(buckets[ck]))
                    for r_i in rows_list:
                        for sb_i in range(1, spb + 1):
                            if len(rs["seats"]) >= rs["cap"]:
                                break
                            if (r_i, c_i, sb_i) in occ:
                                continue
                            st = _pop_cls(line_cls)
                            if not st:
                                break
                            rs["seats"].append((r_i, c_i, sb_i, st))
                            occ.add((r_i, c_i, sb_i))
            else:
                line_idx = 0
                for c_i in cols_list:
                    for sb_i in range(1, spb + 1):
                        if len(rs["seats"]) >= rs["cap"]:
                            break
                        line_cls = ordered_classes[line_idx % len(ordered_classes)]
                        line_idx += 1
                        if not buckets.get(line_cls):
                            alt = [ck for ck in ordered_classes if buckets.get(ck)]
                            if not alt:
                                break
                            line_cls = max(alt, key=lambda ck: len(buckets[ck]))
                        for r_i in rows_list:
                            if len(rs["seats"]) >= rs["cap"]:
                                break
                            if (r_i, c_i, sb_i) in occ:
                                continue
                            st = _pop_cls(line_cls)
                            if not st:
                                break
                            rs["seats"].append((r_i, c_i, sb_i, st))
                            occ.add((r_i, c_i, sb_i))

            leftovers: List[Dict[str, Any]] = []
            for ck in ordered_classes:
                leftovers.extend(buckets.get(ck) or [])
            return leftovers

        # 2) Horizontal alternating class row bands (Row 1 = Class A, Row 2 = Class B...)
        if mode == "class_row_bands" and allowed_benches is None:
            buckets = {}
            for st in pool_list:
                buckets.setdefault(_cls_key(st), []).append(st)
            for b in buckets.values():
                rng.shuffle(b)
            ordered_classes = _ordered_classes_for(buckets)
            rows_list = [r for r in range(1, rs["rows"] + 1) if allowed_rows is None or r in allowed_rows]
            cols_list = [c for c in range(1, rs["cols"] + 1) if allowed_cols is None or c in allowed_cols]

            for idx_r, r_i in enumerate(rows_list):
                row_cls = ordered_classes[idx_r % len(ordered_classes)]
                if not buckets.get(row_cls):
                    alt = [ck for ck in ordered_classes if buckets.get(ck)]
                    if not alt:
                        break
                    row_cls = max(alt, key=lambda ck: len(buckets[ck]))
                for c_i in cols_list:
                    for sb_i in range(1, spb + 1):
                        if len(rs["seats"]) >= rs["cap"]:
                            break
                        if (r_i, c_i, sb_i) in occ:
                            continue
                        if buckets.get(row_cls):
                            st = buckets[row_cls].pop()
                        else:
                            alt = [ck for ck in ordered_classes if buckets.get(ck)]
                            if not alt:
                                break
                            alt.sort(key=lambda ck: -len(buckets[ck]))
                            st = buckets[alt[0]].pop()
                        rs["seats"].append((r_i, c_i, sb_i, st))
                        occ.add((r_i, c_i, sb_i))

            leftovers = []
            for ck in ordered_classes:
                leftovers.extend(buckets.get(ck) or [])
            return leftovers

        positions = [
            p for p in _build_positions(
                rs,
                mode,
                allowed_rows=allowed_rows,
                allowed_cols=allowed_cols,
                allowed_benches=allowed_benches,
            )
            if p not in occ
        ]
        avail_cap = max(0, rs["cap"] - len(rs["seats"]))
        positions = positions[:avail_cap]
        if not positions:
            return list(pool_list)

        # 3) 2D Checkerboard & Anti-Adjacent Side-by-Side (strict bench-mate + optional front-back separation)
        if mode in ("checkerboard_2d", "mix_classes_interleaved", "alternate_empty_seats"):
            buckets = {}
            for st in pool_list:
                buckets.setdefault(_cls_key(st), []).append(st)
            for b in buckets.values():
                rng.shuffle(b)
            strict_front = (mode == "checkerboard_2d")

            for r_i, c_i, sb_i in positions:
                non_empty = [ck for ck, b in buckets.items() if b]
                if not non_empty:
                    break
                # Side-by-side bench-mates on the exact same bench (r_i, c_i)
                bench_classes = {
                    _cls_key(placed_map[(r_i, c_i, other_sb)])
                    for other_sb in range(1, spb + 1)
                    if other_sb != sb_i and (r_i, c_i, other_sb) in placed_map
                }
                # Across-aisle horizontal neighbor (left bench's rightmost seat or right bench's leftmost seat)
                aisle_classes = set()
                if sb_i == 1 and (r_i, c_i - 1, spb) in placed_map:
                    aisle_classes.add(_cls_key(placed_map[(r_i, c_i - 1, spb)]))
                if sb_i == spb and (r_i, c_i + 1, 1) in placed_map:
                    aisle_classes.add(_cls_key(placed_map[(r_i, c_i + 1, 1)]))
                # Front neighbor (directly in front, same seat slot)
                front_cls = _cls_key(placed_map[(r_i - 1, c_i, sb_i)]) if (r_i - 1, c_i, sb_i) in placed_map else None

                def _tier_score(ck: str) -> Tuple[int, int, int, int, float]:
                    same_bench = 1 if ck in bench_classes else 0
                    same_front = 1 if (strict_front and front_cls is not None and ck == front_cls) else 0
                    same_aisle = 1 if (strict_front and ck in aisle_classes) else 0
                    return (same_bench, same_front, same_aisle, -len(buckets[ck]), rng.random())

                picked_cls = min(non_empty, key=_tier_score)
                st = buckets[picked_cls].pop()
                rs["seats"].append((r_i, c_i, sb_i, st))
                occ.add((r_i, c_i, sb_i))
                placed_map[(r_i, c_i, sb_i)] = st

            leftovers = []
            for ck in sorted(buckets.keys()):
                leftovers.extend(buckets[ck])
            return leftovers

        # 4) Anti-Friends: Separate Same Batch & Close Original Roll Numbers on the Same Bench!
        if mode == "batch_anti_adjacent":
            remaining = list(pool_list)
            rng.shuffle(remaining)

            for r_i, c_i, sb_i in positions:
                if not remaining:
                    break
                mates = [
                    placed_map[(r_i, c_i, other_sb)]
                    for other_sb in range(1, spb + 1)
                    if other_sb != sb_i and (r_i, c_i, other_sb) in placed_map
                ]
                front_st = placed_map.get((r_i - 1, c_i, sb_i))

                if not mates and not front_st:
                    st = remaining.pop()
                else:
                    # Evaluate up to 48 candidates for O(N) speed even on 500+ students
                    sample_count = min(len(remaining), 48)
                    sample_indices = (
                        list(range(len(remaining)))
                        if len(remaining) <= sample_count
                        else rng.sample(range(len(remaining)), sample_count)
                    )
                    best_idx = sample_indices[0]
                    best_cost: Tuple[int, int, int, int, float] = (999, 999, 999, 999, 1.0)
                    for idx_cand in sample_indices:
                        cand = remaining[idx_cand]
                        c_cls = _cls_key(cand)
                        c_bat = _batch_key(cand)
                        c_roll = _parse_numeric_roll(cand.get("roll_number"))
                        same_cls_mate = sum(1 for m in mates if _cls_key(m) == c_cls)
                        same_bat_mate = sum(1 for m in mates if c_bat and _batch_key(m) == c_bat)
                        close_roll_mate = 0
                        if c_roll is not None:
                            for m in mates:
                                m_roll = _parse_numeric_roll(m.get("roll_number"))
                                if m_roll is not None and abs(c_roll - m_roll) <= 5:
                                    close_roll_mate += 1
                        same_front = 0
                        if front_st is not None:
                            if _cls_key(front_st) == c_cls and (not c_bat or _batch_key(front_st) == c_bat):
                                same_front = 1
                        cost = (same_cls_mate, same_bat_mate, close_roll_mate, same_front, rng.random())
                        if cost < best_cost:
                            best_cost = cost
                            best_idx = idx_cand
                    st = remaining.pop(best_idx)

                rs["seats"].append((r_i, c_i, sb_i, st))
                occ.add((r_i, c_i, sb_i))
                placed_map[(r_i, c_i, sb_i)] = st

            return remaining

        # 5) Remaining modes (fully_random, class_grouped_shuffled, zigzag_snake_shuffled)
        ordered_pool = _shuffle_pool_by_class_policy(pool_list, mode, rng)
        placed_count = min(len(positions), len(ordered_pool))
        for i in range(placed_count):
            r_i, c_i, sb_i = positions[i]
            st = ordered_pool[i]
            rs["seats"].append((r_i, c_i, sb_i, st))
            occ.add((r_i, c_i, sb_i))
            placed_map[(r_i, c_i, sb_i)] = st
        return ordered_pool[placed_count:]

    # --- Dispatch across Gender Policies (all respecting chosen c_pol!) ---
    if g_pol == "female_separate_rooms":
        f_rem = list(female_pool)
        m_rem = list(other_pool)
        used_for_f = set()
        for rs in room_slots:
            if rs["rule"] == "female_only" and f_rem:
                f_rem = _fill_room_smart(rs, f_rem, c_pol)
                used_for_f.add(id(rs))
        for rs in room_slots:
            if rs["rule"] in ("female_only", "male_only") or not f_rem:
                continue
            f_rem = _fill_room_smart(rs, f_rem, c_pol)
            used_for_f.add(id(rs))
        for rs in room_slots:
            if rs["rule"] == "male_only" and m_rem:
                m_rem = _fill_room_smart(rs, m_rem, c_pol)
        for rs in room_slots:
            if id(rs) in used_for_f or rs["rule"] in ("female_only", "male_only") or not m_rem:
                continue
            m_rem = _fill_room_smart(rs, m_rem, c_pol)
        leftover = f_rem + m_rem
        for rs in room_slots:
            if not leftover:
                break
            leftover = _fill_room_smart(rs, leftover, c_pol)

    elif g_pol == "same_gender_benches":
        # Every bench is strictly Girl+Girl or Boy+Boy (no mixed bench-mates!), sharing the same room
        f_rem = list(female_pool)
        m_rem = list(other_pool)
        for rs in room_slots:
            if rs["rule"] == "female_only" and f_rem:
                f_rem = _fill_room_smart(rs, f_rem, c_pol)
            elif rs["rule"] == "male_only" and m_rem:
                m_rem = _fill_room_smart(rs, m_rem, c_pol)
        for rs in room_slots:
            if rs["rule"] in ("female_only", "male_only") or (not f_rem and not m_rem):
                continue
            spb = rs["spb"]
            all_benches = [(r_i, c_i) for r_i in range(1, rs["rows"] + 1) for c_i in range(1, rs["cols"] + 1)]
            total_benches = min(len(all_benches), (rs["cap"] + spb - 1) // spb)
            f_benches_needed = (len(f_rem) + spb - 1) // spb if f_rem else 0
            m_benches_needed = (len(m_rem) + spb - 1) // spb if m_rem else 0
            f_benches: List[Tuple[int, int]] = []
            m_benches: List[Tuple[int, int]] = []
            # Alternate bench assignment across room so boys & girls benches are balanced cleanly
            for idx_b, b_coord in enumerate(all_benches[:total_benches]):
                want_f = (idx_b % 2 == 0)
                if want_f and len(f_benches) < f_benches_needed:
                    f_benches.append(b_coord)
                elif not want_f and len(m_benches) < m_benches_needed:
                    m_benches.append(b_coord)
                elif len(f_benches) < f_benches_needed:
                    f_benches.append(b_coord)
                elif len(m_benches) < m_benches_needed:
                    m_benches.append(b_coord)
            if f_benches and f_rem:
                f_rem = _fill_room_smart(rs, f_rem, c_pol, allowed_benches=f_benches)
            if m_benches and m_rem:
                m_rem = _fill_room_smart(rs, m_rem, c_pol, allowed_benches=m_benches)
        leftover = f_rem + m_rem
        for rs in room_slots:
            if not leftover:
                break
            leftover = _fill_room_smart(rs, leftover, c_pol)

    elif g_pol == "separate_columns_same_room":
        # Classic Indian exam hall: Left bench columns = Female, Right bench columns = Male
        f_rem = list(female_pool)
        m_rem = list(other_pool)
        for rs in room_slots:
            if rs["rule"] == "female_only" and f_rem:
                f_rem = _fill_room_smart(rs, f_rem, c_pol)
            elif rs["rule"] == "male_only" and m_rem:
                m_rem = _fill_room_smart(rs, m_rem, c_pol)
        for rs in room_slots:
            if rs["rule"] in ("female_only", "male_only") or (not f_rem and not m_rem):
                continue
            cols_total = rs["cols"]
            if not f_rem:
                m_rem = _fill_room_smart(rs, m_rem, c_pol)
            elif not m_rem:
                f_rem = _fill_room_smart(rs, f_rem, c_pol)
            elif cols_total >= 2:
                ratio = len(f_rem) / max(1, len(f_rem) + len(m_rem))
                f_col_cnt = max(1, min(cols_total - 1, round(cols_total * ratio)))
                f_cols = set(range(1, f_col_cnt + 1))
                m_cols = set(range(f_col_cnt + 1, cols_total + 1))
                f_rem = _fill_room_smart(rs, f_rem, c_pol, allowed_cols=f_cols)
                m_rem = _fill_room_smart(rs, m_rem, c_pol, allowed_cols=m_cols)
            else:
                f_rem = _fill_room_smart(rs, f_rem, c_pol)
                m_rem = _fill_room_smart(rs, m_rem, c_pol)
        leftover = f_rem + m_rem
        for rs in room_slots:
            if not leftover:
                break
            leftover = _fill_room_smart(rs, leftover, c_pol)

    elif g_pol == "separate_rows_same_room":
        f_rem = list(female_pool)
        m_rem = list(other_pool)
        for rs in room_slots:
            if rs["rule"] == "female_only" and f_rem:
                f_rem = _fill_room_smart(rs, f_rem, c_pol)
            elif rs["rule"] == "male_only" and m_rem:
                m_rem = _fill_room_smart(rs, m_rem, c_pol)
        for rs in room_slots:
            if rs["rule"] in ("female_only", "male_only") or (not f_rem and not m_rem):
                continue
            odd_rows = {r for r in range(1, rs["rows"] + 1) if r % 2 == 1}
            even_rows = {r for r in range(1, rs["rows"] + 1) if r % 2 == 0}
            if f_rem and odd_rows:
                f_rem = _fill_room_smart(rs, f_rem, c_pol, allowed_rows=odd_rows)
            if m_rem and even_rows:
                m_rem = _fill_room_smart(rs, m_rem, c_pol, allowed_rows=even_rows)
            # Backfill spare seats in this room if one pool had more students
            if f_rem:
                f_rem = _fill_room_smart(rs, f_rem, c_pol)
            if m_rem:
                m_rem = _fill_room_smart(rs, m_rem, c_pol)
        leftover = f_rem + m_rem
        for rs in room_slots:
            if not leftover:
                break
            leftover = _fill_room_smart(rs, leftover, c_pol)

    else:
        # mixed_gender (still honors explicit female_only / male_only room rules)
        f_rem = list(female_pool)
        m_rem = list(other_pool)
        placed_ids = set()
        for rs in room_slots:
            if rs["rule"] == "female_only" and f_rem:
                before = len(rs["seats"])
                f_rem = _fill_room_smart(rs, f_rem, c_pol)
                for _, _, _, st in rs["seats"][before:]:
                    placed_ids.add(int(st["id"]))
            elif rs["rule"] == "male_only" and m_rem:
                before = len(rs["seats"])
                m_rem = _fill_room_smart(rs, m_rem, c_pol)
                for _, _, _, st in rs["seats"][before:]:
                    placed_ids.add(int(st["id"]))
        rem_pool = [s for s in combined_pool if int(s["id"]) not in placed_ids]
        for rs in room_slots:
            if rs["rule"] in ("female_only", "male_only") or not rem_pool:
                continue
            rem_pool = _fill_room_smart(rs, rem_pool, c_pol)

    # Order seats before issuing serial roll numbers (`s_idx` -> `exam_roll_number`):
    # - `col_line_serial` (default): Front-to-back down C1-S1 (R1..Rmax), then C1-S2 (R1..Rmax),
    #   then C2-S1 (R1..Rmax), then C2-S2 (R1..Rmax)... so every student behind R1C1-S1 gets serial,
    #   and where that ends, R1C1-S2 gets the next serial and behind them gets the next serial!
    # - `class_wise_col_serial`: Every student of each class gets one unbroken serial roll range
    #   (e.g. Class 10: 001..100, Class 12: 101..200), still running front-to-back down that class's lines!
    # - `row_bench_serial`: Horizontal left-to-right row-by-row `(bench_row, bench_col, seat_slot)`.
    if r_ord == "row_bench_serial":
        for rs in room_slots:
            rs["seats"].sort(key=lambda item: (item[0], item[1], item[2]))
    elif r_ord == "class_wise_col_serial":
        req_cls_idx = {
            str(c or "").strip().lower(): i
            for i, c in enumerate(class_line_order or [])
            if str(c or "").strip()
        }

        def _cls_roll_rank(stu_d: Dict[str, Any]) -> Tuple[int, int, int, str]:
            ck = _cls_key(stu_d)
            ck_l = ck.lower()
            if ck_l in req_cls_idx:
                return (0, 0, req_cls_idx[ck_l], ck_l)
            g_ord, nat_num, nat_s = _natural_class_sort_key(ck)
            return (1, g_ord, nat_num, nat_s)

        for rs in room_slots:
            rs["seats"].sort(key=lambda item: (_cls_roll_rank(item[3]), item[1], item[2], item[0]))
    else:
        for rs in room_slots:
            rs["seats"].sort(key=lambda item: (item[1], item[2], item[0]))

    existing_tokens = {
        int(r["student_id"]): str(r["verify_token"])
        for r in conn.execute("SELECT student_id, verify_token FROM exam_admit_cards WHERE exam_id = ?", (int(exam_id),)).fetchall()
    }
    conn.execute("DELETE FROM exam_admit_cards WHERE exam_id = ?", (int(exam_id),))

    now_str = now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")
    used_rolls: set = set()
    assigned_total = 0
    room_summaries: List[Dict[str, Any]] = []

    for rs in room_slots:
        rm = rs["room"]
        r_no = str(rm["room_no"])
        r_id = int(rm["id"])
        r_seq = int(rs["room_seq"])
        spb = int(rs["spb"])
        rolls_in_room: List[str] = []
        for s_idx, (b_row, b_col, sb_i, stu) in enumerate(rs["seats"], start=1):
            sid = int(stu["id"])
            exam_roll = generate_seating_exam_roll_number(conn, exam_d, r_seq, s_idx, used_rolls)
            v_tok = existing_tokens.get(sid) or generate_verify_token("ADM", int(exam_id) * 100000 + sid)
            while conn.execute("SELECT 1 FROM exam_admit_cards WHERE verify_token = ?", (v_tok,)).fetchone():
                v_tok = generate_verify_token("ADM", int(exam_id) * 100000 + sid)
            seat_label = f"R{b_row}C{b_col}-S{sb_i}" if spb > 1 else f"R{b_row}C{b_col}"
            conn.execute(
                """
                INSERT INTO exam_admit_cards (
                    exam_id, student_id, exam_roll_number, verify_token,
                    seat_no, room_no, room_id, seat_index, bench_row, bench_col,
                    gender_snapshot, class_snapshot, issued_by, issued_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(exam_id), sid, exam_roll, v_tok,
                    seat_label, r_no, r_id, s_idx, b_row, b_col,
                    str(stu.get("gender") or ""), str(stu.get("school_class") or ""),
                    actor_name, now_str,
                ),
            )
            rolls_in_room.append(exam_roll)
            assigned_total += 1
        room_summaries.append({
            "room_id": r_id,
            "room_no": r_no,
            "room_name": rm.get("room_name") or "",
            "assigned": len(rolls_in_room),
            "capacity": rs["cap"],
            "bench_rows": rs["rows"],
            "bench_cols": rs["cols"],
            "seats_per_bench": spb,
            "roll_start": rolls_in_room[0] if rolls_in_room else "-",
            "roll_end": rolls_in_room[-1] if rolls_in_room else "-",
        })

    # Ensure backward-compatible live DBs without roll_order column upgrade seamlessly
    ex_cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(exams)").fetchall()}
    if "roll_order" not in ex_cols:
        conn.execute("ALTER TABLE exams ADD COLUMN roll_order TEXT DEFAULT 'col_line_serial'")
    conn.execute(
        "UPDATE exams SET seating_mode = ?, roll_order = ?, gender_policy = ?, shuffle_seed = ? WHERE id = ?",
        (c_pol, r_ord, g_pol, seed_str, int(exam_id)),
    )
    conn.commit()
    mode_lbl = SEATING_MODE_LABELS.get(c_pol, c_pol.replace("_", " ").title())
    return (
        True,
        f"Seating plan generated for {assigned_total} student(s) across {len(room_slots)} room(s) using {mode_lbl}.",
        {"assigned": assigned_total, "rooms": room_summaries, "shuffle_seed": seed_str, "roll_order": r_ord},
    )


def build_seating_plan_views(conn: Any, exam_id: int) -> Optional[Dict[str, Any]]:
    """Build structured room-wise multi-seat bench grids (ordered left-to-right S1..SN) for UI and Print."""
    exam = conn.execute("SELECT * FROM exams WHERE id = ?", (int(exam_id),)).fetchone()
    if not exam:
        return None
    exam_d = dict(exam)
    rooms = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM exam_rooms WHERE exam_id = ? ORDER BY sort_order ASC, id ASC",
            (int(exam_id),),
        ).fetchall()
    ]
    cards = [
        dict(r)
        for r in conn.execute(
            """
            SELECT ac.*, s.name, s.father_name, s.school_class, s.batch,
                   s.gender, s.admission_number, s.roll_number, s.photo
            FROM exam_admit_cards ac
            JOIN students s ON s.id = ac.student_id
            WHERE ac.exam_id = ?
            ORDER BY COALESCE(ac.room_no, '') ASC, COALESCE(ac.seat_index, 0) ASC, ac.exam_roll_number ASC
            """,
            (int(exam_id),),
        ).fetchall()
    ]

    room_map: Dict[str, Dict[str, Any]] = {}
    room_order: List[str] = []
    for rm in rooms:
        rno = str(rm["room_no"])
        room_order.append(rno)
        room_map[rno] = {
            "room": rm,
            "bench_rows": max(1, int(rm.get("bench_rows") or 6)),
            "bench_cols": max(1, int(rm.get("bench_cols") or 5)),
            "seats_per_bench": max(1, int(rm.get("seats_per_bench") or 1)),
            "roster": [],
        }

    for c in cards:
        rno = str(c.get("room_no") or "Unassigned")
        if rno not in room_map:
            room_order.append(rno)
            room_map[rno] = {
                "room": {"id": 0, "room_no": rno, "room_name": rno, "capacity": 60, "bench_rows": 6, "bench_cols": 5, "seats_per_bench": 1, "gender_rule": "mixed", "include_in_shuffle": 1},
                "bench_rows": 6,
                "bench_cols": 5,
                "seats_per_bench": 1,
                "roster": [],
            }
        room_map[rno]["roster"].append(c)

    room_views: List[Dict[str, Any]] = []
    for rno in room_order:
        rv = room_map[rno]
        roster = rv["roster"]
        if not roster and not int(rv["room"].get("include_in_shuffle", 1)):
            continue
        b_rows = rv["bench_rows"]
        b_cols = rv["bench_cols"]
        spb = rv["seats_per_bench"]
        max_r = max([b_rows] + [int(c.get("bench_row") or 0) for c in roster])
        max_c = max([b_cols] + [int(c.get("bench_col") or 0) for c in roster])
        bench_grid: List[List[List[Dict[str, Any]]]] = [[[] for _ in range(max_c)] for _ in range(max_r)]
        # Fixed-slot side-by-side bench representation (length == max(spb, len(occupants)), None for empty slot!)
        bench_slots_grid: List[List[List[Optional[Dict[str, Any]]]]] = [
            [[None for _ in range(spb)] for _ in range(max_c)] for _ in range(max_r)
        ]
        grid: List[List[Optional[Dict[str, Any]]]] = [[None for _ in range(max_c)] for _ in range(max_r)]
        class_counts: Dict[str, int] = {}
        class_rolls: Dict[str, List[str]] = {}
        f_cnt = m_cnt = o_cnt = 0
        for idx, c in enumerate(roster):
            br = int(c.get("bench_row") or 0)
            bc = int(c.get("bench_col") or 0)
            slot_num = _parse_seat_slot_index(c.get("seat_no"))
            c["seat_slot"] = slot_num
            if br >= 1 and bc >= 1:
                rr_i, cc_i = br - 1, bc - 1
            else:
                rr_i = (idx // max(1, spb)) // max_c
                cc_i = (idx // max(1, spb)) % max_c
            if 0 <= rr_i < max_r and 0 <= cc_i < max_c:
                bench_grid[rr_i][cc_i].append(c)
                if grid[rr_i][cc_i] is None:
                    grid[rr_i][cc_i] = c
                slot_idx = max(0, slot_num - 1)
                while len(bench_slots_grid[rr_i][cc_i]) <= slot_idx:
                    bench_slots_grid[rr_i][cc_i].append(None)
                if bench_slots_grid[rr_i][cc_i][slot_idx] is None:
                    bench_slots_grid[rr_i][cc_i][slot_idx] = c
                else:
                    # Fallback to first empty slot on bench
                    placed_fb = False
                    for si, ex_s in enumerate(bench_slots_grid[rr_i][cc_i]):
                        if ex_s is None:
                            bench_slots_grid[rr_i][cc_i][si] = c
                            placed_fb = True
                            break
                    if not placed_fb:
                        bench_slots_grid[rr_i][cc_i].append(c)
            cls_lbl = c.get("class_snapshot") or c.get("school_class") or "General"
            class_counts[cls_lbl] = class_counts.get(cls_lbl, 0) + 1
            if c.get("exam_roll_number"):
                class_rolls.setdefault(cls_lbl, []).append(str(c["exam_roll_number"]))
            g_low = str(c.get("gender_snapshot") or c.get("gender") or "").strip().lower()
            if g_low in ("female", "f"):
                f_cnt += 1
            elif g_low in ("male", "m"):
                m_cnt += 1
            else:
                o_cnt += 1

        # Guarantee left-to-right S1 -> S2 -> S3 order inside every bench
        for rr_i in range(max_r):
            for cc_i in range(max_c):
                if len(bench_grid[rr_i][cc_i]) > 1:
                    bench_grid[rr_i][cc_i].sort(
                        key=lambda item: (int(item.get("seat_slot") or 1), int(item.get("seat_index") or 0))
                    )

        class_roll_ranges = {
            ck: (f"{rl[0]}-{rl[-1]}" if len(rl) > 1 else rl[0])
            for ck, rl in class_rolls.items()
            if rl
        }
        rolls = [str(c.get("exam_roll_number") or "") for c in roster if c.get("exam_roll_number")]
        room_views.append({
            "room": rv["room"],
            "room_no": rno,
            "bench_rows": max_r,
            "bench_cols": max_c,
            "seats_per_bench": spb,
            "bench_grid": bench_grid,
            "bench_slots_grid": bench_slots_grid,
            "grid": grid,
            "roster": roster,
            "count": len(roster),
            "roll_start": rolls[0] if rolls else "-",
            "roll_end": rolls[-1] if rolls else "-",
            "female_count": f_cnt,
            "male_count": m_cnt,
            "other_count": o_cnt,
            "class_counts": class_counts,
            "class_roll_ranges": class_roll_ranges,
        })

    raw_mode = str(exam_d.get("seating_mode") or "").strip().lower()
    raw_gpol = str(exam_d.get("gender_policy") or "mixed_gender").strip().lower()
    raw_rord = str(exam_d.get("roll_order") or "col_line_serial").strip().lower()
    return {
        "exam": exam_d,
        "rooms": room_views,
        "total_assigned": len(cards),
        "target_classes": parse_exam_target_classes(exam_d),
        "seating_mode_label": SEATING_MODE_LABELS.get(raw_mode, raw_mode.replace("_", " ").title() or "Shuffled"),
        "gender_policy_label": GENDER_POLICY_LABELS.get(raw_gpol, raw_gpol.replace("_", " ").title()),
        "roll_order_label": ROLL_ORDER_LABELS.get(raw_rord, ROLL_ORDER_LABELS["col_line_serial"]),
    }


def reassign_student_exam_seat(
    conn: Any,
    exam_id: int,
    student_id: int,
    *,
    target_room_id: int,
    bench_row: int,
    bench_col: int,
    seat_slot: int = 1,
    custom_roll_number: str = "",
    actor_name: str = "Admin",
) -> Tuple[bool, str]:
    """
    Easy fix / swap a candidate's bench seat (`room`, `row`, `col`, `seat_slot`)
    and optionally set/fix a unique pure-numeric Exam Roll Number.
    If the target seat is already occupied, atomically swaps positions while keeping
    both candidates' unique roll numbers intact (unless a custom roll number is given).
    """
    eid = int(exam_id)
    sid = int(student_id)
    rm_id = int(target_room_id)
    b_row = int(bench_row)
    b_col = int(bench_col)
    s_slot = int(seat_slot or 1)

    ac = conn.execute(
        "SELECT * FROM exam_admit_cards WHERE exam_id = ? AND student_id = ?",
        (eid, sid),
    ).fetchone()
    if not ac:
        return False, "No admit card/seat found for this candidate in the selected exam."

    rm = conn.execute(
        "SELECT * FROM exam_rooms WHERE id = ? AND exam_id = ?",
        (rm_id, eid),
    ).fetchone()
    if not rm:
        return False, "Selected target room does not exist for this exam."

    max_rows = max(1, int(rm["bench_rows"] or 6))
    max_cols = max(1, int(rm["bench_cols"] or 5))
    spb = max(1, min(4, int(rm["seats_per_bench"] or 1)))
    if not (1 <= b_row <= max_rows):
        return False, f"Bench row must be between 1 and {max_rows} for room {rm['room_no']}."
    if not (1 <= b_col <= max_cols):
        return False, f"Bench column must be between 1 and {max_cols} for room {rm['room_no']}."
    if not (1 <= s_slot <= spb):
        return False, f"Seat slot must be between 1 and {spb} for room {rm['room_no']}."

    clean_roll = str(custom_roll_number or "").strip()
    if clean_roll:
        if not clean_roll.isdigit() or not (4 <= len(clean_roll) <= 20):
            return False, "Exam roll number must be 4 to 20 numeric digits only."
        dup = conn.execute(
            "SELECT student_id FROM exam_admit_cards WHERE exam_roll_number = ? AND NOT (exam_id = ? AND student_id = ?)",
            (clean_roll, eid, sid),
        ).fetchone()
        if dup:
            return False, f"Roll number {clean_roll} is already assigned to another candidate."
    else:
        clean_roll = str(ac["exam_roll_number"])

    target_room_no = str(rm["room_no"])
    target_seat_label = f"R{b_row}C{b_col}-S{s_slot}" if spb > 1 else f"R{b_row}C{b_col}"
    target_seat_index = ((b_row - 1) * max_cols + (b_col - 1)) * spb + s_slot

    occupant = conn.execute(
        """
        SELECT * FROM exam_admit_cards
        WHERE exam_id = ? AND room_id = ? AND bench_row = ? AND bench_col = ? AND seat_no = ?
          AND student_id != ?
        """,
        (eid, rm_id, b_row, b_col, target_seat_label, sid),
    ).fetchone()

    now_str = now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")
    if occupant:
        # Atomic swap between `ac` and `occupant`
        conn.execute(
            """
            UPDATE exam_admit_cards
            SET room_id = ?, room_no = ?, bench_row = ?, bench_col = ?, seat_no = ?, seat_index = ?, issued_by = ?, issued_at = ?
            WHERE id = ?
            """,
            (
                ac["room_id"], ac["room_no"], ac["bench_row"], ac["bench_col"],
                ac["seat_no"], ac["seat_index"], actor_name, now_str, int(occupant["id"]),
            ),
        )

    conn.execute(
        """
        UPDATE exam_admit_cards
        SET room_id = ?, room_no = ?, bench_row = ?, bench_col = ?, seat_no = ?, seat_index = ?,
            exam_roll_number = ?, issued_by = ?, issued_at = ?
        WHERE id = ?
        """,
        (
            rm_id, target_room_no, b_row, b_col, target_seat_label, target_seat_index,
            clean_roll, actor_name, now_str, int(ac["id"]),
        ),
    )
    conn.commit()
    if occupant:
        return True, (
            f"Swapped seats cleanly: moved candidate to {target_room_no} Bench {target_seat_label} "
            f"(Roll {clean_roll}) and moved previous occupant (Roll {occupant['exam_roll_number']}) "
            f"to {ac['room_no']} Bench {ac['seat_no']}."
        )
    return True, f"Updated candidate seat to {target_room_no} Bench {target_seat_label} (Roll {clean_roll})."


def auto_assign_exam_teachers_from_db(conn: Any, exam_id: int) -> Dict[str, Any]:
    """
    Pull Class Teachers directly from `class_teacher_assignments` and auto-match unassigned
    `exam_subjects` to active faculty from `teachers.subject`.
    """
    exam = conn.execute("SELECT * FROM exams WHERE id = ?", (int(exam_id),)).fetchone()
    if not exam:
        return {"class_teachers": [], "subjects_auto_matched": 0}
    exam_d = dict(exam)
    target_classes = parse_exam_target_classes(exam_d)

    if target_classes:
        ph = ",".join("LOWER(?)" for _ in target_classes)
        ct_rows = [
            dict(r)
            for r in conn.execute(
                f"""
                SELECT cta.*, t.full_name, t.username, t.subject, t.phone
                FROM class_teacher_assignments cta
                JOIN teachers t ON t.id = cta.teacher_id
                WHERE COALESCE(t.status,'Active')='Active'
                  AND LOWER(TRIM(COALESCE(cta.school_class,''))) IN ({ph})
                ORDER BY cta.school_class ASC, cta.batch ASC
                """,
                target_classes,
            ).fetchall()
        ]
    else:
        ct_rows = [
            dict(r)
            for r in conn.execute(
                """
                SELECT cta.*, t.full_name, t.username, t.subject, t.phone
                FROM class_teacher_assignments cta
                JOIN teachers t ON t.id = cta.teacher_id
                WHERE COALESCE(t.status,'Active')='Active'
                ORDER BY cta.school_class ASC, cta.batch ASC
                """
            ).fetchall()
        ]

    # Auto-assign unassigned exam subjects matching active teachers' `subject`
    active_teachers = [
        dict(r)
        for r in conn.execute("SELECT id, full_name, subject FROM teachers WHERE COALESCE(status,'Active')='Active' ORDER BY id ASC").fetchall()
    ]
    unassigned_subs = conn.execute(
        "SELECT id, subject_name FROM exam_subjects WHERE exam_id = ? AND assigned_teacher_id IS NULL",
        (int(exam_id),),
    ).fetchall()
    matched = 0
    for sub in unassigned_subs:
        sname = canonical_subject_match_key(str(sub["subject_name"] or ""))
        if not sname:
            continue
        for t in active_teachers:
            t_subs = [canonical_subject_match_key(x) for x in re.split(r"[,;/|]+", str(t.get("subject") or "")) if x.strip()]
            if sname in t_subs or any(sname in ts or ts in sname for ts in t_subs if len(ts) >= 3):
                conn.execute("UPDATE exam_subjects SET assigned_teacher_id = ? WHERE id = ?", (int(t["id"]), int(sub["id"])))
                matched += 1
                break
    if matched:
        conn.commit()
    return {"class_teachers": ct_rows, "subjects_auto_matched": matched}


def get_marks_change_window_status(exam_d: Dict[str, Any]) -> Dict[str, Any]:
    """
    Determine whether the fixed post-publish Marks Change Request window (default 4 days) is still open.
    """
    window_days = max(0, int(exam_d.get("change_window_days") if exam_d.get("change_window_days") is not None else 4))
    pub_raw = str(exam_d.get("published_at") or "").strip()
    if not pub_raw or window_days == 0:
        return {"open": True, "window_days": window_days, "deadline": "", "remaining_days": window_days, "message": f"Open ({window_days} day window)."}
    try:
        pub_dt = datetime.strptime(pub_raw[:19], "%Y-%m-%d %H:%M:%S")
    except ValueError:
        try:
            pub_dt = datetime.strptime(pub_raw[:10], "%Y-%m-%d")
        except ValueError:
            return {"open": True, "window_days": window_days, "deadline": "", "remaining_days": window_days, "message": "Open."}

    from datetime import timedelta
    now_naive = now_in_timezone().replace(tzinfo=None)
    deadline_dt = pub_dt + timedelta(days=window_days)
    is_open = now_naive <= deadline_dt
    rem_sec = max(0.0, (deadline_dt - now_naive).total_seconds())
    rem_days = round(rem_sec / 86400.0, 1)
    dl_str = deadline_dt.strftime("%Y-%m-%d %H:%M")
    msg = (
        f"Correction window open until {dl_str} ({rem_days} day(s) left)."
        if is_open
        else f"Correction window closed on {dl_str} ({window_days} day limit after result publication)."
    )
    return {
        "open": is_open,
        "window_days": window_days,
        "deadline": dl_str,
        "remaining_days": rem_days,
        "message": msg,
    }


def create_marks_change_request(
    conn: Any,
    *,
    exam_id: int,
    student_id: int,
    subject_id: int,
    requested_marks: str,
    reason: str,
) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
    """
    Create a student marks re-evaluation / change request within the fixed post-publish window
    (default 4 days) and automatically route it to Class Teacher, Subject Teacher, and Admin.
    """
    clean_reason = (reason or "").strip()[:500]
    if len(clean_reason) < 5:
        return False, "Please provide a clear reason (at least 5 characters) for your marks change request.", None

    exam = conn.execute("SELECT * FROM exams WHERE id = ? AND results_published = 1", (int(exam_id),)).fetchone()
    if not exam:
        return False, "Published exam not found.", None
    win = get_marks_change_window_status(dict(exam))
    if not win["open"]:
        return False, win["message"], None
    stu = conn.execute("SELECT * FROM students WHERE id = ?", (int(student_id),)).fetchone()
    sub = conn.execute("SELECT * FROM exam_subjects WHERE id = ? AND exam_id = ?", (int(subject_id), int(exam_id))).fetchone()
    if not stu or not sub:
        return False, "Student or subject not found.", None

    mr = conn.execute(
        "SELECT marks_obtained, is_absent FROM student_marks WHERE exam_id = ? AND student_id = ? AND subject_id = ?",
        (int(exam_id), int(student_id), int(subject_id)),
    ).fetchone()
    cur_marks_str = ("Absent" if (mr and mr["is_absent"]) else (str(mr["marks_obtained"]) if (mr and mr["marks_obtained"] is not None) else "Not Entered"))

    # Resolve Class Teacher from DB
    ct = conn.execute(
        """
        SELECT teacher_id FROM class_teacher_assignments
        WHERE LOWER(TRIM(COALESCE(school_class,''))) = LOWER(?)
          AND (LOWER(TRIM(COALESCE(batch,''))) = LOWER(?) OR TRIM(COALESCE(batch,'')) = '')
        ORDER BY CASE WHEN LOWER(TRIM(COALESCE(batch,''))) = LOWER(?) THEN 0 ELSE 1 END, id ASC
        LIMIT 1
        """,
        (str(stu["school_class"] or "").strip(), str(stu["batch"] or "").strip(), str(stu["batch"] or "").strip()),
    ).fetchone()
    class_teacher_id = int(ct["teacher_id"]) if ct else None

    # Resolve Subject Teacher from DB
    subject_teacher_id = int(sub["assigned_teacher_id"]) if sub["assigned_teacher_id"] else None
    if not subject_teacher_id:
        tsa = conn.execute(
            "SELECT teacher_id FROM teacher_subject_assignments WHERE exam_id = ? AND subject_id = ? ORDER BY id ASC LIMIT 1",
            (int(exam_id), int(subject_id)),
        ).fetchone()
        if tsa:
            subject_teacher_id = int(tsa["teacher_id"])
    if not subject_teacher_id:
        sname = str(sub["subject_name"] or "").strip().lower()
        for t in conn.execute("SELECT id, subject FROM teachers WHERE COALESCE(status,'Active')='Active'").fetchall():
            t_subs = [x.strip().lower() for x in re.split(r"[,;/|]+", str(t["subject"] or "")) if x.strip()]
            if sname in t_subs:
                subject_teacher_id = int(t["id"])
                break

    now_str = now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")
    cur = conn.execute(
        """
        INSERT INTO marks_change_requests (
            exam_id, student_id, subject_id, current_marks, requested_marks, reason,
            class_teacher_id, subject_teacher_id, status, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'Pending', ?)
        """,
        (
            int(exam_id), int(student_id), int(subject_id), cur_marks_str,
            str(requested_marks or "").strip()[:32], clean_reason,
            class_teacher_id, subject_teacher_id, now_str,
        ),
    )
    req_id = int(cur.lastrowid)
    conn.commit()
    row = conn.execute("SELECT * FROM marks_change_requests WHERE id = ?", (req_id,)).fetchone()
    return (
        True,
        f"Marks change request #{req_id} submitted for {sub['subject_name']} and forwarded to Class Teacher, Subject Teacher, and Admin.",
        dict(row) if row else None,
    )


def review_marks_change_request(
    conn: Any,
    *,
    request_id: int,
    actor_role: str,
    actor_id: Optional[int],
    actor_name: str,
    decision: str,
    note: str = "",
    new_marks: Optional[str] = None,
) -> Tuple[bool, str]:
    """
    Process a Marks Change Request:
      - Teacher (Class Teacher or Subject Teacher): adds review recommendation note & marks 'Reviewed'.
      - Admin: approves (atomically updates `student_marks` + logs to `marks_audit_log`) or rejects.
    """
    req = conn.execute("SELECT * FROM marks_change_requests WHERE id = ?", (int(request_id),)).fetchone()
    if not req:
        return False, "Marks change request not found."
    req_d = dict(req)
    now_str = now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")
    clean_note = (note or "").strip()[:320]
    role_low = (actor_role or "").strip().lower()

    if role_low == "teacher":
        tid = int(actor_id or 0)
        is_ct = bool(req_d.get("class_teacher_id") and int(req_d["class_teacher_id"]) == tid)
        is_st = bool(req_d.get("subject_teacher_id") and int(req_d["subject_teacher_id"]) == tid)
        if not (is_ct or is_st):
            return False, "You are not assigned as Class Teacher or Subject Teacher for this request."
        dec_lbl = "Recommended" if decision == "recommend" else ("Rejected by Faculty" if decision == "reject" else "Reviewed")
        note_entry = f"[{actor_name} - {dec_lbl}] {clean_note}".strip()
        if is_ct:
            conn.execute(
                "UPDATE marks_change_requests SET class_teacher_note = ?, status = CASE WHEN status='Pending' THEN 'Reviewed' ELSE status END WHERE id = ?",
                (note_entry, int(request_id)),
            )
        if is_st:
            conn.execute(
                "UPDATE marks_change_requests SET subject_teacher_note = ?, status = CASE WHEN status='Pending' THEN 'Reviewed' ELSE status END WHERE id = ?",
                (note_entry, int(request_id)),
            )
        conn.commit()
        return True, f"Recorded your review note on request #{request_id} (forwarded to Admin for final decision)."

    if role_low != "admin":
        return False, "Unauthorized role."

    if decision == "approve":
        sub = conn.execute("SELECT * FROM exam_subjects WHERE id = ?", (int(req_d["subject_id"]),)).fetchone()
        stu = conn.execute("SELECT id, school_class FROM students WHERE id = ?", (int(req_d["student_id"]),)).fetchone()
        if not sub or not stu:
            return False, "Subject or student record missing."
        raw_val = (new_marks if new_marks is not None and str(new_marks).strip() != "" else req_d.get("requested_marks") or "").strip()
        m_val = safe_float(raw_val, -1.0)
        max_m = float(sub["max_marks"] or 100.0)
        if m_val < 0 or m_val > max_m:
            return False, f"Approved marks must be a number between 0 and {max_m:g}."
        final_m = round(m_val, 2)
        old = conn.execute(
            "SELECT marks_obtained, is_absent FROM student_marks WHERE exam_id=? AND student_id=? AND subject_id=?",
            (int(req_d["exam_id"]), int(req_d["student_id"]), int(req_d["subject_id"])),
        ).fetchone()
        old_lbl = ("ABSENT" if old["is_absent"] else str(old["marks_obtained"])) if old else ""
        conn.execute(
            """
            INSERT INTO student_marks (
                exam_id, student_id, subject_id, recorded_class, marks_obtained,
                is_absent, is_absent_override, override_reason, remarks,
                updated_by_role, updated_by_name, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, 0, 0, '', ?, 'Admin', ?, ?, ?)
            ON CONFLICT(exam_id, student_id, subject_id) DO UPDATE SET
                marks_obtained = excluded.marks_obtained,
                is_absent = 0,
                remarks = excluded.remarks,
                updated_by_role = 'Admin',
                updated_by_name = excluded.updated_by_name,
                updated_at = excluded.updated_at
            """,
            (
                int(req_d["exam_id"]), int(req_d["student_id"]), int(req_d["subject_id"]),
                stu["school_class"] or "", final_m, f"Re-eval #{request_id}: {clean_note}"[:180],
                actor_name, now_str, now_str,
            ),
        )
        conn.execute(
            """
            INSERT INTO marks_audit_log (
                exam_id, student_id, subject_id, old_marks, new_marks, action,
                is_absent_override, override_reason, changed_by_role, changed_by_name, changed_at
            ) VALUES (?, ?, ?, ?, ?, 'CHANGE_REQUEST_APPROVED', 0, ?, 'Admin', ?, ?)
            """,
            (
                int(req_d["exam_id"]), int(req_d["student_id"]), int(req_d["subject_id"]),
                old_lbl, str(final_m), clean_note or f"Approved Request #{request_id}", actor_name, now_str,
            ),
        )
        cur_req = conn.execute(
            "UPDATE marks_change_requests SET status='Approved', admin_note=?, resolved_by=?, resolved_at=? WHERE id=? AND status NOT IN ('Approved','Rejected')",
            (clean_note or f"Updated marks to {final_m:g}", actor_name, now_str, int(request_id)),
        )
        if cur_req.rowcount != 1:
            conn.rollback()
            return False, f"Request #{request_id} has already been resolved."
        conn.commit()
        return True, f"Approved request #{request_id} and updated marks to {final_m:g} (logged in audit trail)."

    cur_rej = conn.execute(
        "UPDATE marks_change_requests SET status='Rejected', admin_note=?, resolved_by=?, resolved_at=? WHERE id=? AND status NOT IN ('Approved','Rejected')",
        (clean_note or "Rejected after verification.", actor_name, now_str, int(request_id)),
    )
    if cur_rej.rowcount != 1:
        conn.rollback()
        return False, f"Request #{request_id} has already been resolved."
    conn.commit()
    return True, f"Marked request #{request_id} as Rejected."


def release_exam_admit_cards(conn: Any, exam_id: int, release: bool, actor_name: str = "Admin") -> Tuple[bool, str, int]:
    """
    Toggle Admit Card Release for an exam.
    Strictly BLOCKED if releasing when no subject/timetable row has an `exam_date` scheduled.
    Uses existing seating-plan admit cards (if generated); otherwise issues pure-integer Exam Roll Numbers
    for all eligible students across single or multi-class targets.
    """
    exam = conn.execute("SELECT * FROM exams WHERE id = ?", (int(exam_id),)).fetchone()
    if not exam:
        return False, "Exam not found.", 0
    exam_d = dict(exam)

    if release:
        scheduled_cnt = int(
            conn.execute(
                "SELECT COUNT(*) FROM exam_subjects WHERE exam_id = ? AND TRIM(COALESCE(exam_date, '')) != ''",
                (int(exam_id),),
            ).fetchone()[0]
        ) + int(
            conn.execute(
                "SELECT COUNT(*) FROM exam_timetable WHERE exam_id = ? AND TRIM(COALESCE(exam_date, '')) != ''",
                (int(exam_id),),
            ).fetchone()[0]
        )
        if scheduled_cnt == 0:
            return False, "Cannot release Admit Cards: schedule at least one subject with an Exam Date first.", 0

        students = get_exam_eligible_students(conn, exam_d)
        first_room = conn.execute(
            "SELECT room_no FROM exam_subjects WHERE exam_id = ? AND TRIM(COALESCE(room_no,'')) != '' ORDER BY exam_date ASC LIMIT 1",
            (int(exam_id),),
        ).fetchone()
        default_room = first_room["room_no"] if first_room else ""
        for idx, stu in enumerate(students, start=1):
            ex_card = conn.execute(
                "SELECT id FROM exam_admit_cards WHERE exam_id = ? AND student_id = ?",
                (int(exam_id), int(stu["id"])),
            ).fetchone()
            if not ex_card:
                ensure_student_admit_card(conn, exam_d, stu, seat_no=f"{idx:03d}", room_no=default_room, issued_by=actor_name)

        now_str = now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")
        conn.execute(
            "UPDATE exams SET admit_cards_released = 1, admit_released_at = ? WHERE id = ?",
            (now_str, int(exam_id)),
        )
        conn.commit()
        total_cards = int(conn.execute("SELECT COUNT(*) FROM exam_admit_cards WHERE exam_id = ?", (int(exam_id),)).fetchone()[0])
        return True, f"Admit Cards released for {total_cards} student(s).", total_cards

    conn.execute("UPDATE exams SET admit_cards_released = 0 WHERE id = ?", (int(exam_id),))
    conn.commit()
    return True, "Admit Cards unpublished (hidden from students).", 0


def resolve_exam_day_attendance(
    conn: Any,
    exam_id: int,
    student_id: int,
    subject_exam_date: str = "",
) -> str:
    """
    Resolve a student's exam-day attendance status for a subject:
      1. Check `exam_attendance` for (exam_id, student_id, subject_exam_date) — QR check-in / exam hall mark.
      2. If not found and `EXAM_ATTENDANCE_DAILY_FALLBACK` is true, check daily `attendance` on `subject_exam_date`.
      Returns: 'PRESENT' | 'ABSENT' | 'NOT MARKED'
    """
    dt = (subject_exam_date or "").strip()[:10]
    if dt:
        ea = conn.execute(
            "SELECT status FROM exam_attendance WHERE exam_id = ? AND student_id = ? AND exam_date = ?",
            (int(exam_id), int(student_id), dt),
        ).fetchone()
    else:
        ea = conn.execute(
            "SELECT status FROM exam_attendance WHERE exam_id = ? AND student_id = ? ORDER BY id DESC LIMIT 1",
            (int(exam_id), int(student_id)),
        ).fetchone()

    if ea:
        st = str(ea["status"] or "").strip().lower()
        if st == "present":
            return "PRESENT"
        if st in ("absent", "leave"):
            return "ABSENT"

    cfg = get_institute_config()
    if dt and cfg.get("EXAM_ATTENDANCE_DAILY_FALLBACK", True):
        da = conn.execute(
            "SELECT status FROM attendance WHERE student_id = ? AND att_date = ?",
            (int(student_id), dt),
        ).fetchone()
        if da:
            st = str(da["status"] or "").strip().lower()
            if st == "present":
                return "PRESENT"
            if st in ("absent", "leave"):
                return "ABSENT"

    return "NOT MARKED"


EXAM_STREAM_SUBJECT_BUNDLES: Dict[str, Dict[str, Any]] = {
    "secondary": {
        "label": "Secondary (Class 9 / 10 — Core + Optional Sanskrit)",
        "stream": "",
        "subjects": [
            ("Mathematics", 0),
            ("Science", 0),
            ("Social Science", 0),
            ("English", 0),
            ("Hindi", 0),
            ("Sanskrit", 1),
        ],
    },
    "science_pcm": {
        "label": "Class 11 / 12 — Science (PCM)",
        "stream": "Science",
        "subjects": [
            ("Physics", 0),
            ("Chemistry", 0),
            ("Mathematics", 0),
            ("English", 0),
            ("Hindi", 1),
            ("Computer Science", 1),
        ],
    },
    "science_pcb": {
        "label": "Class 11 / 12 — Science (PCB)",
        "stream": "Science",
        "subjects": [
            ("Physics", 0),
            ("Chemistry", 0),
            ("Biology", 0),
            ("English", 0),
            ("Hindi", 1),
        ],
    },
    "science_all": {
        "label": "Class 11 / 12 — Science (Combined PCM + Bio/CS Optional)",
        "stream": "Science",
        "subjects": [
            ("Physics", 0),
            ("Chemistry", 0),
            ("English", 0),
            ("Mathematics", 1),
            ("Biology", 1),
            ("Computer Science", 1),
            ("Hindi", 1),
        ],
    },
    "commerce": {
        "label": "Class 11 / 12 — Commerce",
        "stream": "Commerce",
        "subjects": [
            ("Accountancy", 0),
            ("Business Studies", 0),
            ("Economics", 0),
            ("English", 0),
            ("Hindi", 1),
            ("Mathematics", 1),
        ],
    },
    "arts": {
        "label": "Class 11 / 12 — Arts / Humanities",
        "stream": "Arts",
        "subjects": [
            ("History", 0),
            ("Political Science", 0),
            ("Geography", 0),
            ("Hindi", 0),
            ("English", 0),
            ("Economics", 1),
        ],
    },
}


def ensure_exam_subject_scoping_schema(conn: Any) -> None:
    """
    Idempotently upgrade live SQLite DBs to support Class-, Stream-, and Student-scoped exam subjects:
      - Adds `target_class`, `target_stream`, `is_optional` to `exam_subjects`
      - Replaces legacy `UNIQUE(exam_id, subject_name)` with `UNIQUE(exam_id, subject_name, target_class, target_stream)`
        while preserving every existing row & exact `id` (zero foreign-key breakage)
      - Creates `student_exam_subjects` override table if missing
      - Adds `students.enrolled_subjects` column if missing
    """
    ddl_row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='exam_subjects'"
    ).fetchone()
    ddl_sql = str(ddl_row["sql"] or "") if ddl_row else ""
    cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(exam_subjects)").fetchall()}
    needs_rebuild = (
        "target_class" not in cols
        or "target_stream" not in cols
        or "is_optional" not in cols
        or ("UNIQUE(exam_id, subject_name)" in ddl_sql.replace("  ", " ") and "target_class" not in ddl_sql)
    )
    if needs_rebuild and cols:
        conn.execute("PRAGMA foreign_keys = OFF")
        try:
            conn.execute("DROP TABLE IF EXISTS exam_subjects__mig_new")
            conn.execute(
                """
                CREATE TABLE exam_subjects__mig_new (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    exam_id INTEGER NOT NULL,
                    subject_name TEXT NOT NULL,
                    target_class TEXT NOT NULL DEFAULT '',
                    target_stream TEXT NOT NULL DEFAULT '',
                    is_optional INTEGER NOT NULL DEFAULT 0,
                    exam_date TEXT DEFAULT '',
                    start_time TEXT DEFAULT '',
                    end_time TEXT DEFAULT '',
                    room_no TEXT DEFAULT '',
                    max_marks REAL NOT NULL DEFAULT 100,
                    pass_marks REAL NOT NULL DEFAULT 33,
                    assigned_teacher_id INTEGER,
                    sort_order INTEGER NOT NULL DEFAULT 0,
                    UNIQUE(exam_id, subject_name, target_class, target_stream),
                    FOREIGN KEY (exam_id) REFERENCES exams (id) ON DELETE CASCADE
                )
                """
            )
            tc_expr = "COALESCE(target_class, '')" if "target_class" in cols else "''"
            ts_expr = "COALESCE(target_stream, '')" if "target_stream" in cols else "''"
            opt_expr = "COALESCE(is_optional, 0)" if "is_optional" in cols else "0"
            conn.execute(
                f"""
                INSERT INTO exam_subjects__mig_new (
                    id, exam_id, subject_name, target_class, target_stream, is_optional,
                    exam_date, start_time, end_time, room_no, max_marks, pass_marks,
                    assigned_teacher_id, sort_order
                )
                SELECT
                    id, exam_id, subject_name, {tc_expr}, {ts_expr}, {opt_expr},
                    COALESCE(exam_date, ''), COALESCE(start_time, ''), COALESCE(end_time, ''),
                    COALESCE(room_no, ''), COALESCE(max_marks, 100), COALESCE(pass_marks, 33),
                    assigned_teacher_id, COALESCE(sort_order, 0)
                FROM exam_subjects
                """  # nosec B608
            )
            conn.execute("DROP TABLE exam_subjects")
            conn.execute("ALTER TABLE exam_subjects__mig_new RENAME TO exam_subjects")
            conn.commit()
        finally:
            conn.execute("PRAGMA foreign_keys = ON")

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS student_exam_subjects (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            exam_id INTEGER NOT NULL,
            student_id INTEGER NOT NULL,
            subject_id INTEGER NOT NULL,
            mode TEXT NOT NULL DEFAULT 'include',
            updated_by TEXT DEFAULT '',
            updated_at TEXT NOT NULL DEFAULT '',
            UNIQUE(exam_id, student_id, subject_id),
            FOREIGN KEY (exam_id) REFERENCES exams (id) ON DELETE CASCADE,
            FOREIGN KEY (student_id) REFERENCES students (id) ON DELETE CASCADE,
            FOREIGN KEY (subject_id) REFERENCES exam_subjects (id) ON DELETE CASCADE
        )
        """
    )
    stu_cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(students)").fetchall()}
    if stu_cols and "enrolled_subjects" not in stu_cols:
        conn.execute("ALTER TABLE students ADD COLUMN enrolled_subjects TEXT DEFAULT ''")


def _split_scope_tokens(raw: Any) -> List[str]:
    return [tok.strip().lower() for tok in str(raw or "").split(",") if tok.strip()]


def load_student_exam_subject_overrides(conn: Any, exam_id: int) -> Dict[Tuple[int, int], str]:
    """Load explicit per-student exam subject include/exclude overrides for an exam."""
    ensure_exam_subject_scoping_schema(conn)
    rows = conn.execute(
        "SELECT student_id, subject_id, mode FROM student_exam_subjects WHERE exam_id = ?",
        (int(exam_id),),
    ).fetchall()
    return {
        (int(r["student_id"]), int(r["subject_id"])): str(r["mode"] or "include").strip().lower()
        for r in rows
    }


def subject_applies_to_student(
    subject: Dict[str, Any],
    student: Dict[str, Any],
    override_mode: Optional[str] = None,
) -> bool:
    """
    Single Source of Truth deciding whether an `exam_subjects` row applies to `student`:
      1) Explicit per-exam override (`include` / `exclude`) always wins.
      2) `target_class` (if non-empty, comma-separated) must match `student.school_class`.
      3) `target_stream` (if non-empty, comma-separated) must match `student.stream`.
      4) If `is_optional == 1`, student must have the subject in `student.enrolled_subjects`
         (or an explicit `include` override handled in step 1).
    """
    ov = str(override_mode or "").strip().lower()
    if ov == "include":
        return True
    if ov == "exclude":
        return False

    tc_list = _split_scope_tokens(subject.get("target_class"))
    if tc_list:
        stu_cls = str(student.get("school_class") or "").strip().lower()
        if stu_cls not in tc_list:
            return False

    ts_list = _split_scope_tokens(subject.get("target_stream"))
    if ts_list:
        stu_stream = str(student.get("stream") or "").strip().lower()
        if stu_stream not in ts_list:
            return False

    if int(subject.get("is_optional") or 0) == 1:
        enrolled_raw = str(student.get("enrolled_subjects") or "").strip()
        if not enrolled_raw:
            return False
        enrolled_keys = {
            canonical_subject_match_key(tok)
            for tok in enrolled_raw.replace("/", ",").split(",")
            if tok.strip()
        }
        sub_key = canonical_subject_match_key(str(subject.get("subject_name") or ""))
        return bool(sub_key and sub_key in enrolled_keys)

    return True


def get_student_exam_subjects(
    conn: Any,
    exam_id: int,
    student: Dict[str, Any],
    *,
    all_subjects: Optional[List[Dict[str, Any]]] = None,
    overrides_map: Optional[Dict[Tuple[int, int], str]] = None,
) -> List[Dict[str, Any]]:
    """Return ONLY the subjects of `exam_id` applicable to `student` (class, stream & electives)."""
    ensure_exam_subject_scoping_schema(conn)
    if all_subjects is None:
        all_subjects = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM exam_subjects WHERE exam_id=? ORDER BY exam_date ASC, start_time ASC, sort_order ASC, id ASC",
                (int(exam_id),),
            ).fetchall()
        ]
    if overrides_map is None:
        overrides_map = load_student_exam_subject_overrides(conn, int(exam_id))
    sid = int(student.get("id") or 0)
    return [
        sub
        for sub in all_subjects
        if subject_applies_to_student(sub, student, overrides_map.get((sid, int(sub["id"]))))
    ]


def get_subject_eligible_students(
    conn: Any,
    exam_d: Dict[str, Any],
    subject: Dict[str, Any],
    *,
    students: Optional[List[Dict[str, Any]]] = None,
    overrides_map: Optional[Dict[Tuple[int, int], str]] = None,
    school_class: str = "",
    batch: str = "",
) -> List[Dict[str, Any]]:
    """Return ONLY the exam-eligible students who appear in `subject`."""
    exam_id = int(exam_d["id"])
    if students is None:
        students = get_exam_eligible_students(conn, exam_d, school_class=school_class, batch=batch)
    if overrides_map is None:
        overrides_map = load_student_exam_subject_overrides(conn, exam_id)
    sub_id = int(subject["id"])
    return [
        st
        for st in students
        if subject_applies_to_student(subject, st, overrides_map.get((int(st["id"]), sub_id)))
    ]


def format_subject_scope_label(sub: Dict[str, Any]) -> str:
    """Compact human label describing a subject's class/stream/optional scope."""
    parts: List[str] = []
    tc = str(sub.get("target_class") or "").strip()
    ts = str(sub.get("target_stream") or "").strip()
    if tc:
        parts.append(tc)
    if ts:
        parts.append(ts)
    base = " · ".join(parts) if parts else "All Classes"
    if int(sub.get("is_optional") or 0) == 1:
        base += " (Optional)"
    return base


def build_marks_sheet(
    conn: Any,
    exam_id: int,
    subject_id: Optional[int] = None,
    school_class: str = "",
    batch: str = "",
    teacher_id: Optional[int] = None,
) -> Optional[Dict[str, Any]]:
    """Build the attendance-coupled marks entry dataset for Web and REST API (scoped by subject class/stream/electives)."""
    ensure_exam_subject_scoping_schema(conn)
    exam = conn.execute("SELECT * FROM exams WHERE id = ?", (int(exam_id),)).fetchone()
    if not exam:
        return None
    exam_d = dict(exam)

    if teacher_id:
        subjects = [
            dict(r)
            for r in conn.execute(
                """
                SELECT DISTINCT es.* FROM exam_subjects es
                LEFT JOIN teacher_subject_assignments tsa ON tsa.subject_id = es.id AND tsa.exam_id = es.exam_id
                WHERE es.exam_id = ? AND (es.assigned_teacher_id = ? OR tsa.teacher_id = ?)
                ORDER BY es.sort_order ASC, es.exam_date ASC, es.id ASC
                """,
                (int(exam_id), int(teacher_id), int(teacher_id)),
            ).fetchall()
        ]
        if not subjects:
            subjects = []
    else:
        subjects = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM exam_subjects WHERE exam_id = ? ORDER BY sort_order ASC, exam_date ASC, id ASC",
                (int(exam_id),),
            ).fetchall()
        ]

    for s in subjects:
        s["scope_label"] = format_subject_scope_label(s)

    selected_sub = None
    if subject_id:
        selected_sub = next((s for s in subjects if int(s["id"]) == int(subject_id)), None)
    if not selected_sub and subjects:
        selected_sub = subjects[0]

    students = get_exam_eligible_students(conn, exam_d, school_class=school_class, batch=batch)
    if selected_sub:
        overrides_map = load_student_exam_subject_overrides(conn, int(exam_id))
        students = get_subject_eligible_students(
            conn, exam_d, selected_sub, students=students, overrides_map=overrides_map
        )

    marks_map: Dict[int, Dict[str, Any]] = {}
    if selected_sub:
        for mr in conn.execute(
            "SELECT * FROM student_marks WHERE exam_id = ? AND subject_id = ?",
            (int(exam_id), int(selected_sub["id"])),
        ).fetchall():
            marks_map[int(mr["student_id"])] = dict(mr)

    rows: List[Dict[str, Any]] = []
    sub_date = (selected_sub.get("exam_date") or exam_d.get("exam_date") or "") if selected_sub else ""
    for stu in students:
        sid = int(stu["id"])
        att_status = resolve_exam_day_attendance(conn, int(exam_id), sid, sub_date)
        mr = marks_map.get(sid) or {}
        is_locked_for_teacher = att_status == "ABSENT"
        rows.append({
            "student_id": sid,
            "name": stu["name"],
            "username": stu["username"],
            "school_class": stu.get("school_class") or "",
            "stream": stu.get("stream") or "",
            "batch": stu.get("batch") or "",
            "roll_number": stu.get("roll_number") or "",
            "admission_number": stu.get("admission_number") or "",
            "attendance_status": att_status,
            "locked_for_teacher": is_locked_for_teacher,
            "marks_obtained": mr.get("marks_obtained"),
            "is_absent": 1 if (mr.get("is_absent") or (att_status == "ABSENT" and not mr.get("is_absent_override"))) else 0,
            "is_absent_override": int(mr.get("is_absent_override") or 0),
            "override_reason": mr.get("override_reason") or "",
            "remarks": mr.get("remarks") or "",
        })

    return {
        "exam": exam_d,
        "subjects": subjects,
        "selected_subject": selected_sub,
        "rows": rows,
    }


def save_marks_entries(
    conn: Any,
    *,
    exam_id: int,
    subject_id: int,
    entries: List[Dict[str, Any]],
    actor_role: str,
    actor_name: str,
    teacher_id: Optional[int] = None,
) -> Tuple[bool, str, int, int]:
    """
    Save marks entries with strict server-side attendance-coupled lock:
      - If student exam-day attendance is `ABSENT`:
          * Teacher CANNOT submit numeric marks -> returns (False, error_msg, 403, 0).
          * Admin CAN submit numeric marks ONLY if `absent_override=True` AND `override_reason` is non-empty,
            permanently logging the override into `marks_audit_log`.
    Returns: (ok, message, http_status, saved_count)
    """
    ensure_exam_subject_scoping_schema(conn)
    exam = conn.execute("SELECT * FROM exams WHERE id = ?", (int(exam_id),)).fetchone()
    subject = conn.execute("SELECT * FROM exam_subjects WHERE id = ? AND exam_id = ?", (int(subject_id), int(exam_id))).fetchone()
    if not exam or not subject:
        return False, "Exam or subject not found.", 404, 0

    exam_d = dict(exam)
    subject_d = dict(subject)
    max_marks = float(subject_d["max_marks"] or 100.0)
    sub_date = str(subject_d["exam_date"] or exam_d["exam_date"] or "").strip()[:10]
    now_str = now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")
    is_admin = actor_role.lower() == "admin"
    if not is_admin:
        if int(exam_d["results_published"] or 0) == 1:
            return False, "Marks entry is locked because exam results are already published.", 403, 0
        if teacher_id:
            assigned_sub = (subject_d["assigned_teacher_id"] is not None and int(subject_d["assigned_teacher_id"]) == int(teacher_id))
            if not assigned_sub:
                tsa_row = conn.execute(
                    "SELECT 1 FROM teacher_subject_assignments WHERE exam_id = ? AND subject_id = ? AND teacher_id = ?",
                    (int(exam_id), int(subject_id), int(teacher_id)),
                ).fetchone()
                assigned_sub = bool(tsa_row)
            if not assigned_sub:
                return False, "You are not assigned to enter marks for this subject.", 403, 0
    eligible_ids = {int(s["id"]) for s in get_subject_eligible_students(conn, exam_d, subject_d)}
    saved = 0

    for entry in entries:
        sid = int(entry.get("student_id") or 0)
        if not sid or (eligible_ids and sid not in eligible_ids):
            continue
        stu = conn.execute("SELECT id, name, school_class FROM students WHERE id = ?", (sid,)).fetchone()
        if not stu:
            continue

        raw_marks = entry.get("marks_obtained")
        has_numeric = raw_marks is not None and str(raw_marks).strip() != ""
        is_abs_flag = bool(entry.get("is_absent"))
        override_flag = bool(entry.get("absent_override") or entry.get("is_absent_override"))
        override_reason = str(entry.get("override_reason") or "").strip()[:240]
        remarks = str(entry.get("remarks") or "").strip()[:180]

        att_status = resolve_exam_day_attendance(conn, int(exam_id), sid, sub_date)

        if att_status == "ABSENT" and has_numeric:
            if not is_admin:
                return (
                    False,
                    f"Blocked: {stu['name']} is marked ABSENT on {sub_date or 'exam day'}. Teachers cannot enter numeric marks for absent students.",
                    403,
                    0,
                )
            if not override_flag or not override_reason:
                return (
                    False,
                    f"Admin Absent Override for {stu['name']} requires checking 'Absent Override' and providing a mandatory override reason.",
                    400,
                    0,
                )

        if has_numeric:
            m_val = safe_float(raw_marks, -1.0)
            if m_val < 0 or m_val > max_marks:
                return False, f"Marks for {stu['name']} must be between 0 and {max_marks:g}.", 400, 0
            final_marks: Optional[float] = round(m_val, 2)
            final_absent = 0
            final_override = 1 if (att_status == "ABSENT" and is_admin and override_flag) else 0
        elif is_abs_flag or att_status == "ABSENT":
            final_marks = None
            final_absent = 1
            final_override = 0
            override_reason = ""
        else:
            continue

        old = conn.execute(
            "SELECT marks_obtained, is_absent FROM student_marks WHERE exam_id = ? AND student_id = ? AND subject_id = ?",
            (int(exam_id), sid, int(subject_id)),
        ).fetchone()
        old_lbl = ("ABSENT" if old["is_absent"] else str(old["marks_obtained"])) if old else ""
        new_lbl = "ABSENT" if final_absent else str(final_marks)

        conn.execute(
            """
            INSERT INTO student_marks (
                exam_id, student_id, subject_id, recorded_class, marks_obtained,
                is_absent, is_absent_override, override_reason, remarks,
                entered_by_teacher_id, updated_by_role, updated_by_name, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(exam_id, student_id, subject_id) DO UPDATE SET
                marks_obtained = excluded.marks_obtained,
                is_absent = excluded.is_absent,
                is_absent_override = excluded.is_absent_override,
                override_reason = excluded.override_reason,
                remarks = excluded.remarks,
                updated_by_role = excluded.updated_by_role,
                updated_by_name = excluded.updated_by_name,
                updated_at = excluded.updated_at
            """,
            (
                int(exam_id), sid, int(subject_id), stu["school_class"] or "",
                final_marks, final_absent, final_override, override_reason, remarks,
                int(teacher_id) if teacher_id else None, actor_role, actor_name, now_str, now_str,
            ),
        )

        action_lbl = "ABSENT_OVERRIDE" if final_override else ("UPDATE" if old else "CREATE")
        if old_lbl != new_lbl or final_override:
            conn.execute(
                """
                INSERT INTO marks_audit_log (
                    exam_id, student_id, subject_id, old_marks, new_marks, action,
                    is_absent_override, override_reason, changed_by_role, changed_by_name, changed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(exam_id), sid, int(subject_id), old_lbl, new_lbl, action_lbl,
                    final_override, override_reason, actor_role, actor_name, now_str,
                ),
            )
        saved += 1

    conn.commit()
    return True, f"Saved marks for {saved} student(s) in {subject['subject_name']}.", 200, saved


def calculate_grade(percentage: float, passed: bool) -> str:
    if not passed:
        return "F"
    for cutoff, g in ((90, "A+"), (80, "A"), (70, "B+"), (60, "B"), (50, "C"), (33, "D")):
        if percentage >= cutoff:
            return g
    return "F"


def compute_exam_summary(subjects: List[Dict[str, Any]], marks_by_sub: Dict[int, Dict[str, Any]], pass_pct: float = 33.0) -> Dict[str, Any]:
    total_obt = 0.0
    total_max = 0.0
    entered = 0
    abs_cnt = 0
    failed = False
    for s in subjects:
        s_max = float(s.get("max_marks") or 100.0)
        s_pass = float(s.get("pass_marks") or (s_max * pass_pct / 100.0))
        total_max += s_max
        mr = marks_by_sub.get(int(s["id"]))
        if not mr:
            continue
        if int(mr.get("is_absent") or 0) == 1:
            abs_cnt += 1
            failed = True
        elif mr.get("marks_obtained") is not None:
            mv = float(mr["marks_obtained"])
            total_obt += mv
            entered += 1
            if mv < s_pass:
                failed = True
    pct = round((total_obt / total_max) * 100.0, 2) if total_max > 0 else 0.0
    if entered == 0 and abs_cnt == 0:
        status, passed = "Pending", False
    elif abs_cnt > 0 and entered == 0:
        status, passed = "Absent", False
    elif failed or pct < pass_pct:
        status, passed = "Fail", False
    else:
        status, passed = "Pass", True
    return {
        "total_obtained": round(total_obt, 2),
        "total_max": round(total_max, 2),
        "percentage": pct,
        "grade": calculate_grade(pct, passed) if status in ("Pass", "Fail") else "-",
        "status": status,
    }


# ------------------------------------------------------------------------------
# One-Click Academic Year Promotion Wizard
# ------------------------------------------------------------------------------
def promote_students_batch(
    conn: Any,
    student_ids: List[int],
    to_class: str,
    to_batch: str = "",
    new_session: str = "",
    actor_role: str = "Admin",
    actor_name: str = "Admin",
    alphabetical_roll: Optional[bool] = None,
) -> int:
    """
    Promote students to a new class / batch / academic session while strictly
    preserving all historical fees, attendance, and exam records.
    In April (month == 4) — or when `alphabetical_roll=True` — target class/batch
    roll numbers are sorted alphabetically (`1..N`). Outside April, mid-session
    next-available unique roll numbers are assigned automatically.
    """
    clean_to = (to_class or "").strip()
    if not clean_to:
        raise ValueError("Target class is required.")
    now_dt = now_in_timezone()
    now_str = now_dt.strftime("%Y-%m-%d %H:%M:%S")
    sess_target = (new_session or get_default_academic_session()).strip()
    do_alpha = (now_dt.month == 4) if alphabetical_roll is None else bool(alphabetical_roll)
    promoted = 0
    touched_batches = set()
    for sid in dict.fromkeys(int(x) for x in student_ids if str(x).isdigit()):
        stu = conn.execute("SELECT id, school_class, batch, academic_session FROM students WHERE id = ?", (sid,)).fetchone()
        if not stu:
            continue
        from_cls = stu["school_class"] or "-"
        from_bch = stu["batch"] or ""
        from_sess = stu["academic_session"] or ""
        final_bch = to_batch.strip() or from_bch
        new_roll = generate_next_roll_number(conn, clean_to, final_bch, exclude_student_id=sid)
        conn.execute(
            "UPDATE students SET school_class = ?, batch = ?, academic_session = ?, roll_number = ?, updated_at = ? WHERE id = ?",
            (clean_to, final_bch, sess_target, new_roll, now_str, sid),
        )
        touched_batches.add(final_bch)
        conn.execute(
            """
            INSERT INTO class_migration_log (
                student_id, from_class, to_class, from_batch, to_batch,
                from_session, academic_session, migrated_by_role, migrated_by_name, migrated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (sid, from_cls, clean_to, from_bch, final_bch, from_sess, sess_target, actor_role, actor_name, now_str),
        )
        promoted += 1
    if do_alpha and promoted:
        for bch in touched_batches:
            reorder_class_rolls_alphabetically(conn, clean_to, bch)
    conn.commit()
    return promoted


def get_active_notices(audiences: Sequence[str] = ("all", "public"), limit: int = 12) -> List[Dict[str, Any]]:
    conn = get_db_connection()
    try:
        ph = ",".join("?" for _ in audiences)
        rows = conn.execute(
            f"SELECT * FROM announcements WHERE is_active = 1 AND target_audience IN ({ph}) ORDER BY id DESC LIMIT ?",
            (*audiences, int(limit)),
        ).fetchall()
        return [dict(r) for r in rows]
    except Exception:
        return []
    finally:
        conn.close()


# ------------------------------------------------------------------------------
# Teacher Permissions, Class Assignments, 12-Month Fee Matrix, Report Cards & Handover
# ------------------------------------------------------------------------------
TEACHER_PERMISSION_FIELDS = (
    ("can_add_student", "Enroll Students"),
    ("can_edit_student", "Edit Students"),
    ("can_approve_admissions", "Approve Admissions"),
    ("can_update_fees", "Collect Fees"),
    ("can_manage_exams", "Manage Exam Marks"),
    ("can_manage_mock_tests", "Manage Online CBT"),
    ("can_post_notices", "Post Web Notices"),
)


def get_teacher_permissions(conn: Any, teacher_id: int) -> Dict[str, bool]:
    row = conn.execute("SELECT * FROM teachers WHERE id = ?", (int(teacher_id),)).fetchone()
    if not row:
        return {k: False for k, _ in TEACHER_PERMISSION_FIELDS}
    rd = dict(row)
    out: Dict[str, bool] = {}
    for k, _ in TEACHER_PERMISSION_FIELDS:
        val = rd.get(k)
        if k == "can_manage_mock_tests" and val is None:
            out[k] = bool(int(rd.get("can_manage_exams") or 0))
        else:
            out[k] = bool(int(val if val is not None else 0))
    return out


def get_teacher_class_assignments(conn: Any, teacher_id: int) -> List[Dict[str, Any]]:
    return [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM class_teacher_assignments WHERE teacher_id = ? ORDER BY school_class ASC, batch ASC",
            (int(teacher_id),),
        ).fetchall()
    ]


def _month_year_sort_key(my: str) -> Tuple[int, int, str]:
    """Sort key ordering `'Month YYYY'` strings chronologically using MONTH_NAMES."""
    raw = str(my or "").strip()
    parts = raw.split()
    if len(parts) == 2 and parts[0] in MONTH_NAMES and parts[1].isdigit():
        return (int(parts[1]), MONTH_NAMES.index(parts[0]) + 1, raw)
    return (9999, 99, raw)


def revert_fee_periods(
    conn: Any,
    *,
    student_id: int = 0,
    month_years: Sequence[str] = (),
    fee_id: int = 0,
    scope: str = "month",
    reason: str = "",
    actor_name: str = "Admin",
    actor_role: str = "Admin",
    actor_id: int = 0,
) -> Tuple[bool, str, Dict[str, Any]]:
    """
    Safely revert wrongly updated fee record(s) for an Admin.

    - `scope='month'` (or `student_id` + `month_years`): deletes only the selected
      month row(s) and re-syncs any remaining sibling rows that shared the same
      combined receipt (`covered_months`, `combined_total`, `is_lumpsum`, and
      clears cached `office_pdf_path`).
    - `scope='receipt'` (with `fee_id`): deletes all linked rows belonging to the
      same student receipt (`receipt_group_id` or `receipt_no`).
    - Refuses direct deletion when an immutable `fee_ledger_adjustments` entry
      already references any target fee row (`ON DELETE RESTRICT`).
    """
    if str(actor_role or "").strip().lower() != "admin":
        return False, "Only administrators can revert paid fee records.", {}

    scope_clean = (scope or "month").strip().lower()
    target_rows: List[Dict[str, Any]] = []
    target_sid = int(student_id or 0)

    if int(fee_id or 0) > 0:
        anchor = conn.execute("SELECT * FROM fees WHERE id = ?", (int(fee_id),)).fetchone()
        if not anchor:
            return False, "Fee record not found.", {}
        target_sid = int(anchor["student_id"])
        if scope_clean == "receipt":
            grp = str(anchor["receipt_group_id"] or "").strip()
            rcpt = str(anchor["receipt_no"] or "").strip()
            if grp:
                target_rows = [
                    dict(r)
                    for r in conn.execute(
                        "SELECT * FROM fees WHERE student_id = ? AND receipt_group_id = ? ORDER BY id ASC",
                        (target_sid, grp),
                    ).fetchall()
                ]
            elif rcpt:
                target_rows = [
                    dict(r)
                    for r in conn.execute(
                        "SELECT * FROM fees WHERE student_id = ? AND receipt_no = ? ORDER BY id ASC",
                        (target_sid, rcpt),
                    ).fetchall()
                ]
            else:
                target_rows = [dict(anchor)]
        else:
            target_rows = [dict(anchor)]
    else:
        periods = list(dict.fromkeys(str(p).strip() for p in month_years if p and str(p).strip()))
        if target_sid <= 0 or not periods:
            return False, "Select a valid student and at least one month to revert.", {}
        ph = ",".join("?" for _ in periods)
        target_rows = [
            dict(r)
            for r in conn.execute(
                f"SELECT * FROM fees WHERE student_id = ? AND month_year IN ({ph}) ORDER BY id ASC",
                (target_sid, *periods),
            ).fetchall()
        ]

    if not target_rows:
        return False, "No matching fee record found to revert.", {}

    target_ids = [int(r["id"]) for r in target_rows]
    id_ph = ",".join("?" for _ in target_ids)

    # Guard against FK ON DELETE RESTRICT from immutable fee_ledger_adjustments
    has_adj_tbl = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='fee_ledger_adjustments'"
    ).fetchone()
    if has_adj_tbl:
        adj_hit = conn.execute(
            f"SELECT adjustment_ref, original_fee_id FROM fee_ledger_adjustments WHERE original_fee_id IN ({id_ph}) LIMIT 1",
            tuple(target_ids),
        ).fetchone()
        if adj_hit:
            return (
                False,
                f"Cannot delete fee #{adj_hit['original_fee_id']} because immutable adjustment {adj_hit['adjustment_ref']} already exists for it.",
                {},
            )

    stu = conn.execute("SELECT id, name FROM students WHERE id = ?", (target_sid,)).fetchone()
    stu_name = str(stu["name"]) if stu else f"Student #{target_sid}"

    now_str = now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")
    cfg = get_institute_config()
    sym = cfg.get("CURRENCY_SYMBOL", "₹")

    reverted_months = sorted(
        list(dict.fromkeys(str(r.get("month_year") or "").strip() for r in target_rows if r.get("month_year"))),
        key=_month_year_sort_key,
    )
    reverted_amount = round(sum(float(r.get("amount") or 0.0) for r in target_rows), 2)
    reverted_rcpts = sorted(
        list(dict.fromkeys(str(r.get("receipt_no") or "").strip() for r in target_rows if r.get("receipt_no")))
    )

    affected_groups: List[Tuple[int, str, str]] = []
    seen_grp_keys = set()
    for r in target_rows:
        grp = str(r.get("receipt_group_id") or "").strip()
        rcpt = str(r.get("receipt_no") or "").strip()
        if grp or rcpt:
            gk = (int(r["student_id"]), grp, "" if grp else rcpt)
            if gk not in seen_grp_keys:
                seen_grp_keys.add(gk)
                affected_groups.append(gk)

    conn.execute(f"DELETE FROM fees WHERE id IN ({id_ph})", tuple(target_ids))

    # Re-sync any remaining sibling rows sharing the same combined receipt
    remaining_months: List[str] = []
    remaining_total = 0.0
    updated_receipt_notes: List[str] = []
    for g_sid, grp, rcpt in affected_groups:
        if grp:
            rem_rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM fees WHERE student_id = ? AND receipt_group_id = ? AND status = 'Paid' ORDER BY id ASC",
                    (g_sid, grp),
                ).fetchall()
            ]
        else:
            rem_rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM fees WHERE student_id = ? AND receipt_no = ? AND status = 'Paid' ORDER BY id ASC",
                    (g_sid, rcpt),
                ).fetchall()
            ]
        if not rem_rows:
            continue
        rem_months = sorted(
            [str(r.get("month_year") or "").strip() for r in rem_rows if r.get("month_year")],
            key=_month_year_sort_key,
        )
        rem_covered = ", ".join(rem_months)
        rem_sum = round(sum(float(r.get("amount") or 0.0) for r in rem_rows), 2)
        rem_is_lumpsum = 0 if len(rem_rows) == 1 else (1 if any(int(r.get("is_lumpsum") or 0) == 1 for r in rem_rows) else 0)
        rem_ids = [int(r["id"]) for r in rem_rows]
        rem_ph = ",".join("?" for _ in rem_ids)
        conn.execute(
            f"""
            UPDATE fees
            SET covered_months = ?, combined_total = ?, is_lumpsum = ?, office_pdf_path = '',
                updated_by = ?, updated_by_role = ?, updated_at = ?
            WHERE id IN ({rem_ph})
            """,
            (rem_covered, rem_sum, rem_is_lumpsum, actor_name, actor_role, now_str, *rem_ids),
        )
        rem_rcpt_label = str(rem_rows[0].get("receipt_no") or grp)
        remaining_months.extend(rem_months)
        remaining_total = round(remaining_total + rem_sum, 2)
        updated_receipt_notes.append(f"Receipt #{rem_rcpt_label} updated to keep {rem_covered} ({sym}{rem_sum:,.2f})")

    clean_reason = (reason or "").strip()[:240]
    try:
        from app.core.audit.service import record_audit_event
        audit_summary = (
            f"Reverted fee period(s) for {stu_name}: {', '.join(reverted_months)} "
            f"(amt={reverted_amount:.2f}, rcpt={','.join(reverted_rcpts) or '-'})"
        )
        if remaining_months:
            audit_summary += f"; kept {', '.join(remaining_months)} ({remaining_total:.2f})"
        if clean_reason:
            audit_summary += f" | reason={clean_reason}"
        record_audit_event(
            "fee_period_reverted",
            actor_role="admin",
            actor_id=int(actor_id or 0),
            actor_name=actor_name,
            target_type="student",
            target_id=str(target_sid),
            summary=audit_summary,
        )
    except Exception:
        pass

    conn.commit()

    msg = f"Reverted {', '.join(reverted_months)} ({sym}{reverted_amount:,.2f}) for {stu_name} back to unpaid."
    if updated_receipt_notes:
        msg += " " + "; ".join(updated_receipt_notes) + "."
    return True, msg, {
        "student_id": target_sid,
        "student_name": stu_name,
        "reverted_months": reverted_months,
        "reverted_amount": reverted_amount,
        "reverted_receipts": reverted_rcpts,
        "remaining_months": remaining_months,
        "remaining_total": remaining_total,
    }


def toggle_fee_period_status(
    conn: Any,
    *,
    student_id: int,
    month_years: List[str],
    action_type: str,
    notes: str = "",
    actor_name: str = "Admin",
    actor_role: str = "Admin",
    teacher_id: Optional[int] = None,
) -> Tuple[bool, str]:
    """Handle `clear_unpaid`, `revert_paid`, or `mark_not_attending` / `toggle_break` for fee periods."""
    stu = conn.execute("SELECT id, name FROM students WHERE id = ?", (int(student_id),)).fetchone()
    periods = list(dict.fromkeys(p.strip() for p in month_years if p and p.strip()))
    if not stu or not periods:
        return False, "Select a valid student and fee period."

    now = now_in_timezone()
    now_str = now.strftime("%Y-%m-%d %H:%M:%S")
    pay_dt = now.strftime("%Y-%m-%d")

    if action_type == "revert_paid":
        ok, msg, _ = revert_fee_periods(
            conn,
            student_id=int(student_id),
            month_years=periods,
            reason=notes,
            actor_name=actor_name,
            actor_role=actor_role,
        )
        return ok, msg

    if action_type == "clear_unpaid":
        is_admin = str(actor_role or "").strip().lower() == "admin" and not teacher_id
        if is_admin:
            ph = ",".join("?" for _ in periods)
            paid_rows = conn.execute(
                f"SELECT month_year FROM fees WHERE student_id = ? AND month_year IN ({ph}) AND status = 'Paid'",
                (int(student_id), *periods),
            ).fetchall()
            paid_periods = [str(r["month_year"]) for r in paid_rows if r["month_year"]]
            rev_msg = ""
            if paid_periods:
                ok_rev, rev_msg, _ = revert_fee_periods(
                    conn,
                    student_id=int(student_id),
                    month_years=paid_periods,
                    reason=notes,
                    actor_name=actor_name,
                    actor_role=actor_role,
                )
                if not ok_rev:
                    return False, rev_msg
            non_paid_periods = [p for p in periods if p not in set(paid_periods)]
            if non_paid_periods:
                np_ph = ",".join("?" for _ in non_paid_periods)
                conn.execute(
                    f"DELETE FROM fees WHERE student_id = ? AND month_year IN ({np_ph}) AND COALESCE(status,'') <> 'Paid'",
                    (int(student_id), *non_paid_periods),
                )
                conn.commit()
            if rev_msg and non_paid_periods:
                return True, f"{rev_msg} Also cleared {', '.join(non_paid_periods)}."
            if rev_msg:
                return True, rev_msg
            return True, f"Cleared fee status for {stu['name']} ({', '.join(periods)})."

        for my in periods:
            conn.execute(
                "DELETE FROM fees WHERE student_id = ? AND month_year = ? AND COALESCE(status,'') <> 'Paid'",
                (int(student_id), my),
            )
        if teacher_id:
            conn.execute(
                "INSERT INTO teacher_activity_log (teacher_id, action_type, detail, created_at) VALUES (?, 'CLEAR_FEE', ?, ?)",
                (int(teacher_id), f"Cleared non-paid fee status for {stu['name']} ({', '.join(periods)})", now_str),
            )
        conn.commit()
        return True, f"Cleared fee status for {stu['name']} ({', '.join(periods)})."

    note_txt = (notes or "Not Attending / Break").strip()[:180]
    for my in periods:
        ex = conn.execute("SELECT id, status FROM fees WHERE student_id = ? AND month_year = ?", (int(student_id), my)).fetchone()
        if ex and ex["status"] in ("Not Attending", "Exempt", "Break") and action_type == "toggle_break":
            conn.execute("DELETE FROM fees WHERE id = ?", (ex["id"],))
        elif ex:
            conn.execute(
                "UPDATE fees SET amount=0, tuition_fee=0, bus_fee=0, status='Not Attending', payment_mode='Exempt', notes=?, updated_by=?, updated_by_role=?, updated_at=? WHERE id=?",
                (note_txt, actor_name, actor_role, now_str, ex["id"]),
            )
        else:
            conn.execute(
                """
                INSERT INTO fees (student_id, month_year, amount, tuition_fee, bus_fee, status, payment_date, receipt_no, payment_mode, notes, updated_by, updated_by_role, updated_at, created_at)
                VALUES (?, ?, 0, 0, 0, 'Not Attending', ?, '', 'Exempt', ?, ?, ?, ?, ?)
                """,
                (int(student_id), my, pay_dt, note_txt, actor_name, actor_role, now_str, now_str),
            )
    conn.commit()
    return True, f"Updated Not Attending / Break status for {stu['name']} ({', '.join(periods)})."


def build_fee_matrix_ledger(
    conn: Any,
    *,
    year: int,
    month_mode: str = "Whole Year",
    school_class: str = "",
    batch: str = "",
    gender: str = "Both",
    status_filter: str = "All",
) -> Dict[str, Any]:
    """
    Build the full 12-Month Matrix OR Single-Month Fee Ledger supporting:
    Paid, Unpaid, Not Attending (Break), Before Admission, and Upcoming statuses.
    """
    now = now_in_timezone()
    cur_yr, cur_m = now.year, now.month
    m_to_idx = {m: i + 1 for i, m in enumerate(MONTH_NAMES)}

    sql = "SELECT * FROM students WHERE COALESCE(status,'Active')='Active'"
    params: List[Any] = []
    if school_class:
        sql += " AND LOWER(TRIM(COALESCE(school_class,''))) = LOWER(?)"
        params.append(school_class.strip())
    if batch:
        sql += " AND LOWER(TRIM(COALESCE(batch,''))) = LOWER(?)"
        params.append(batch.strip())
    if gender in ("Male", "Female"):
        sql += " AND LOWER(TRIM(COALESCE(gender,''))) = ?"
        params.append(gender.lower())
    students = [dict(r) for r in conn.execute(sql + f" ORDER BY {STUDENT_BATCH_ROLL_ORDER_SQL}", params).fetchall()]  # nosec B608

    yr_fees = conn.execute("SELECT * FROM fees WHERE month_year LIKE ?", (f"% {year}",)).fetchall()
    paid_map: Dict[Tuple[int, int], Dict[str, Any]] = {}
    exempt_map: Dict[Tuple[int, int], Dict[str, Any]] = {}
    for fr in yr_fees:
        m_name = str(fr["month_year"] or "").replace(f" {year}", "").strip()
        mi = m_to_idx.get(m_name)
        if not mi:
            continue
        st_v = str(fr["status"] or "").strip()
        if st_v == "Paid":
            paid_map[(int(fr["student_id"]), mi)] = dict(fr)
        elif st_v in ("Not Attending", "Exempt", "Break", "Paused"):
            exempt_map[(int(fr["student_id"]), mi)] = dict(fr)

    def _adm_ym(raw_dt: Any) -> Optional[Tuple[int, int]]:
        m = re.match(r"^(\d{4})-(\d{1,2})", str(raw_dt or "").strip())
        return (int(m.group(1)), int(m.group(2))) if m else None

    def _cell(sid: int, mi: int, adm_ym: Optional[Tuple[int, int]]) -> Dict[str, Any]:
        rec = paid_map.get((sid, mi))
        if rec:
            return {
                "month": MONTH_NAMES[mi - 1],
                "short": MONTH_NAMES[mi - 1][:3],
                "code": "Paid",
                "fee_id": rec["id"],
                "amount": float(rec["amount"] or 0),
                "receipt_no": rec.get("receipt_no") or "",
                "verify_token": rec.get("verify_token") or "",
                "payment_mode": rec.get("payment_mode") or "Cash",
                "payment_date": rec.get("payment_date") or "",
            }
        ex = exempt_map.get((sid, mi))
        if ex:
            return {"month": MONTH_NAMES[mi - 1], "short": MONTH_NAMES[mi - 1][:3], "code": "Break", "fee_id": ex["id"], "amount": 0.0, "notes": ex.get("notes") or "Break"}
        if adm_ym and (year, mi) < adm_ym:
            return {"month": MONTH_NAMES[mi - 1], "short": MONTH_NAMES[mi - 1][:3], "code": "BeforeAdmission", "fee_id": None, "amount": 0.0}
        if year > cur_yr or (year == cur_yr and mi > cur_m):
            return {"month": MONTH_NAMES[mi - 1], "short": MONTH_NAMES[mi - 1][:3], "code": "Upcoming", "fee_id": None, "amount": 0.0}
        return {"month": MONTH_NAMES[mi - 1], "short": MONTH_NAMES[mi - 1][:3], "code": "Unpaid", "fee_id": None, "amount": 0.0}

    rows: List[Dict[str, Any]] = []
    total_collected = 0.0
    paid_students = 0
    unpaid_students = 0
    target_mi = m_to_idx.get(month_mode) if month_mode != "Whole Year" else None

    for st in students:
        sid = int(st["id"])
        adm = _adm_ym(st.get("admission_date"))
        cells = [_cell(sid, mi, adm) for mi in range(1, 13)]
        if target_mi:
            c = cells[target_mi - 1]
            if c["code"] == "Paid":
                total_collected += c["amount"]
                paid_students += 1
            elif c["code"] == "Unpaid":
                unpaid_students += 1
            if status_filter == "Paid" and c["code"] != "Paid":
                continue
            if status_filter == "Unpaid" and c["code"] != "Unpaid":
                continue
            rows.append({**st, "cell": c, "cells": cells, "year_total": c["amount"]})
        else:
            p_cnt = sum(1 for c in cells if c["code"] == "Paid")
            u_cnt = sum(1 for c in cells if c["code"] == "Unpaid")
            y_tot = sum(c["amount"] for c in cells if c["code"] == "Paid")
            total_collected += y_tot
            if p_cnt > 0 and u_cnt == 0:
                paid_students += 1
            elif u_cnt > 0:
                unpaid_students += 1
            if status_filter == "Paid" and not (p_cnt > 0 and u_cnt == 0):
                continue
            if status_filter == "Unpaid" and u_cnt == 0:
                continue
            rows.append({**st, "cells": cells, "paid_months": p_cnt, "unpaid_months": u_cnt, "year_total": y_tot})

    return {
        "year": year,
        "month_mode": month_mode,
        "rows": rows,
        "total_collected": round(total_collected, 2),
        "paid_students": paid_students,
        "unpaid_students": unpaid_students,
        "total_students": len(students),
    }


def build_report_card_dataset(
    conn: Any,
    exam_id: int,
    student_id: Optional[int] = None,
    school_class: str = "",
    batch: str = "",
) -> Optional[Dict[str, Any]]:
    """Build printable report card entries with class/stream/elective-scoped subjects & per-(class, stream) Rank."""
    ensure_exam_subject_scoping_schema(conn)
    exam = conn.execute("SELECT * FROM exams WHERE id = ?", (int(exam_id),)).fetchone()
    if not exam:
        return None
    exam_d = dict(exam)
    subjects = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM exam_subjects WHERE exam_id=? ORDER BY sort_order ASC, exam_date ASC, id ASC",
            (int(exam_id),),
        ).fetchall()
    ]
    overrides_map = load_student_exam_subject_overrides(conn, int(exam_id))
    pass_pct = float(exam_d.get("pass_percentage") or 33.0)

    if student_id:
        students = [dict(r) for r in conn.execute("SELECT * FROM students WHERE id = ?", (int(student_id),)).fetchall()]
    else:
        students = get_exam_eligible_students(conn, exam_d, school_class=school_class, batch=batch)

    all_marks = conn.execute("SELECT * FROM student_marks WHERE exam_id = ?", (int(exam_id),)).fetchall()
    marks_by_stu: Dict[int, Dict[int, Dict[str, Any]]] = {}
    for mr in all_marks:
        marks_by_stu.setdefault(int(mr["student_id"]), {})[int(mr["subject_id"])] = dict(mr)

    admit_by_stu = {
        int(r["student_id"]): dict(r)
        for r in conn.execute(
            "SELECT student_id, exam_roll_number, room_no, seat_no FROM exam_admit_cards WHERE exam_id = ?",
            (int(exam_id),),
        ).fetchall()
    }

    def _subjects_for_student(stu_d: Dict[str, Any], sub_map: Dict[int, Dict[str, Any]]) -> List[Dict[str, Any]]:
        applicable_ids = {
            int(s["id"])
            for s in get_student_exam_subjects(
                conn, int(exam_id), stu_d, all_subjects=subjects, overrides_map=overrides_map
            )
        }
        # Never drop a subject where marks/absent were already entered for this student
        for marked_sub_id, mr in sub_map.items():
            if mr.get("marks_obtained") is not None or int(mr.get("is_absent") or 0) == 1:
                applicable_ids.add(int(marked_sub_id))
        return [s for s in subjects if int(s["id"]) in applicable_ids]

    # Build peer ranking pools grouped by (school_class, stream) so Class 9 is ranked with Class 9,
    # Class 12 Science with Class 12 Science, Class 12 Commerce with Class 12 Commerce, etc.
    rank_students_by_id: Dict[int, Dict[str, Any]] = {}
    for st_el in get_exam_eligible_students(conn, exam_d):
        rank_students_by_id[int(st_el["id"])] = st_el
    missing_rank_ids = [sid_k for sid_k in marks_by_stu.keys() if sid_k not in rank_students_by_id]
    if missing_rank_ids:
        ph = ",".join("?" for _ in missing_rank_ids)
        for r_st in conn.execute(f"SELECT * FROM students WHERE id IN ({ph})", tuple(missing_rank_ids)).fetchall():  # nosec B608
            rank_students_by_id[int(r_st["id"])] = dict(r_st)

    peer_pools: Dict[Tuple[str, str], List[Tuple[int, float, float]]] = {}
    for sid_k, sub_map in marks_by_stu.items():
        stu_p = rank_students_by_id.get(sid_k)
        if not stu_p:
            continue
        stu_p_subs = _subjects_for_student(stu_p, sub_map)
        sm = compute_exam_summary(stu_p_subs, sub_map, pass_pct)
        if sm["status"] != "Pending":
            peer_key = (
                str(stu_p.get("school_class") or "").strip().lower(),
                str(stu_p.get("stream") or "").strip().lower(),
            )
            peer_pools.setdefault(peer_key, []).append((sid_k, sm["percentage"], sm["total_obtained"]))

    rank_map: Dict[int, int] = {}
    for pool in peer_pools.values():
        pool.sort(key=lambda x: (-x[1], -x[2], x[0]))
        for idx, (sid_k, _, _) in enumerate(pool):
            rank_map[sid_k] = idx + 1

    entries: List[Dict[str, Any]] = []
    for stu in students:
        sid = int(stu["id"])
        sub_map = marks_by_stu.get(sid, {})
        stu_subjects = _subjects_for_student(stu, sub_map)
        summary = compute_exam_summary(stu_subjects, sub_map, pass_pct)
        breakdown = []
        for s in stu_subjects:
            mr = sub_map.get(int(s["id"])) or {}
            is_abs = int(mr.get("is_absent") or 0) == 1
            mv = mr.get("marks_obtained")
            p_m = float(s.get("pass_marks") or 33.0)
            st_lbl = "Absent" if is_abs else ("Pending" if mv is None else ("Pass" if float(mv) >= p_m else "Fail"))
            breakdown.append({
                "subject_id": int(s["id"]),
                "subject_name": s["subject_name"],
                "max_marks": s["max_marks"],
                "pass_marks": s["pass_marks"],
                "marks_obtained": mv,
                "is_absent": is_abs,
                "status": st_lbl,
                "is_optional": int(s.get("is_optional") or 0),
                "scope_label": format_subject_scope_label(s),
            })
        ac_info = admit_by_stu.get(sid) or {}
        entries.append({
            "student": stu,
            "exam_roll_number": ac_info.get("exam_roll_number") or "",
            "admit_card": ac_info,
            "subjects": breakdown,
            "summary": summary,
            "rank": rank_map.get(sid, "-"),
        })
    return {"exam": exam_d, "subjects": subjects, "entries": entries}


def build_marks_entry_progress(conn: Any, exam_id: int) -> List[Dict[str, Any]]:
    """Compute marks-entry completion percentage per subject (scoped to eligible class/stream/elective students)."""
    ensure_exam_subject_scoping_schema(conn)
    exam = conn.execute("SELECT * FROM exams WHERE id=?", (int(exam_id),)).fetchone()
    if not exam:
        return []
    exam_d = dict(exam)
    all_eligible = get_exam_eligible_students(conn, exam_d)
    overrides_map = load_student_exam_subject_overrides(conn, int(exam_id))
    subs = conn.execute(
        """
        SELECT es.*, t.full_name AS teacher_name
        FROM exam_subjects es
        LEFT JOIN teachers t ON t.id = es.assigned_teacher_id
        WHERE es.exam_id = ?
        ORDER BY es.sort_order ASC, es.exam_date ASC, es.id ASC
        """,
        (int(exam_id),),
    ).fetchall()
    out: List[Dict[str, Any]] = []
    for s in subs:
        s_d = dict(s)
        sub_eligible = get_subject_eligible_students(
            conn, exam_d, s_d, students=all_eligible, overrides_map=overrides_map
        )
        total_stus = len(sub_eligible)
        entered = int(
            conn.execute(
                "SELECT COUNT(*) FROM student_marks WHERE exam_id=? AND subject_id=? AND (marks_obtained IS NOT NULL OR is_absent=1)",
                (int(exam_id), int(s_d["id"])),
            ).fetchone()[0]
        )
        pct = min(100.0, round((entered * 100.0 / total_stus), 1)) if total_stus else 0.0
        out.append({
            "subject_id": s_d["id"],
            "subject_name": s_d["subject_name"],
            "target_class": s_d.get("target_class") or "",
            "target_stream": s_d.get("target_stream") or "",
            "is_optional": int(s_d.get("is_optional") or 0),
            "scope_label": format_subject_scope_label(s_d),
            "exam_date": s_d["exam_date"] or "TBA",
            "exam_date_raw": s_d["exam_date"] or "",
            "start_time": s_d["start_time"] or "",
            "end_time": s_d["end_time"] or "",
            "room_no": s_d["room_no"] or "",
            "max_marks": float(s_d["max_marks"] or 100),
            "pass_marks": float(s_d["pass_marks"] or 33),
            "assigned_teacher_id": s_d["assigned_teacher_id"],
            "teacher_name": s_d["teacher_name"] or "Any Faculty",
            "entered": entered,
            "total": total_stus,
            "remaining": max(0, total_stus - entered),
            "pct": pct,
        })
    return out


def reassign_teacher_duties(
    conn: Any,
    *,
    from_teacher_id: int,
    to_teacher_id: int,
    move_subjects: bool = True,
    move_classes: bool = True,
    move_marks: bool = False,
    mark_departed: bool = False,
    actor_name: str = "Admin",
) -> Dict[str, int]:
    """Transfer subject assignments, class-teacher duties, and optional marks ownership cleanly."""
    if int(from_teacher_id) == int(to_teacher_id):
        raise ValueError("Source and replacement teachers must be different.")
    now_str = now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")
    moved_sub = moved_cls = moved_marks = 0

    if move_subjects:
        c1 = conn.execute(
            "UPDATE exam_subjects SET assigned_teacher_id = ? WHERE assigned_teacher_id = ?",
            (int(to_teacher_id), int(from_teacher_id)),
        )
        moved_sub += c1.rowcount
        for sr in conn.execute("SELECT exam_id, subject_id FROM teacher_subject_assignments WHERE teacher_id=?", (int(from_teacher_id),)).fetchall():
            conn.execute(
                "INSERT OR IGNORE INTO teacher_subject_assignments (exam_id, teacher_id, subject_id, assigned_by, assigned_at) VALUES (?, ?, ?, ?, ?)",
                (sr["exam_id"], int(to_teacher_id), sr["subject_id"], actor_name, now_str),
            )
        conn.execute("DELETE FROM teacher_subject_assignments WHERE teacher_id=?", (int(from_teacher_id),))

    if move_classes:
        for cr in conn.execute("SELECT school_class, batch FROM class_teacher_assignments WHERE teacher_id=?", (int(from_teacher_id),)).fetchall():
            conn.execute(
                "INSERT OR IGNORE INTO class_teacher_assignments (teacher_id, school_class, batch, assigned_by, assigned_at) VALUES (?, ?, ?, ?, ?)",
                (int(to_teacher_id), cr["school_class"], cr["batch"] or "", actor_name, now_str),
            )
            moved_cls += 1
        conn.execute("DELETE FROM class_teacher_assignments WHERE teacher_id=?", (int(from_teacher_id),))

    if move_marks:
        c2 = conn.execute(
            "UPDATE student_marks SET entered_by_teacher_id = ?, updated_at = ? WHERE entered_by_teacher_id = ?",
            (int(to_teacher_id), now_str, int(from_teacher_id)),
        )
        moved_marks = c2.rowcount

    if mark_departed:
        conn.execute("UPDATE teachers SET status='Left', updated_at=? WHERE id=?", (now_str, int(from_teacher_id)))

    conn.commit()
    return {"moved_subjects": moved_sub, "moved_classes": moved_cls, "moved_marks": moved_marks}


def build_student_monthly_matrix(
    conn: Any,
    *,
    year: int,
    month: int = 0,
    school_class: str = "",
    batch: str = "",
    query: str = "",
    student_id: Optional[int] = None,
    allowed_classes: Optional[List[Tuple[str, str]]] = None,
) -> Dict[str, Any]:
    """
    Build rich Monthly (day-by-day 1..31) or Whole-Year (Jan..Dec) Student Attendance Report.
    Supports typo-tolerant student search, class/batch filtering, and teacher class-teacher scoping.
    """
    yr = max(2000, min(2100, int(year or now_in_timezone().year)))
    mo = int(month or 0)
    is_whole_year = mo < 1 or mo > 12

    sql = "SELECT id, name, roll_number, admission_number, school_class, batch, gender FROM students WHERE COALESCE(status,'Active')='Active'"
    params: List[Any] = []
    if student_id:
        sql += " AND id = ?"
        params.append(int(student_id))
    if school_class:
        sql += " AND LOWER(TRIM(COALESCE(school_class,''))) = LOWER(?)"
        params.append(school_class.strip())
    if batch:
        sql += " AND LOWER(TRIM(COALESCE(batch,''))) = LOWER(?)"
        params.append(batch.strip())
    sql += f" ORDER BY {STUDENT_BATCH_ROLL_ORDER_SQL}"
    students = [dict(r) for r in conn.execute(sql, params).fetchall()]  # nosec B608

    if allowed_classes is not None:
        if not allowed_classes:
            students = []
        else:
            def _matches_allowed(st: Dict[str, Any]) -> bool:
                sc = str(st.get("school_class") or "").strip().lower()
                sb = str(st.get("batch") or "").strip().lower()
                for ac, ab in allowed_classes:
                    if sc == ac.strip().lower() and (not ab.strip() or sb == ab.strip().lower()):
                        return True
                return False
            students = [s for s in students if _matches_allowed(s)]

    q_clean = (query or "").strip().lower()
    if q_clean:
        q_tokens = [t for t in q_clean.split() if t]
        scored = []
        for s in students:
            sc = _typo_match_score(
                q_clean,
                q_tokens,
                [str(s.get("name") or ""), str(s.get("admission_number") or ""), str(s.get("roll_number") or "")],
            )
            if sc > 0:
                scored.append((sc, s))
        scored.sort(key=lambda x: (-x[0], str(x[1].get("name") or "")))
        students = [x[1] for x in scored]

    sids = [int(s["id"]) for s in students]
    att_rows: List[Dict[str, Any]] = []
    if sids:
        ph = ",".join("?" for _ in sids)
        prefix = f"{yr:04d}-" if is_whole_year else f"{yr:04d}-{mo:02d}-"
        att_rows = [
            dict(r)
            for r in conn.execute(
                f"SELECT student_id, att_date, status FROM attendance WHERE student_id IN ({ph}) AND att_date LIKE ?",
                (*sids, prefix + "%"),
            ).fetchall()
        ]

    days_in_month = 0 if is_whole_year else calendar.monthrange(yr, mo)[1]
    days_list = list(range(1, days_in_month + 1))

    by_stu: Dict[int, Dict[str, str]] = {}
    for ar in att_rows:
        by_stu.setdefault(int(ar["student_id"]), {})[str(ar["att_date"])] = str(ar["status"] or "")

    rows_out: List[Dict[str, Any]] = []
    for s in students:
        sid = int(s["id"])
        rec_map = by_stu.get(sid, {})
        p_cnt = a_cnt = l_cnt = 0
        day_codes: Dict[int, str] = {}
        month_summary: Dict[int, Dict[str, int]] = {m_i: {"P": 0, "A": 0, "L": 0} for m_i in range(1, 13)}

        for dt_s, st_v in rec_map.items():
            code = "P" if st_v == "Present" else ("A" if st_v == "Absent" else ("L" if st_v == "Leave" else ""))
            if not code:
                continue
            if code == "P":
                p_cnt += 1
            elif code == "A":
                a_cnt += 1
            elif code == "L":
                l_cnt += 1
            parts = dt_s.split("-")
            if len(parts) == 3 and parts[1].isdigit() and parts[2].isdigit():
                m_num = int(parts[1])
                d_num = int(parts[2])
                if not is_whole_year and m_num == mo:
                    day_codes[d_num] = code
                if 1 <= m_num <= 12:
                    month_summary[m_num][code] += 1

        marked_tot = p_cnt + a_cnt + l_cnt
        pct = round((p_cnt * 100.0 / marked_tot), 1) if marked_tot else 0.0
        rows_out.append({
            **s,
            "present": p_cnt,
            "absent": a_cnt,
            "leave": l_cnt,
            "total": marked_tot,
            "pct": pct,
            "day_codes": day_codes,
            "month_summary": month_summary,
        })

    month_label = f"Whole Year {yr}" if is_whole_year else f"{calendar.month_name[mo]} {yr}"
    return {
        "year": yr,
        "month": mo,
        "is_whole_year": is_whole_year,
        "month_label": month_label,
        "days": days_list,
        "days_in_month": days_in_month,
        "rows": rows_out,
    }


def compute_fee_ledger_snapshot(
    conn: Any,
    *,
    mode: str = "month",
    month_name: str = "",
    year: int = 0,
    academic_session: str = "",
) -> Dict[str, Any]:
    """
    Fast SQL Ledger Snapshot supporting:
      - mode='month' (default: current month, e.g. 'December 2026')
      - mode='session' (e.g. '2026-27' -> Apr 2026..Mar 2027)
      - mode='year' (whole calendar year, e.g. 2026)
    Does NOT load full student rows; returns aggregate KPIs only.
    """
    now = now_in_timezone()
    yr = int(year or now.year)
    m_name = (month_name or now.strftime("%B")).strip()
    if m_name not in MONTH_NAMES:
        m_name = now.strftime("%B")
    eff_mode = (mode or "month").strip().lower()
    if eff_mode not in ("month", "session", "year"):
        eff_mode = "month"

    active_total = int(
        conn.execute("SELECT COUNT(*) FROM students WHERE COALESCE(status,'Active')='Active'").fetchone()[0]
    )

    periods: List[str] = []
    if eff_mode == "month":
        periods = [f"{m_name} {yr}"]
        label = f"{m_name} {yr}"
    elif eff_mode == "session":
        sess = (academic_session or get_default_academic_session()).strip()
        m_sess = re.match(r"^(\d{4})\s*-\s*(\d{2,4})$", sess)
        if m_sess:
            y1 = int(m_sess.group(1))
            y2_raw = m_sess.group(2)
            y2 = int(y2_raw) if len(y2_raw) == 4 else (y1 // 100) * 100 + int(y2_raw)
        else:
            y1 = yr
            y2 = yr + 1
            sess = f"{y1}-{str(y2)[-2:]}"
        # Apr..Dec of y1 + Jan..Mar of y2
        periods = [f"{MONTH_NAMES[i]} {y1}" for i in range(3, 12)] + [f"{MONTH_NAMES[i]} {y2}" for i in range(0, 3)]
        label = f"Session {sess}"
    else:
        periods = [f"{m} {yr}" for m in MONTH_NAMES]
        label = f"Whole Year {yr}"

    ph = ",".join("?" for _ in periods)
    row_sum = conn.execute(
        f"SELECT COALESCE(SUM(amount), 0) AS col, COUNT(DISTINCT student_id) AS paid_cnt FROM fees WHERE status='Paid' AND month_year IN ({ph})",
        tuple(periods),
    ).fetchone()
    collected = float(row_sum["col"] or 0.0) if row_sum else 0.0
    paid_students = int(row_sum["paid_cnt"] or 0) if row_sum else 0
    due_students = max(0, active_total - paid_students)

    return {
        "mode": eff_mode,
        "month_name": m_name,
        "year": yr,
        "academic_session": academic_session or get_default_academic_session(),
        "label": label,
        "collected": round(collected, 2),
        "paid_students": paid_students,
        "due_students": due_students,
        "active_students": active_total,
    }


# ==============================================================================
# Canonical Subject Catalog (Eliminates Math vs Mathematics / PHYSICS mismatches)
# ==============================================================================
_SUBJECT_SYNONYMS: Dict[str, str] = {
    "math": "mathematics",
    "maths": "mathematics",
    "mathematics": "mathematics",
    "phy": "physics",
    "physics": "physics",
    "chem": "chemistry",
    "chemistry": "chemistry",
    "bio": "biology",
    "biology": "biology",
    "eng": "english",
    "english": "english",
    "cs": "computer science",
    "comp": "computer science",
    "computer": "computer science",
    "computer science": "computer science",
    "sst": "social science",
    "social studies": "social science",
    "social science": "social science",
    "gk": "general knowledge",
    "general knowledge": "general knowledge",
    "evs": "environmental studies",
}

_SHORT_SUBJECT_ACRONYMS = {"it", "ai", "gk", "gs", "evs", "sst", "ict", "cse", "bca", "mca", "bba", "mba"}


def canonical_subject_key(raw: Any) -> str:
    """Return normalized lowercase single-spaced key for subject deduplication."""
    return " ".join(str(raw or "").strip().split()).lower()


def canonical_subject_match_key(raw: Any) -> str:
    """Return synonym-normalized key so 'Math', 'Maths', and 'Mathematics' always match."""
    ck = canonical_subject_key(raw)
    return _SUBJECT_SYNONYMS.get(ck, ck)


def format_subject_display(raw: Any) -> str:
    """Cleanly format a new subject name (fixes ALL-CAPS like 'PHYSICS' -> 'Physics')."""
    cleaned = " ".join(str(raw or "").strip().split())
    if not cleaned:
        return ""
    low = cleaned.lower()
    if low in _SHORT_SUBJECT_ACRONYMS:
        return low.upper()
    if cleaned.isupper() or cleaned.islower():
        return " ".join(
            (w.upper() if w.lower() in _SHORT_SUBJECT_ACRONYMS else w.capitalize())
            for w in cleaned.split(" ")
        )
    return cleaned


def list_catalog_subjects(conn: Any) -> List[str]:
    """
    Return sorted list of canonical subject names from `subjects_catalog`.
    Auto-merges any legacy teacher/exam subject not yet indexed in `subjects_catalog`.
    """
    seen: Dict[str, str] = {}
    try:
        for r in conn.execute("SELECT name, canonical_key FROM subjects_catalog ORDER BY name COLLATE NOCASE ASC").fetchall():
            nm = str(r["name"] or "").strip()
            ck = str(r["canonical_key"] or "").strip().lower() or canonical_subject_key(nm)
            if nm and ck not in seen:
                seen[ck] = nm
    except Exception:
        pass
    for fallback_sql in (
        "SELECT DISTINCT subject AS s FROM teachers WHERE TRIM(COALESCE(subject,'')) <> ''",
        "SELECT DISTINCT subject_name AS s FROM exam_subjects WHERE TRIM(COALESCE(subject_name,'')) <> ''",
    ):
        try:
            for r in conn.execute(fallback_sql).fetchall():
                raw = " ".join(str(r["s"] or "").strip().split())
                if not raw:
                    continue
                ck = canonical_subject_key(raw)
                syn = _SUBJECT_SYNONYMS.get(ck, ck)
                if ck not in seen and syn not in seen:
                    seen[ck] = format_subject_display(raw)
        except Exception:
            pass
    return sorted(seen.values(), key=lambda x: x.lower())


def get_catalog_subjects_safe() -> List[str]:
    """Fetch canonical subjects safely for Jinja globals with config fallback."""
    from app.database.schema import get_db_connection
    cfg = get_institute_config()
    try:
        conn = get_db_connection()
        try:
            subs = list_catalog_subjects(conn)
            if subs:
                return subs
        finally:
            conn.close()
    except Exception:
        pass
    return list(cfg.get("SUBJECT_OPTIONS_LIST") or ["Mathematics", "Physics", "Chemistry", "Biology", "English", "Hindi", "Science", "General"])


def resolve_or_create_subject(
    conn: Any,
    raw_name: Any,
    *,
    actor: str = "Admin",
    allow_create: bool = True,
) -> Tuple[str, bool]:
    """
    Resolve `raw_name` to an existing canonical subject in `subjects_catalog`
    (matching case-insensitively and across common shorthands like 'math' -> 'Mathematics'
    and 'PHYSICS' -> 'Physics'), or insert a cleanly formatted canonical subject if new.
    Returns `(canonical_name, existed_before)`.
    """
    cleaned = " ".join(str(raw_name or "").strip().split())
    if not cleaned:
        return "", False
    ck = canonical_subject_key(cleaned)
    promote_actor = str(actor or "").strip()
    can_promote = bool(allow_create and promote_actor and promote_actor.lower() != "system")

    def _maybe_promote(matched_row: Any) -> None:
        if not can_promote:
            return
        cur_owner = str(matched_row["created_by"] if "created_by" in matched_row.keys() else "System").strip()
        if not cur_owner or cur_owner.lower() == "system":
            matched_key = str(matched_row["canonical_key"] or "").strip()
            if matched_key:
                conn.execute(
                    "UPDATE subjects_catalog SET created_by = ? WHERE canonical_key = ?",
                    (promote_actor, matched_key),
                )

    # 1. Exact canonical_key match (e.g. PHYSICS / physics -> Physics)
    row = conn.execute(
        "SELECT name, canonical_key, created_by FROM subjects_catalog WHERE canonical_key = ?",
        (ck,),
    ).fetchone()
    if row and row["name"]:
        _maybe_promote(row)
        return str(row["name"]), True

    # 2. Synonym target match (e.g. math / maths -> Mathematics if Mathematics is stored)
    syn_key = _SUBJECT_SYNONYMS.get(ck, "")
    if syn_key and syn_key != ck:
        row_syn = conn.execute(
            "SELECT name, canonical_key, created_by FROM subjects_catalog WHERE canonical_key = ?",
            (syn_key,),
        ).fetchone()
        if row_syn and row_syn["name"]:
            _maybe_promote(row_syn)
            return str(row_syn["name"]), True

    # 3. Also check if any existing stored subject maps to the same synonym group
    if syn_key:
        for r in conn.execute("SELECT name, canonical_key, created_by FROM subjects_catalog").fetchall():
            if _SUBJECT_SYNONYMS.get(str(r["canonical_key"] or ""), "") == syn_key:
                _maybe_promote(r)
                return str(r["name"]), True

    display_name = format_subject_display(cleaned)
    final_key = canonical_subject_key(display_name)
    if allow_create:
        now_str = now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")
        conn.execute(
            "INSERT OR IGNORE INTO subjects_catalog (name, canonical_key, created_by, created_at) VALUES (?, ?, ?, ?)",
            (display_name, final_key, actor, now_str),
        )
        row_after = conn.execute("SELECT name FROM subjects_catalog WHERE canonical_key = ?", (final_key,)).fetchone()
        if row_after and row_after["name"]:
            return str(row_after["name"]), False
    return display_name, False


def _natural_class_sort_key(name: str) -> Tuple[int, int, str]:
    """Sort numeric class names (e.g. Class 9, Class 10, Class 11) before alphabetical exam tracks."""
    s = str(name or "").strip()
    m = re.match(r"^(?:class|grade|std|standard)?\s*(\d{1,2})\b", s, flags=re.IGNORECASE)
    if m:
        return (0, int(m.group(1)), s.lower())
    return (1, 0, s.lower())


def list_db_available_classes(conn: Any) -> List[Dict[str, Any]]:
    """
    Return ONLY classes actually present in the database:
      - Active students (`students.school_class`, with active student counts)
      - Assigned class teachers (`class_teacher_assignments.school_class`)
    Deduplicates case-insensitively and returns NO hardcoded CLASS_OPTIONS fallbacks.
    """
    classes_map: Dict[str, Dict[str, Any]] = {}
    try:
        rows = conn.execute(
            """
            SELECT TRIM(school_class) AS name, COUNT(*) AS student_count
            FROM students
            WHERE COALESCE(status, 'Active') = 'Active'
              AND TRIM(COALESCE(school_class, '')) <> ''
            GROUP BY TRIM(school_class)
            """
        ).fetchall()
        for r in rows:
            nm = " ".join(str(r["name"] or "").split())
            if not nm:
                continue
            key = nm.lower()
            cnt = int(r["student_count"] or 0)
            if key in classes_map:
                classes_map[key]["student_count"] += cnt
            else:
                classes_map[key] = {"name": nm, "student_count": cnt}
    except Exception:
        pass

    try:
        cta_rows = conn.execute(
            """
            SELECT DISTINCT TRIM(school_class) AS name
            FROM class_teacher_assignments
            WHERE TRIM(COALESCE(school_class, '')) <> ''
            """
        ).fetchall()
        for r in cta_rows:
            nm = " ".join(str(r["name"] or "").split())
            if not nm:
                continue
            key = nm.lower()
            if key not in classes_map:
                classes_map[key] = {"name": nm, "student_count": 0}
    except Exception:
        pass

    result = list(classes_map.values())
    result.sort(key=lambda item: _natural_class_sort_key(item["name"]))
    return result


def list_db_available_subjects(conn: Any) -> List[Dict[str, Any]]:
    """
    Return ONLY subjects actually saved in the database (zero hardcoded SUBJECT_OPTIONS
    and excluding untouched pre-seeded `'System'` rows in `subjects_catalog`):
      1. Active teachers' subjects (`teachers.subject`, split on `,` or `/`, with `teacher_count`)
      2. Scheduled offline exam subjects (`exam_subjects.subject_name`)
      3. Admin/user-saved catalog subjects (`subjects_catalog` where `created_by <> 'System'`)
    Deduplicates by synonym-aware canonical key.
    """
    canon_names: Dict[str, str] = {}
    try:
        for r in conn.execute("SELECT name, canonical_key FROM subjects_catalog").fetchall():
            nm = str(r["name"] or "").strip()
            if not nm:
                continue
            mk = canonical_subject_match_key(nm)
            if mk and mk not in canon_names:
                canon_names[mk] = nm
    except Exception:
        pass

    subjects_map: Dict[str, Dict[str, Any]] = {}

    def _register(raw_nm: Any) -> Optional[str]:
        cleaned = " ".join(str(raw_nm or "").strip().split())
        if not cleaned:
            return None
        mk = canonical_subject_match_key(cleaned)
        if not mk:
            return None
        if mk not in subjects_map:
            display = canon_names.get(mk) or format_subject_display(cleaned)
            subjects_map[mk] = {"name": display, "teacher_count": 0}
        return mk

    # 1. Active teachers (counting distinct teachers per subject)
    try:
        t_rows = conn.execute(
            """
            SELECT id, subject
            FROM teachers
            WHERE COALESCE(status, 'Active') = 'Active'
              AND TRIM(COALESCE(subject, '')) <> ''
            """
        ).fetchall()
        for tr in t_rows:
            seen_for_teacher = set()
            for tok in re.split(r"[,/]+", str(tr["subject"] or "")):
                mk = _register(tok)
                if mk and mk not in seen_for_teacher:
                    seen_for_teacher.add(mk)
                    subjects_map[mk]["teacher_count"] += 1
    except Exception:
        pass

    # 2. Scheduled offline exam subjects
    try:
        for r in conn.execute(
            "SELECT DISTINCT TRIM(subject_name) AS s FROM exam_subjects WHERE TRIM(COALESCE(subject_name, '')) <> ''"
        ).fetchall():
            _register(r["s"])
    except Exception:
        pass

    # 3. Admin/user-added catalog subjects (exclude untouched 'System' pre-seeds)
    try:
        for r in conn.execute(
            """
            SELECT TRIM(name) AS s
            FROM subjects_catalog
            WHERE TRIM(COALESCE(name, '')) <> ''
              AND LOWER(TRIM(COALESCE(created_by, 'system'))) <> 'system'
            """
        ).fetchall():
            _register(r["s"])
    except Exception:
        pass

    result = list(subjects_map.values())
    result.sort(key=lambda item: item["name"].lower())
    return result
