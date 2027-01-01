"""
First-Time Web UI Setup Wizard (`app/modules/setup/routes.py`)
Allows non-IT administrators to configure the entire portal from the browser:
  - Step 1: Rotate default Admin username & strong password (min 8 chars; verifies current password when logged in)
  - Step 2: Institute identity, tagline, address, contact, academic session, default language, currency, logo upload
  - Step 3: Default theme (light/dark + color preset) & on/off module toggles
  - Step 4: Review & Finish -> atomic write to `config/institute.cfg` + DB update + post-setup lockout
"""

from __future__ import annotations

import os
import re
import tempfile
from typing import Any, Dict, Tuple

from flask import Blueprint, flash, jsonify, redirect, render_template, request, session, url_for

from app.config.settings import (
    CONFIG_DIR,
    MODULE_DEFINITIONS,
    get_institute_config,
    now_in_timezone,
)
from app.core.audit.service import record_audit_event
from app.core.decorators import admin_permission_required
from app.core.security import admin_required
from app.core.security import (
    hash_password,
    is_api_request,
    is_rate_limited,
    rotate_csrf_token,
    verify_password,
)
from app.database.schema import get_db_connection, get_module_flags
from app.services.portal_helpers import log_app, save_validated_upload, validate_phone

setup_bp = Blueprint("setup", __name__)

USERNAME_RE = re.compile(r"^[A-Za-z0-9._@-]{3,40}$")


def _get_meta(conn: Any, key: str, default: str = "") -> str:
    try:
        row = conn.execute("SELECT meta_value FROM system_meta WHERE meta_key = ?", (key,)).fetchone()
        return str(row["meta_value"]) if row and row["meta_value"] is not None else default
    except Exception:
        return default


def _set_meta(conn: Any, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO system_meta (meta_key, meta_value) VALUES (?, ?) "
        "ON CONFLICT(meta_key) DO UPDATE SET meta_value = excluded.meta_value",
        (key, str(value)),
    )


def get_setup_status() -> Dict[str, Any]:
    """Return current first-time web setup status from Main DB (safe; never raises)."""
    try:
        conn = get_db_connection()
        try:
            admin_count = int(conn.execute("SELECT COUNT(*) FROM admins").fetchone()[0])
            stu_count = int(conn.execute("SELECT COUNT(*) FROM students").fetchone()[0])
            raw_meta = conn.execute(
                "SELECT meta_value FROM system_meta WHERE meta_key = 'web_setup_completed'"
            ).fetchone()
            if raw_meta is not None:
                completed = str(raw_meta["meta_value"] or "").strip() == "1"
            else:
                # Existing live deployments (pre-wizard) with students or institute.cfg are already set up.
                inst_cfg_path = os.environ.get("AS_INSTITUTE_CFG_PATH") or os.path.join(CONFIG_DIR, "institute.cfg")
                completed = bool(stu_count > 0 or (admin_count > 0 and os.path.isfile(inst_cfg_path)))
            creds_custom = _get_meta(conn, "admin_credentials_customized", "0") == "1"
        finally:
            conn.close()
        return {
            "admin_count": admin_count,
            "web_setup_completed": completed,
            "admin_credentials_customized": creds_custom,
            "unauth_allowed": (admin_count == 0) or (not completed and not creds_custom and os.environ.get("SETUP_WIZARD_ENABLED", "0") == "1"),
            "needs_setup": (admin_count == 0) or (not completed),
        }
    except Exception:
        return {
            "admin_count": 1,
            "web_setup_completed": True,
            "admin_credentials_customized": True,
            "unauth_allowed": False,
            "needs_setup": False,
        }


def is_first_time_setup_needed() -> bool:
    return bool(get_setup_status().get("needs_setup"))


def is_admin_mandatory_setup_required(admin_id: int) -> bool:
    """
    Return True when an authenticated Admin MUST complete first-time profile & institute setup
    before accessing the rest of the Admin panel.
    Triggers on fresh deploys where `install.py` set `web_setup_completed='0'` or `admins.profile_completed=0`.
    Safe for already-configured live deployments (never locks out existing admins).
    """
    try:
        conn = get_db_connection()
        try:
            row = conn.execute("SELECT profile_completed FROM admins WHERE id = ?", (int(admin_id),)).fetchone()
            if row is not None and int(row["profile_completed"] or 0) == 0:
                return True
            meta_row = conn.execute(
                "SELECT meta_value FROM system_meta WHERE meta_key = 'web_setup_completed'"
            ).fetchone()
            if meta_row is not None and str(meta_row["meta_value"] or "").strip() == "0":
                return True
        finally:
            conn.close()
    except Exception:
        return False
    return False


