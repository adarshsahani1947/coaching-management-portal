"""
Coaching Management Portal — Hot-Reloading Configuration & Secrets Loader (`core/config_loader.py`)
Reads `config/institute.cfg` (hot-reloading on mtime change) and `config/secrets.cfg`
with environment variable overrides.
"""

from __future__ import annotations

import os
import secrets as py_secrets
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir, os.pardir))
CONFIG_DIR = os.path.join(BASE_DIR, "config")
STORAGE_DIR = os.path.join(BASE_DIR, "storage")
LOGS_DIR = os.path.join(STORAGE_DIR, "logs")
PRIVATE_DOCS_DIR = os.path.join(STORAGE_DIR, "private_docs")
OFFICE_RECEIPTS_DIR = os.path.join(STORAGE_DIR, "office_receipts")
UPLOAD_DIR = os.path.join(BASE_DIR, "app", "static", "uploads")
LEGACY_PHOTOS_DIR = os.path.join(UPLOAD_DIR, "photos")
PHOTOS_DIR = os.path.join(STORAGE_DIR, "private_photos")
EXAM_MEDIA_DIR = os.path.join(STORAGE_DIR, "exam_media")

for _d in (CONFIG_DIR, STORAGE_DIR, LOGS_DIR, PRIVATE_DOCS_DIR, OFFICE_RECEIPTS_DIR, UPLOAD_DIR, PHOTOS_DIR, EXAM_MEDIA_DIR):
    os.makedirs(_d, exist_ok=True)


def _load_dotenv_once() -> None:
    """Load optional `.env` file using stdlib only (never overrides real OS/hosting env vars)."""
    env_file = Path(BASE_DIR) / ".env"
    if not env_file.is_file():
        return
    try:
        for raw in env_file.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            if line.startswith("export "):
                line = line[7:].strip()
            key, val = line.split("=", 1)
            key, val = key.strip(), val.strip()
            if len(val) >= 2 and ((val[0] == '"' and val[-1] == '"') or (val[0] == "'" and val[-1] == "'")):
                val = val[1:-1]
            if key and key not in os.environ:
                os.environ[key] = val
    except OSError:
        pass


_load_dotenv_once()



MODULE_DEFINITIONS: List[Dict[str, str]] = [
    {
        "key": "module_fees",
        "cfg_key": "MODULE_FEES",
        "title": "Fees, Ledgers & Receipts",
        "description": "Fee collection, student ledgers, A4 1-up/2-up/3-up Candidate Copies, and Digital Office Copy archiving.",
        "icon": "💳",
    },
    {
        "key": "module_attendance",
        "cfg_key": "MODULE_ATTENDANCE",
        "title": "Student Attendance",
        "description": "Daily student attendance registers, monthly reports, and student attendance analytics.",
        "icon": "📋",
    },
    {
        "key": "module_teacher_attendance",
        "cfg_key": "MODULE_TEACHER_ATTENDANCE",
        "title": "Faculty Attendance & Payroll",
        "description": "Teacher attendance tracking and faculty salary / payout ledgers.",
        "icon": "👨‍🏫",
    },
    {
        "key": "module_exams",
        "cfg_key": "MODULE_EXAMS",
        "title": "Exams, Admit Cards & Results",
        "description": "Exam scheduling, timetable-driven Admit Card release, attendance-locked marks entry, and report cards.",
        "icon": "📝",
    },
    {
        "key": "module_transport",
        "cfg_key": "MODULE_TRANSPORT",
        "title": "Bus / Transport Service",
        "description": "Transport routes, driver details, student bus stop assignment, and transport fees.",
        "icon": "🚌",
    },
    {
        "key": "module_announcements",
        "cfg_key": "MODULE_ANNOUNCEMENTS",
        "title": "Notices & Announcements",
        "description": "Role-targeted institute announcements and email/SMS notification broadcasts.",
        "icon": "📢",
    },
    {
        "key": "module_admissions",
        "cfg_key": "MODULE_ADMISSIONS",
        "title": "Online Admissions & Approvals",
        "description": "Online student and faculty self-registration portals plus approval queues.",
        "icon": "🎓",
    },
    {
        "key": "module_qr_scan",
        "cfg_key": "MODULE_QR_SCAN",
        "title": "QR Verification & Exam Scanner",
        "description": "Exam-day QR admit card scanner check-in and public QR verification.",
        "icon": "📷",
    },
]

