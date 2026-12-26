"""
Coaching Management Portal — Allowlisted Theme & Appearance Manager (`core/appearance.py`)

Security rule:
  - NEVER accepts arbitrary CSS, HTML, or JavaScript from any user or admin.
  - Strictly validates theme mode, preset, colors (hex allowlist), radius, font,
    spacing, and sidebar state against explicit server-side allowlists.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from app.database.schema import get_db_connection

ALLOWED_THEME_MODES = ("original", "light", "dark")
ALLOWED_PRESETS = {
    "indigo": {"label": "Electric Indigo (Modern)", "primary": "#5e35f2", "secondary": "#3ed598", "accent": "#ff5c8d", "sidebar": "#5e35f2", "bg": "#f4f6fc"},
    "sky": {"label": "Ocean Sky", "primary": "#0284c7", "secondary": "#0f766e", "accent": "#38bdf8", "sidebar": "#0369a1", "bg": "#f0f9ff"},
    "emerald": {"label": "Campus Emerald", "primary": "#059669", "secondary": "#5e35f2", "accent": "#34d399", "sidebar": "#047857", "bg": "#ecfdf5"},
    "slate": {"label": "Executive Slate", "primary": "#334155", "secondary": "#5e35f2", "accent": "#64748b", "sidebar": "#1e293b", "bg": "#f8fafc"},
    "amber": {"label": "Classic Amber", "primary": "#b45309", "secondary": "#0f766e", "accent": "#f59e0b", "sidebar": "#92400e", "bg": "#fffbeb"},
    "rose": {"label": "Heritage Rose", "primary": "#be123c", "secondary": "#5e35f2", "accent": "#fb7185", "sidebar": "#9f1239", "bg": "#fff1f2"},
}
ALLOWED_FONTS = ("system", "inter", "poppins", "serif")
ALLOWED_SPACING = ("comfortable", "compact")
ALLOWED_SIDEBAR_STATES = ("expanded", "collapsed")
ALLOWED_RADII = ("0", "6", "10", "14", "18", "22")
_HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


def sanitize_hex_color(raw: Any, fallback: str) -> str:
    s = str(raw or "").strip()
    return s.lower() if _HEX_COLOR_RE.fullmatch(s) else fallback


def ensure_appearance_table() -> None:
    conn = get_db_connection()
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS user_appearance_preferences (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_role TEXT NOT NULL CHECK (user_role IN ('student', 'teacher', 'admin', 'developer')),
                user_id INTEGER NOT NULL,
                theme_mode TEXT NOT NULL DEFAULT 'inherit' CHECK (theme_mode IN ('inherit', 'original', 'light', 'dark')),
                theme_preset TEXT NOT NULL DEFAULT 'inherit',
                spacing_mode TEXT NOT NULL DEFAULT 'inherit' CHECK (spacing_mode IN ('inherit', 'comfortable', 'compact')),
                sidebar_state TEXT NOT NULL DEFAULT 'inherit' CHECK (sidebar_state IN ('inherit', 'expanded', 'collapsed')),
                updated_at_utc TEXT NOT NULL,
                UNIQUE (user_role, user_id)
            );
            """
        )
        conn.commit()
    finally:
        conn.close()