def _write_institute_cfg_atomic(values: Dict[str, Any]) -> Tuple[bool, str]:
    """Atomically persist institute settings to `config/institute.cfg` (or `AS_INSTITUTE_CFG_PATH`)."""
    target = os.environ.get("AS_INSTITUTE_CFG_PATH") or os.path.join(CONFIG_DIR, "institute.cfg")
    os.makedirs(os.path.dirname(target), exist_ok=True)
    lines = [
        "# Coaching Management Portal — Institute Configuration",
        "# Managed via Web Setup Wizard (/admin/setup). Safe to edit carefully.",
        "",
        "[institute]",
    ]
    ordered_keys = [
        "INSTITUTE_NAME",
        "INSTITUTE_NAME_HI",
        "INSTITUTE_FULL_NAME",
        "INSTITUTE_FULL_NAME_HI",
        "INSTITUTE_TAGLINE",
        "INSTITUTE_TAGLINE_HI",
        "INSTITUTE_ADDRESS",
        "INSTITUTE_ADDRESS_HI",
        "INSTITUTE_PHONE",
        "INSTITUTE_EMAIL",
        "INSTITUTE_WEBSITE",
        "LOGO_PATH",
        "ABOUT_TEXT",
        "ABOUT_TEXT_HI",
        "COURSES_AND_EXAMS",
        "COURSES_AND_EXAMS_HI",
        "PORTAL_HIGHLIGHTS",
        "PORTAL_HIGHLIGHTS_HI",
        "DEFAULT_ACADEMIC_SESSION",
        "DEFAULT_LANGUAGE",
        "CURRENCY_SYMBOL",
        "CLASS_OPTIONS",
        "BATCH_OPTIONS",
        "STREAM_OPTIONS",
        "THEME_MODE",
        "THEME_PRESET",
    ]
    for k in ordered_keys:
        if k in values and values[k] is not None:
            safe_val = str(values[k]).replace("\r", " ").replace("\n", " ").strip()
            lines.append(f'{k} = "{safe_val.replace(chr(34), chr(39))}"')
    content = "\n".join(lines) + "\n"
    try:
        fd, tmp_path = tempfile.mkstemp(prefix=".institute_cfg_", suffix=".tmp", dir=os.path.dirname(target))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(content)
            os.replace(tmp_path, target)
        finally:
            if os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
        return True, target
    except Exception as exc:
        log_app(f"Setup wizard failed to write institute.cfg: {exc}", level="warning")
        return False, str(exc)


def _upsert_setting(conn: Any, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO institute_settings (setting_key, setting_value) VALUES (?, ?) "
        "ON CONFLICT(setting_key) DO UPDATE SET setting_value = excluded.setting_value",
        (str(key), str(value)),
    )


def _clear_settings_cfg_cache() -> None:
    try:
        import app.config.settings as _s
        _s._CFG_CACHE = {}
        _s._CFG_MTIME = 0.0
    except Exception:
        pass


_WEAK_PASSWORDS = {
    "admin123", "admin1234", "password", "password1", "password123",
    "12345678", "123456789", "1234567890", "qwerty123", "principal123",
    "welcome123", "letmein123", "institute123", "changeme", "changeme123",
}