MODULE_KEYS = tuple(m["key"] for m in MODULE_DEFINITIONS)

DEFAULT_INSTITUTE_CONFIG: Dict[str, Any] = {
    "SUITE_NAME": "Coaching Management Portal",
    "AUTHOR_NAME": "Adarsh Sahani",
    "INSTITUTE_NAME": "My Institute",
    "INSTITUTE_NAME_HI": "",
    "INSTITUTE_FULL_NAME": "Your Institute Full Name",
    "INSTITUTE_FULL_NAME_HI": "",
    "INSTITUTE_SHORT_TAG": "Global Multi-Role Academic Management Portal",
    "INSTITUTE_TYPE": "Academic & Competitive Institute",
    "INSTITUTE_TAGLINE": "Excellence in Education, Transparency in Management",
    "INSTITUTE_TAGLINE_HI": "",
    "INSTITUTE_ADDRESS": "",
    "INSTITUTE_ADDRESS_HI": "",
    "INSTITUTE_LOCATION": "",
    "INSTITUTE_PHONE": "",
    "INSTITUTE_EMAIL": "",
    "INSTITUTE_WEBSITE": "",
    "LOGO_PATH": "image/logo.jpg",
    "FAVICON_PATH": "image/favicon.png",
    "LOGO_ALT": "Institute Logo",
    "HEADER_ICON": "🏫",
    "PORTAL_ICON": "🎓",
    "THEME_PRIMARY": "#0284c7",
    "THEME_SECONDARY": "#0f766e",
    "THEME_NAVY_TOP": "#e0f2fe",
    "THEME_NAVY_BOT": "#38bdf8",
    "THEME_BANNER_TEXT": "#0c4a6e",
    "ABOUT_TITLE": "About Institute",
    "ABOUT_TEXT": "Powered by Coaching Management Portal.",
    "ABOUT_TEXT_HI": "",
    "COURSES_AND_EXAMS": "",
    "COURSES_AND_EXAMS_HI": "",
    "PORTAL_HIGHLIGHTS": "",
    "PORTAL_HIGHLIGHTS_HI": "",
    "CURRENCY_SYMBOL": "₹",
    "CURRENCY_CODE": "INR",
    "CURRENCY_PDF_PREFIX": "INR",
    "TIMEZONE": "Asia/Kolkata",
    "POSTAL_CODE_LABEL": "PIN / Postal Code",
    "DEFAULT_COUNTRY": "India",
    "DEFAULT_STATE": "Bihar",
    "DEFAULT_DISTRICT": "Begusarai",
    "DEFAULT_SUBDIVISION": "Teghra",
    "INSTITUTE_MODE": "coaching",
    "CLASS_LABEL": "Class",
    "GROUP_LABEL": "Batch",
    "ID_LABEL": "Student ID",
    "CLASS_OPTIONS": "Nursery,LKG,UKG,Class 1,Class 2,Class 3,Class 4,Class 5,Class 6,Class 7,Class 8,Class 9,Class 10,Class 11,Class 12,Undergraduate,Postgraduate,Competitive",
    "BATCH_OPTIONS": "Morning,Afternoon,Evening,Foundation,Target",
    "STREAM_OPTIONS": "Science,Commerce,Arts,General",
    "SUBJECT_OPTIONS": "Mathematics,Physics,Chemistry,Biology,English,Hindi,Science,Social Science,Computer Science,Sanskrit,General Knowledge,Reasoning,General",
    "ACADEMIC_SESSION_START_MONTH": "4",
    "PASS_PERCENTAGE": "33",
    "DEFAULT_EXAM_CHANGE_WINDOW_DAYS": "4",
    "SHOW_STREAM": "true",
    "SHOW_RANK": "true",
    "EXAM_ATTENDANCE_DAILY_FALLBACK": "true",
    "MODULE_FEES": "true",
    "MODULE_ATTENDANCE": "true",
    "MODULE_TEACHER_ATTENDANCE": "true",
    "MODULE_EXAMS": "true",
    "MODULE_TRANSPORT": "false",
    "MODULE_ANNOUNCEMENTS": "true",
    "MODULE_ADMISSIONS": "true",
    "MODULE_QR_SCAN": "true",
    "FEE_CYCLE_MODE": "monthly",
    "DEFAULT_MONTHLY_FEE": "0",
    "CANDIDATE_RECEIPT_LAYOUT": "2",
    "AUTO_ARCHIVE_OFFICE_COPY": "true",
    "INACTIVITY_TIMEOUT_SEC": "600",
    "OTHER_DEVICE_LOGIN_WAIT_SEC": "120",
    "ADMISSION_OPEN": "true",
    "TEACHER_REGISTRATION_OPEN": "true",
    "SUPPORT_EMAIL": "",
    "PRIVACY_CONTACT_NAME": "Data Protection Officer",
    "DATA_RETENTION_POLICY": "Academic and financial records are retained for enrollment plus 5 academic years unless a verified deletion request is completed.",
}

