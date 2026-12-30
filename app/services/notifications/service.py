"""
Coaching Management Portal — Notifications & OTP Service (`app/services/notifications/service.py`)
Supports:
  - SQLite-backed HMAC-SHA256 OTP generation & verification
  - SMTP Email OTP delivery
  - Optional HTTP/Fast2SMS OTP delivery
"""

from __future__ import annotations

import hmac
import json
import os
import secrets as py_secrets
import smtplib
import time
import urllib.parse
import urllib.request
from email.mime.text import MIMEText
from typing import Any, Dict, Optional, Tuple

from app.config.settings import get_institute_config, load_secrets, now_in_timezone
from app.database.schema import get_db_connection, get_setting


from app.core.encryption_service import generate_otp_salt, hash_otp_hmac


def _hash_otp(code: str, salt: str = "", scope: str = "otp", identifier: str = "") -> str:
    if not salt:
        raise ValueError("OTP salt is required for HMAC-SHA256 hashing.")
    return hash_otp_hmac(code, salt, scope, identifier)


def _is_safe_outbound_https_url(raw_url: str) -> bool:
    """Prevent SSRF: allow ONLY https:// public hostnames resolving to global IPs."""
    import ipaddress
    import socket
    from urllib.parse import urlsplit
    parsed = urlsplit((raw_url or "").strip())
    if parsed.scheme.lower() != "https" or not parsed.hostname:
        return False
    host = parsed.hostname.lower()
    if host in ("localhost", "127.0.0.1", "::1", "169.254.169.254"):
        return False
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_global
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host, parsed.port or 443, type=socket.SOCK_STREAM)
        if not infos:
            return False
        for info in infos:
            ip = ipaddress.ip_address(info[4][0])
            if not ip.is_global:
                return False
        return True
    except Exception:
        return False


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> None:
        return None


_NO_REDIRECT_OPENER = urllib.request.build_opener(_NoRedirectHandler())


def _safe_header(val: str) -> str:
    s = str(val or "").strip()
    if "\r" in s or "\n" in s or "\x00" in s:
        raise ValueError("Invalid control character in email header.")
    return s


def format_sms_message(otp_code: str, institute_name: str) -> str:
    """Format plain verification SMS payload."""
    return f"{institute_name}: Your verification OTP is {otp_code}. Valid for 10 minutes."


def _resolve_test_otp_config(sec: Dict[str, str]) -> Tuple[bool, str]:
    """
    Allow test OTP ONLY in non-production environments (never when AS_ENV=production).
    Reads from env vars or secrets.cfg so local QA can safely exercise OTP recovery flows.
    """
    if os.environ.get("AS_ENV", "development").strip().lower() == "production":
        return False, ""
    raw_allow = os.environ.get("ALLOW_TEST_OTP")
    if raw_allow is None:
        raw_allow = sec.get("ALLOW_TEST_OTP", "false")
    allow_test = str(raw_allow).strip().lower() in ("1", "true", "yes", "on")
    raw_code = os.environ.get("TEST_OTP_CODE")
    if raw_code is None:
        raw_code = sec.get("TEST_OTP_CODE") or ""
    test_code = "".join(ch for ch in str(raw_code) if ch.isdigit())
    if allow_test and len(test_code) == 6:
        return True, test_code
    return False, ""


