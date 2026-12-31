"""
Coaching Management Portal — Notifications & OTP Service (`app/services/notifications/service.py`)
Supports:
  - Strict 6-digit SQLite-backed HMAC-SHA256 OTP generation & verification
  - Temporary 10-minute OTP TTL with automatic pruning of expired records
  - Latest-OTP-only invalidation (dispatching a new OTP immediately invalidates older ones)
  - SMTP Email OTP delivery
  - Optional SMS OTP delivery (Fast2SMS, Twilio, Custom HTTPS Webhook)
  - Explicit Test OTP mode (6-digit code, never revealed in responses/UI)
"""

from __future__ import annotations

import base64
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
from app.core.encryption_service import generate_otp_salt, hash_otp_hmac
from app.database.schema import get_db_connection, get_setting

OTP_TTL_SECONDS = 600  # Strictly temporary: 10 minutes only


def _hash_otp(code: str, salt: str = "", scope: str = "otp", identifier: str = "") -> str:
    if not salt:
        raise ValueError("OTP salt is required for HMAC-SHA256 hashing.")
    return hash_otp_hmac(code, salt, scope, identifier)


def _mask_target(ident: str) -> str:
    s = (ident or "").strip()
    if "@" in s:
        name, domain = s.split("@", 1)
        return f"{name[:2]}***@{domain}" if len(name) > 2 else f"***@{domain}"
    if len(s) >= 4:
        return f"***{s[-4:]}"
    return "***"


def _log_otp_event(message: str) -> None:
    try:
        from app.core.audit.service import log_app
        log_app(message)
    except Exception:
        pass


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


def _resolve_test_otp_config(sec: Dict[str, str], mode: str = "") -> Tuple[bool, str]:
    """
    Resolve explicit 6-digit Test OTP mode.
    Active ONLY when:
      - `ALLOW_TEST_OTP` is truthy AND a valid exact 6-digit `TEST_OTP_CODE` is configured, AND
      - either the environment is non-production OR `OTP_CHANNEL_MODE` is explicitly set to `test`.
    SECURITY: Never reveals the test OTP code in any response or UI message.
    """
    raw_allow = os.environ.get("ALLOW_TEST_OTP")
    if raw_allow is None:
        raw_allow = sec.get("ALLOW_TEST_OTP", "false")
    allow_test = str(raw_allow).strip().lower() in ("1", "true", "yes", "on")
    if not allow_test:
        return False, ""

    configured_mode = (mode or sec.get("OTP_CHANNEL_MODE") or "").strip().lower()
    in_prod = os.environ.get("AS_ENV", "development").strip().lower() == "production"
    if in_prod and configured_mode != "test":
        return False, ""

    raw_code = os.environ.get("TEST_OTP_CODE")
    if raw_code is None:
        raw_code = sec.get("TEST_OTP_CODE") or ""
    test_code = str(raw_code).strip()
    if test_code.isdigit() and len(test_code) == 6:
        return True, test_code
    return False, ""


def _send_email_otp(sec: Dict[str, str], inst_name: str, ident: str, code: str) -> Tuple[bool, str]:
    import ssl
    try:
        msg = MIMEText(
            f"Your {inst_name} verification code is: {code}\n"
            "Valid for 10 minutes. If a newer code is requested, this code becomes invalid."
        )
        msg["Subject"] = _safe_header(f"{inst_name} — Verification OTP")
        msg["From"] = _safe_header(sec.get("SMTP_FROM") or sec["SMTP_USER"])
        msg["To"] = _safe_header(ident)
        port = int(sec.get("SMTP_PORT", "587") or 587)
        host = sec.get("SMTP_HOST", "smtp.gmail.com")
        tls_ctx = ssl.create_default_context()
        if port == 465:
            with smtplib.SMTP_SSL(host, port, timeout=10, context=tls_ctx) as smtp:
                smtp.login(sec["SMTP_USER"], sec["SMTP_PASS"])
                smtp.send_message(msg)
        else:
            with smtplib.SMTP(host, port, timeout=10) as smtp:
                if str(sec.get("SMTP_USE_TLS", "true")).lower() in ("1", "true", "yes"):
                    smtp.starttls(context=tls_ctx)
                smtp.login(sec["SMTP_USER"], sec["SMTP_PASS"])
                smtp.send_message(msg)
        return True, "A 6-digit verification OTP has been sent to your registered email (valid for 10 minutes)."
    except Exception:
        return False, "Verification code generated. Check your email or contact administration if not received."