_CFG_LOCK = threading.Lock()
_CFG_CACHE: Dict[str, Any] = {}
_CFG_MTIME: Optional[Tuple[str, Optional[float]]] = None

_BOOL_KEYS = {
    "SHOW_STREAM",
    "SHOW_RANK",
    "EXAM_ATTENDANCE_DAILY_FALLBACK",
    "MODULE_FEES",
    "MODULE_ATTENDANCE",
    "MODULE_TEACHER_ATTENDANCE",
    "MODULE_EXAMS",
    "MODULE_TRANSPORT",
    "MODULE_ANNOUNCEMENTS",
    "MODULE_ADMISSIONS",
    "MODULE_QR_SCAN",
    "AUTO_ARCHIVE_OFFICE_COPY",
    "ADMISSION_OPEN",
    "TEACHER_REGISTRATION_OPEN",
}


def parse_kv_file(filepath: str | Path) -> Dict[str, str]:
    """Parse KEY=VALUE config files while skipping comments and blank lines."""
    p = Path(filepath) if os.path.isabs(str(filepath)) else (Path(BASE_DIR) / str(filepath))
    parsed: Dict[str, str] = {}
    if not p.exists():
        return parsed
    for raw in p.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith(("#", ";", "[")) or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key, val = key.strip(), val.strip()
        if len(val) >= 2 and ((val[0] == '"' and val[-1] == '"') or (val[0] == "'" and val[-1] == "'")):
            val = val[1:-1]
        if key:
            parsed[key] = val
    return parsed


def load_secrets() -> Dict[str, str]:
    """Load `config/secrets.cfg` if present, merged with environment variable overrides."""
    cfg_path = os.environ.get("AS_SECRETS_PATH") or os.path.join(CONFIG_DIR, "secrets.cfg")
    data = parse_kv_file(cfg_path)
    # Environment variables always take precedence over file values
    env_keys = (
        "FLASK_SECRET_KEY",
        "SECRET_KEY",
        "MASTER_KEY",
        "INITIAL_ADMIN_USERNAME",
        "INITIAL_ADMIN_PASSWORD",
        "INITIAL_ADMIN_NAME",
        "INITIAL_ADMIN_EMAIL",
        "ADMIN_USERNAME",
        "ADMIN_PASSWORD",
        "ADMIN_NAME",
        "CODER_USERNAME",
        "CODER_PASSWORD",
        "CODER_NAME",
        "CODER_EMAIL",
        "BRUTEFORCE_MAX_ATTEMPTS",
        "BRUTEFORCE_LOCKOUT_SECONDS",
        "OTP_CHANNEL_MODE",
        "ALLOW_TEST_OTP",
        "TEST_OTP_CODE",
        "SMTP_HOST",
        "SMTP_PORT",
        "SMTP_USER",
        "SMTP_PASS",
        "SMTP_FROM",
        "SMTP_USE_TLS",
        "SMS_PROVIDER",
        "SMS_API_KEY",
        "SMS_SENDER_ID",
        "SMS_ROUTE",
        "TWILIO_ACCOUNT_SID",
        "TWILIO_AUTH_TOKEN",
        "TWILIO_FROM_NUMBER",
        "SMS_API_URL",
        "AS_DATA_ENCRYPTION_KEY",
        "AI_API_KEY",
        "AI_API_BASE_URL",
        "AI_MODEL",
    )
    for k in env_keys:
        val = os.environ.get(k)
        if val is not None and val.strip() != "":
            data[k] = val.strip()
    return data


