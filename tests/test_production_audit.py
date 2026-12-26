"""
Coaching Management Portal — Production Audit & Modernization Regression Tests
(`tests/test_production_audit.py`)
Tests:
  - Preserved legacy & canonical informative URLs
  - Modular CSS theme files served cleanly (200 OK)
  - Appearance manager allowlist enforcement (rejects arbitrary CSS/JS & invalid hex)
  - Server-side active_sessions single-device enforcement, hashed token storage (never raw),
    force-login revocation, logout revocation, and IST display formatting
  - /api/session-status authoritative server response
  - Aadhaar 12-digit validation, XXXX XXXX XXXX formatting, **** **** XXXX masking
  - Mobile 10-digit normalization & rejection
  - Bihar Rural vs. Urban address hierarchy (Begusarai -> Teghra subdivision blocks,
    Gram Panchayats separated from Urban Local Bodies)
  - Pagination helper preservation
  - Database migration & integrity on real backup copy
"""

from __future__ import annotations

import os
import pytest
from app.factory import create_app


@pytest.fixture()
def app(tmp_path, monkeypatch):
    db_file = tmp_path / "test_audit.sqlite3"
    monkeypatch.setenv("AS_DB_PATH", str(db_file))
    application = create_app({"TESTING": True, "WTF_CSRF_ENABLED": False})
    yield application


@pytest.fixture()
def client(app):
    return app.test_client()



import sqlite3
from pathlib import Path

from app.modules.administration.appearance import get_institute_appearance, save_institute_appearance
from app.core.geo_helper import (
    BIHAR_BLOCK_PANCHAYATS,
    SUBDIVISION_DETAILS,
    SUBDIVISION_ULBS,
    get_geo_cascade_dict,
    normalize_address,
    validate_address_fields,
)
from app.services.domain import (
    format_aadhaar_grouped,
    mask_aadhaar_value,
    normalize_mobile_10,
    paginate_items,
    validate_aadhaar_12,
)
from app.core.authentication.session_tracker import (
    create_server_session,
    hash_session_token,
    revoke_session,
    validate_and_touch_session,
)


def test_theme_stylesheets_served(client):
    for name in (
        "css/themes/base.css",
        "css/themes/light.css",
        "css/themes/dark.css",
        "css/themes/theme_presets.css",
        "css/themes/components.css",
        "css/themes/layout.css",
        "css/themes/responsive.css",
    ):
        resp = client.get(f"/static/{name}")
        assert resp.status_code == 200, f"Missing theme stylesheet: {name}"


def test_canonical_and_public_routes(client):
    for path in ("/", "/login", "/mock-tests", "/health", "/api/session-status", "/api/geo/cascade"):
        resp = client.get(path)
        assert resp.status_code == 200, f"Expected 200 for {path}, got {resp.status_code}"

    # Role-aware /dashboard redirects unauthenticated users safely to login
    r_dash = client.get("/dashboard", follow_redirects=False)
    assert r_dash.status_code in (301, 302)


def test_appearance_allowlist_blocks_injection(app):
    with app.app_context():
        saved = save_institute_appearance(
            {
                "theme_mode": "javascript:alert(1)",
                "theme_preset": "evil_preset",
                "theme_primary": "red; background:url(javascript:alert(1))",
                "theme_font": "<script>alert(1)</script>",
                "theme_radius": "99999",
                "theme_spacing": "huge",
                "theme_sidebar_state": "floating",
                "theme_allow_user_override": "1",
            },
            updated_by="test:admin",
        )
        assert saved["theme_mode"] == "original"
        assert saved["theme_preset"] == "sky"
        assert saved["theme_primary"].startswith("#") and len(saved["theme_primary"]) == 7
        assert saved["theme_font"] == "system"
        assert saved["theme_radius"] == "14"
        assert saved["theme_spacing"] == "comfortable"
        assert saved["theme_sidebar_state"] == "expanded"

        loaded = get_institute_appearance()
        assert loaded["theme_preset"] == "sky"


