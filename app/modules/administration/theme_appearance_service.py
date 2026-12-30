"""
Coaching Management Portal — Allowlisted Theme & Appearance Manager (`app/modules/administration/appearance.py`)

Security rule:
  - NEVER accepts arbitrary CSS, HTML, or JavaScript from any user or admin.
  - Strictly validates theme mode, preset, colors (hex allowlist), radius, font,
    spacing, and sidebar state against explicit server-side allowlists.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Tuple

from app.database.schema import get_db_connection

ALLOWED_THEME_MODES = ("original", "light", "dark")
ALLOWED_PRESETS: Dict[str, Dict[str, str]] = {
    "indigo": {
        "label": "Electric Indigo (Modern)",
        "primary": "#5e35f2",
        "secondary": "#3ed598",
        "accent": "#ff5c8d",
        "sidebar": "#5e35f2",
        "bg": "#f4f6fc",
    },
    "sky": {
        "label": "Ocean Sky",
        "primary": "#0284c7",
        "secondary": "#0f766e",
        "accent": "#38bdf8",
        "sidebar": "#0369a1",
        "bg": "#f0f9ff",
    },
    "emerald": {
        "label": "Campus Emerald",
        "primary": "#059669",
        "secondary": "#5e35f2",
        "accent": "#34d399",
        "sidebar": "#047857",
        "bg": "#ecfdf5",
    },
    "teal": {
        "label": "Teal Breeze",
        "primary": "#0d9488",
        "secondary": "#0284c7",
        "accent": "#2dd4bf",
        "sidebar": "#115e59",
        "bg": "#f0fdfa",
    },
    "violet": {
        "label": "Royal Violet",
        "primary": "#7c3aed",
        "secondary": "#10b981",
        "accent": "#c084fc",
        "sidebar": "#6d28d9",
        "bg": "#f5f3ff",
    },
    "slate": {
        "label": "Executive Slate",
        "primary": "#334155",
        "secondary": "#5e35f2",
        "accent": "#64748b",
        "sidebar": "#1e293b",
        "bg": "#f8fafc",
    },
    "amber": {
        "label": "Classic Amber",
        "primary": "#b45309",
        "secondary": "#0f766e",
        "accent": "#f59e0b",
        "sidebar": "#92400e",
        "bg": "#fffbeb",
    },
    "rose": {
        "label": "Heritage Rose",
        "primary": "#be123c",
        "secondary": "#5e35f2",
        "accent": "#fb7185",
        "sidebar": "#9f1239",
        "bg": "#fff1f2",
    },
}
ALLOWED_FONTS = ("system", "inter", "poppins", "serif")
ALLOWED_SPACING = ("comfortable", "compact")
ALLOWED_SIDEBAR_STATES = ("expanded", "collapsed")
ALLOWED_RADII = ("0", "6", "10", "14", "16", "18", "22")
_HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


def sanitize_hex_color(raw: Any, fallback: str) -> str:
    s = str(raw or "").strip()
    return s.lower() if _HEX_COLOR_RE.fullmatch(s) else fallback


def _hex_to_rgb(hex_color: str) -> Tuple[int, int, int]:
    h = sanitize_hex_color(hex_color, "#5e35f2").lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def _shade_hex(hex_color: str, factor: float) -> str:
    """Darken (<1.0) or lighten (>1.0) a validated #rrggbb hex color safely."""
    r, g, b = _hex_to_rgb(hex_color)
    if factor >= 1.0:
        t = min(1.0, factor - 1.0)
        nr = int(round(r + (255 - r) * t))
        ng = int(round(g + (255 - g) * t))
        nb = int(round(b + (255 - b) * t))
    else:
        f = max(0.0, factor)
        nr = int(round(r * f))
        ng = int(round(g * f))
        nb = int(round(b * f))
    return f"#{max(0, min(255, nr)):02x}{max(0, min(255, ng)):02x}{max(0, min(255, nb)):02x}"