def _load_institute_cfg_raw(path: str, example_path: Optional[str] = None) -> Dict[str, Any]:
    cfg: Dict[str, Any] = dict(DEFAULT_INSTITUTE_CONFIG)
    if example_path and os.path.isfile(example_path):
        cfg.update(parse_kv_file(example_path))
    if path and os.path.isfile(path):
        cfg.update(parse_kv_file(path))
    for bk in _BOOL_KEYS:
        cfg[bk] = str(cfg.get(bk, "false")).strip().lower() in ("1", "true", "yes", "on")

    cfg["CLASS_OPTIONS_LIST"] = [c.strip() for c in str(cfg.get("CLASS_OPTIONS", "")).split(",") if c.strip()]
    cfg["BATCH_OPTIONS_LIST"] = [b.strip() for b in str(cfg.get("BATCH_OPTIONS", "")).split(",") if b.strip()]
    cfg["STREAM_OPTIONS_LIST"] = [s.strip() for s in str(cfg.get("STREAM_OPTIONS", "")).split(",") if s.strip()]
    cfg["SUBJECT_OPTIONS_LIST"] = [s.strip() for s in str(cfg.get("SUBJECT_OPTIONS", "")).split(",") if s.strip()]
    cfg["COURSES_LIST"] = [c.strip() for c in str(cfg.get("COURSES_AND_EXAMS", "")).split(",") if c.strip()]
    cfg["HIGHLIGHTS_LIST"] = [h.strip() for h in str(cfg.get("PORTAL_HIGHLIGHTS", "")).split("|") if h.strip()]

    try:
        cfg["INACTIVITY_TIMEOUT_SEC"] = max(60, int(cfg.get("INACTIVITY_TIMEOUT_SEC", 600)))
    except (TypeError, ValueError):
        cfg["INACTIVITY_TIMEOUT_SEC"] = 600

    try:
        cfg["OTHER_DEVICE_LOGIN_WAIT_SEC"] = max(0, min(600, int(cfg.get("OTHER_DEVICE_LOGIN_WAIT_SEC", 120))))
    except (TypeError, ValueError):
        cfg["OTHER_DEVICE_LOGIN_WAIT_SEC"] = 120

    try:
        cfg["PASS_PERCENTAGE"] = max(1.0, min(100.0, float(cfg.get("PASS_PERCENTAGE", 33))))
    except (TypeError, ValueError):
        cfg["PASS_PERCENTAGE"] = 33.0

    try:
        cfg["ACADEMIC_SESSION_START_MONTH"] = max(1, min(12, int(cfg.get("ACADEMIC_SESSION_START_MONTH", 4))))
    except (TypeError, ValueError):
        cfg["ACADEMIC_SESSION_START_MONTH"] = 4

    layout_raw = str(cfg.get("CANDIDATE_RECEIPT_LAYOUT", "2")).strip().lower()
    if layout_raw in ("1", "1up"):
        cfg["CANDIDATE_RECEIPT_LAYOUT"] = "1up"
    elif layout_raw in ("3", "3up"):
        cfg["CANDIDATE_RECEIPT_LAYOUT"] = "3up"
    else:
        cfg["CANDIDATE_RECEIPT_LAYOUT"] = "2up"

    if not cfg.get("CURRENCY_PDF_PREFIX"):
        cfg["CURRENCY_PDF_PREFIX"] = cfg.get("CURRENCY_CODE") or "INR"
    return cfg


def get_institute_config() -> Dict[str, Any]:
    """
    Return hot-reloaded `config/institute.cfg` settings.
    If `config/institute.cfg` has not been created yet (fresh clone/first setup),
    falls back gracefully to `config/institute.example.cfg` + `DEFAULT_INSTITUTE_CONFIG`.
    """
    global _CFG_CACHE, _CFG_MTIME
    target = os.environ.get("AS_INSTITUTE_CFG_PATH") or os.path.join(CONFIG_DIR, "institute.cfg")
    example_path = os.path.join(CONFIG_DIR, "institute.example.cfg")
    with _CFG_LOCK:
        p = Path(target)
        pe = Path(example_path)
        try:
            mt = (
                target,
                p.stat().st_mtime if p.exists() else None,
                pe.stat().st_mtime if pe.exists() else None,
            )
        except OSError:
            mt = (target, None, None)
        if mt != _CFG_MTIME or not _CFG_CACHE:
            _CFG_CACHE = _load_institute_cfg_raw(target, example_path=example_path)
            _CFG_MTIME = mt
        return dict(_CFG_CACHE)


