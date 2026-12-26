"""
Coaching Management Portal — Flask Application Factory (`app/factory.py`)
Developed by Adarsh Sahani.
Registers all modular blueprints, enforces:
  - CSRF on browser POST/PUT/PATCH/DELETE requests
  - Strict configurable browser inactivity auto-logout (server-side `web_sessions`)
  - Security headers & rotating access/error logs
  - Dynamic global template context (`cfg`, `modules`, `countries`, `india_states`, `csrf_token`)
"""

from __future__ import annotations

import hmac
import os
import time
from typing import Any, Dict

from flask import Flask, Response, flash, g, jsonify, redirect, request, send_from_directory, session, url_for
from werkzeug.exceptions import HTTPException
from werkzeug.middleware.proxy_fix import ProxyFix

from app.config.settings import (
    BASE_DIR,
    MODULE_DEFINITIONS,
    get_config_setup_status,
    get_default_academic_session,
    get_institute_config,
    now_in_timezone,
    resolve_flask_secret_key,
)
from app.database.schema import get_all_settings, get_db_connection, get_module_flags, init_db
from app.core.geo_helper import COUNTRIES, DEFAULT_GEO, INDIA_STATES_UTS, get_geo_cascade_json
from app.modules.administration.routes import admin_bp
from app.modules.developer.routes import developer_bp
from app.modules.users.public_routes import public_bp
from app.modules.examinations.scanner_routes import scanner_bp
from app.modules.students.routes import student_bp
from app.modules.teachers.routes import teacher_bp
from app.modules.examinations.routes import mocktest_bp
from app.modules.ai_assistant.routes import ai_bp
from app.core.security import (
    clear_web_db_token,
    clear_web_role_session,
    get_active_web_session,
    get_csrf_token,
    is_api_request,
    is_safe_redirect,
)
from app.services.domain import (
    format_aadhaar_grouped,
    get_active_notices,
    get_catalog_subjects_safe,
    log_access,
    log_app,
    log_exception,
    normalize_mobile_10,
    safe_student_contact,
    safe_whatsapp_phone,
)