def issue_otp(scope: str, identifier: str, channel: Optional[str] = None) -> Dict[str, Any]:
    """
    Generate, hash-store in SQLite, and dispatch a 6-digit OTP via configured channel.
    SECURITY GUARANTEE: Never returns or reveals any OTP code, test code, or test hint
    in API responses or UI messages.
    """
    sec = load_secrets()
    cfg = get_institute_config()
    mode = (channel or sec.get("OTP_CHANNEL_MODE") or get_setting("otp_channel_mode", "email")).strip().lower()
    allow_test, test_code = _resolve_test_otp_config(sec)

    if mode == "test" and allow_test and len(test_code) == 6:
        code = test_code
    else:
        code = f"{py_secrets.randbelow(900000) + 100000}"

    expires_ts = time.time() + 600
    now_str = now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")
    ident = (identifier or "").strip().lower()

    salt = generate_otp_salt()
    conn = get_db_connection()
    try:
        conn.execute(
            "UPDATE otp_codes SET consumed = 1 WHERE scope = ? AND identifier = ? AND consumed = 0",
            (scope, ident),
        )
        conn.execute(
            """
            INSERT INTO otp_codes (scope, identifier, code_hash, code_salt, channel, expires_ts, attempts, consumed, created_at)
            VALUES (?, ?, ?, ?, ?, ?, 0, 0, ?)
            """,
            (scope, ident, _hash_otp(code, salt, scope, ident), salt, mode, expires_ts, now_str),
        )
        conn.commit()
    finally:
        conn.close()

    delivered = False
    delivery_note = "A 6-digit verification code has been generated. Contact administration if delivery is not configured."
    inst_name = cfg.get("INSTITUTE_NAME") or "My Institute"

    if mode in ("email", "both") and "@" in ident and sec.get("SMTP_USER") and sec.get("SMTP_PASS"):
        import ssl
        try:
            msg = MIMEText(f"Your {inst_name} verification code is: {code}\nValid for 10 minutes. Do not share this code.")
            msg["Subject"] = _safe_header(f"{inst_name} — Verification OTP")
            msg["From"] = _safe_header(sec.get("SMTP_FROM") or sec["SMTP_USER"])
            msg["To"] = _safe_header(ident)
            port = int(sec.get("SMTP_PORT", "587") or 587)
            tls_ctx = ssl.create_default_context()
            with smtplib.SMTP(sec.get("SMTP_HOST", "smtp.gmail.com"), port, timeout=10) as smtp:
                if str(sec.get("SMTP_USE_TLS", "true")).lower() in ("1", "true", "yes"):
                    smtp.starttls(context=tls_ctx)
                smtp.login(sec["SMTP_USER"], sec["SMTP_PASS"])
                smtp.send_message(msg)
            delivered = True
            delivery_note = "A 6-digit verification OTP has been sent to your registered email."
        except Exception:
            delivery_note = "Verification code generated. Check your email or contact administration if not received."

    elif mode in ("sms", "mobile", "both") and sec.get("SMS_API_KEY"):
        sms_text = f"{inst_name}: Your verification OTP is {code}. Valid for 10 minutes."
        provider = (sec.get("SMS_PROVIDER") or "custom_http").strip().lower()
        try:
            if provider == "custom_http" and sec.get("SMS_API_URL"):
                raw_url = str(sec["SMS_API_URL"]).strip()
                if "{otp}" in raw_url or "{phone}" in raw_url:
                    url = raw_url.replace("{phone}", urllib.parse.quote(ident, safe="")).replace("{otp}", urllib.parse.quote(code, safe=""))
                    if not _is_safe_outbound_https_url(url):
                        raise ValueError("Blocked unsafe non-HTTPS or internal SMS API URL.")
                    req = urllib.request.Request(url, method="GET")
                else:
                    if not _is_safe_outbound_https_url(raw_url):
                        raise ValueError("Blocked unsafe non-HTTPS or internal SMS API URL.")
                    payload = json.dumps({"phone": ident, "otp": code, "message": sms_text}).encode("utf-8")
                    req = urllib.request.Request(
                        raw_url,
                        data=payload,
                        headers={"Authorization": f"Bearer {sec['SMS_API_KEY']}", "Content-Type": "application/json"},
                        method="POST",
                    )
                with _NO_REDIRECT_OPENER.open(req, timeout=8) as resp:  # nosec B310
                    resp.read(4096)
                delivered = True
                delivery_note = "A 6-digit verification OTP has been sent to your registered mobile number."
            elif provider == "fast2sms":
                payload = json.dumps({
                    "route": sec.get("SMS_ROUTE", "otp"),
                    "variables_values": code,
                    "numbers": "".join(ch for ch in ident if ch.isdigit())[-10:],
                    "message": sms_text,
                }).encode("utf-8")
                req = urllib.request.Request(
                    "https://www.fast2sms.com/dev/bulkV2",
                    data=payload,
                    headers={"authorization": sec["SMS_API_KEY"], "Content-Type": "application/json"},
                )
                with _NO_REDIRECT_OPENER.open(req, timeout=8) as resp:  # nosec B310
                    resp.read(4096)
                delivered = True
                delivery_note = "A 6-digit verification OTP has been sent via SMS."
        except Exception:
            delivery_note = "Verification code generated. Check your mobile SMS or contact administration if not received."
    elif allow_test:
        delivered = True
        delivery_note = "Verification OTP issued in non-production test mode."
    else:
        delivered = False
        delivery_note = "OTP delivery provider is not configured. Please contact administration."

    return {
        "delivered": delivered,
        "channel": mode if mode != "test" else "otp",
        "message": delivery_note,
    }


def verify_otp(scope: str, identifier: str, submitted_code: str) -> Tuple[bool, str]:
    """
    Strictly verify submitted 6-digit numeric OTP against SQLite `otp_codes` record.
    Never accepts blank/non-6-digit OTPs and never exposes test OTP hints.
    """
    code = (submitted_code or "").strip()
    if not code:
        return False, "Verification OTP is required and cannot be left blank."
    if not code.isdigit() or len(code) != 6:
        return False, "Please enter a valid 6-digit numeric OTP code."

    ident = (identifier or "").strip().lower()
    conn = get_db_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT * FROM otp_codes WHERE scope = ? AND identifier = ? AND consumed = 0 ORDER BY id DESC LIMIT 1",
            (scope, ident),
        ).fetchone()
        if not row:
            conn.rollback()
            return False, "OTP not found or already used. Please request a new code."
        if time.time() > float(row["expires_ts"]):
            conn.rollback()
            return False, "OTP has expired. Please request a new code."
        if int(row["attempts"]) >= 5:
            conn.rollback()
            return False, "Too many invalid OTP attempts. Please request a new code."
        sec = load_secrets()
        allow_test, test_code = _resolve_test_otp_config(sec)
        row_salt = str(row["code_salt"] or "") if "code_salt" in row.keys() else ""
        if not row_salt:
            conn.execute("UPDATE otp_codes SET consumed = 1 WHERE id = ?", (row["id"],))
            conn.commit()
            return False, "OTP format is invalid or expired. Please request a new code."
        matches_stored = hmac.compare_digest(str(row["code_hash"] or ""), _hash_otp(code, row_salt, scope, ident))
        matches_test = bool(allow_test and len(test_code) == 6 and hmac.compare_digest(code, test_code))
        if matches_stored or matches_test:
            cur = conn.execute(
                "UPDATE otp_codes SET consumed = 1 WHERE id = ? AND consumed = 0 AND attempts < 5",
                (row["id"],),
            )
            conn.commit()
            if cur.rowcount != 1:
                return False, "OTP was already consumed or locked. Please request a new code."
            return True, "OTP verified successfully."
        conn.execute("UPDATE otp_codes SET attempts = attempts + 1 WHERE id = ? AND consumed = 0", (row["id"],))
        conn.commit()
        return False, "Invalid OTP code. Please check and try again."
    finally:
        conn.close()