def get_config_setup_status() -> Dict[str, Any]:
    """Report whether private `config/institute.cfg` and `config/secrets.cfg` have been created."""
    inst_path = os.environ.get("AS_INSTITUTE_CFG_PATH") or os.path.join(CONFIG_DIR, "institute.cfg")
    sec_path = os.environ.get("AS_SECRETS_PATH") or os.path.join(CONFIG_DIR, "secrets.cfg")
    return {
        "institute_cfg_exists": os.path.isfile(inst_path),
        "secrets_cfg_exists": os.path.isfile(sec_path),
        "institute_cfg_path": "config/institute.cfg",
        "secrets_cfg_path": "config/secrets.cfg",
    }


def resolve_flask_secret_key() -> str:
    """Resolve Flask signing secret key from env/secrets.cfg; fail fast in production if missing."""
    sec = load_secrets()
    cand = (sec.get("FLASK_SECRET_KEY") or sec.get("SECRET_KEY") or "").strip()
    if cand and not cand.upper().startswith("CHANGE_THIS"):
        return cand
    if is_production_env():
        raise RuntimeError(
            "FLASK_SECRET_KEY must be explicitly configured via environment variable or config/secrets.cfg in production."
        )
    key_file = Path(BASE_DIR) / ".secret_key"
    if key_file.exists():
        saved = key_file.read_text(encoding="utf-8").strip()
        if saved:
            return saved
    generated = py_secrets.token_hex(32)
    try:
        fd = os.open(str(key_file), os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o600)
        try:
            os.write(fd, generated.encode("utf-8"))
        finally:
            os.close(fd)
    except FileExistsError:
        saved = key_file.read_text(encoding="utf-8").strip()
        if saved:
            return saved
    except OSError:
        pass
    return generated


_FORBIDDEN_PREDICTABLE_PASSWORDS = {
    "admin", "admin123", "admin@123", "password", "password123",
    "123456", "12345678", "developer", "developer@2026", "changeme",
    "root", "qwerty", "test1234",
}


def is_production_env() -> bool:
    """Detect production deployment environments (PythonAnywhere or explicit AS_ENV/FLASK_ENV)."""
    if os.environ.get("PYTHONANYWHERE_DOMAIN"):
        return True
    if os.environ.get("AS_ENV", "").strip().lower() in ("prod", "production"):
        return True
    if os.environ.get("FLASK_ENV", "").strip().lower() in ("prod", "production"):
        return True
    return False


def get_bootstrap_credentials() -> Dict[str, Any]:
    """
    Read initial bootstrap credentials for ONE-TIME fresh DB seeding.
    Security policy:
      - NEVER uses predictable default passwords (e.g. Admin@123 / Developer@2026).
      - In production (PythonAnywhere / AS_ENV=production), explicit strong passwords
        must be provided via environment variables or `config/secrets.cfg`, otherwise
        bootstrap refuses to seed weak/default credentials.
      - In non-production/local dev, if omitted, generates cryptographically random
        one-time passwords so fresh local setups still work safely without predictable defaults.
    """
    sec = load_secrets()
    inst = get_institute_config()
    in_prod = is_production_env()

    def _clean(val: str, fallback: str = "") -> str:
        s = (val or "").strip()
        if not s or s.upper().startswith("CHANGE_THIS"):
            return fallback
        return s

    admin_user = _clean(sec.get("INITIAL_ADMIN_USERNAME") or sec.get("ADMIN_USERNAME", ""), "principal_admin")
    raw_admin_pw = _clean(sec.get("INITIAL_ADMIN_PASSWORD") or sec.get("ADMIN_PASSWORD", ""), "")
    coder_user = _clean(sec.get("CODER_USERNAME", ""), "portal_developer")
    raw_coder_pw = _clean(sec.get("CODER_PASSWORD", ""), "")

    if in_prod:
        if not raw_admin_pw or len(raw_admin_pw) < 10 or raw_admin_pw.lower() in _FORBIDDEN_PREDICTABLE_PASSWORDS:
            raise RuntimeError(
                "Insecure production bootstrap blocked: set a strong INITIAL_ADMIN_PASSWORD "
                "(>= 10 characters, non-predictable) in environment variables or config/secrets.cfg."
            )
        if not raw_coder_pw or len(raw_coder_pw) < 10 or raw_coder_pw.lower() in _FORBIDDEN_PREDICTABLE_PASSWORDS:
            raise RuntimeError(
                "Insecure production bootstrap blocked: set a strong CODER_PASSWORD "
                "(>= 10 characters, non-predictable) in environment variables or config/secrets.cfg."
            )

    generated_admin_pw = False
    if not raw_admin_pw or raw_admin_pw.lower() in _FORBIDDEN_PREDICTABLE_PASSWORDS:
        raw_admin_pw = py_secrets.token_urlsafe(15)
        generated_admin_pw = True

    generated_coder_pw = False
    if not raw_coder_pw or raw_coder_pw.lower() in _FORBIDDEN_PREDICTABLE_PASSWORDS:
        raw_coder_pw = py_secrets.token_urlsafe(15)
        generated_coder_pw = True

    return {
        "admin_username": admin_user,
        "admin_password": raw_admin_pw,
        "admin_name": _clean(sec.get("INITIAL_ADMIN_NAME") or sec.get("ADMIN_NAME", ""), "Institute Administrator"),
        "admin_email": (sec.get("INITIAL_ADMIN_EMAIL") or inst.get("INSTITUTE_EMAIL") or "").strip(),
        "coder_username": coder_user,
        "coder_password": raw_coder_pw,
        "coder_name": _clean(sec.get("CODER_NAME", ""), "Adarsh Sahani (Developer)"),
        "coder_email": (sec.get("CODER_EMAIL") or "").strip(),
        "generated_admin_password": generated_admin_pw,
        "generated_coder_password": generated_coder_pw,
    }