def compute_theme_tokens(eff: Dict[str, Any]) -> Dict[str, str]:
    """Derive safe, validated CSS token values for both Light & Dark mode from an appearance dict."""
    primary = sanitize_hex_color(eff.get("theme_primary"), "#5e35f2")
    secondary = sanitize_hex_color(eff.get("theme_secondary"), "#3ed598")
    accent = sanitize_hex_color(eff.get("theme_accent"), "#ff5c8d")
    sidebar = sanitize_hex_color(eff.get("theme_sidebar"), primary)
    bg = sanitize_hex_color(eff.get("theme_bg"), "#f4f6fc")
    radius = str(eff.get("theme_radius") or "16").strip()
    if radius not in ALLOWED_RADII:
        radius = "16"

    pr, pg, pb = _hex_to_rgb(primary)
    primary_hover = _shade_hex(primary, 0.84)
    sidebar_to = _shade_hex(sidebar, 1.12)
    sidebar_active = _shade_hex(sidebar, 0.74)

    # Dark-mode companion colors preserve the chosen brand hue with crisp readability
    dark_primary = _shade_hex(primary, 1.28)
    dpr, dpg, dpb = _hex_to_rgb(dark_primary)
    dark_primary_hover = _shade_hex(primary, 1.42)
    dark_sidebar_from = _shade_hex(sidebar, 0.56)
    dark_sidebar_to = _shade_hex(sidebar, 0.36)
    dark_sidebar_active = primary

    return {
        "primary": primary,
        "primary_hover": primary_hover,
        "primary_rgb": f"{pr}, {pg}, {pb}",
        "secondary": secondary,
        "accent": accent,
        "sidebar_from": sidebar,
        "sidebar_to": sidebar_to,
        "sidebar_active": sidebar_active,
        "bg_canvas": bg,
        "radius_lg": f"{radius}px",
        "dark_primary": dark_primary,
        "dark_primary_hover": dark_primary_hover,
        "dark_primary_rgb": f"{dpr}, {dpg}, {dpb}",
        "dark_sidebar_from": dark_sidebar_from,
        "dark_sidebar_to": dark_sidebar_to,
        "dark_sidebar_active": dark_sidebar_active,
    }