def get_institute_appearance() -> Dict[str, Any]:
    from app.core.cache import ttl_get_or_load
    from app.database.schema import get_db_path

    def _load() -> Dict[str, Any]:
        defaults: Dict[str, Any] = {
            "theme_mode": "light",
            "theme_preset": "indigo",
            "theme_primary": "#5e35f2",
            "theme_secondary": "#3ed598",
            "theme_accent": "#ff5c8d",
            "theme_sidebar": "#5e35f2",
            "theme_bg": "#f4f6fc",
            "theme_radius": "16",
            "theme_font": "system",
            "theme_spacing": "comfortable",
            "theme_sidebar_state": "expanded",
            "theme_allow_user_override": "1",
        }
        conn = get_db_connection()
        try:
            rows = conn.execute(
                "SELECT setting_key, setting_value FROM institute_settings WHERE setting_key LIKE 'theme_%'"
            ).fetchall()
            for r in rows:
                k = r["setting_key"]
                v = str(r["setting_value"] or "").strip()
                if k in defaults and v:
                    defaults[k] = v
        except Exception:
            pass
        finally:
            conn.close()

        if defaults["theme_mode"] not in ALLOWED_THEME_MODES:
            defaults["theme_mode"] = "light"
        if defaults["theme_preset"] not in ALLOWED_PRESETS:
            defaults["theme_preset"] = "indigo"
        if defaults["theme_font"] not in ALLOWED_FONTS:
            defaults["theme_font"] = "system"
        if defaults["theme_spacing"] not in ALLOWED_SPACING:
            defaults["theme_spacing"] = "comfortable"
        if defaults["theme_sidebar_state"] not in ALLOWED_SIDEBAR_STATES:
            defaults["theme_sidebar_state"] = "expanded"
        if defaults["theme_radius"] not in ("0", "6", "10", "14", "16", "18", "22"):
            defaults["theme_radius"] = "16"
        for color_key in ("theme_primary", "theme_secondary", "theme_accent", "theme_sidebar", "theme_bg"):
            defaults[color_key] = sanitize_hex_color(defaults[color_key], "#5e35f2")
        return defaults

    return dict(ttl_get_or_load(f"appearance:inst:{get_db_path()}", _load, ttl_sec=60.0))


def save_institute_appearance(payload: Dict[str, Any], updated_by: str) -> Dict[str, Any]:
    """Validate against strict allowlists and persist institute-wide appearance settings."""
    preset = str(payload.get("theme_preset") or "sky").strip().lower()
    if preset not in ALLOWED_PRESETS:
        preset = "sky"
    preset_colors = ALLOWED_PRESETS[preset]

    mode = str(payload.get("theme_mode") or "original").strip().lower()
    if mode not in ALLOWED_THEME_MODES:
        mode = "original"

    font = str(payload.get("theme_font") or "system").strip().lower()
    if font not in ALLOWED_FONTS:
        font = "system"

    spacing = str(payload.get("theme_spacing") or "comfortable").strip().lower()
    if spacing not in ALLOWED_SPACING:
        spacing = "comfortable"

    sidebar_state = str(payload.get("theme_sidebar_state") or "expanded").strip().lower()
    if sidebar_state not in ALLOWED_SIDEBAR_STATES:
        sidebar_state = "expanded"

    radius = str(payload.get("theme_radius") or "14").strip()
    if radius not in ALLOWED_RADII:
        radius = "14"

    allow_override = "1" if str(payload.get("theme_allow_user_override", "1")).strip() in ("1", "true", "on", "yes") else "0"

    clean = {
        "theme_mode": mode,
        "theme_preset": preset,
        "theme_primary": sanitize_hex_color(payload.get("theme_primary"), preset_colors["primary"]),
        "theme_secondary": sanitize_hex_color(payload.get("theme_secondary"), preset_colors["secondary"]),
        "theme_accent": sanitize_hex_color(payload.get("theme_accent"), preset_colors["accent"]),
        "theme_sidebar": sanitize_hex_color(payload.get("theme_sidebar"), preset_colors["sidebar"]),
        "theme_bg": sanitize_hex_color(payload.get("theme_bg"), preset_colors["bg"]),
        "theme_radius": radius,
        "theme_font": font,
        "theme_spacing": spacing,
        "theme_sidebar_state": sidebar_state,
        "theme_allow_user_override": allow_override,
    }
    now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    conn = get_db_connection()
    try:
        with conn:
            for k, v in clean.items():
                conn.execute(
                    """
                    INSERT INTO institute_settings (setting_key, setting_value, updated_by, updated_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(setting_key) DO UPDATE SET
                        setting_value = excluded.setting_value,
                        updated_by = excluded.updated_by,
                        updated_at = excluded.updated_at
                    """,
                    (k, v, updated_by[:80], now_utc),
                )
        return clean
    finally:
        conn.close()
        try:
            from app.core.cache import ttl_invalidate_prefix
            ttl_invalidate_prefix("appearance:")
        except Exception:
            pass