def _apply_setup_submission(*, is_authenticated_admin: bool) -> Tuple[bool, str, int]:
    """Validate and apply the 4-step web setup wizard payload."""
    form = request.form
    is_json = request.is_json
    data = request.get_json(silent=True) if is_json else form
    if not data:
        return False, "Missing setup form data.", 400

    inst_name = " ".join(str(data.get("institute_name") or data.get("short_name") or "").strip().split())[:80]
    inst_name_hi = " ".join(str(data.get("institute_name_hi") or "").strip().split())[:100]
    inst_full = " ".join(str(data.get("institute_full_name") or data.get("full_name") or inst_name).strip().split())[:140]
    inst_full_hi = " ".join(str(data.get("institute_full_name_hi") or "").strip().split())[:180]
    tagline = " ".join(str(data.get("institute_tagline") or data.get("tagline") or "").strip().split())[:180]
    tagline_hi = " ".join(str(data.get("institute_tagline_hi") or "").strip().split())[:220]
    inst_addr = " ".join(str(data.get("institute_address") or data.get("address") or "").strip().split())[:240]
    inst_addr_hi = " ".join(str(data.get("institute_address_hi") or "").strip().split())[:280]
    about_text = str(data.get("about_text") or "").strip()[:600]
    about_text_hi = str(data.get("about_text_hi") or "").strip()[:800]
    courses_en = str(data.get("courses_and_exams") or "").strip()[:400]
    courses_hi = str(data.get("courses_and_exams_hi") or "").strip()[:500]
    highlights_en = str(data.get("portal_highlights") or "").strip()[:500]
    highlights_hi = str(data.get("portal_highlights_hi") or "").strip()[:600]
    inst_phone = str(data.get("institute_phone") or "").strip()[:30]
    inst_email = str(data.get("institute_email") or "").strip().lower()[:120]
    inst_website = str(data.get("institute_website") or "").strip()[:180]
    acad_session = str(data.get("academic_session") or "2026-27").strip()[:24]
    default_lang = str(data.get("default_language") or "en").strip().lower()
    if default_lang not in ("en", "hi"):
        default_lang = "en"
    currency_sym = str(data.get("currency_symbol") or "₹").strip()[:6] or "₹"
    theme_mode = str(data.get("theme_mode") or "light").strip().lower()
    if theme_mode not in ("light", "dark"):
        theme_mode = "light"
    theme_preset = str(data.get("theme_preset") or "indigo").strip().lower()[:24]
    class_opts = str(data.get("class_options") or "").strip()[:400]
    batch_opts = str(data.get("batch_options") or "").strip()[:400]
    stream_opts = str(data.get("stream_options") or "").strip()[:400]

    new_username = str(data.get("admin_username") or data.get("new_username") or data.get("username") or "").strip()
    admin_full_name = " ".join(str(data.get("admin_full_name") or "").strip().split())[:120]
    admin_email = str(data.get("admin_email") or "").strip().lower()[:120]
    raw_admin_phone = str(data.get("admin_phone") or "").strip()
    admin_phone, _ = validate_phone(raw_admin_phone, required=False)
    current_pw = str(data.get("current_password") or "")
    new_pw = str(data.get("new_password") or data.get("admin_password") or data.get("password") or "")
    confirm_pw = str(data.get("confirm_password") or new_pw)

    if len(admin_full_name) < 2:
        return False, "Admin Full Name is required (at least 2 characters).", 400
    if len(inst_name) < 2:
        return False, "Institute Short Name must be at least 2 characters.", 400
    if new_username and not USERNAME_RE.match(new_username):
        return False, "Admin username must be 3-40 characters (letters, numbers, ., _, @, -).", 400
    if new_pw:
        if len(new_pw) < 8:
            return False, "New admin password must be at least 8 characters.", 400
        if new_pw.strip().lower() in _WEAK_PASSWORDS or (new_username and new_pw.strip().lower() == new_username.lower()):
            return False, "Please choose a stronger password (avoid common words like 'admin123' or your username).", 400
        if new_pw != confirm_pw:
            return False, "New password and confirmation do not match.", 400

    conn = get_db_connection()
    now_str = now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")
    existing_cfg = get_institute_config()
    eff_logo_path = str(existing_cfg.get("LOGO_PATH") or "image/logo.jpg").strip()
    try:
        admin_count = int(conn.execute("SELECT COUNT(*) FROM admins").fetchone()[0])

        if admin_count == 0:
            if not new_username or not new_pw:
                return False, "Admin username and password (min 8 characters) are required for initial setup.", 400
            conn.execute(
                """
                INSERT INTO admins (username, password_hash, full_name, email, phone, profile_completed, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, 1, ?, ?)
                """,
                (new_username, hash_password(new_pw), admin_full_name, admin_email, admin_phone, now_str, now_str),
            )
            _set_meta(conn, "initial_admin_seeded", "1")
            _set_meta(conn, "admin_credentials_customized", "1")
            target_admin_id = int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])
            target_username = new_username
        elif is_authenticated_admin:
            aid = int(session.get("admin_id") or 0)
            adm = conn.execute("SELECT * FROM admins WHERE id = ?", (aid,)).fetchone()
            if not adm:
                return False, "Administrator account not found.", 404
            target_username = new_username or str(adm["username"])
            changing_creds = bool(new_pw) or (target_username.lower() != str(adm["username"]).lower())
            if changing_creds:
                if not current_pw or not verify_password(str(adm["password_hash"]), current_pw):
                    return False, "Please enter your valid current password to change the admin username or password.", 400
                if target_username.lower() != str(adm["username"]).lower():
                    dup = conn.execute(
                        "SELECT 1 FROM admins WHERE LOWER(username) = LOWER(?) AND id != ?",
                        (target_username, aid),
                    ).fetchone()
                    if dup:
                        return False, f"Username '{target_username}' is already taken.", 400
            pw_hash = hash_password(new_pw) if new_pw else str(adm["password_hash"])
            conn.execute(
                "UPDATE admins SET username=?, password_hash=?, full_name=?, email=?, phone=?, profile_completed=1, updated_at=? WHERE id=?",
                (target_username, pw_hash, admin_full_name, admin_email, admin_phone, now_str, aid),
            )
            if changing_creds:
                _set_meta(conn, "admin_credentials_customized", "1")
            session["admin_username"] = target_username
            session["admin_name"] = admin_full_name
            target_admin_id = aid
        else:
            adm = conn.execute("SELECT * FROM admins ORDER BY id ASC LIMIT 1").fetchone()
            if not adm:
                return False, "No administrator found.", 400
            if not new_username or not new_pw:
                return False, "Please choose a new Admin username and strong password (min 8 chars).", 400
            conn.execute(
                "UPDATE admins SET username=?, password_hash=?, full_name=?, email=?, phone=?, profile_completed=1, updated_at=? WHERE id=?",
                (new_username, hash_password(new_pw), admin_full_name, admin_email, admin_phone, now_str, int(adm["id"])),
            )
            _set_meta(conn, "admin_credentials_customized", "1")
            target_admin_id = int(adm["id"])
            target_username = new_username

        # Optional Institute Logo upload (wired live into LOGO_PATH + institute_settings)
        logo_file = request.files.get("institute_logo") if not is_json else None
        if logo_file and logo_file.filename:
            from app.config.settings import UPLOAD_DIR
            from app.services.portal_helpers import ALLOWED_PHOTO_EXTS, MAX_PHOTO_BYTES
            fname, ferr = save_validated_upload(logo_file, "institute_logo", ALLOWED_PHOTO_EXTS, MAX_PHOTO_BYTES, "Institute Logo", UPLOAD_DIR)
            if ferr:
                return False, ferr, 400
            if fname:
                eff_logo_path = f"uploads/{fname}"
                _upsert_setting(conn, "institute_logo_file", fname)
                _upsert_setting(conn, "institute_logo_path", eff_logo_path)

        # Persist institute & appearance settings in Main DB
        db_settings = {
            "institute_name": inst_name,
            "institute_name_hi": inst_name_hi,
            "institute_full_name": inst_full,
            "institute_full_name_hi": inst_full_hi,
            "institute_tagline": tagline,
            "institute_tagline_hi": tagline_hi,
            "institute_address": inst_addr,
            "institute_address_hi": inst_addr_hi,
            "institute_phone": inst_phone,
            "institute_email": inst_email,
            "institute_website": inst_website,
            "about_text": about_text,
            "about_text_hi": about_text_hi,
            "courses_and_exams": courses_en,
            "courses_and_exams_hi": courses_hi,
            "portal_highlights": highlights_en,
            "portal_highlights_hi": highlights_hi,
            "default_academic_session": acad_session,
            "default_language": default_lang,
            "currency_symbol": currency_sym,
            "theme_mode": theme_mode,
            "theme_preset": theme_preset,
        }
        from app.config.settings import parse_csv_options
        norm_classes = ", ".join(parse_csv_options(class_opts))
        norm_batches = ", ".join(parse_csv_options(batch_opts))
        if norm_classes:
            db_settings["class_options"] = norm_classes
        if norm_batches:
            db_settings["batch_options"] = norm_batches
        if stream_opts:
            db_settings["stream_options"] = stream_opts
        for k, v in db_settings.items():
            _upsert_setting(conn, k, v)

        for mdef in MODULE_DEFINITIONS:
            mkey = mdef["key"]
            if is_json and "modules" in data and isinstance(data["modules"], dict):
                enabled = bool(data["modules"].get(mkey, True))
            elif mkey in data:
                enabled = str(data.get(mkey)).lower() in ("1", "true", "on", "yes")
            elif not is_json and data.get("modules_submitted") == "1":
                enabled = False
            else:
                continue
            _upsert_setting(conn, mkey, "1" if enabled else "0")

        try:
            conn.execute(
                "UPDATE coaching_centres SET name=?, full_name=?, tagline=? WHERE id=1",
                (inst_name, inst_full, tagline),
            )
        except Exception:
            pass

        _set_meta(conn, "web_setup_completed", "1")
        conn.commit()
    finally:
        conn.close()

    # Sync live appearance service cache without clobbering custom appearance fields
    try:
        from app.modules.administration.theme_appearance_service import (
            ALLOWED_PRESETS,
            get_institute_appearance,
            save_institute_appearance,
        )
        cur_app = get_institute_appearance()
        merged_app = {
            "theme_mode": theme_mode,
            "theme_preset": theme_preset,
            "theme_font": cur_app.get("theme_font", "system"),
            "theme_spacing": cur_app.get("theme_spacing", "comfortable"),
            "theme_radius": cur_app.get("theme_radius", "16"),
            "theme_sidebar_state": cur_app.get("theme_sidebar_state", "expanded"),
            "theme_allow_user_override": cur_app.get("theme_allow_user_override", "1"),
        }
        if theme_preset != cur_app.get("theme_preset") and theme_preset in ALLOWED_PRESETS:
            p_cols = ALLOWED_PRESETS[theme_preset]
            merged_app.update({
                "theme_primary": p_cols["primary"],
                "theme_secondary": p_cols["secondary"],
                "theme_accent": p_cols["accent"],
                "theme_sidebar": p_cols["sidebar"],
                "theme_bg": p_cols["bg"],
            })
        else:
            merged_app.update({
                "theme_primary": cur_app.get("theme_primary", "#5e35f2"),
                "theme_secondary": cur_app.get("theme_secondary", "#3ed598"),
                "theme_accent": cur_app.get("theme_accent", "#ff5c8d"),
                "theme_sidebar": cur_app.get("theme_sidebar", "#5e35f2"),
                "theme_bg": cur_app.get("theme_bg", "#f4f6fc"),
            })
        save_institute_appearance(merged_app, updated_by=f"setup:{target_username}")
    except Exception:
        pass
    try:
        from app.core.cache import ttl_invalidate
        from app.services.portal_helpers import invalidate_search_cache
        ttl_invalidate()
        invalidate_search_cache()
    except Exception:
        pass

    _write_institute_cfg_atomic({
        "INSTITUTE_NAME": inst_name,
        "INSTITUTE_NAME_HI": inst_name_hi,
        "INSTITUTE_FULL_NAME": inst_full,
        "INSTITUTE_FULL_NAME_HI": inst_full_hi,
        "INSTITUTE_TAGLINE": tagline,
        "INSTITUTE_TAGLINE_HI": tagline_hi,
        "INSTITUTE_ADDRESS": inst_addr,
        "INSTITUTE_ADDRESS_HI": inst_addr_hi,
        "INSTITUTE_PHONE": inst_phone,
        "INSTITUTE_EMAIL": inst_email,
        "INSTITUTE_WEBSITE": inst_website,
        "LOGO_PATH": eff_logo_path,
        "ABOUT_TEXT": about_text,
        "ABOUT_TEXT_HI": about_text_hi,
        "COURSES_AND_EXAMS": courses_en,
        "COURSES_AND_EXAMS_HI": courses_hi,
        "PORTAL_HIGHLIGHTS": highlights_en,
        "PORTAL_HIGHLIGHTS_HI": highlights_hi,
        "DEFAULT_ACADEMIC_SESSION": acad_session,
        "DEFAULT_LANGUAGE": default_lang,
        "CURRENCY_SYMBOL": currency_sym,
        "CLASS_OPTIONS": norm_classes or class_opts,
        "BATCH_OPTIONS": norm_batches or batch_opts,
        "STREAM_OPTIONS": stream_opts,
        "THEME_MODE": theme_mode,
        "THEME_PRESET": theme_preset,
    })
    _clear_settings_cfg_cache()

    rotate_csrf_token()
    record_audit_event(
        "web_setup_completed",
        actor_role="admin",
        actor_id=target_admin_id,
        actor_name=admin_full_name,
        target_type="system",
        target_id=1,
        summary=f"Completed web setup wizard for {inst_name} (admin @{target_username})",
    )
    return True, f"Setup complete! '{inst_full}' is ready. Admin account: @{target_username}.", 200