def now_in_timezone(tz_name: Optional[str] = None) -> datetime:
    """Return current datetime in the institute's configured IANA timezone."""
    tz_str = (tz_name or get_institute_config().get("TIMEZONE") or "UTC").strip()
    try:
        return datetime.now(ZoneInfo(tz_str)).replace(tzinfo=None)
    except Exception:
        return datetime.now()


def get_default_academic_session(now: Optional[datetime] = None, start_month: Optional[int] = None) -> str:
    """Compute academic session string (e.g. '2026-27') using configured start month."""
    dt = now or now_in_timezone()
    sm = start_month if start_month is not None else int(get_institute_config().get("ACADEMIC_SESSION_START_MONTH", 4))
    sm = max(1, min(12, sm))
    start_year = dt.year if dt.month >= sm else (dt.year - 1)
    return f"{start_year}-{str(start_year + 1)[-2:]}"


def get_default_module_flags() -> Dict[str, bool]:
    """Return default module flags from `config/institute.cfg`."""
    cfg = get_institute_config()
    return {m["key"]: bool(cfg.get(m["cfg_key"], True)) for m in MODULE_DEFINITIONS}


def parse_csv_options(raw: Any) -> List[str]:
    """Split comma/newline-separated options, trim, and deduplicate case-insensitively."""
    if isinstance(raw, (list, tuple)):
        parts = [str(x).strip() for x in raw]
    else:
        txt = str(raw or "").replace("\r", ",").replace("\n", ",")
        parts = [p.strip() for p in txt.split(",")]
    seen = set()
    out: List[str] = []
    for p in parts:
        if not p:
            continue
        k = p.lower()
        if k in seen:
            continue
        seen.add(k)
        out.append(p)
    return out


def get_configured_class_options(
    settings: Optional[Dict[str, Any]] = None,
    cfg: Optional[Dict[str, Any]] = None,
) -> List[str]:
    """Return ONLY the Admin-configured class options (DB `institute_settings` overrides `institute.cfg`)."""
    st = settings or {}
    if "class_options" in st and str(st.get("class_options") or "").strip():
        return parse_csv_options(st.get("class_options"))
    c = cfg or get_institute_config()
    return parse_csv_options(c.get("CLASS_OPTIONS_LIST") or c.get("CLASS_OPTIONS") or "")


def get_configured_batch_options(
    settings: Optional[Dict[str, Any]] = None,
    cfg: Optional[Dict[str, Any]] = None,
) -> List[str]:
    """Return ONLY the Admin-configured batch options (DB `institute_settings` overrides `institute.cfg`)."""
    st = settings or {}
    if "batch_options" in st and str(st.get("batch_options") or "").strip():
        return parse_csv_options(st.get("batch_options"))
    c = cfg or get_institute_config()
    return parse_csv_options(c.get("BATCH_OPTIONS_LIST") or c.get("BATCH_OPTIONS") or "")


