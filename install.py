#!/usr/bin/env python3
"""
Coaching Management Portal — Universal Interactive Installer (`install.py`)

Single post-clone setup script for ANY hosting environment:
  - Local Computer (Windows / macOS / Linux)
  - PythonAnywhere (generates exact Web Tab & WSGI config)
  - Linux Server / VPS (Gunicorn + Nginx + systemd service unit)
  - Cloud PaaS / Docker (Render, Railway, Fly.io, generic WSGI)

Features:
  - Pure Python 3.10+ stdlib at bootstrap (offers automatic `requirements.txt` install).
  - Step-by-step interactive wizard with clear examples, validation, and Back (`b`)
    navigation across every section and OTP delivery sub-menu.
  - Strict 6-digit OTP configuration (Test OTP, Email SMTP, SMS Fast2SMS/Twilio/Custom HTTPS,
    Both, or Configure Later) with 10-minute temporary TTL & latest-OTP-only enforcement.
  - Final Review & Jump-to-Edit menu before writing `config/institute.cfg`,
    `config/secrets.cfg`, and `.env` (chmod 0600 on POSIX).
  - Initializes Main DB + Exam DB + `storage/exam_media/` cleanly with zero test data.
  - Re-runnable anytime via `python3 install.py --reconfigure` or `--check`.
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import re
import secrets
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

REQUIRED_MODULES: Tuple[str, ...] = (
    "flask",
    "werkzeug",
    "jinja2",
    "cryptography",
    "reportlab",
    "openpyxl",
    "tzdata",
    "pypdf",
)

_FORBIDDEN_PREDICTABLE_PASSWORDS = {
    "admin", "admin123", "admin@123", "password", "password123",
    "123456", "12345678", "developer", "developer@2026", "changeme",
    "root", "qwerty", "test1234",
}


class _GoBack(Exception):
    """Internal control-flow signal when the user types 'b' / 'back'."""


def _hr(title: str = "") -> None:
    line = "=" * 74
    if title:
        print(f"\n{line}\n  {title}\n{line}")
    else:
        print(line)


def _subhr(title: str) -> None:
    print(f"\n--- {title} ---")


def _is_back(raw: str) -> bool:
    return raw.strip().lower() in ("b", "back")


def _read_line(prompt_text: str, *, secret: bool = False) -> str:
    if secret and sys.stdin.isatty():
        return getpass.getpass(prompt_text)
    return input(prompt_text)


def _mask_secret(val: str) -> str:
    s = str(val or "").strip()
    if not s:
        return "(not set)"
    if len(s) <= 6:
        return "*" * len(s)
    return f"{'*' * 8}{s[-4:]}"


def _ask(
    label: str,
    *,
    default: str = "",
    example: str = "",
    required: bool = False,
    secret: bool = False,
    allow_back: bool = True,
    validator: Optional[Any] = None,
) -> str:
    """Interactive prompt with example hint, default display, validation, and Back (`b`) support."""
    while True:
        hint_parts: List[str] = []
        if example:
            hint_parts.append(f"e.g. {example}")
        if default:
            hint_parts.append(f"default: {_mask_secret(default) if secret else default}")
        if allow_back:
            hint_parts.append("b=back")
        hint = f" ({' | '.join(hint_parts)})" if hint_parts else ""
        raw = _read_line(f"  {label}{hint}: ", secret=secret).strip()

        if allow_back and _is_back(raw):
            raise _GoBack()
        val = raw if raw != "" else default
        if required and not val:
            print("    ✗ This field is required. Please enter a value (or type 'b' to go back).")
            continue
        if validator is not None:
            err = validator(val)
            if err:
                print(f"    ✗ {err}")
                continue
        return val


def _ask_bool(
    label: str,
    *,
    default: bool = True,
    allow_back: bool = True,
) -> bool:
    hint_yn = "Y/n" if default else "y/N"
    back_hint = " | b=back" if allow_back else ""
    while True:
        raw = _read_line(f"  {label} [{hint_yn}{back_hint}]: ").strip().lower()
        if allow_back and _is_back(raw):
            raise _GoBack()
        if raw == "":
            return default
        if raw in ("y", "yes", "1", "true"):
            return True
        if raw in ("n", "no", "0", "false"):
            return False
        print("    ✗ Please enter 'y' or 'n' (or 'b' to go back).")


def _ask_choice(
    title: str,
    options: List[Tuple[str, str]],
    *,
    default_idx: int = 1,
    allow_back: bool = True,
) -> str:
    """Display numbered menu and return selected option key."""
    print(f"\n  {title}:")
    for idx, (_key, label) in enumerate(options, start=1):
        marker = " (default)" if idx == default_idx else ""
        print(f"    {idx}. {label}{marker}")
    if allow_back:
        print("    b. ← Go Back")
    while True:
        raw = _read_line(f"  Select [1-{len(options)}] (default {default_idx}): ").strip().lower()
        if allow_back and _is_back(raw):
            raise _GoBack()
        if raw == "":
            return options[default_idx - 1][0]
        if raw.isdigit():
            n = int(raw)
            if 1 <= n <= len(options):
                return options[n - 1][0]
        for key, _label in options:
            if raw == key.lower():
                return key
        print(f"    ✗ Invalid selection. Enter a number 1–{len(options)}" + (" or 'b' to go back." if allow_back else "."))


def _validate_password(pw: str, min_len: int) -> str:
    s = (pw or "").strip()
    if not s:
        return f"Password cannot be blank (minimum {min_len} characters required)."
    if len(s) < min_len:
        return f"Password must be at least {min_len} characters (got {len(s)})."
    if s.lower() in _FORBIDDEN_PREDICTABLE_PASSWORDS:
        return "Password is too common/predictable. Please choose a stronger passphrase."
    return ""


def _validate_six_digit_otp(val: str) -> str:
    s = str(val or "").strip()
    if not s.isdigit() or len(s) != 6:
        return (
            "Invalid OTP: please enter an exact 6-digit numeric OTP (e.g. 123456). "
            "No letters or other lengths allowed (or type 'b' to choose another OTP method)."
        )
    return ""


def _validate_int_range(min_v: int, max_v: int, name: str):
    def _check(val: str) -> str:
        s = str(val or "").strip()
        if not s.isdigit():
            return f"{name} must be a whole number between {min_v} and {max_v}."
        n = int(s)
        if not (min_v <= n <= max_v):
            return f"{name} must be between {min_v} and {max_v}."
        return ""
    return _check


def _validate_https_url(val: str) -> str:
    s = str(val or "").strip()
    if not s.lower().startswith("https://"):
        return "URL must start with https:// (required for secure outbound SMS webhooks)."
    return ""


def _prompt_password_interactive(
    label: str,
    min_len: int,
    *,
    allow_blank_auto: bool = False,
    allow_back: bool = True,
) -> Tuple[str, bool]:
    while True:
        hint_parts = [f"min {min_len} chars"]
        if allow_blank_auto:
            hint_parts.append("Enter=auto-generate strong password")
        if allow_back:
            hint_parts.append("b=back")
        raw = _read_line(f"  {label} ({' | '.join(hint_parts)}): ", secret=True).strip()
        if allow_back and _is_back(raw):
            raise _GoBack()
        if not raw and allow_blank_auto:
            return secrets.token_urlsafe(14), True
        err = _validate_password(raw, min_len)
        if err:
            print(f"    ✗ {err}")
            continue
        if sys.stdin.isatty():
            confirm = _read_line(f"  Confirm {label}: ", secret=True).strip()
            if allow_back and _is_back(confirm):
                raise _GoBack()
            if confirm != raw:
                print("    ✗ Passwords do not match. Please try again.")
                continue
        return raw, False


def _parse_kv_file(path: Path) -> Dict[str, str]:
    parsed: Dict[str, str] = {}
    if not path.is_file():
        return parsed
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith(("#", ";", "[")) or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip()
        if len(v) >= 2 and ((v[0] == '"' and v[-1] == '"') or (v[0] == "'" and v[-1] == "'")):
            v = v[1:-1]
        if k:
            parsed[k] = v
    return parsed


def _write_private_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, content.encode("utf-8"))
    finally:
        os.close(fd)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _set_cfg_kv(text: str, key: str, value: str) -> str:
    safe_val = str(value).replace("\r", "").replace("\n", "").replace("\x00", "")
    pat = re.compile(rf"^{re.escape(key)}=.*$", re.M)
    replacement = f"{key}={safe_val}"
    if pat.search(text):
        return pat.sub(lambda _m: replacement, text, count=1)
    return text.rstrip("\n") + "\n" + replacement + "\n"


def _write_cfg_from_template(example_path: Path, dest_path: Path, overrides: Dict[str, str]) -> None:
    content = example_path.read_text(encoding="utf-8") if example_path.is_file() else ""
    for k, v in overrides.items():
        content = _set_cfg_kv(content, k, v)
    _write_private_text(dest_path, content)


def _detect_default_hosting() -> str:
    if os.environ.get("PYTHONANYWHERE_DOMAIN") or os.environ.get("PYTHONANYWHERE_SITE"):
        return "pythonanywhere"
    if os.path.isfile("/.dockerenv") or os.environ.get("RENDER") or os.environ.get("RAILWAY_ENVIRONMENT") or os.environ.get("FLY_APP_NAME"):
        return "cloud"
    if os.environ.get("AS_ENV", "").strip().lower() in ("prod", "production"):
        return "linux_vps"
    return "local"


def _detect_pa_username(target_root: Path) -> str:
    parts = target_root.parts
    if len(parts) >= 3 and parts[0] == "/" and parts[1] == "home":
        return parts[2]
    return os.environ.get("USER") or "<your-pythonanywhere-username>"


def check_dependencies() -> List[str]:
    missing: List[str] = []
    for mod in REQUIRED_MODULES:
        try:
            __import__(mod)
        except ImportError:
            missing.append(mod)
    return missing


def install_requirements(req_file: Path) -> int:
    in_venv = (sys.prefix != getattr(sys, "base_prefix", sys.prefix)) or bool(os.environ.get("VIRTUAL_ENV"))
    base_cmd = [sys.executable, "-m", "pip", "install"]
    if not in_venv:
        base_cmd.append("--user")
    cmd = base_cmd + ["-r", str(req_file)]
    print(f"\nInstalling Python packages from {req_file} ({'virtualenv' if in_venv else '--user'}) ...")
    rc = subprocess.call(cmd)
    if rc != 0 and not in_venv:
        print("Retrying with --break-system-packages for externally-managed Linux Python ...")
        rc = subprocess.call(base_cmd + ["--break-system-packages", "-r", str(req_file)])
    return rc


def _default_state(target_root: Path, args: argparse.Namespace) -> Dict[str, Any]:
    """Build initial configuration state from existing files (if reconfiguring), env vars, or defaults."""
    inst_existing = _parse_kv_file(target_root / "config" / "institute.cfg")
    sec_existing = _parse_kv_file(target_root / "config" / "secrets.cfg")
    env_existing = _parse_kv_file(target_root / ".env")

    def _get(cli_val: Any, *sources: Tuple[Dict[str, str], str], fallback: str = "") -> str:
        if cli_val not in (None, ""):
            return str(cli_val).strip()
        for src, key in sources:
            v = str(src.get(key) or "").strip()
            if v and not v.upper().startswith("CHANGE_THIS"):
                return v
        return fallback

    hosting = args.hosting or _detect_default_hosting()
    eff_env = args.env or _get("", (os.environ, "AS_ENV"), (env_existing, "AS_ENV"), fallback=("development" if hosting == "local" else "production"))

    allow_test_raw = _get("", (os.environ, "ALLOW_TEST_OTP"), (sec_existing, "ALLOW_TEST_OTP"), fallback="false")
    otp_mode_raw = _get(args.otp_mode, (os.environ, "OTP_CHANNEL_MODE"), (sec_existing, "OTP_CHANNEL_MODE"), fallback="email").lower()
    if str(allow_test_raw).lower() in ("1", "true", "yes") and otp_mode_raw == "test":
        otp_mode = "test"
    elif otp_mode_raw in ("email", "sms", "both", "none"):
        otp_mode = otp_mode_raw
    else:
        otp_mode = "email"

    return {
        # Section 1: Hosting & Runtime
        "hosting": hosting,
        "env": eff_env,
        "host": "127.0.0.1" if hosting == "local" else "0.0.0.0",
        "port": int(_get("", (os.environ, "PORT"), (env_existing, "PORT"), fallback=("5000" if hosting == "local" else "8000"))),
        "session_cookie_secure": (eff_env == "production"),

        # Section 2: Institute Identity & Localization
        "app_name": _get(args.app_name, (os.environ, "APP_NAME"), (inst_existing, "SUITE_NAME"), fallback="Coaching Management Portal"),
        "centre_name": _get(args.centre_name, (os.environ, "CENTRE_NAME"), (inst_existing, "INSTITUTE_NAME"), fallback="My Coaching Institute"),
        "centre_full_name": _get("", (inst_existing, "INSTITUTE_FULL_NAME"), fallback=""),
        "centre_code": _get(args.centre_code, (os.environ, "CENTRE_CODE"), fallback="MAIN").upper(),
        "branch_name": _get(args.branch_name, fallback="Main Campus"),
        "branch_code": _get(args.branch_code, fallback="HQ").upper(),
        "tagline": _get("", (inst_existing, "INSTITUTE_TAGLINE"), fallback="Excellence in Education, Transparency in Management"),
        "address": _get("", (inst_existing, "INSTITUTE_ADDRESS"), fallback=""),
        "phone": _get("", (inst_existing, "INSTITUTE_PHONE"), fallback=""),
        "email": _get(args.admin_email, (inst_existing, "INSTITUTE_EMAIL"), fallback=""),
        "website": _get("", (inst_existing, "INSTITUTE_WEBSITE"), fallback=""),
        "default_lang": _get(args.default_lang, (inst_existing, "DEFAULT_LANGUAGE"), (env_existing, "APP_DEFAULT_LANG"), fallback="en").lower(),
        "currency_symbol": _get("", (inst_existing, "CURRENCY_SYMBOL"), fallback="₹"),
        "currency_code": _get("", (inst_existing, "CURRENCY_CODE"), fallback="INR").upper(),
        "timezone": _get(args.timezone, (inst_existing, "TIMEZONE"), (env_existing, "APP_TIMEZONE"), fallback="Asia/Kolkata"),
        "academic_session": _get(args.academic_session, (env_existing, "DEFAULT_ACADEMIC_SESSION"), fallback="2026-27"),
        "class_options": _get("", (inst_existing, "CLASS_OPTIONS"), fallback="Class 8,Class 9,Class 10,Class 11,Class 12,Competitive"),
        "batch_options": _get("", (inst_existing, "BATCH_OPTIONS"), fallback="Morning,Afternoon,Evening"),
        "admission_prefix": _get(args.admission_prefix, (env_existing, "ADMISSION_PREFIX"), fallback="CMP").upper(),
        "admission_format": _get(args.admission_format, (env_existing, "ADMISSION_FORMAT"), fallback="{yy}{seq:03d}"),

        # Section 3: Security & Secrets
        "flask_secret_key": _get("", (os.environ, "FLASK_SECRET_KEY"), (sec_existing, "FLASK_SECRET_KEY"), fallback=""),
        "master_key": _get("", (os.environ, "MASTER_KEY"), (sec_existing, "MASTER_KEY"), fallback=""),
        "data_encryption_key": _get("", (os.environ, "AS_DATA_ENCRYPTION_KEY"), (sec_existing, "AS_DATA_ENCRYPTION_KEY"), (env_existing, "AS_DATA_ENCRYPTION_KEY"), fallback=""),
        "timeout_sec": int(_get(args.timeout_sec or "", (inst_existing, "INACTIVITY_TIMEOUT_SEC"), fallback="600")),
        "bruteforce_max_attempts": int(_get("", (sec_existing, "BRUTEFORCE_MAX_ATTEMPTS"), fallback="5")),
        "bruteforce_lockout_seconds": int(_get("", (sec_existing, "BRUTEFORCE_LOCKOUT_SECONDS"), fallback="900")),

        # Section 4: Initial Accounts
        "seed_admin_now": True,
        "admin_username": _get(args.admin_username, (os.environ, "INITIAL_ADMIN_USERNAME"), (sec_existing, "INITIAL_ADMIN_USERNAME"), fallback="admin"),
        "admin_name": _get("", (sec_existing, "INITIAL_ADMIN_NAME"), fallback="Institute Administrator"),
        "admin_email": _get(args.admin_email, (os.environ, "INITIAL_ADMIN_EMAIL"), (sec_existing, "INITIAL_ADMIN_EMAIL"), fallback=""),
        "admin_password": _get(args.admin_password, (os.environ, "INITIAL_ADMIN_PASSWORD"), fallback=""),
        "dev_username": _get(args.dev_username, (os.environ, "CODER_USERNAME"), (sec_existing, "CODER_USERNAME"), fallback="developer"),
        "dev_password": _get(args.dev_password, (os.environ, "CODER_PASSWORD"), fallback=""),
        "dev_was_generated": False,

        # Section 5: OTP Delivery
        "otp_mode": otp_mode,
        "allow_test_otp": otp_mode == "test",
        "test_otp_code": _get(args.test_otp, (os.environ, "TEST_OTP_CODE"), (sec_existing, "TEST_OTP_CODE"), fallback=""),
        "smtp_host": _get(args.smtp_host, (sec_existing, "SMTP_HOST"), fallback="smtp.gmail.com"),
        "smtp_port": int(_get(args.smtp_port or "", (sec_existing, "SMTP_PORT"), fallback="587")),
        "smtp_use_tls": str(_get("", (sec_existing, "SMTP_USE_TLS"), fallback="true")).lower() in ("1", "true", "yes"),
        "smtp_user": _get(args.smtp_user, (sec_existing, "SMTP_USER"), fallback=""),
        "smtp_pass": _get("", (os.environ, "SMTP_PASS"), (sec_existing, "SMTP_PASS"), fallback=""),
        "smtp_from": _get(args.smtp_from, (sec_existing, "SMTP_FROM"), fallback=""),
        "sms_provider": _get("", (sec_existing, "SMS_PROVIDER"), fallback="fast2sms").lower(),
        "sms_api_key": _get("", (sec_existing, "SMS_API_KEY"), fallback=""),
        "sms_sender_id": _get("", (sec_existing, "SMS_SENDER_ID"), fallback="CMPORT"),
        "sms_route": _get("", (sec_existing, "SMS_ROUTE"), fallback="otp"),
        "sms_api_url": _get("", (sec_existing, "SMS_API_URL"), fallback=""),
        "twilio_account_sid": _get("", (sec_existing, "TWILIO_ACCOUNT_SID"), fallback=""),
        "twilio_auth_token": _get("", (sec_existing, "TWILIO_AUTH_TOKEN"), fallback=""),
        "twilio_from_number": _get("", (sec_existing, "TWILIO_FROM_NUMBER"), fallback=""),
        "require_reg_otp": False,

        # Section 6: Storage, Modules & Optional AI
        "db_path": _get(args.db_path, (os.environ, "AS_DB_PATH"), (env_existing, "AS_DB_PATH"), fallback=str(target_root / "storage" / "as_institute.sqlite3")),
        "exam_db_path": _get(args.exam_db_path, (os.environ, "EXAM_DB_PATH"), (env_existing, "EXAM_DB_PATH"), fallback=str(target_root / "storage" / "as_exams.sqlite3")),
        "exam_media_dir": _get("", (os.environ, "EXAM_MEDIA_DIR"), (env_existing, "EXAM_MEDIA_DIR"), fallback=str(target_root / "storage" / "exam_media")),
        "enable_mock_tests": not args.disable_mock_tests,
        "enable_ai_assistant": not args.disable_ai_assistant,
        "ai_provider": "none",
        "ai_api_key": _get(args.ai_api_key, (os.environ, "AI_API_KEY"), (sec_existing, "AI_API_KEY"), fallback=""),
        "ai_api_base_url": _get("", (os.environ, "AI_API_BASE_URL"), (sec_existing, "AI_API_BASE_URL"), fallback=""),
        "ai_model": _get("", (os.environ, "AI_MODEL"), (sec_existing, "AI_MODEL"), fallback=""),
    }


# ---------------------------------------------------------------------------
# Interactive Wizard Sections (every section supports 'b' to step backward!)
# ---------------------------------------------------------------------------

def _section_1_hosting(st: Dict[str, Any], *, allow_back: bool) -> None:
    _subhr("Section 1 / 6 — Hosting Platform & Runtime")
    hosting_opts = [
        ("local", "Local Computer (Windows / macOS / Linux — http://127.0.0.1:5000)"),
        ("pythonanywhere", "PythonAnywhere Cloud Hosting (WSGI, no virtualenv required)"),
        ("linux_vps", "Linux Server / VPS (Ubuntu/Debian + Gunicorn + Nginx/systemd)"),
        ("cloud", "Docker / Cloud PaaS (Render, Railway, Fly.io, Generic WSGI)"),
    ]
    def_idx = next((i for i, (k, _) in enumerate(hosting_opts, 1) if k == st["hosting"]), 1)

    step = 0
    while step < 3:
        try:
            if step == 0:
                st["hosting"] = _ask_choice("Where are you deploying this portal?", hosting_opts, default_idx=def_idx, allow_back=allow_back)
                if st["hosting"] == "local":
                    st["env"] = "development"
                    st["host"] = "127.0.0.1"
                    st["port"] = 5000
                    st["session_cookie_secure"] = False
                else:
                    st["env"] = "production"
                    st["host"] = "0.0.0.0"
                    st["port"] = 8000 if st["hosting"] != "pythonanywhere" else 5000
                    st["session_cookie_secure"] = True
                step += 1
            elif step == 1:
                env_opts = [
                    ("production", "Production (HTTPS cookies, strong >= 10-char passwords)"),
                    ("development", "Development (Local HTTP, >= 8-char passwords)"),
                ]
                e_idx = 1 if st["env"] == "production" else 2
                st["env"] = _ask_choice("Application environment mode", env_opts, default_idx=e_idx, allow_back=True)
                st["session_cookie_secure"] = (st["env"] == "production")
                step += 1
            elif step == 2:
                if st["hosting"] == "pythonanywhere":
                    step += 1
                else:
                    st["host"] = _ask("Bind host", default=st["host"], example="127.0.0.1 or 0.0.0.0")
                    st["port"] = int(_ask("Listen port", default=str(st["port"]), example="5000 or 8000", validator=_validate_int_range(1, 65535, "Port")))
                    step += 1
        except _GoBack:
            if step == 0:
                raise
            step -= 1


def _section_2_institute(st: Dict[str, Any]) -> None:
    _subhr("Section 2 / 6 — Institute Identity, Branding & Localization")
    steps: List[Tuple[str, Any]] = [
        ("app_name", lambda: _ask("Portal Suite Name", default=st["app_name"], example="Coaching Management Portal", required=True)),
        ("centre_name", lambda: _ask("Institute Short Name", default=st["centre_name"], example="Bright Future Academy", required=True)),
        ("centre_full_name", lambda: _ask("Institute Full Official Name", default=st["centre_full_name"] or st["centre_name"], example="Bright Future Coaching Institute", required=True)),
        ("tagline", lambda: _ask("Institute Tagline / Motto", default=st["tagline"], example="Excellence in Education")),
        ("address", lambda: _ask("Campus Address", default=st["address"], example="12 Station Road, Patna, Bihar")),
        ("phone", lambda: _ask("Official Helpline Phone", default=st["phone"], example="+91-98765-43210")),
        ("email", lambda: _ask("Official Public Email", default=st["email"], example="office@brightfuture.in")),
        ("website", lambda: _ask("Official Website URL (optional)", default=st["website"], example="https://brightfuture.in")),
        ("default_lang", lambda: _ask_choice("Default Portal Language", [("en", "English"), ("hi", "Hindi / Hinglish")], default_idx=(1 if st["default_lang"] != "hi" else 2))),
        ("currency_symbol", lambda: _ask("Currency Symbol", default=st["currency_symbol"], example="₹ or $ or £", required=True)),
        ("currency_code", lambda: _ask("Currency ISO Code (3 letters)", default=st["currency_code"], example="INR or USD or GBP", required=True).upper()),
        ("timezone", lambda: _ask("IANA Timezone", default=st["timezone"], example="Asia/Kolkata, UTC, America/New_York", required=True)),
        ("academic_session", lambda: _ask("Academic Session", default=st["academic_session"], example="2026-27", required=True)),
        ("class_options", lambda: _ask("Allowed Classes (comma-separated)", default=st["class_options"], example="Class 8, Class 9, Class 10, Class 11, Class 12", required=True)),
        ("batch_options", lambda: _ask("Allowed Batches (comma-separated)", default=st["batch_options"], example="Morning, Afternoon, Evening", required=True)),
        ("admission_prefix", lambda: _ask("Admission Number Prefix", default=st["admission_prefix"], example="BFA or ASI", required=True).upper()),
        ("admission_format", lambda: _ask("Admission Number Format", default=st["admission_format"], example="{yy}{seq:03d} -> 26001", required=True)),
    ]
    idx = 0
    while idx < len(steps):
        key, fn = steps[idx]
        try:
            st[key] = fn()
            idx += 1
        except _GoBack:
            if idx == 0:
                raise
            idx -= 1


def _section_3_security(st: Dict[str, Any]) -> None:
    _subhr("Section 3 / 6 — Security Keys & Session Policy")
    print("  Tip: Press Enter on any key below to auto-generate a strong cryptographic random key.")
    step = 0
    while step < 6:
        try:
            if step == 0:
                val = _ask("Flask Secret Key (leave blank to auto-generate)", default=st["flask_secret_key"], example="64-char random hex", secret=True)
                st["flask_secret_key"] = val or secrets.token_hex(32)
                step += 1
            elif step == 1:
                val = _ask("Emergency Master Key for /developer/logs (blank to auto-generate)", default=st["master_key"], example="48-char random hex", secret=True)
                st["master_key"] = val or secrets.token_hex(24)
                step += 1
            elif step == 2:
                val = _ask("Field Data Encryption Key (blank to auto-generate)", default=st["data_encryption_key"], example="64-char random hex", secret=True)
                st["data_encryption_key"] = val or secrets.token_hex(32)
                step += 1
            elif step == 3:
                st["timeout_sec"] = int(_ask("Web Inactivity Auto-Logout (seconds)", default=str(st["timeout_sec"]), example="600 = 10 minutes", validator=_validate_int_range(60, 86400, "Timeout")))
                step += 1
            elif step == 4:
                st["bruteforce_max_attempts"] = int(_ask("Max Wrong Login Attempts Before Lockout", default=str(st["bruteforce_max_attempts"]), example="5", validator=_validate_int_range(3, 50, "Max attempts")))
                step += 1
            elif step == 5:
                st["bruteforce_lockout_seconds"] = int(_ask("Lockout Duration (seconds)", default=str(st["bruteforce_lockout_seconds"]), example="900 = 15 minutes", validator=_validate_int_range(60, 86400, "Lockout duration")))
                step += 1
        except _GoBack:
            if step == 0:
                raise
            step -= 1


def _section_4_accounts(st: Dict[str, Any]) -> None:
    _subhr("Section 4 / 6 — Administrator & Developer Accounts")
    min_pw = 10 if st["env"] == "production" else 8
    print(f"  Password policy for {st['env']} mode: minimum {min_pw} characters (common passwords blocked).")
    step = 0
    while step < 7:
        try:
            if step == 0:
                st["seed_admin_now"] = _ask_bool(
                    "Create initial Admin account now? (Choose 'n' to use Web First-Run /setup wizard instead)",
                    default=st["seed_admin_now"],
                )
                step += 1
            elif step == 1:
                if not st["seed_admin_now"]:
                    step = 5
                else:
                    st["admin_username"] = _ask("Admin Username", default=st["admin_username"], example="principal or admin", required=True)
                    step += 1
            elif step == 2:
                st["admin_name"] = _ask("Admin Display Name", default=st["admin_name"] or f"{st['centre_name']} Admin", example="Dr. R. K. Sharma", required=True)
                step += 1
            elif step == 3:
                st["admin_email"] = _ask("Admin Email (for recovery OTPs)", default=st["admin_email"] or st["email"], example="admin@brightfuture.in")
                step += 1
            elif step == 4:
                pw, _ = _prompt_password_interactive("Admin Password", min_pw, allow_blank_auto=False)
                st["admin_password"] = pw
                step += 1
            elif step == 5:
                st["dev_username"] = _ask("Developer Console Username (/developer/login)", default=st["dev_username"], example="developer", required=True)
                step += 1
            elif step == 6:
                pw, was_gen = _prompt_password_interactive("Developer Console Password", min_pw, allow_blank_auto=True)
                st["dev_password"] = pw
                st["dev_was_generated"] = was_gen
                step += 1
        except _GoBack:
            if step == 0:
                raise
            if step == 5 and not st["seed_admin_now"]:
                step = 0
            else:
                step -= 1


def _configure_smtp_subflow(st: Dict[str, Any]) -> None:
    """Interactive SMTP sub-flow. Pressing 'b' at step 0 returns to OTP delivery selection."""
    presets = [
        ("gmail", "Gmail SMTP (smtp.gmail.com, port 587, STARTTLS — uses 16-char App Password)"),
        ("zoho", "Zoho Mail (smtp.zoho.in, port 587, STARTTLS)"),
        ("outlook", "Outlook / Office 365 (smtp.office365.com, port 587, STARTTLS)"),
        ("custom", "Custom SMTP Server"),
    ]
    step = 0
    while step < 7:
        try:
            if step == 0:
                pick = _ask_choice("Select Email SMTP Preset", presets, default_idx=1, allow_back=True)
                if pick == "gmail":
                    st["smtp_host"], st["smtp_port"], st["smtp_use_tls"] = "smtp.gmail.com", 587, True
                elif pick == "zoho":
                    st["smtp_host"], st["smtp_port"], st["smtp_use_tls"] = "smtp.zoho.in", 587, True
                elif pick == "outlook":
                    st["smtp_host"], st["smtp_port"], st["smtp_use_tls"] = "smtp.office365.com", 587, True
                step += 1
            elif step == 1:
                st["smtp_host"] = _ask("SMTP Hostname", default=st["smtp_host"], example="smtp.gmail.com", required=True)
                step += 1
            elif step == 2:
                st["smtp_port"] = int(_ask("SMTP Port", default=str(st["smtp_port"]), example="587 for TLS or 465 for SSL", validator=_validate_int_range(1, 65535, "SMTP Port")))
                step += 1
            elif step == 3:
                st["smtp_use_tls"] = _ask_bool("Enable STARTTLS?", default=(st["smtp_port"] != 465))
                step += 1
            elif step == 4:
                st["smtp_user"] = _ask("SMTP Login Email / Username", default=st["smtp_user"] or st["email"], example="alerts@brightfuture.in", required=True)
                step += 1
            elif step == 5:
                st["smtp_pass"] = _ask("SMTP Password / Gmail App Password", default=st["smtp_pass"], example="16-char app password", required=True, secret=True)
                step += 1
            elif step == 6:
                st["smtp_from"] = _ask("Sender 'From' Address", default=st["smtp_from"] or st["smtp_user"], example="no-reply@brightfuture.in", required=True)
                step += 1
        except _GoBack:
            if step == 0:
                raise
            step -= 1


def _configure_sms_subflow(st: Dict[str, Any]) -> None:
    """Interactive SMS Gateway sub-flow. Pressing 'b' at provider choice returns to OTP menu."""
    sms_opts = [
        ("fast2sms", "Fast2SMS (India — DLT / OTP Route)"),
        ("twilio", "Twilio Programmable SMS (Global)"),
        ("custom_http", "Custom HTTPS SMS Webhook (GET with {phone}/{otp} or POST JSON)"),
    ]
    while True:
        def_idx = next((i for i, (k, _) in enumerate(sms_opts, 1) if k == st["sms_provider"]), 1)
        provider = _ask_choice("Select SMS OTP Provider", sms_opts, default_idx=def_idx, allow_back=True)
        st["sms_provider"] = provider
        try:
            if provider == "fast2sms":
                s_step = 0
                while s_step < 3:
                    try:
                        if s_step == 0:
                            st["sms_api_key"] = _ask("Fast2SMS API Key", default=st["sms_api_key"], example="your-fast2sms-api-key", required=True, secret=True)
                            s_step += 1
                        elif s_step == 1:
                            st["sms_sender_id"] = _ask("Approved SMS Sender ID", default=st["sms_sender_id"], example="CMPORT", required=True)
                            s_step += 1
                        elif s_step == 2:
                            st["sms_route"] = _ask("Fast2SMS Route", default=st["sms_route"], example="otp or dlt", required=True)
                            s_step += 1
                    except _GoBack:
                        if s_step == 0:
                            raise
                        s_step -= 1
                return
            if provider == "twilio":
                s_step = 0
                while s_step < 3:
                    try:
                        if s_step == 0:
                            st["twilio_account_sid"] = _ask("Twilio Account SID", default=st["twilio_account_sid"], example="ACxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx", required=True)
                            s_step += 1
                        elif s_step == 1:
                            st["twilio_auth_token"] = _ask("Twilio Auth Token", default=st["twilio_auth_token"], example="twilio-auth-token", required=True, secret=True)
                            s_step += 1
                        elif s_step == 2:
                            st["twilio_from_number"] = _ask("Twilio From Number (E.164)", default=st["twilio_from_number"], example="+14155552671", required=True)
                            s_step += 1
                    except _GoBack:
                        if s_step == 0:
                            raise
                        s_step -= 1
                return
            # custom_http
            s_step = 0
            while s_step < 2:
                try:
                    if s_step == 0:
                        st["sms_api_url"] = _ask(
                            "Custom HTTPS SMS Webhook URL",
                            default=st["sms_api_url"],
                            example="https://api.example.com/sms?to={phone}&otp={otp}",
                            required=True,
                            validator=_validate_https_url,
                        )
                        s_step += 1
                    elif s_step == 1:
                        st["sms_api_key"] = _ask("Optional Bearer API Token (leave blank if URL has auth)", default=st["sms_api_key"], example="sk-sms-token", secret=True)
                        s_step += 1
                except _GoBack:
                    if s_step == 0:
                        raise
                    s_step -= 1
            return
        except _GoBack:
            # Return to SMS provider menu cleanly
            continue


def _section_5_otp(st: Dict[str, Any]) -> None:
    _subhr("Section 5 / 6 — OTP Delivery Configuration (6-Digit, 10-Min Temporary TTL)")
    print("  All OTPs are strictly 6 digits, valid for 10 minutes only, and dispatching")
    print("  a new OTP immediately invalidates any older OTP.")
    otp_opts = [
        ("test", "Test OTP Mode — Fixed 6-digit OTP (e.g. 123456) for testing / offline setup"),
        ("email", "Email OTP via SMTP (Gmail, Zoho, Outlook, or Custom SMTP)"),
        ("sms", "SMS OTP Gateway (Fast2SMS, Twilio, or Custom HTTPS Webhook)"),
        ("both", "Both Email (SMTP) + SMS Gateway"),
        ("none", "Disabled / Configure Later in Admin/Developer Settings"),
    ]

    while True:
        def_idx = next((i for i, (k, _) in enumerate(otp_opts, 1) if k == st["otp_mode"]), 2)
        mode = _ask_choice("Choose OTP Delivery Method", otp_opts, default_idx=def_idx, allow_back=True)
        try:
            if mode == "test":
                if st["env"] == "production":
                    print("    ! Note: Test OTP is intended for staging/setup before Email/SMS is configured.")
                    print("      The code is NEVER shown on the website, and you can switch to Email/SMS anytime via --reconfigure.")
                code = _ask(
                    "Enter fixed 6-digit Test OTP code",
                    default=st["test_otp_code"] if (len(st["test_otp_code"]) == 6 and st["test_otp_code"].isdigit()) else "",
                    example="123456",
                    required=True,
                    validator=_validate_six_digit_otp,
                )
                st["otp_mode"] = "test"
                st["allow_test_otp"] = True
                st["test_otp_code"] = code
            elif mode == "email":
                _configure_smtp_subflow(st)
                st["otp_mode"] = "email"
                st["allow_test_otp"] = False
                st["test_otp_code"] = ""
            elif mode == "sms":
                _configure_sms_subflow(st)
                st["otp_mode"] = "sms"
                st["allow_test_otp"] = False
                st["test_otp_code"] = ""
            elif mode == "both":
                sub_step = 0
                while sub_step < 2:
                    try:
                        if sub_step == 0:
                            print("\n  [Step A/2: Configure Email SMTP]")
                            _configure_smtp_subflow(st)
                            sub_step += 1
                        else:
                            print("\n  [Step B/2: Configure SMS Gateway]")
                            _configure_sms_subflow(st)
                            sub_step += 1
                    except _GoBack:
                        if sub_step == 0:
                            raise
                        sub_step -= 1
                st["otp_mode"] = "both"
                st["allow_test_otp"] = False
                st["test_otp_code"] = ""
            else:
                st["otp_mode"] = "email"
                st["allow_test_otp"] = False
                st["test_otp_code"] = ""
                st["smtp_user"] = ""
                st["smtp_pass"] = ""
                st["sms_api_key"] = ""
                st["twilio_account_sid"] = ""
                st["twilio_auth_token"] = ""
                st["sms_api_url"] = ""

            st["require_reg_otp"] = _ask_bool(
                "Require 6-digit OTP verification during public Student/Teacher self-registration?",
                default=st["require_reg_otp"],
            )
            return
        except _GoBack:
            # Return smoothly to OTP delivery menu so the user can pick another option!
            continue


def _section_6_storage_and_ai(st: Dict[str, Any]) -> None:
    _subhr("Section 6 / 6 — Databases, Exam Media Folder & Optional AI Copilot")
    ai_opts = [
        ("none", "Built-in Free Live GK Search + Math Engine Only (No API key needed)"),
        ("github", "GitHub Models (gpt-4o-mini)"),
        ("groq", "Groq Cloud (llama-3.1-8b-instant)"),
        ("gemini", "Google Gemini OpenAI-Compatible Endpoint"),
        ("custom", "Custom OpenAI-Compatible API Endpoint"),
    ]
    step = 0
    while step < 6:
        try:
            if step == 0:
                st["db_path"] = _ask("Main Portal SQLite DB Path", default=st["db_path"], example="storage/as_institute.sqlite3", required=True)
                step += 1
            elif step == 1:
                st["enable_mock_tests"] = _ask_bool("Enable Online CBT Mock Tests & Exam DB?", default=st["enable_mock_tests"])
                step += 1
            elif step == 2:
                if not st["enable_mock_tests"]:
                    step += 1
                else:
                    st["exam_db_path"] = _ask("Exam SQLite DB Path", default=st["exam_db_path"], example="storage/as_exams.sqlite3", required=True)
                    step += 1
            elif step == 3:
                if not st["enable_mock_tests"]:
                    step += 1
                else:
                    st["exam_media_dir"] = _ask("External Exam Media Directory (for JSON images/SVGs)", default=st["exam_media_dir"], example="storage/exam_media", required=True)
                    step += 1
            elif step == 4:
                st["enable_ai_assistant"] = _ask_bool("Enable VidyaAI Study & Portal Copilot?", default=st["enable_ai_assistant"])
                step += 1
            elif step == 5:
                if not st["enable_ai_assistant"]:
                    step += 1
                else:
                    def_idx = next((i for i, (k, _) in enumerate(ai_opts, 1) if k == st["ai_provider"]), 1)
                    pick = _ask_choice("Optional LLM Upgrade for VidyaAI", ai_opts, default_idx=def_idx, allow_back=True)
                    st["ai_provider"] = pick
                    if pick == "none":
                        st["ai_api_key"] = ""
                        st["ai_api_base_url"] = ""
                        st["ai_model"] = ""
                        step += 1
                    else:
                        if pick == "github":
                            st["ai_api_base_url"] = "https://models.inference.ai.azure.com/chat/completions"
                            st["ai_model"] = "gpt-4o-mini"
                        elif pick == "groq":
                            st["ai_api_base_url"] = "https://api.groq.com/openai/v1/chat/completions"
                            st["ai_model"] = "llama-3.1-8b-instant"
                        elif pick == "gemini":
                            st["ai_api_base_url"] = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
                            st["ai_model"] = "gemini-2.0-flash"
                        a_step = 0
                        while a_step < 3:
                            try:
                                if a_step == 0:
                                    st["ai_api_key"] = _ask("AI API Key", default=st["ai_api_key"], example="ghp_... or gsk_...", required=True, secret=True)
                                    a_step += 1
                                elif a_step == 1:
                                    st["ai_api_base_url"] = _ask("AI API Base URL", default=st["ai_api_base_url"], example="https://api.groq.com/openai/v1/chat/completions", required=True, validator=_validate_https_url)
                                    a_step += 1
                                elif a_step == 2:
                                    st["ai_model"] = _ask("AI Model Name", default=st["ai_model"], example="gpt-4o-mini or llama-3.1-8b-instant", required=True)
                                    a_step += 1
                            except _GoBack:
                                if a_step == 0:
                                    raise
                                a_step -= 1
                        step += 1
        except _GoBack:
            if step == 0:
                raise
            step -= 1


def _print_review_summary(st: Dict[str, Any]) -> None:
    _hr("Review Your Configuration")
    otp_desc = st["otp_mode"].upper()
    if st["otp_mode"] == "test":
        otp_desc = f"TEST OTP (6-digit code: {_mask_secret(st['test_otp_code'])}, 10-min temporary TTL)"
    elif st["otp_mode"] == "email":
        otp_desc = f"EMAIL SMTP ({st['smtp_host']}:{st['smtp_port']}, user={st['smtp_user'] or '(not configured)'})"
    elif st["otp_mode"] == "sms":
        otp_desc = f"SMS ({st['sms_provider']})"
    elif st["otp_mode"] == "both":
        otp_desc = f"EMAIL ({st['smtp_host']}) + SMS ({st['sms_provider']})"

    print(f"  [1] Hosting & Runtime : {st['hosting']} | env={st['env']} | bind={st['host']}:{st['port']} | secure_cookie={st['session_cookie_secure']}")
    print(f"  [2] Institute         : {st['centre_name']} ({st['centre_full_name'] or st['centre_name']})")
    print(f"                        : lang={st['default_lang']} | currency={st['currency_symbol']} ({st['currency_code']}) | tz={st['timezone']} | session={st['academic_session']}")
    print(f"                        : classes={st['class_options']}")
    print(f"                        : batches={st['batch_options']}")
    print(f"  [3] Security Keys     : FLASK_SECRET_KEY={_mask_secret(st['flask_secret_key'])} | MASTER_KEY={_mask_secret(st['master_key'])} | timeout={st['timeout_sec']}s")
    print(f"  [4] Accounts          : Admin={'seed now (' + st['admin_username'] + ')' if st['seed_admin_now'] else 'Web /setup wizard'} | Developer={st['dev_username']}")
    print(f"  [5] OTP Delivery      : {otp_desc} | reg_otp={'ON' if st['require_reg_otp'] else 'OFF'}")
    print(f"  [6] Storage & AI      : Main DB={st['db_path']}")
    print(f"                        : Exam DB={st['exam_db_path'] if st['enable_mock_tests'] else '(disabled)'} | Media={st['exam_media_dir']}")
    print(f"                        : AI Copilot={'ON (' + st['ai_provider'] + ')' if st['enable_ai_assistant'] else 'OFF'}")
    print("")


def _run_interactive_wizard(st: Dict[str, Any]) -> bool:
    _hr("Coaching Management Portal — Universal Interactive Setup")
    print("  Configure your portal for Local, PythonAnywhere, Linux VPS, or Cloud hosting.")
    print("  Press Enter to accept defaults, or type 'b' at any prompt to go back.")

    sections = [
        lambda: _section_1_hosting(st, allow_back=False),
        lambda: _section_2_institute(st),
        lambda: _section_3_security(st),
        lambda: _section_4_accounts(st),
        lambda: _section_5_otp(st),
        lambda: _section_6_storage_and_ai(st),
    ]

    sec_idx = 0
    while sec_idx < len(sections):
        try:
            sections[sec_idx]()
            sec_idx += 1
        except _GoBack:
            if sec_idx > 0:
                sec_idx -= 1

    # Interactive review & jump-to-edit loop
    while True:
        _print_review_summary(st)
        raw = _read_line("  Enter [1-6] to edit a section, 's' to Save & Install, or 'q' to Quit [s]: ").strip().lower()
        if raw in ("", "s", "save", "y", "yes"):
            return True
        if raw in ("q", "quit", "exit"):
            print("Installation cancelled. No files were modified.")
            return False
        if raw in ("1", "2", "3", "4", "5", "6"):
            try:
                sections[int(raw) - 1]()
            except _GoBack:
                pass
            continue
        print("  ✗ Enter a number 1–6 to edit, 's' to save & install, or 'q' to quit.")


def _build_env_file(st: Dict[str, Any]) -> str:
    lines = [
        "# Generated by install.py — DO NOT COMMIT THIS FILE",
        f"AS_ENV={st['env']}",
        f"HOST={st['host']}",
        f"PORT={st['port']}",
        f"FLASK_DEBUG={'1' if st['env'] == 'development' else '0'}",
        f"SESSION_COOKIE_SECURE={'1' if st['session_cookie_secure'] else '0'}",
        f"INACTIVITY_TIMEOUT_SEC={st['timeout_sec']}",
        "",
        f"FLASK_SECRET_KEY={st['flask_secret_key']}",
        f"MASTER_KEY={st['master_key']}",
        f"AS_DATA_ENCRYPTION_KEY={st['data_encryption_key']}",
        "",
        f"AS_DB_PATH={st['db_path']}",
        f"EXAM_DB_PATH={st['exam_db_path']}",
        f"EXAM_MEDIA_DIR={st['exam_media_dir']}",
        "",
        f"APP_DEFAULT_LANG={st['default_lang']}",
        f"APP_TIMEZONE={st['timezone']}",
        f"DEFAULT_ACADEMIC_SESSION={st['academic_session']}",
        f"ADMISSION_PREFIX={st['admission_prefix']}",
        f"ADMISSION_FORMAT={st['admission_format']}",
        "",
        f"OTP_CHANNEL_MODE={st['otp_mode']}",
        f"ALLOW_TEST_OTP={'true' if st['allow_test_otp'] else 'false'}",
    ]
    if st["allow_test_otp"] and st["test_otp_code"]:
        lines.append(f"TEST_OTP_CODE={st['test_otp_code']}")
    if st["ai_api_key"]:
        lines.append(f"AI_API_KEY={st['ai_api_key']}")
        lines.append(f"AI_API_BASE_URL={st['ai_api_base_url']}")
        lines.append(f"AI_MODEL={st['ai_model']}")
    return "\n".join(lines) + "\n"


def _print_hosting_guide(target_root: Path, st: Dict[str, Any]) -> None:
    proj = target_root.as_posix()
    static_dir = (target_root / "app" / "static").as_posix()
    py_ver = f"python{sys.version_info.major}.{sys.version_info.minor}"
    hosting = st["hosting"]

    _hr(f"NEXT STEPS — {hosting.upper()} DEPLOYMENT GUIDE")
    if hosting == "local":
        print("\n  Start the portal locally:")
        print(f"    cd {proj}")
        print("    python3 main.py   # (or: python main.py on Windows)")
        print(f"\n  Open in your browser: http://{st['host']}:{st['port']}")
    elif hosting == "pythonanywhere":
        pa_user = _detect_pa_username(target_root)
        print("\n  [1] PYTHONANYWHERE WEB TAB SETTINGS:")
        print(f"      Python version    : {py_ver}")
        print(f"      Source code       : {proj}")
        print(f"      Working directory : {proj}")
        print("      Static files URL  : /static/")
        print(f"      Static files path : {static_dir}")
        print("      Force HTTPS       : Enabled")
        print("\n  [2] WSGI CONFIGURATION FILE:")
        print("      import os, sys")
        print(f"      path = '{proj}'")
        print("      if path not in sys.path:")
        print("          sys.path.insert(0, path)")
        print("      os.environ['AS_ENV'] = 'production'")
        print("      from wsgi import application")
        print(f"\n  [3] Click 'Reload' in the Web tab and open: https://{pa_user}.pythonanywhere.com")
    elif hosting == "linux_vps":
        print("\n  [1] Install Gunicorn (if not installed):")
        print("      pip3 install gunicorn")
        print("\n  [2] Run with Gunicorn:")
        print(f"      cd {proj}")
        print(f"      gunicorn -w 2 -b {st['host']}:{st['port']} wsgi:application")
        print("\n  [3] Reverse proxy via Nginx / Caddy with HTTPS to the port above.")
    else:
        print("\n  Start command for Docker / Render / Railway / Fly.io:")
        print("      gunicorn -w 2 -b 0.0.0.0:${PORT:-8000} wsgi:application")
        print("  Mount persistent volume on: storage/ and config/")

    if st["seed_admin_now"]:
        print(f"\n  Admin Login     : username = {st['admin_username']}")
    else:
        print("\n  First-Time Admin: Open your portal URL -> /setup wizard opens automatically.")
    print(f"  Developer Login : username = {st['dev_username']}  (/developer/login)")
    print("  Reconfigure     : python3 install.py --reconfigure")
    print("=" * 74 + "\n")


def _run_check(target_root: Path) -> int:
    _hr("Coaching Management Portal — Environment & Config Check")
    missing = check_dependencies()
    print(f"  Python version       : {sys.version.split()[0]}")
    print(f"  Dependencies         : {'OK' if not missing else 'MISSING -> ' + ', '.join(missing)}")
    for rel in ("config/institute.cfg", "config/secrets.cfg", ".env", "storage/as_institute.sqlite3", "storage/as_exams.sqlite3", "storage/exam_media"):
        p = target_root / rel
        status = "OK" if p.exists() else "not created yet"
        print(f"  {rel:<28}: {status}")
    return 0 if not missing else 1


def run_install(args: argparse.Namespace) -> int:
    target_root = Path(args.target_dir).resolve() if args.target_dir else ROOT
    if args.check:
        return _run_check(target_root)

    lock_file = target_root / ".installed.lock"
    if lock_file.exists() and not (args.force_reinstall or args.reconfigure):
        print(f"Installation already completed ({lock_file}).")
        print("Run `python3 install.py --reconfigure` to edit configuration, or `--force-reinstall` to re-run.")
        return 0

    req_file = ROOT / "requirements.txt"
    if args.install_deps and req_file.is_file():
        rc = install_requirements(req_file)
        if rc != 0:
            print("ERROR: pip install failed. Install requirements manually and retry.")
            return rc

    missing = check_dependencies()
    if missing:
        if not args.non_interactive and req_file.is_file():
            print(f"\nMissing required Python packages: {', '.join(missing)}")
            if _ask_bool("Install missing packages from requirements.txt now?", default=True, allow_back=False):
                rc = install_requirements(req_file)
                if rc != 0:
                    print("ERROR: pip install failed. Please install packages manually and re-run install.py.")
                    return rc
                missing = check_dependencies()
        if missing:
            print(f"ERROR: Missing Python dependencies: {', '.join(missing)}")
            print("Run: pip3 install -r requirements.txt  (or: python3 install.py --install-deps)")
            return 1

    st = _default_state(target_root, args)

    if args.non_interactive:
        min_pw = 10 if st["env"] == "production" else 8
        st["flask_secret_key"] = st["flask_secret_key"] or secrets.token_hex(32)
        st["master_key"] = st["master_key"] or secrets.token_hex(24)
        st["data_encryption_key"] = st["data_encryption_key"] or secrets.token_hex(32)
        st["centre_full_name"] = st["centre_full_name"] or st["centre_name"]
        if not st["admin_password"]:
            print(f"ERROR: --admin-password (or INITIAL_ADMIN_PASSWORD) is required in --non-interactive mode (min {min_pw} chars).")
            return 1
        err_a = _validate_password(st["admin_password"], min_pw)
        if err_a:
            print(f"ERROR: Admin password invalid — {err_a}")
            return 1
        if not st["dev_password"]:
            st["dev_password"] = secrets.token_urlsafe(14)
            st["dev_was_generated"] = True
        else:
            err_d = _validate_password(st["dev_password"], min_pw)
            if err_d:
                print(f"ERROR: Developer password invalid — {err_d}")
                return 1
        if st["otp_mode"] == "test":
            err_otp = _validate_six_digit_otp(st["test_otp_code"])
            if err_otp:
                print(f"ERROR: {err_otp}")
                return 1
            st["allow_test_otp"] = True
    else:
        if not _run_interactive_wizard(st):
            return 0

    if st["default_lang"] not in ("en", "hi"):
        st["default_lang"] = "en"
    st["centre_full_name"] = st["centre_full_name"] or st["centre_name"]

    # Create and verify runtime directories
    storage_dir = target_root / "storage"
    exam_media_path = Path(st["exam_media_dir"])
    if not exam_media_path.is_absolute():
        exam_media_path = (target_root / exam_media_path).resolve()
        st["exam_media_dir"] = str(exam_media_path)

    for d in (
        storage_dir / "logs",
        storage_dir / "private_docs",
        storage_dir / "office_receipts",
        storage_dir / "private_photos",
        exam_media_path,
        target_root / "config",
        target_root / "app" / "static" / "uploads" / "photos",
    ):
        d.mkdir(parents=True, exist_ok=True)
        probe = d / ".write_check"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)

    # Write .secret_key, config/institute.cfg, config/secrets.cfg, and .env (all 0600)
    _write_private_text(target_root / ".secret_key", st["flask_secret_key"])

    inst_cfg_dest = target_root / "config" / "institute.cfg"
    _write_cfg_from_template(
        ROOT / "config" / "institute.example.cfg",
        inst_cfg_dest,
        {
            "SUITE_NAME": st["app_name"],
            "INSTITUTE_NAME": st["centre_name"],
            "INSTITUTE_FULL_NAME": st["centre_full_name"],
            "INSTITUTE_TAGLINE": st["tagline"],
            "INSTITUTE_ADDRESS": st["address"],
            "INSTITUTE_PHONE": st["phone"],
            "INSTITUTE_EMAIL": st["email"],
            "INSTITUTE_WEBSITE": st["website"],
            "DEFAULT_LANGUAGE": st["default_lang"],
            "CURRENCY_SYMBOL": st["currency_symbol"],
            "CURRENCY_CODE": st["currency_code"],
            "CURRENCY_PDF_PREFIX": st["currency_code"],
            "TIMEZONE": st["timezone"],
            "CLASS_OPTIONS": st["class_options"],
            "BATCH_OPTIONS": st["batch_options"],
            "INACTIVITY_TIMEOUT_SEC": str(st["timeout_sec"]),
            "SUPPORT_EMAIL": st["email"],
            "PRIVACY_CONTACT_NAME": f"Data Protection Officer, {st['centre_name']}",
        },
    )

    sec_overrides: Dict[str, str] = {
        "FLASK_SECRET_KEY": st["flask_secret_key"],
        "MASTER_KEY": st["master_key"],
        "AS_DATA_ENCRYPTION_KEY": st["data_encryption_key"],
        "INITIAL_ADMIN_USERNAME": st["admin_username"],
        "INITIAL_ADMIN_PASSWORD": st["admin_password"] if st["seed_admin_now"] else "",
        "INITIAL_ADMIN_NAME": st["admin_name"] or f"{st['centre_name']} Admin",
        "INITIAL_ADMIN_EMAIL": st["admin_email"] or st["email"],
        "CODER_USERNAME": st["dev_username"],
        "CODER_PASSWORD": st["dev_password"],
        "CODER_EMAIL": st["admin_email"] or st["email"],
        "BRUTEFORCE_MAX_ATTEMPTS": str(st["bruteforce_max_attempts"]),
        "BRUTEFORCE_LOCKOUT_SECONDS": str(st["bruteforce_lockout_seconds"]),
        "OTP_CHANNEL_MODE": st["otp_mode"],
        "ALLOW_TEST_OTP": "true" if st["allow_test_otp"] else "false",
        "TEST_OTP_CODE": st["test_otp_code"] if st["allow_test_otp"] else "",
        "SMTP_HOST": st["smtp_host"],
        "SMTP_PORT": str(st["smtp_port"]),
        "SMTP_USER": st["smtp_user"],
        "SMTP_PASS": st["smtp_pass"],
        "SMTP_FROM": st["smtp_from"] or st["smtp_user"],
        "SMTP_USE_TLS": "true" if st["smtp_use_tls"] else "false",
        "SMS_PROVIDER": st["sms_provider"],
        "SMS_API_KEY": st["sms_api_key"],
        "SMS_SENDER_ID": st["sms_sender_id"],
        "SMS_ROUTE": st["sms_route"],
        "SMS_API_URL": st["sms_api_url"],
        "TWILIO_ACCOUNT_SID": st["twilio_account_sid"],
        "TWILIO_AUTH_TOKEN": st["twilio_auth_token"],
        "TWILIO_FROM_NUMBER": st["twilio_from_number"],
    }
    if st["ai_api_key"]:
        sec_overrides["AI_API_KEY"] = st["ai_api_key"]
        sec_overrides["AI_API_BASE_URL"] = st["ai_api_base_url"]
        sec_overrides["AI_MODEL"] = st["ai_model"]

    sec_cfg_dest = target_root / "config" / "secrets.cfg"
    _write_cfg_from_template(ROOT / "config" / "secrets.example.cfg", sec_cfg_dest, sec_overrides)

    env_dest = target_root / ".env"
    _write_private_text(env_dest, _build_env_file(st))

    # Populate current process env so DB init & smoke check target the configured paths
    os.environ["AS_INSTITUTE_CFG_PATH"] = str(inst_cfg_dest)
    os.environ["AS_SECRETS_PATH"] = str(sec_cfg_dest)
    os.environ["AS_DB_PATH"] = st["db_path"]
    os.environ["EXAM_DB_PATH"] = st["exam_db_path"]
    os.environ["EXAM_MEDIA_DIR"] = st["exam_media_dir"]
    os.environ["FLASK_SECRET_KEY"] = st["flask_secret_key"]
    os.environ["MASTER_KEY"] = st["master_key"]
    os.environ["AS_DATA_ENCRYPTION_KEY"] = st["data_encryption_key"]
    os.environ["INITIAL_ADMIN_USERNAME"] = st["admin_username"]
    deferred_admin_tmp = False
    if st["seed_admin_now"] and st["admin_password"]:
        os.environ["INITIAL_ADMIN_PASSWORD"] = st["admin_password"]
    else:
        # Provide temporary strong value only during schema init, then leave admins empty so /setup opens
        os.environ["INITIAL_ADMIN_PASSWORD"] = secrets.token_urlsafe(18)
        deferred_admin_tmp = True
    os.environ["CODER_USERNAME"] = st["dev_username"]
    os.environ["CODER_PASSWORD"] = st["dev_password"]
    os.environ["AS_ENV"] = st["env"]
    os.environ["OTP_CHANNEL_MODE"] = st["otp_mode"]
    os.environ["ALLOW_TEST_OTP"] = "true" if st["allow_test_otp"] else "false"
    if st["allow_test_otp"] and st["test_otp_code"]:
        os.environ["TEST_OTP_CODE"] = st["test_otp_code"]

    from app.core.security import hash_password
    from app.database.schema import get_db_connection, init_db, set_setting
    from app.version import APP_VERSION

    init_db()
    conn = get_db_connection(st["db_path"])
    try:
        conn.execute(
            """
            UPDATE coaching_centres
            SET code = ?, name = ?, full_name = ?, default_lang = ?, timezone = ?,
                academic_session = ?, admission_prefix = ?, admission_format = ?
            WHERE id = 1
            """,
            (
                st["centre_code"],
                st["centre_name"],
                st["centre_full_name"],
                st["default_lang"],
                st["timezone"],
                st["academic_session"],
                st["admission_prefix"],
                st["admission_format"],
            ),
        )
        conn.execute("UPDATE branches SET code = ?, name = ? WHERE id = 1", (st["branch_code"], st["branch_name"]))

        if deferred_admin_tmp and not args.reconfigure:
            # Leave admins table empty (while keeping initial_admin_seeded=1) so Web /setup creates the first Admin
            conn.execute("DELETE FROM admins")
        elif st["seed_admin_now"] and st["admin_password"]:
            existing_admin = conn.execute("SELECT id FROM admins WHERE LOWER(username)=LOWER(?)", (st["admin_username"],)).fetchone()
            if not existing_admin:
                conn.execute(
                    "INSERT INTO admins (username, password_hash, full_name, email, tenant_id, branch_id) VALUES (?, ?, ?, ?, 1, 1)",
                    (st["admin_username"], hash_password(st["admin_password"]), st["admin_name"], st["admin_email"]),
                )
        existing_dev = conn.execute("SELECT id FROM developers WHERE LOWER(username)=LOWER(?)", (st["dev_username"],)).fetchone()
        if not existing_dev and st["dev_password"]:
            conn.execute(
                "INSERT INTO developers (username, password_hash, full_name, email) VALUES (?, ?, ?, ?)",
                (st["dev_username"], hash_password(st["dev_password"]), "Portal Developer", st["admin_email"] or st["email"]),
            )

        set_setting("default_language", st["default_lang"], updated_by="Installer", conn=conn)
        set_setting("academic_session", st["academic_session"], updated_by="Installer", conn=conn)
        set_setting("class_options", st["class_options"], updated_by="Installer", conn=conn)
        set_setting("batch_options", st["batch_options"], updated_by="Installer", conn=conn)
        set_setting("otp_channel_mode", st["otp_mode"], updated_by="Installer", conn=conn)
        set_setting("require_reg_otp", "1" if st["require_reg_otp"] else "0", updated_by="Installer", conn=conn)
        set_setting("app_version", APP_VERSION, updated_by="Installer", conn=conn)
        conn.commit()
    finally:
        conn.close()

    if st["enable_mock_tests"]:
        from exam_system.database.migrations import init_exam_db
        init_exam_db(st["exam_db_path"], seed_defaults=False)

    lock_payload = {
        "installed_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "version": APP_VERSION,
        "hosting": st["hosting"],
        "env": st["env"],
        "db_path": st["db_path"],
        "exam_db_path": st["exam_db_path"] if st["enable_mock_tests"] else "",
        "exam_media_dir": st["exam_media_dir"],
        "otp_mode": st["otp_mode"],
        "institute_cfg": str(inst_cfg_dest),
        "secrets_cfg": str(sec_cfg_dest),
        "dotenv": str(env_dest),
    }
    lock_file.write_text(json.dumps(lock_payload, indent=2), encoding="utf-8")

    wsgi_ok = False
    if target_root == ROOT:
        try:
            import importlib
            import wsgi as _wsgi_mod
            importlib.reload(_wsgi_mod)
            wsgi_ok = _wsgi_mod.application is not None
        except Exception as exc:
            print(f"WARNING: WSGI smoke check raised: {exc}")

    _hr(f"SUCCESS — {st['app_name']} v{APP_VERSION} Installed!")
    print(f"  config/institute.cfg : {inst_cfg_dest}")
    print(f"  config/secrets.cfg   : {sec_cfg_dest} (chmod 600)")
    print(f"  .env                 : {env_dest} (chmod 600)")
    print(f"  Main DB              : {st['db_path']}")
    print(f"  Exam DB              : {st['exam_db_path'] if st['enable_mock_tests'] else '(disabled)'}")
    print(f"  Exam Media Dir       : {st['exam_media_dir']}")
    print(f"  OTP Mode             : {st['otp_mode']} (strict 6-digit, 10-min temporary TTL)")
    if st["dev_was_generated"]:
        print(f"  Generated Dev Pass   : {st['dev_password']}  (save now — shown once!)")
    if target_root == ROOT:
        print(f"  WSGI smoke check     : {'PASS' if wsgi_ok else 'CHECK LOGS'}")

    _print_hosting_guide(target_root, st)
    return 0


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Universal interactive installer for Coaching Management Portal.")
    p.add_argument("--reconfigure", action="store_true", help="Re-open interactive wizard pre-filled with existing settings.")
    p.add_argument("--check", action="store_true", help="Verify Python version, dependencies, and config/DB status without modifying files.")
    p.add_argument("--non-interactive", action="store_true", help="Apply values from flags/env without prompts.")
    p.add_argument("--force-reinstall", action="store_true", help="Explicitly re-run even if .installed.lock exists.")
    p.add_argument("--install-deps", action="store_true", help="Run pip install -r requirements.txt automatically.")
    p.add_argument("--target-dir", default="", help="Optional target installation directory.")
    p.add_argument("--hosting", default="", choices=("", "local", "pythonanywhere", "linux_vps", "cloud"))
    p.add_argument("--env", default="", choices=("", "development", "production"))
    p.add_argument("--app-name", default="")
    p.add_argument("--centre-name", default="")
    p.add_argument("--centre-code", default="")
    p.add_argument("--branch-name", default="")
    p.add_argument("--branch-code", default="")
    p.add_argument("--admin-username", default="")
    p.add_argument("--admin-email", default="")
    p.add_argument("--admin-password", default="")
    p.add_argument("--dev-username", default="")
    p.add_argument("--dev-password", default="")
    p.add_argument("--db-path", default="")
    p.add_argument("--exam-db-path", default="")
    p.add_argument("--default-lang", default="")
    p.add_argument("--timezone", default="")
    p.add_argument("--academic-session", default="")
    p.add_argument("--admission-prefix", default="")
    p.add_argument("--admission-format", default="")
    p.add_argument("--timeout-sec", type=int, default=0)
    p.add_argument("--otp-mode", default="", choices=("", "test", "email", "sms", "both", "none"))
    p.add_argument("--test-otp", default="", help="Exact 6-digit numeric Test OTP code (when --otp-mode=test).")
    p.add_argument("--smtp-host", default="")
    p.add_argument("--smtp-port", type=int, default=0)
    p.add_argument("--smtp-user", default="")
    p.add_argument("--smtp-from", default="")
    p.add_argument("--ai-api-key", default="")
    p.add_argument("--disable-mock-tests", action="store_true")
    p.add_argument("--disable-ai-assistant", action="store_true")
    return p.parse_args()


if __name__ == "__main__":
    raise SystemExit(run_install(parse_args()))