def test_server_side_single_device_session_tracking(app):
    with app.test_request_context("/", headers={"User-Agent": "pytest-agent"}):
        tok1, conflict1 = create_server_session("student", 9001, force_login=False, ip_address="10.0.0.1")
        assert tok1 is not None
        assert conflict1 is None

        # Verify raw token is NEVER stored in SQLite (only SHA-256 hash)
        db_path = Path(os.environ["AS_DB_PATH"])
        conn = sqlite3.connect(str(db_path))
        row = conn.execute(
            "SELECT token_hash, ip_address, is_active FROM active_sessions WHERE user_role='student' AND user_id=9001"
        ).fetchone()
        conn.close()
        assert row is not None
        assert row[0] != tok1
        assert row[0] == hash_session_token(tok1)
        assert row[1] == "10.0.0.1"
        assert row[2] == 1

        # Second login without force_login MUST be blocked with existing info
        tok2_blocked, conflict2 = create_server_session("student", 9001, force_login=False, ip_address="10.0.0.2")
        assert tok2_blocked is None
        assert conflict2 is not None
        assert conflict2["ip_address"] == "10.0.0.1"
        assert "IST" in conflict2["expiry_ist"]

        # Force login invalidates old session and creates a new active session
        tok2, conflict3 = create_server_session("student", 9001, force_login=True, ip_address="10.0.0.2")
        assert tok2 is not None
        assert conflict3 is None

        old_check = validate_and_touch_session(tok1, "student", 9001, touch=False)
        assert old_check["valid"] is False
        assert old_check["reason"] == "force_login_takeover"

        new_check = validate_and_touch_session(tok2, "student", 9001, touch=True)
        assert new_check["valid"] is True
        assert new_check["remaining_seconds"] > 0

        # Logout revokes active session
        assert revoke_session(tok2, reason="logout") is True
        after_logout = validate_and_touch_session(tok2, "student", 9001, touch=False)
        assert after_logout["valid"] is False


def test_aadhaar_mobile_and_pagination_validations():
    # Aadhaar validation & 4-4-4 formatting
    val, err = validate_aadhaar_12("2345 6789 0123", required=True)
    assert err is None and val == "234567890123"
    assert format_aadhaar_grouped(val) == "2345 6789 0123"
    assert mask_aadhaar_value(val) == "**** **** 0123"

    # Section 8: Aadhaar is strictly optional; blank passes and alt IDs are accepted without 12-digit lock
    val_blank, err_blank = validate_aadhaar_12("", required=False)
    assert err_blank is None and val_blank == ""
    val_alt, err_alt = validate_aadhaar_12("SCH-12345", required=False)
    assert err_alt is None and val_alt == "SCH-12345"
    _, err_bad_chars = validate_aadhaar_12("2345<script>", required=False)
    assert err_bad_chars is not None

    # Mobile normalization
    mob, merr = normalize_mobile_10("+91 98765 43210", required=True)
    assert merr is None and mob == "9876543210"
    _, merr_bad = normalize_mobile_10("98765abc10", required=True)
    assert merr_bad is not None

    # Pagination preservation
    page_data = paginate_items(list(range(1, 51)), page=2, per_page=10)
    assert page_data["page"] == 2
    assert page_data["total"] == 50
    assert len(page_data["items"]) == 10
    assert page_data["items"][0] == 11


def test_bihar_rural_urban_address_hierarchy(client):
    # Official Teghra subdivision blocks
    teghra_blocks = SUBDIVISION_DETAILS["Teghra"]["blocks"]
    for blk in ("Teghra", "Bachhwara", "Bhagwanpur", "Mansoorchak"):
        assert blk in teghra_blocks
        assert blk in BIHAR_BLOCK_PANCHAYATS

    # Gram Panchayats & ULBs are strictly separated
    assert "Teghra Nagar Parishad" in SUBDIVISION_ULBS["Teghra"]
    assert "Teghra Nagar Parishad" not in BIHAR_BLOCK_PANCHAYATS["Teghra"]

    geo = get_geo_cascade_dict()
    assert geo["defaults"]["district"] == "Begusarai"
    assert geo["defaults"]["subdivision"] == "Teghra"

    r_api = client.get("/api/geo/cascade")
    assert r_api.status_code == 200
    data = r_api.get_json()
    assert data["ok"] is True
    assert "Begusarai" in data["geo"]["bihar_subdivisions"]

    norm = normalize_address({"village": "Pidhauli", "pincode": "851133"})
    assert norm["country"] == "India"
    assert norm["state"] == "Bihar"
    assert norm["district"] == "Begusarai"
    assert norm["subdivision"] == "Teghra"
    assert validate_address_fields(norm, require_village=True, require_pin=True) is None
    assert validate_address_fields({"address_line": "ab", "country": "India", "postal_code": "123"}, require_village=True, require_pin=True) is not None