def _enrich_appearance(eff: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(eff)
    out["tokens"] = compute_theme_tokens(out)
    return out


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
                custom_primary TEXT NOT NULL DEFAULT '',
                custom_sidebar TEXT NOT NULL DEFAULT '',
                spacing_mode TEXT NOT NULL DEFAULT 'inherit' CHECK (spacing_mode IN ('inherit', 'comfortable', 'compact')),
                sidebar_state TEXT NOT NULL DEFAULT 'inherit' CHECK (sidebar_state IN ('inherit', 'expanded', 'collapsed')),
                updated_at_utc TEXT NOT NULL,
                UNIQUE (user_role, user_id)
            );
            """
        )
        # Idempotent column migration for existing DBs
        cols = {str(r[1]).lower() for r in conn.execute("PRAGMA table_info(user_appearance_preferences)").fetchall()}
        if "custom_primary" not in cols:
            conn.execute("ALTER TABLE user_appearance_preferences ADD COLUMN custom_primary TEXT NOT NULL DEFAULT ''")
        if "custom_sidebar" not in cols:
            conn.execute("ALTER TABLE user_appearance_preferences ADD COLUMN custom_sidebar TEXT NOT NULL DEFAULT ''")
        conn.commit()
    finally:
        conn.close()


def _invalidate_appearance_caches() -> None:
    try:
        from app.core.cache import ttl_invalidate
        ttl_invalidate(prefix="appearance:")
        ttl_invalidate(prefix="ctx:appearance_default:")
    except Exception:
        pass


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
                if k in defaults and v != "":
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
        if defaults["theme_radius"] not in ALLOWED_RADII:
            defaults["theme_radius"] = "16"
        preset_fb = ALLOWED_PRESETS[defaults["theme_preset"]]
        defaults["theme_primary"] = sanitize_hex_color(defaults["theme_primary"], preset_fb["primary"])
        defaults["theme_secondary"] = sanitize_hex_color(defaults["theme_secondary"], preset_fb["secondary"])
        defaults["theme_accent"] = sanitize_hex_color(defaults["theme_accent"], preset_fb["accent"])
        defaults["theme_sidebar"] = sanitize_hex_color(defaults["theme_sidebar"], preset_fb["sidebar"])
        defaults["theme_bg"] = sanitize_hex_color(defaults["theme_bg"], preset_fb["bg"])
        defaults["theme_allow_user_override"] = "1" if defaults["theme_allow_user_override"] == "1" else "0"
        return _enrich_appearance(defaults)

    return dict(ttl_get_or_load(f"appearance:inst:{get_db_path()}", _load, ttl_sec=60.0))


def save_institute_appearance(payload: Dict[str, Any], updated_by: str) -> Dict[str, Any]:
    """Validate against strict allowlists and persist institute-wide appearance settings."""
    preset = str(payload.get("theme_preset") or "indigo").strip().lower()
    if preset not in ALLOWED_PRESETS:
        preset = "indigo"
    preset_colors = ALLOWED_PRESETS[preset]

    mode = str(payload.get("theme_mode") or "light").strip().lower()
    if mode not in ALLOWED_THEME_MODES:
        mode = "light"

    font = str(payload.get("theme_font") or "system").strip().lower()
    if font not in ALLOWED_FONTS:
        font = "system"

    spacing = str(payload.get("theme_spacing") or "comfortable").strip().lower()
    if spacing not in ALLOWED_SPACING:
        spacing = "comfortable"

    sidebar_state = str(payload.get("theme_sidebar_state") or "expanded").strip().lower()
    if sidebar_state not in ALLOWED_SIDEBAR_STATES:
        sidebar_state = "expanded"

    radius = str(payload.get("theme_radius") or "16").strip()
    if radius not in ALLOWED_RADII:
        radius = "16"

    # Properly respect unchecked checkbox when submitted via HTML form
    if "theme_allow_user_override_present" in payload:
        raw_allow = str(payload.get("theme_allow_user_override") or "0").strip().lower()
    else:
        raw_allow = str(payload.get("theme_allow_user_override", "1")).strip().lower()
    allow_override = "1" if raw_allow in ("1", "true", "on", "yes") else "0"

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
        return _enrich_appearance(clean)
    finally:
        conn.close()
        _invalidate_appearance_caches()


def get_user_appearance_raw(user_role: str, user_id: int) -> Dict[str, str]:
    """Return the user's raw saved preference row (or inherit defaults)."""
    from app.core.cache import ttl_get_or_load
    from app.database.schema import get_db_path

    def _load_user() -> Dict[str, str]:
        ensure_appearance_table()
        conn = get_db_connection()
        try:
            row = conn.execute(
                """
                SELECT theme_mode, theme_preset, custom_primary, custom_sidebar, spacing_mode, sidebar_state
                FROM user_appearance_preferences
                WHERE user_role = ? AND user_id = ?
                """,
                (user_role, int(user_id)),
            ).fetchone()
            return dict(row) if row else {}
        except Exception:
            return {}
        finally:
            conn.close()

    base = {
        "theme_mode": "inherit",
        "theme_preset": "inherit",
        "custom_primary": "",
        "custom_sidebar": "",
        "spacing_mode": "inherit",
        "sidebar_state": "inherit",
    }
    saved = ttl_get_or_load(f"appearance:u:{get_db_path()}:{user_role}:{int(user_id)}", _load_user, ttl_sec=60.0)
    if saved:
        base.update({k: str(v or "") for k, v in saved.items() if k in base})
    return base


def get_effective_appearance(user_role: Optional[str] = None, user_id: Optional[int] = None) -> Dict[str, Any]:
    """Combine institute defaults with optional per-user preference (TTL-cached)."""
    eff = get_institute_appearance()
    if eff.get("theme_allow_user_override") != "1" or not user_role or not user_id:
        return _enrich_appearance(eff)

    pref = get_user_appearance_raw(user_role, int(user_id))
    if pref:
        if pref.get("theme_mode") in ALLOWED_THEME_MODES:
            eff["theme_mode"] = pref["theme_mode"]
        if pref.get("theme_preset") in ALLOWED_PRESETS:
            p_key = pref["theme_preset"]
            eff["theme_preset"] = p_key
            p_cols = ALLOWED_PRESETS[p_key]
            eff["theme_primary"] = p_cols["primary"]
            eff["theme_secondary"] = p_cols["secondary"]
            eff["theme_accent"] = p_cols["accent"]
            eff["theme_sidebar"] = p_cols["sidebar"]
            eff["theme_bg"] = p_cols["bg"]
        if pref.get("custom_primary") and _HEX_COLOR_RE.fullmatch(pref["custom_primary"]):
            eff["theme_primary"] = pref["custom_primary"].lower()
            if not (pref.get("custom_sidebar") and _HEX_COLOR_RE.fullmatch(pref["custom_sidebar"])):
                eff["theme_sidebar"] = eff["theme_primary"]
        if pref.get("custom_sidebar") and _HEX_COLOR_RE.fullmatch(pref["custom_sidebar"]):
            eff["theme_sidebar"] = pref["custom_sidebar"].lower()
        if pref.get("spacing_mode") in ALLOWED_SPACING:
            eff["theme_spacing"] = pref["spacing_mode"]
        if pref.get("sidebar_state") in ALLOWED_SIDEBAR_STATES:
            eff["theme_sidebar_state"] = pref["sidebar_state"]
        eff["user_has_custom_theme"] = (
            pref.get("theme_mode") != "inherit"
            or pref.get("theme_preset") != "inherit"
            or bool(pref.get("custom_primary"))
            or bool(pref.get("custom_sidebar"))
            or pref.get("spacing_mode") != "inherit"
        )
    return _enrich_appearance(eff)