@setup_bp.route("/setup", methods=["GET", "POST"])
def public_setup_wizard() -> Any:
    """Unauthenticated first-time setup route — strictly locked out after setup completes."""
    status = get_setup_status()
    if not status["unauth_allowed"]:
        if session.get("admin_id"):
            return redirect(url_for("setup.admin_setup_wizard"))
        if request.method == "POST" or is_api_request():
            return jsonify({"ok": False, "error": "Initial setup is already completed and locked."}), 403
        flash("Initial setup is already completed. Please sign in as Administrator.", "info")
        return redirect(url_for("public.portal_home", role="admin"))

    if request.method == "POST":
        if is_rate_limited("public_setup_wizard", max_attempts=10, window_sec=900):
            err_msg = "Too many setup attempts from this IP. Please wait 15 minutes and try again."
            if request.is_json or is_api_request():
                return jsonify({"ok": False, "error": err_msg}), 429
            flash(err_msg, "danger")
            return redirect(url_for("setup.public_setup_wizard"))
        ok, msg, code = _apply_setup_submission(is_authenticated_admin=False)
        if request.is_json or is_api_request():
            return jsonify({"ok": ok, "message": msg if ok else None, "error": None if ok else msg}), code
        flash(msg, "success" if ok else "danger")
        if ok:
            return redirect(url_for("public.portal_home", role="admin"))

    from app.config.settings import build_effective_cfg
    from app.database.schema import get_all_settings
    eff_cfg_data, _, _ = build_effective_cfg(get_institute_config(), get_all_settings(), "en")
    return render_template(
        "setup/wizard.html",
        is_admin_mode=False,
        mandatory_setup=True,
        setup_status=status,
        admin={},
        cfg_data=eff_cfg_data,
        module_flags=get_module_flags(),
        module_defs=MODULE_DEFINITIONS,
    )