def validate_configured_class_batch(
    school_class: str,
    batch: str,
    *,
    settings: Optional[Dict[str, Any]] = None,
    cfg: Optional[Dict[str, Any]] = None,
    require_class: bool = False,
    require_batch: bool = False,
    existing_class: str = "",
    existing_batch: str = "",
) -> Tuple[str, str, Optional[str]]:
    """
    Validate submitted class & batch strictly against Admin's configured lists.
    Returns `(canonical_class, canonical_batch, error_message)`.
    Preserves an unchanged `existing_class`/`existing_batch` when editing legacy records.
    """
    st = settings or {}
    c = cfg or get_institute_config()
    allowed_classes = get_configured_class_options(st, c)
    allowed_batches = get_configured_batch_options(st, c)
    cls_map = {x.lower(): x for x in allowed_classes}
    bch_map = {x.lower(): x for x in allowed_batches}
    cls_lbl = str(c.get("CLASS_LABEL") or "Class")
    grp_lbl = str(c.get("GROUP_LABEL") or "Batch")

    sc = (school_class or "").strip()
    sb = (batch or "").strip()

    if sc:
        if sc.lower() in cls_map:
            sc = cls_map[sc.lower()]
        elif existing_class and sc.lower() == existing_class.strip().lower():
            sc = existing_class.strip()
        elif allowed_classes:
            return sc, sb, f"Invalid {cls_lbl} '{sc}'. Allowed {cls_lbl} options: {', '.join(allowed_classes)}."
    elif require_class and allowed_classes:
        return sc, sb, f"Please select a configured {cls_lbl} ({', '.join(allowed_classes)})."

    if sb:
        if sb.lower() in bch_map:
            sb = bch_map[sb.lower()]
        elif existing_batch and sb.lower() == existing_batch.strip().lower():
            sb = existing_batch.strip()
        elif allowed_batches:
            return sc, sb, f"Invalid {grp_lbl} '{sb}'. Allowed {grp_lbl} options: {', '.join(allowed_batches)}."
    elif require_batch and allowed_batches:
        return sc, sb, f"Please select a configured {grp_lbl} ({', '.join(allowed_batches)})."

    return sc, sb, None