def save_user_appearance(user_role: str, user_id: int, payload: Dict[str, Any]) -> Dict[str, str]:
    """Merge and persist per-user appearance preferences (preserves untouched fields)."""
    ensure_appearance_table()
    if str(payload.get("reset") or "").strip().lower() in ("1", "true", "yes"):
        existing = {
            "theme_mode": "inherit",
            "theme_preset": "inherit",
            "custom_primary": "",
            "custom_sidebar": "",
            "spacing_mode": "inherit",
            "sidebar_state": "inherit",
        }
    else:
        existing = get_user_appearance_raw(user_role, int(user_id))

    if "theme_mode" in payload and payload.get("theme_mode") is not None:
        m = str(payload.get("theme_mode") or "inherit").strip().lower()
        existing["theme_mode"] = m if m in ("inherit",) + ALLOWED_THEME_MODES else "inherit"

    if "theme_preset" in payload and payload.get("theme_preset") is not None:
        p = str(payload.get("theme_preset") or "inherit").strip().lower()
        existing["theme_preset"] = p if (p == "inherit" or p in ALLOWED_PRESETS) else "inherit"
        # When switching to a preset without explicit custom hex in the same payload, clear stale custom hex
        if "custom_primary" not in payload:
            existing["custom_primary"] = ""
        if "custom_sidebar" not in payload:
            existing["custom_sidebar"] = ""

    if "custom_primary" in payload:
        cp = str(payload.get("custom_primary") or "").strip()
        existing["custom_primary"] = cp.lower() if _HEX_COLOR_RE.fullmatch(cp) else ""

    if "custom_sidebar" in payload:
        cs = str(payload.get("custom_sidebar") or "").strip()
        existing["custom_sidebar"] = cs.lower() if _HEX_COLOR_RE.fullmatch(cs) else ""

    if "spacing_mode" in payload and payload.get("spacing_mode") is not None:
        sp = str(payload.get("spacing_mode") or "inherit").strip().lower()
        existing["spacing_mode"] = sp if sp in ("inherit",) + ALLOWED_SPACING else "inherit"

    if "sidebar_state" in payload and payload.get("sidebar_state") is not None:
        sb = str(payload.get("sidebar_state") or "inherit").strip().lower()
        existing["sidebar_state"] = sb if sb in ("inherit",) + ALLOWED_SIDEBAR_STATES else "inherit"

    now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    conn = get_db_connection()
    try:
        with conn:
            conn.execute(
                """
                INSERT INTO user_appearance_preferences
                    (user_role, user_id, theme_mode, theme_preset, custom_primary, custom_sidebar, spacing_mode, sidebar_state, updated_at_utc)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_role, user_id) DO UPDATE SET
                    theme_mode = excluded.theme_mode,
                    theme_preset = excluded.theme_preset,
                    custom_primary = excluded.custom_primary,
                    custom_sidebar = excluded.custom_sidebar,
                    spacing_mode = excluded.spacing_mode,
                    sidebar_state = excluded.sidebar_state,
                    updated_at_utc = excluded.updated_at_utc
                """,
                (
                    user_role,
                    int(user_id),
                    existing["theme_mode"],
                    existing["theme_preset"],
                    existing["custom_primary"],
                    existing["custom_sidebar"],
                    existing["spacing_mode"],
                    existing["sidebar_state"],
                    now_utc,
                ),
            )
    finally:
        conn.close()
        _invalidate_appearance_caches()

    return existing