def _send_sms_otp(sec: Dict[str, str], inst_name: str, ident: str, code: str) -> Tuple[bool, str]:
    sms_text = format_sms_message(code, inst_name)
    provider = (sec.get("SMS_PROVIDER") or "fast2sms").strip().lower()
    try:
        if provider == "twilio" and sec.get("TWILIO_ACCOUNT_SID") and sec.get("TWILIO_AUTH_TOKEN") and sec.get("TWILIO_FROM_NUMBER"):
            sid = sec["TWILIO_ACCOUNT_SID"].strip()
            tok = sec["TWILIO_AUTH_TOKEN"].strip()
            from_num = sec["TWILIO_FROM_NUMBER"].strip()
            to_num = ident if ident.startswith("+") else f"+{''.join(ch for ch in ident if ch.isdigit())}"
            api_url = f"https://api.twilio.com/2010-04-01/Accounts/{urllib.parse.quote(sid, safe='')}/Messages.json"
            form_data = urllib.parse.urlencode({"To": to_num, "From": from_num, "Body": sms_text}).encode("utf-8")
            auth_b64 = base64.b64encode(f"{sid}:{tok}".encode("utf-8")).decode("ascii")
            req = urllib.request.Request(
                api_url,
                data=form_data,
                headers={"Authorization": f"Basic {auth_b64}", "Content-Type": "application/x-www-form-urlencoded"},
                method="POST",
            )
            with _NO_REDIRECT_OPENER.open(req, timeout=10) as resp:  # nosec B310
                resp.read(4096)
            return True, "A 6-digit verification OTP has been sent via SMS (valid for 10 minutes)."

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
                headers = {"Content-Type": "application/json"}
                if sec.get("SMS_API_KEY"):
                    headers["Authorization"] = f"Bearer {sec['SMS_API_KEY']}"
                req = urllib.request.Request(raw_url, data=payload, headers=headers, method="POST")
            with _NO_REDIRECT_OPENER.open(req, timeout=8) as resp:  # nosec B310
                resp.read(4096)
            return True, "A 6-digit verification OTP has been sent to your registered mobile number (valid for 10 minutes)."

        if provider == "fast2sms" and sec.get("SMS_API_KEY"):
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
            return True, "A 6-digit verification OTP has been sent via SMS (valid for 10 minutes)."
    except Exception:
        return False, "Verification code generated. Check your mobile SMS or contact administration if not received."
    return False, "SMS OTP provider is not configured. Please contact administration."


def issue_otp(scope: str, identifier: str, channel: Optional[str] = None) -> Dict[str, Any]:
    """
    Generate, hash-store temporarily (10 minutes) in SQLite, and dispatch a 6-digit OTP.
    - Immediately purges expired OTP records (> 10 minutes old).
    - Immediately replaces any older OTP for `(scope, identifier)` so ONLY the latest OTP works.
    - SECURITY GUARANTEE: Never returns or reveals any OTP code, test code, or test hint
      in API responses, UI messages, or permanent logs.
    """
    sec = load_secrets()
    cfg = get_institute_config()
    mode = (channel or sec.get("OTP_CHANNEL_MODE") or get_setting("otp_channel_mode", "email")).strip().lower()
    allow_test, test_code = _resolve_test_otp_config(sec, mode=mode)

    if mode == "test" and allow_test and len(test_code) == 6:
        code = test_code
    else:
        code = f"{py_secrets.randbelow(900000) + 100000}"

    now_ts = time.time()
    expires_ts = now_ts + OTP_TTL_SECONDS
    now_str = now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")
    ident = (identifier or "").strip().lower()

    salt = generate_otp_salt()
    conn = get_db_connection()
    try:
        # Purge all expired temporary OTP records (> 10 min) and replace any prior OTP for this target
        conn.execute("DELETE FROM otp_codes WHERE expires_ts <= ?", (now_ts,))
        conn.execute("DELETE FROM otp_codes WHERE scope = ? AND identifier = ?", (scope, ident))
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
    delivery_note = "A 6-digit verification code has been generated (valid for 10 minutes). Contact administration if delivery is not configured."
    inst_name = cfg.get("INSTITUTE_NAME") or "Coaching Management Portal"

    if mode == "test" and allow_test:
        delivered = True
        delivery_note = "Verification OTP issued in configured test mode (valid for 10 minutes)."
    elif mode == "both":
        email_ok = False
        sms_ok = False
        if "@" in ident and sec.get("SMTP_USER") and sec.get("SMTP_PASS"):
            email_ok, delivery_note = _send_email_otp(sec, inst_name, ident, code)
        if sec.get("SMS_API_KEY") or sec.get("TWILIO_ACCOUNT_SID") or sec.get("SMS_API_URL"):
            sms_ok, sms_note = _send_sms_otp(sec, inst_name, ident, code)
            if sms_ok and not email_ok:
                delivery_note = sms_note
        delivered = bool(email_ok or sms_ok)
        if email_ok and sms_ok:
            delivery_note = "A 6-digit verification OTP has been sent via email and SMS (valid for 10 minutes)."
    elif mode == "email" and "@" in ident and sec.get("SMTP_USER") and sec.get("SMTP_PASS"):
        delivered, delivery_note = _send_email_otp(sec, inst_name, ident, code)
    elif mode in ("sms", "mobile") and (sec.get("SMS_API_KEY") or sec.get("TWILIO_ACCOUNT_SID") or sec.get("SMS_API_URL")):
        delivered, delivery_note = _send_sms_otp(sec, inst_name, ident, code)
    elif allow_test:
        delivered = True
        delivery_note = "Verification OTP issued in configured test mode (valid for 10 minutes)."
    else:
        delivered = False
        delivery_note = "OTP delivery provider is not configured. Please contact administration."

    _log_otp_event(
        f"[OTP] Dispatched temporary 10-min OTP scope={scope} channel={mode} target={_mask_target(ident)} delivered={delivered}"
    )

    return {
        "delivered": delivered,
        "channel": mode if mode != "test" else "otp",
        "message": delivery_note,
    }