def build_effective_cfg(
    cfg: Optional[Dict[str, Any]],
    settings: Optional[Dict[str, Any]],
    lang: str = "en",
) -> Tuple[Dict[str, Any], List[str], List[str]]:
    """
    Merge DB `institute_settings` over `config/institute.cfg` and optionally overlay
    bilingual Hindi/Hinglish coaching details when `lang == 'hi'`.
    """
    eff = dict(cfg or get_institute_config())
    st = settings or {}
    overlay_map = (
        ("institute_name", "INSTITUTE_NAME"),
        ("institute_name_hi", "INSTITUTE_NAME_HI"),
        ("institute_full_name", "INSTITUTE_FULL_NAME"),
        ("institute_full_name_hi", "INSTITUTE_FULL_NAME_HI"),
        ("institute_tagline", "INSTITUTE_TAGLINE"),
        ("institute_tagline_hi", "INSTITUTE_TAGLINE_HI"),
        ("institute_address", "INSTITUTE_ADDRESS"),
        ("institute_address_hi", "INSTITUTE_ADDRESS_HI"),
        ("institute_phone", "INSTITUTE_PHONE"),
        ("institute_email", "INSTITUTE_EMAIL"),
        ("institute_website", "INSTITUTE_WEBSITE"),
        ("about_text", "ABOUT_TEXT"),
        ("about_text_hi", "ABOUT_TEXT_HI"),
        ("courses_and_exams", "COURSES_AND_EXAMS"),
        ("courses_and_exams_hi", "COURSES_AND_EXAMS_HI"),
        ("portal_highlights", "PORTAL_HIGHLIGHTS"),
        ("portal_highlights_hi", "PORTAL_HIGHLIGHTS_HI"),
        ("currency_symbol", "CURRENCY_SYMBOL"),
    )
    for db_k, cfg_k in overlay_map:
        val = st.get(db_k)
        if val is not None and str(val).strip() != "":
            eff[cfg_k] = str(val).strip()

    # Apply uploaded Institute Logo (from Setup Wizard / Admin Profile) when file exists under app/static/
    raw_logo_rel = str(st.get("institute_logo_path") or "").strip().lstrip("/").replace("\\", "/")
    if not raw_logo_rel and str(st.get("institute_logo_file") or "").strip():
        raw_logo_rel = f"uploads/{os.path.basename(str(st['institute_logo_file']).strip())}"
    if raw_logo_rel:
        static_root = os.path.realpath(os.path.join(BASE_DIR, "app", "static"))
        cand_logo = os.path.realpath(os.path.join(static_root, raw_logo_rel))
        if (cand_logo == static_root or cand_logo.startswith(static_root + os.sep)) and os.path.isfile(cand_logo):
            eff["LOGO_PATH"] = raw_logo_rel

    eff_classes = get_configured_class_options(st, eff)
    eff_batches = get_configured_batch_options(st, eff)
    eff["CLASS_OPTIONS_LIST"] = eff_classes
    eff["BATCH_OPTIONS_LIST"] = eff_batches
    eff["CLASS_OPTIONS"] = ", ".join(eff_classes)
    eff["BATCH_OPTIONS"] = ", ".join(eff_batches)
    eff["COURSES_LIST"] = parse_csv_options(eff.get("COURSES_AND_EXAMS", ""))
    eff["HIGHLIGHTS_LIST"] = [h.strip() for h in str(eff.get("PORTAL_HIGHLIGHTS", "")).split("|") if h.strip()]

    # Strip stale example/template placeholders so live pages never show fake .example domains or "My Institute"
    real_name = str(eff.get("INSTITUTE_NAME") or "").strip()
    for ekey in ("INSTITUTE_EMAIL", "SUPPORT_EMAIL"):
        if str(eff.get(ekey) or "").strip().lower().endswith(".example"):
            eff[ekey] = ""
    if ".example" in str(eff.get("INSTITUTE_WEBSITE") or "").strip().lower():
        eff["INSTITUTE_WEBSITE"] = ""
    if real_name and real_name.lower() != "my institute" and "My Institute" in str(eff.get("ABOUT_TEXT") or ""):
        eff["ABOUT_TEXT"] = str(eff["ABOUT_TEXT"]).replace("My Institute", real_name)

    # Preserve English originals for Admin editing forms
    for base_k in (
        "INSTITUTE_NAME",
        "INSTITUTE_FULL_NAME",
        "INSTITUTE_TAGLINE",
        "INSTITUTE_ADDRESS",
        "ABOUT_TEXT",
        "COURSES_AND_EXAMS",
        "PORTAL_HIGHLIGHTS",
    ):
        eff[f"{base_k}_EN"] = str(eff.get(base_k) or "")

    # Overlay Hindi/Hinglish text when active language is `hi`
    if str(lang or "en").strip().lower()[:2] == "hi":
        for base_k in (
            "INSTITUTE_NAME",
            "INSTITUTE_FULL_NAME",
            "INSTITUTE_TAGLINE",
            "INSTITUTE_ADDRESS",
            "ABOUT_TEXT",
            "COURSES_AND_EXAMS",
            "PORTAL_HIGHLIGHTS",
        ):
            hi_val = str(eff.get(f"{base_k}_HI") or "").strip()
            if hi_val:
                eff[base_k] = hi_val
        if str(eff.get("COURSES_AND_EXAMS_HI") or "").strip():
            eff["COURSES_LIST"] = parse_csv_options(eff["COURSES_AND_EXAMS_HI"])
        if str(eff.get("PORTAL_HIGHLIGHTS_HI") or "").strip():
            eff["HIGHLIGHTS_LIST"] = [h.strip() for h in str(eff["PORTAL_HIGHLIGHTS_HI"]).split("|") if h.strip()]

    return eff, eff_classes, eff_batches


def resolve_existing_media(fname: Any, base_dir: Optional[str] = None) -> str:
    """Return sanitized filename ONLY if the file physically exists in `base_dir`, else `''` (prevents 404s)."""
    raw = os.path.basename(str(fname or "").strip())
    if not raw:
        return ""
    target_dir = base_dir or PHOTOS_DIR
    cand = os.path.join(target_dir, raw)
    return raw if os.path.isfile(cand) else ""


def get_admin_filter_class_options(conn: Any, settings: Optional[Dict[str, Any]] = None) -> List[str]:
    """Union of Admin-configured classes + distinct active classes present in `students` table (for Admin filters)."""
    base = list(get_configured_class_options(settings))
    seen = {c.strip().lower() for c in base if c.strip()}
    try:
        rows = conn.execute(
            "SELECT DISTINCT TRIM(school_class) AS sc FROM students WHERE TRIM(COALESCE(school_class, '')) != '' ORDER BY sc ASC"
        ).fetchall()
        for r in rows:
            sc = str(r[0] or "").strip()
            if sc and sc.lower() not in seen:
                seen.add(sc.lower())
                base.append(sc)
    except Exception:
        pass
    return base
