"""
AS Institute Portal — Cryptographic Primitives (`app/core/crypto.py`)

Provides:
  - Authenticated symmetric encryption (Fernet AES-128-CBC + HMAC-SHA256) for
    retained sensitive identifiers (e.g., optional Aadhaar numbers, MFA secrets).
  - Keyed HMAC-SHA256 OTP hashing with constant-time verification.
  - Pure-Python RFC 6238 TOTP MFA (6-digit, 30s period) + QR provisioning URI +
    single-use hashed recovery codes.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
import struct
import time
from typing import List, Optional, Tuple
from urllib.parse import quote

from cryptography.fernet import Fernet, InvalidToken

_ENC_PREFIX = "enc:v1:"


def _derive_fernet_key(secret_material: str, purpose: str) -> bytes:
    digest = hashlib.sha256(f"as-institute::{purpose}::{secret_material}".encode("utf-8")).digest()
    return base64.urlsafe_b64encode(digest)


def _get_encryption_secret() -> str:
    """
    Resolve dedicated field encryption key (`AS_DATA_ENCRYPTION_KEY`) strictly decoupled
    from `FLASK_SECRET_KEY`.
      - Production: fails fast with RuntimeError if `AS_DATA_ENCRYPTION_KEY` is missing or placeholder.
      - Local dev/testing: reads env/`config/secrets.cfg`, or atomically creates `.data_encryption_key` (0o600).
    """
    from pathlib import Path
    from app.config.settings import BASE_DIR, is_production_env, load_secrets

    explicit = (os.environ.get("AS_DATA_ENCRYPTION_KEY") or "").strip()
    if not explicit:
        sec = load_secrets()
        explicit = (sec.get("AS_DATA_ENCRYPTION_KEY") or "").strip()
    if explicit and not explicit.upper().startswith("CHANGE_THIS"):
        return explicit

    if is_production_env():
        raise RuntimeError(
            "AS_DATA_ENCRYPTION_KEY is required in production and must be set independently of FLASK_SECRET_KEY."
        )

    key_file = Path(BASE_DIR) / ".data_encryption_key"
    if key_file.exists():
        saved = key_file.read_text(encoding="utf-8").strip()
        if saved:
            return saved
    generated = secrets.token_hex(32)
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


def encrypt_sensitive(plaintext: str, *, purpose: str = "pii", secret_override: Optional[str] = None) -> str:
    """Encrypt a non-empty string at rest using Fernet authenticated encryption."""
    raw = (plaintext or "").strip()
    if not raw:
        return ""
    if raw.startswith(_ENC_PREFIX):
        return raw
    key_mat = secret_override if secret_override is not None else _get_encryption_secret()
    f = Fernet(_derive_fernet_key(key_mat, purpose))
    token = f.encrypt(raw.encode("utf-8")).decode("ascii")
    return f"{_ENC_PREFIX}{token}"


def decrypt_sensitive(stored: str, *, purpose: str = "pii", secret_override: Optional[str] = None) -> str:
    """Decrypt an `enc:v1:...` string; returns legacy plaintext values unchanged."""
    val = (stored or "").strip()
    if not val:
        return ""
    if not val.startswith(_ENC_PREFIX):
        return val
    token = val[len(_ENC_PREFIX) :].encode("ascii")
    try:
        key_mat = secret_override if secret_override is not None else _get_encryption_secret()
        f = Fernet(_derive_fernet_key(key_mat, purpose))
        return f.decrypt(token).decode("utf-8")
    except (InvalidToken, ValueError):
        return ""


def rotate_encrypted_value(stored: str, *, old_secret: str, new_secret: str, purpose: str = "pii") -> str:
    """Re-encrypt an `enc:v1:...` value from `old_secret` to `new_secret`."""
    val = (stored or "").strip()
    if not val or not val.startswith(_ENC_PREFIX):
        return val
    plain = decrypt_sensitive(val, purpose=purpose, secret_override=old_secret)
    if not plain:
        raise ValueError("Unable to decrypt stored ciphertext with old_secret.")
    return encrypt_sensitive(plain, purpose=purpose, secret_override=new_secret)


def is_encrypted_value(val: str) -> bool:
    return bool(val and str(val).startswith(_ENC_PREFIX))


def blind_index_value(raw: str, *, purpose: str = "id_lookup") -> str:
    """Compute keyed HMAC-SHA256 blind index for exact lookup without storing plaintext."""
    cleaned = (raw or "").strip().lower()
    if not cleaned:
        return ""
    key = hashlib.sha256(f"as-blind::{purpose}::{_get_encryption_secret()}".encode("utf-8")).digest()
    return hmac.new(key, cleaned.encode("utf-8"), hashlib.sha256).hexdigest()


def hash_otp_hmac(code: str, salt: str, scope: str, identifier: str) -> str:
    """Keyed HMAC-SHA256 OTP hash (prevents offline brute-force of 6-digit codes)."""
    secret_key = _get_encryption_secret().encode("utf-8")
    msg = f"{scope}|{(identifier or '').strip().lower()}|{salt}|{(code or '').strip()}".encode("utf-8")
    return hmac.new(secret_key, msg, hashlib.sha256).hexdigest()


def generate_otp_salt() -> str:
    return secrets.token_hex(16)


# ------------------------------------------------------------------------------
# RFC 6238 TOTP MFA (Zero extra dependency)
# ------------------------------------------------------------------------------
def generate_totp_secret() -> str:
    """Generate a 160-bit Base32 TOTP shared secret."""
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def _totp_at_counter(secret_b32: str, counter: int, digits: int = 6) -> str:
    padded = secret_b32.upper().strip()
    missing = len(padded) % 8
    if missing:
        padded += "=" * (8 - missing)
    key = base64.b32decode(padded, casefold=True)
    msg = struct.pack(">Q", counter)
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code_int = (struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF) % (10 ** digits)
    return str(code_int).zfill(digits)


def generate_totp_code(secret_b32: str, *, timestamp: Optional[float] = None, interval: int = 30) -> str:
    ts = int(time.time() if timestamp is None else timestamp)
    return _totp_at_counter(secret_b32, ts // interval)


def verify_totp_code_with_step(secret_b32: str, submitted: str, *, window: int = 1, interval: int = 30) -> Tuple[bool, Optional[int]]:
    code = "".join(ch for ch in (submitted or "") if ch.isdigit())
    if len(code) != 6 or not secret_b32:
        return False, None
    counter = int(time.time()) // interval
    for delta in range(-window, window + 1):
        step = counter + delta
        expected = _totp_at_counter(secret_b32, step)
        if hmac.compare_digest(code, expected):
            return True, step
    return False, None


def verify_totp_code(secret_b32: str, submitted: str, *, window: int = 1, interval: int = 30) -> bool:
    ok, _step = verify_totp_code_with_step(secret_b32, submitted, window=window, interval=interval)
    return ok


def build_totp_provisioning_uri(secret_b32: str, account_name: str, issuer: str = "AS Institute") -> str:
    label = quote(f"{issuer}:{account_name}")
    return f"otpauth://totp/{label}?secret={quote(secret_b32)}&issuer={quote(issuer)}&digits=6&period=30"


def generate_recovery_codes(count: int = 8) -> Tuple[List[str], List[str]]:
    """Return `(plain_codes_to_display_once, hashed_codes_to_store)`."""
    plain: List[str] = []
    hashed: List[str] = []
    for _ in range(count):
        raw = f"{secrets.token_hex(2).upper()}-{secrets.token_hex(2).upper()}-{secrets.token_hex(2).upper()}"
        plain.append(raw)
        hashed.append(blind_index_value(raw.replace("-", ""), purpose="mfa_recovery"))
    return plain, hashed


def verify_and_consume_recovery_code(submitted: str, stored_hashes: List[str]) -> Tuple[bool, List[str]]:
    cleaned = "".join(ch for ch in (submitted or "").upper() if ch.isalnum())
    if len(cleaned) < 8:
        return False, stored_hashes
    cand_hash = blind_index_value(cleaned, purpose="mfa_recovery")
    for idx, h in enumerate(stored_hashes):
        if hmac.compare_digest(h, cand_hash):
            remaining = [x for i, x in enumerate(stored_hashes) if i != idx]
            return True, remaining
    return False, stored_hashes