@setup_bp.route("/admin/setup", methods=["GET", "POST"])
@admin_required
@admin_permission_required("manage_settings")
def admin_setup_wizard() -> Any:
    """Authenticated Admin 4-step setup & reconfiguration wizard."""
    if request.method == "POST":
        ok, msg, code = _apply_setup_submission(is_authenticated_admin=True)
        if request.is_json or is_api_request():
            return jsonify({"ok": ok, "message": msg if ok else None, "error": None if ok else msg}), code
        flash(msg, "success" if ok else "danger")
        if ok:
            return redirect(url_for("admin.admin_dashboard"))

    aid = int(session["admin_id"])
    conn = get_db_connection()
    try:
        adm = conn.execute("SELECT * FROM admins WHERE id = ?", (aid,)).fetchone()
    finally:
        conn.close()

    from app.config.settings import build_effective_cfg
    from app.database.schema import get_all_settings
    eff_cfg_data, _, _ = build_effective_cfg(get_institute_config(), get_all_settings(), "en")
    return render_template(
        "setup/wizard.html",
        is_admin_mode=True,
        mandatory_setup=is_admin_mandatory_setup_required(aid),
        setup_status=get_setup_status(),
        admin=dict(adm) if adm else {},
        cfg_data=eff_cfg_data,
        module_flags=get_module_flags(),
        module_defs=MODULE_DEFINITIONS,
    )