def verify_otp(scope: str, identifier: str, submitted_code: str) -> Tuple[bool, str]:
    """
    Strictly verify submitted 6-digit numeric OTP against the LATEST unexpired (< 10 min)
    SQLite `otp_codes` record. Expired OTPs are purged automatically; consumed OTPs are deleted.
    """
    code = (submitted_code or "").strip()
    if not code:
        return False, "Verification OTP is required and cannot be left blank."
    if not code.isdigit() or len(code) != 6:
        return False, "Please enter a valid 6-digit numeric OTP code."

    ident = (identifier or "").strip().lower()
    now_ts = time.time()
    conn = get_db_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        # Purge expired temporary OTP records (> 10 min)
        conn.execute("DELETE FROM otp_codes WHERE expires_ts <= ?", (now_ts,))
        row = conn.execute(
            "SELECT * FROM otp_codes WHERE scope = ? AND identifier = ? AND consumed = 0 ORDER BY id DESC LIMIT 1",
            (scope, ident),
        ).fetchone()
        if not row:
            conn.commit()
            return False, "OTP not found, expired (10-min limit), or already used. Please request a new code."
        if now_ts > float(row["expires_ts"]):
            conn.execute("DELETE FROM otp_codes WHERE id = ?", (row["id"],))
            conn.commit()
            return False, "OTP has expired (10-minute limit). Please request a new code."
        if int(row["attempts"]) >= 5:
            conn.execute("DELETE FROM otp_codes WHERE id = ?", (row["id"],))
            conn.commit()
            return False, "Too many invalid OTP attempts. Please request a new code."

        sec = load_secrets()
        row_channel = str(row["channel"] or "") if "channel" in row.keys() else ""
        allow_test, test_code = _resolve_test_otp_config(sec, mode=row_channel)
        row_salt = str(row["code_salt"] or "") if "code_salt" in row.keys() else ""
        if not row_salt:
            conn.execute("DELETE FROM otp_codes WHERE id = ?", (row["id"],))
            conn.commit()
            return False, "OTP format is invalid or expired. Please request a new code."

        matches_stored = hmac.compare_digest(str(row["code_hash"] or ""), _hash_otp(code, row_salt, scope, ident))
        matches_test = bool(allow_test and len(test_code) == 6 and hmac.compare_digest(code, test_code))
        if matches_stored or matches_test:
            cur = conn.execute(
                "DELETE FROM otp_codes WHERE id = ? AND consumed = 0 AND attempts < 5",
                (row["id"],),
            )
            conn.commit()
            if cur.rowcount != 1:
                return False, "OTP was already consumed or locked. Please request a new code."
            return True, "OTP verified successfully."

        conn.execute("UPDATE otp_codes SET attempts = attempts + 1 WHERE id = ? AND consumed = 0", (row["id"],))
        conn.commit()
        return False, "Invalid OTP code. Please check the latest code and try again."
    finally:
        conn.close()