def get_effective_appearance(user_role: Optional[str] = None, user_id: Optional[int] = None) -> Dict[str, Any]:
    """Combine institute defaults with optional per-user preference (TTL-cached, zero DDL per request)."""
    eff = get_institute_appearance()
    if eff.get("theme_allow_user_override") != "1" or not user_role or not user_id:
        return eff

    from app.core.cache import ttl_get_or_load
    from app.database.schema import get_db_path

    def _load_user() -> Dict[str, str]:
        conn = get_db_connection()
        try:
            row = conn.execute(
                "SELECT theme_mode, theme_preset, spacing_mode, sidebar_state FROM user_appearance_preferences WHERE user_role = ? AND user_id = ?",
                (user_role, int(user_id)),
            ).fetchone()
            return dict(row) if row else {}
        except Exception:
            return {}
        finally:
            conn.close()

    pref = ttl_get_or_load(f"appearance:u:{get_db_path()}:{user_role}:{int(user_id)}", _load_user, ttl_sec=60.0)
    if pref:
        if pref.get("theme_mode") in ALLOWED_THEME_MODES:
            eff["theme_mode"] = pref["theme_mode"]
        if pref.get("theme_preset") in ALLOWED_PRESETS:
            eff["theme_preset"] = pref["theme_preset"]
        if pref.get("spacing_mode") in ALLOWED_SPACING:
            eff["theme_spacing"] = pref["spacing_mode"]
        if pref.get("sidebar_state") in ALLOWED_SIDEBAR_STATES:
            eff["theme_sidebar_state"] = pref["sidebar_state"]
    return eff


def save_user_appearance(user_role: str, user_id: int, payload: Dict[str, Any]) -> Dict[str, str]:
    mode = str(payload.get("theme_mode") or "inherit").strip().lower()
    if mode not in ("inherit",) + ALLOWED_THEME_MODES:
        mode = "inherit"
    preset = str(payload.get("theme_preset") or "inherit").strip().lower()
    if preset != "inherit" and preset not in ALLOWED_PRESETS:
        preset = "inherit"
    spacing = str(payload.get("spacing_mode") or "inherit").strip().lower()
    if spacing not in ("inherit",) + ALLOWED_SPACING:
        spacing = "inherit"
    sidebar = str(payload.get("sidebar_state") or "inherit").strip().lower()
    if sidebar not in ("inherit",) + ALLOWED_SIDEBAR_STATES:
        sidebar = "inherit"
    now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    conn = get_db_connection()
    try:
        ensure_appearance_table()
        with conn:
            conn.execute(
                """
                INSERT INTO user_appearance_preferences
                    (user_role, user_id, theme_mode, theme_preset, spacing_mode, sidebar_state, updated_at_utc)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_role, user_id) DO UPDATE SET
                    theme_mode = excluded.theme_mode,
                    theme_preset = excluded.theme_preset,
                    spacing_mode = excluded.spacing_mode,
                    sidebar_state = excluded.sidebar_state,
                    updated_at_utc = excluded.updated_at_utc
                """,
                (user_role, int(user_id), mode, preset, spacing, sidebar, now_utc),
            )
        return {"theme_mode": mode, "theme_preset": preset, "spacing_mode": spacing, "sidebar_state": sidebar}
    finally:
        conn.close()
        try:
            from app.core.cache import ttl_invalidate_prefix
            from app.database.schema import get_db_path
            ttl_invalidate_prefix(f"appearance:u:{get_db_path()}:{user_role}:{int(user_id)}")
        except Exception:
            pass