def create_app(test_config: Dict[str, Any] | None = None) -> Flask:
    """Create and configure the Coaching Management Portal Flask application."""
    app = Flask(
        __name__,
        template_folder=os.path.join(BASE_DIR, "app", "templates"),
        static_folder=os.path.join(BASE_DIR, "app", "static"),
    )
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)  # type: ignore[method-assign]
    app.secret_key = resolve_flask_secret_key()

    is_https = (
        os.environ.get("SESSION_COOKIE_SECURE", "").strip() == "1"
        or bool(os.environ.get("PYTHONANYWHERE_DOMAIN"))
    )
    is_debug = os.environ.get("FLASK_DEBUG", "").strip() == "1"
    app.config.update(
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=is_https,
        MAX_CONTENT_LENGTH=8 * 1024 * 1024,
        JSON_SORT_KEYS=False,
        TEMPLATES_AUTO_RELOAD=is_debug,
        SEND_FILE_MAX_AGE_DEFAULT=86400,
    )
    if test_config:
        app.config.update(test_config)

    init_db()
    from exam_system.database.migrations import init_exam_db
    init_exam_db()
    from app.database.connection import close_request_connections
    app.teardown_appcontext(close_request_connections)

    app.register_blueprint(public_bp)
    app.register_blueprint(admin_bp)
    app.register_blueprint(teacher_bp)
    app.register_blueprint(student_bp)
    app.register_blueprint(scanner_bp)
    app.register_blueprint(developer_bp)
    app.register_blueprint(mocktest_bp)
    app.register_blueprint(ai_bp)
    from app.modules.administration.platform_routes import platform_ext_bp
    from app.modules.privacy.routes import privacy_bp
    from app.modules.administration.control_center import control_bp
    from app.modules.administration.tenants import tenants_bp
    from app.api.v1.ext_routes import api_v1_ext_bp
    from exam_system.routes import exams_hub_bp
    app.register_blueprint(platform_ext_bp)
    app.register_blueprint(privacy_bp)
    app.register_blueprint(control_bp)
    app.register_blueprint(tenants_bp)
    app.register_blueprint(api_v1_ext_bp)
    app.register_blueprint(exams_hub_bp)

    # Register localization & formatting filters
    from app.services.i18n import format_indian_date, format_inr, normalize_lang, translate
    app.jinja_env.filters["inr"] = format_inr
    app.jinja_env.filters["indian_date"] = format_indian_date

    @app.route("/lang/<lang_code>")
    def switch_language(lang_code: str) -> Any:
        from urllib.parse import urlsplit
        session["lang"] = normalize_lang(lang_code)
        nxt = (request.args.get("next") or "").strip()
        if nxt and is_safe_redirect(nxt) and not nxt.startswith("/lang/"):
            return redirect(nxt)
        ref = request.referrer or ""
        if ref:
            parts = urlsplit(ref)
            if not parts.netloc or parts.netloc == request.host:
                rel = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
                if is_safe_redirect(rel) and not rel.startswith("/lang/"):
                    return redirect(rel)
        return redirect(url_for("public.portal_home"))

    # Backward-compatible routes for consolidated Mock Test paths
    @app.route("/mock-tests")
    def _compat_public_mock_tests() -> Any:
        from app.modules.examinations.routes import public_catalog
        return public_catalog()

    @app.route("/student/mock-tests")
    def _compat_student_mock_tests() -> Any:
        return redirect(url_for("mocktest.student_dashboard"))

    @app.route("/mock-tests/manage")
    def _compat_manage_mock_tests() -> Any:
        return redirect(url_for("mocktest.manage_console"))

    @app.route("/exam/guest", methods=["GET", "POST"])
    def _alias_exam_guest() -> Any:
        return redirect(url_for("mocktest.guest_exam_entry"), code=307 if request.method == "POST" else 302)

    @app.before_request
    def _enforce_security_and_timeout() -> Any:
        import secrets as _sec
        g._req_start = time.perf_counter()
        g._db_query_count = 0
        g._db_query_ms = 0.0
        g.csp_nonce = _sec.token_urlsafe(16)
        if request.endpoint == "static":
            return None

        if request.method in ("POST", "PUT", "PATCH", "DELETE") and not app.config.get("WTF_CSRF_DISABLED"):
            sent = (
                request.form.get("csrf_token")
                or request.form.get("_csrf_token")
                or request.headers.get("X-CSRFToken")
                or request.headers.get("X-CSRF-Token")
                or ""
            ).strip()
            expected = session.get("_csrf_token") or ""
            if not expected or not sent or not hmac.compare_digest(sent, expected):
                if is_api_request():
                    return jsonify({"ok": False, "error": "Invalid or missing CSRF token."}), 400
                flash("Security token expired. Please submit the form again.", "danger")
                ref = request.referrer or url_for("public.portal_home")
                return redirect(ref if is_safe_redirect(ref) else url_for("public.portal_home"))

        role, uid, tok_key, act_key, tbl = get_active_web_session()
        if not role or not act_key:
            return None

        cfg = get_institute_config()
        timeout_sec = int(cfg.get("INACTIVITY_TIMEOUT_SEC", 600))
        now_ts = time.time()
        try:
            last_f = float(session.get(act_key) or now_ts)
        except (TypeError, ValueError):
            last_f = now_ts

        if (now_ts - last_f) > timeout_sec:
            if uid and tbl:
                clear_web_db_token(tbl, uid)
            clear_web_role_session(role)
            msg = f"Signed out automatically after {timeout_sec // 60} minutes of browser inactivity."
            if is_api_request():
                return jsonify({"ok": False, "session_expired": True, "error": msg}), 401
            flash(msg, "warning")
            return redirect(url_for("public.portal_home"))

        # Authoritative server-side session lifecycle check (never relies on browser close)
        sid = str(session.get(f"{role}_sid") or "")
        if sid and uid and tbl:
            from app.core.sessions import validate_and_touch_server_session
            slide = request.endpoint not in ("public.session_clock", "public.session_heartbeat")
            s_ok, s_reason, _s_rem = validate_and_touch_server_session(
                sid, role, int(uid), idle_timeout_sec=timeout_sec, slide=slide, now_ts=now_ts
            )
            if not s_ok:
                clear_web_role_session(role)
                msg = (
                    "Your account has been disabled. Please contact Administration."
                    if s_reason == "account_disabled"
                    else f"Your session expired or was revoked ({s_reason}). Please sign in again."
                )
                if is_api_request():
                    return jsonify({"ok": False, "session_expired": True, "reason": s_reason, "error": msg}), 401
                flash(msg, "warning")
                return redirect(url_for("public.portal_home"))

        # Single-session enforcement: detect if another browser confirmed session takeover
        if uid and tbl and tok_key and session.get(tok_key):
            try:
                conn = get_db_connection()
                row = conn.execute(f"SELECT active_session_token FROM {tbl} WHERE id = ?", (uid,)).fetchone()
                conn.close()
                db_tok = (row["active_session_token"] or "") if row else ""
                sess_tok = session.get(tok_key) or ""
                if not db_tok or not sess_tok or not hmac.compare_digest(db_tok, sess_tok):
                    clear_web_role_session(role)
                    msg = "Your account was signed in from another browser session. This session has been closed."
                    if is_api_request():
                        return jsonify({"ok": False, "kicked_out": True, "error": msg}), 401
                    flash(msg, "warning")
                    return redirect(url_for("public.portal_home"))
            except Exception as exc:
                log_app(f"Single-session token check error: {exc}", level="warning")

        if request.endpoint not in ("public.session_clock", "public.session_heartbeat"):
            session[act_key] = now_ts
        return None

    @app.after_request
    def _security_headers_and_log(response: Response) -> Response:
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault("Permissions-Policy", "geolocation=(), microphone=(), camera=(self)")
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; "
            "script-src 'self' 'unsafe-inline' 'wasm-unsafe-eval' https://esm.run https://cdn.jsdelivr.net; "
            "worker-src 'self' blob:; "
            "style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data: blob:; "
            "media-src 'self' blob:; "
            "font-src 'self' data:; "
            "connect-src 'self' https://huggingface.co https://*.huggingface.co https://*.hf.co https://*.xethub.hf.co https://raw.githubusercontent.com https://github.com https://objects.githubusercontent.com https://esm.run https://cdn.jsdelivr.net; "
            "frame-ancestors 'self'; "
            "base-uri 'self'; "
            "form-action 'self';",
        )
        if request.is_secure or os.environ.get("PYTHONANYWHERE_DOMAIN"):
            response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        if request.endpoint != "static":
            elapsed_ms = (time.perf_counter() - getattr(g, "_req_start", time.perf_counter())) * 1000.0
            role, _, _, _, _ = get_active_web_session()
            if app.debug or app.testing or role in ("admin", "developer"):
                response.headers["X-Response-Time-Ms"] = f"{elapsed_ms:.1f}"
                response.headers["X-Query-Count"] = str(getattr(g, "_db_query_count", 0))
            if role or request.path.startswith("/api/v1/"):
                response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, private"
                response.headers["Pragma"] = "no-cache"
                response.headers["Expires"] = "0"
            log_access(request.method, request.path, response.status_code, elapsed_ms, role or "guest", request.remote_addr or "-")
        return response

    @app.errorhandler(403)
    def _err_403(err: Any) -> Any:
        from flask import render_template
        if is_api_request():
            return jsonify({"ok": False, "data": None, "error": "Access forbidden."}), 403
        return render_template("errors/403.html", error=err), 403

    @app.errorhandler(404)
    def _err_404(err: Any) -> Any:
        from flask import render_template
        if is_api_request():
            return jsonify({"ok": False, "data": None, "error": "Resource not found."}), 404
        return render_template("errors/404.html", error=err), 404

    @app.errorhandler(500)
    def _err_500(err: Any) -> Any:
        from flask import render_template
        if is_api_request():
            return jsonify({"ok": False, "data": None, "error": "Internal server error."}), 500
        return render_template("errors/500.html", error=err), 500

    @app.errorhandler(Exception)
    def _unhandled_error(err: Exception) -> Any:
        if isinstance(err, HTTPException):
            return err
        log_exception(err, request.method, request.path, request.remote_addr or "-")
        if is_api_request():
            return jsonify({"ok": False, "data": None, "error": "Internal server error."}), 500
        flash("An unexpected error occurred and was recorded in the developer log.", "danger")
        return redirect(url_for("public.portal_home"))

    @app.route("/favicon.ico")
    def _favicon() -> Any:
        ico = os.path.join(app.static_folder or "", "image", "favicon.png")
        if os.path.isfile(ico):
            return send_from_directory(os.path.dirname(ico), os.path.basename(ico))
        return ("", 204)

    @app.route("/robots.txt")
    def _robots_txt() -> Response:
        txt = (
            "User-agent: *\n"
            "Disallow: /admin\n"
            "Disallow: /teacher\n"
            "Disallow: /student\n"
            "Disallow: /developer\n"
            "Disallow: /coder\n"
            "Disallow: /api/\n"
            "Allow: /\n"
        )
        resp = Response(txt, mimetype="text/plain")
        resp.headers["Cache-Control"] = "public, max-age=86400"
        return resp

    @app.route("/manifest.webmanifest")
    def _manifest_webmanifest() -> Response:
        import json as _json
        cfg = get_institute_config()
        name = str(cfg.get("INSTITUTE_FULL_NAME") or cfg.get("SUITE_NAME") or "Coaching Management Portal")
        short = str(cfg.get("INSTITUTE_NAME") or "Portal")[:24]
        manifest = {
            "name": name,
            "short_name": short,
            "start_url": "/",
            "display": "standalone",
            "background_color": "#f0f9ff",
            "theme_color": str(cfg.get("THEME_PRIMARY") or "#0284c7"),
            "icons": [
                {"src": "/favicon.ico", "sizes": "64x64 32x32 16x16", "type": "image/png"},
            ],
        }
        resp = Response(_json.dumps(manifest), mimetype="application/manifest+json")
        resp.headers["Cache-Control"] = "public, max-age=3600"
        return resp

    @app.template_filter("format_aadhaar")
    def _jinja_format_aadhaar(val: Any) -> str:
        return format_aadhaar_grouped(val)

    @app.template_filter("format_mobile10")
    def _jinja_format_mobile10(val: Any) -> str:
        norm, _ = normalize_mobile_10(val, required=False)
        return norm or str(val or "")

    @app.template_filter("wa_phone")
    def _jinja_wa_phone(val_or_rec: Any, rec: Any = None) -> str:
        return safe_whatsapp_phone(val_or_rec, rec)

    @app.template_filter("priv_phone")
    def _jinja_priv_phone(val_or_rec: Any, rec_or_self: Any = None, is_self: bool = False, allow_reveal: bool = False) -> str:
        if isinstance(val_or_rec, dict) or hasattr(val_or_rec, "keys"):
            return safe_student_contact(val_or_rec, "phone", is_self=bool(rec_or_self), allow_reveal=bool(is_self or allow_reveal))
        if isinstance(rec_or_self, dict) or hasattr(rec_or_self, "keys"):
            return safe_student_contact(rec_or_self, "phone", is_self=bool(is_self), allow_reveal=bool(allow_reveal))
        norm, _ = normalize_mobile_10(val_or_rec, required=False)
        return norm or str(val_or_rec or "")

    @app.template_filter("priv_email")
    def _jinja_priv_email(val_or_rec: Any, rec_or_self: Any = None, is_self: bool = False, allow_reveal: bool = False) -> str:
        if isinstance(val_or_rec, dict) or hasattr(val_or_rec, "keys"):
            return safe_student_contact(val_or_rec, "email", is_self=bool(rec_or_self), allow_reveal=bool(is_self or allow_reveal))
        if isinstance(rec_or_self, dict) or hasattr(rec_or_self, "keys"):
            return safe_student_contact(rec_or_self, "email", is_self=bool(is_self), allow_reveal=bool(allow_reveal))
        return str(val_or_rec or "")

    @app.template_filter("priv_aadhaar")
    def _jinja_priv_aadhaar(val_or_rec: Any, rec_or_self: Any = None, is_self: bool = False, allow_reveal: bool = False) -> str:
        if isinstance(val_or_rec, dict) or hasattr(val_or_rec, "keys"):
            return safe_student_contact(val_or_rec, "national_id", is_self=bool(rec_or_self), allow_reveal=bool(is_self or allow_reveal))
        if isinstance(rec_or_self, dict) or hasattr(rec_or_self, "keys"):
            return safe_student_contact(rec_or_self, "national_id", is_self=bool(is_self), allow_reveal=bool(allow_reveal))
        return format_aadhaar_grouped(val_or_rec)

    @app.context_processor
    def _inject_globals() -> Dict[str, Any]:
        cfg = get_institute_config()
        settings = get_all_settings()
        modules = get_module_flags()
        role, _, _, act_key, _ = get_active_web_session()
        timeout_sec = int(cfg.get("INACTIVITY_TIMEOUT_SEC", 600))
        rem_sec = timeout_sec
        if role and act_key:
            try:
                rem_sec = max(0, int(timeout_sec - (time.time() - float(session.get(act_key) or time.time()))))
            except (TypeError, ValueError):
                rem_sec = timeout_sec
        from app.core.cache import ttl_get_or_load
        from app.core.features import get_feature_bool_map
        from app.core.validators.identity import id_type_options_dicts
        from app.database.schema import get_db_path
        from app.version import APP_VERSION
        db_tag = get_db_path()
        cached_subjects = ttl_get_or_load(f"ctx:subjects:{db_tag}", get_catalog_subjects_safe, ttl_sec=30.0)
        cached_notices = (
            ttl_get_or_load(f"ctx:notices:{db_tag}", lambda: get_active_notices(("all", "public"), 6), ttl_sec=30.0)
            if modules.get("module_announcements", True)
            else []
        )
        cur_lang = normalize_lang(session.get("lang") or "en")
        now = now_in_timezone()
        def _static_v(filename: str) -> str:
            try:
                fp = os.path.join(app.static_folder or "", *filename.replace("\\", "/").split("/"))
                mt = int(os.path.getmtime(fp))
                ver = f"{APP_VERSION}.{mt}"
            except OSError:
                ver = APP_VERSION
            return url_for("static", filename=filename, v=ver)

        return {
            "cfg": cfg,
            "settings": settings,
            "modules": modules,
            "feature_flags": get_feature_bool_map(),
            "app_version": APP_VERSION,
            "static_v": _static_v,
            "id_types": id_type_options_dicts(),
            "lang": cur_lang,
            "t": lambda k, default=None: translate(k, cur_lang, default),
            "csp_nonce": getattr(g, "csp_nonce", ""),
            "module_defs": MODULE_DEFINITIONS,
            "countries": COUNTRIES,
            "india_states": INDIA_STATES_UTS,
            "default_geo": DEFAULT_GEO,
            "geo_cascade_json": get_geo_cascade_json(),
            "principal_signature_path": str(settings.get("principal_signature_path") or ""),
            "class_options": cfg.get("CLASS_OPTIONS_LIST", []),
            "batch_options": cfg.get("BATCH_OPTIONS_LIST", []),
            "stream_options": cfg.get("STREAM_OPTIONS_LIST", []),
            "subject_options": cached_subjects,
            "currency_symbol": cfg.get("CURRENCY_SYMBOL", "₹"),
            "postal_code_label": cfg.get("POSTAL_CODE_LABEL", "PIN / Postal Code"),
            "default_academic_session": get_default_academic_session(),
            "today_iso": now.strftime("%Y-%m-%d"),
            "server_date_str": now.strftime("%d %b %Y"),
            "server_time_str": now.strftime("%I:%M:%S %p"),
            "is_logged_in": bool(role),
            "active_role": role or "",
            "inactivity_timeout_sec": timeout_sec,
            "session_remaining_sec": rem_sec,
            "public_notices": cached_notices,
            "config_status": get_config_setup_status(),
            "csrf_token": get_csrf_token,
            "current_year": str(now.year),
            "maintenance_mode": bool(settings.get("maintenance_mode", False)),
            "maintenance_message": str(settings.get("maintenance_message") or ""),
        }

    log_app("Coaching Management Portal Flask application initialized.")

    @app.context_processor
    def _inject_as_appearance():
        try:
            from app.core.cache import ttl_get_or_load
            from app.database.schema import get_db_path
            from app.modules.administration.appearance import get_effective_appearance
            role, uid, _, _, _ = get_active_web_session()
            if not uid or role not in ("student", "teacher", "admin", "developer"):
                return {"as_appearance": ttl_get_or_load(f"ctx:appearance_default:{get_db_path()}", lambda: get_effective_appearance(None, None), ttl_sec=30.0)}
            return {"as_appearance": get_effective_appearance(role, int(uid))}
        except Exception:
            return {"as_appearance": {
                "theme_mode": "original", "theme_preset": "sky",
                "theme_primary": "#0284c7", "theme_secondary": "#0f766e",
                "theme_accent": "#38bdf8", "theme_sidebar": "#e0f2fe",
                "theme_bg": "#f0f9ff", "theme_radius": "14",
                "theme_font": "system", "theme_spacing": "comfortable",
                "theme_sidebar_state": "expanded", "theme_allow_user_override": "1",
            }}

    return app
