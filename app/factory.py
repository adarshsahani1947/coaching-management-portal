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
from typing import Any, Dict, Tuple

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
from app.core.india_geography_data import COUNTRIES, DEFAULT_GEO, INDIA_STATES_UTS, get_geo_cascade_json
from app.modules.administration.admin_routes import admin_bp
from app.modules.developer.developer_routes import developer_bp
from app.modules.users.auth_and_public_routes import public_bp
from app.modules.examinations.exam_qr_scanner_routes import scanner_bp
from app.modules.students.student_routes import student_bp
from app.modules.teachers.teacher_routes import teacher_bp
from app.modules.examinations.mocktest_routes import mocktest_bp
from app.modules.ai_assistant.ai_assistant_routes import ai_bp
from app.core.security import (
    clear_web_db_token,
    clear_web_role_session,
    get_active_web_session,
    get_csrf_token,
    is_api_request,
    is_safe_redirect,
)
from app.services.portal_helpers import (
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


def build_pwa_manifest_payload() -> Dict[str, Any]:
    """Return canonical PWA manifest dictionary shared by /manifest.json and /manifest.webmanifest."""
    cfg = get_institute_config()
    return {
        "name": str(cfg.get("INSTITUTE_FULL_NAME") or cfg.get("SUITE_NAME") or "Coaching Management Portal"),
        "short_name": str(cfg.get("INSTITUTE_NAME") or "Portal")[:24],
        "description": str(cfg.get("INSTITUTE_TAGLINE") or "Coaching Management Portal"),
        "start_url": "/",
        "display": "standalone",
        "background_color": "#f0f9ff",
        "theme_color": str(cfg.get("THEME_PRIMARY") or "#0284c7"),
        "icons": [
            {"src": url_for("static", filename=cfg.get("FAVICON_PATH", "image/favicon.png")), "sizes": "192x192", "type": "image/png"},
            {"src": url_for("static", filename=cfg.get("LOGO_PATH", "image/logo.jpg")), "sizes": "512x512", "type": "image/jpeg"},
        ],
    }


def create_app(test_config: Dict[str, Any] | None = None) -> Flask:
    """Create and configure the Coaching Management Portal Flask application."""
    app = Flask(
        __name__,
        template_folder=os.path.join(BASE_DIR, "app", "templates"),
        static_folder=os.path.join(BASE_DIR, "app", "static"),
    )
    if os.environ.get("TRUST_PROXY", "").strip() == "1":
        # Never trust X-Forwarded-Host unconditionally (x_host=0); validate ALLOWED_HOSTS below.
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=0)  # type: ignore[method-assign]
    app.secret_key = resolve_flask_secret_key()

    env_mode = (os.environ.get("AS_ENV") or os.environ.get("FLASK_ENV") or "").strip().lower()
    raw_secure = os.environ.get("SESSION_COOKIE_SECURE", "").strip()
    is_https = (
        raw_secure == "1"
        or bool(os.environ.get("PYTHONANYWHERE_DOMAIN"))
        or (env_mode == "production" and raw_secure != "0")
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

    if os.environ.get("SKIP_STARTUP_MIGRATIONS", "").strip() != "1":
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
    from app.core.observability import init_optional_sentry
    init_optional_sentry()

    from app.modules.administration.platform_settings_routes import platform_ext_bp
    from app.modules.privacy.privacy_routes import privacy_bp
    from app.modules.administration.feature_control_center import control_bp
    from app.modules.administration.centres_and_branches import tenants_bp
    from app.api.v1.portal_api_routes import api_v1_ext_bp
    from exam_system.exam_hub_routes import exams_hub_bp
    from app.modules.setup.setup_wizard_routes import setup_bp
    from app.modules.productivity.productivity_routes import productivity_bp
    from app.modules.upgrades.portal_upgrades_routes import upgrades_bp
    app.register_blueprint(platform_ext_bp)
    app.register_blueprint(privacy_bp)
    app.register_blueprint(control_bp)
    app.register_blueprint(tenants_bp)
    app.register_blueprint(api_v1_ext_bp)
    app.register_blueprint(exams_hub_bp)
    app.register_blueprint(setup_bp)
    app.register_blueprint(productivity_bp)
    app.register_blueprint(upgrades_bp)

    # Register localization & formatting filters
    from app.services.localization_service import format_indian_date, format_inr, normalize_lang, translate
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
        from app.modules.examinations.mocktest_routes import public_catalog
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
        g.request_id = (request.headers.get("X-Request-ID") or "").strip()[:64] or _sec.token_hex(8)

        # Validate Host header against ALLOWED_HOSTS when explicitly configured (exempt loopback health probes)
        allowed_hosts_raw = (app.config.get("ALLOWED_HOSTS") or os.environ.get("ALLOWED_HOSTS") or "").strip()
        is_loopback_probe = (
            request.path in ("/healthz", "/readyz")
            and (request.remote_addr or "") in ("127.0.0.1", "::1")
        )
        if allowed_hosts_raw and not is_loopback_probe:
            allowed_set = {h.strip().lower() for h in allowed_hosts_raw.split(",") if h.strip()}
            req_host = (request.host or "").split(":", 1)[0].strip().lower()
            if allowed_set and req_host not in allowed_set:
                log_app(f"Blocked untrusted Host header: {req_host!r}", level="warning")
                if is_api_request():
                    return jsonify({"ok": False, "error": "Invalid Host header."}), 400
                return Response("Invalid Host header.", status=400, mimetype="text/plain")

        if request.endpoint == "static":
            return None

        if (
            request.method in ("POST", "PUT", "PATCH", "DELETE")
            and not app.config.get("WTF_CSRF_DISABLED")
            and request.path != "/api/webhooks/payment"
        ):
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
                from urllib.parse import urlsplit
                ref = request.referrer or ""
                if ref:
                    parts = urlsplit(ref)
                    if not parts.netloc or parts.netloc == request.host:
                        rel = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
                        if is_safe_redirect(rel):
                            return redirect(rel)
                return redirect(url_for("public.portal_home"))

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

        _non_sliding_eps = {
            "public.session_clock",
            "public.session_heartbeat",
            "public.session_save_state",
            "public.session_restore_state",
            "public.session_clear_state",
        }
        if (now_ts - last_f) > timeout_sec:
            if uid and tbl:
                clear_web_db_token(tbl, uid)
            clear_web_role_session(role)
            if request.method == "GET" and not is_api_request():
                resume_path = request.full_path.rstrip("?") if request.query_string else request.path
                if is_safe_redirect(resume_path) and not resume_path.startswith(("/login", "/logout", "/developer/login")):
                    session["post_login_resume_url"] = resume_path
            msg = f"Signed out automatically after {timeout_sec // 60} minutes of browser inactivity. Your saved state will be restored on sign-in."
            if is_api_request():
                return jsonify({"ok": False, "session_expired": True, "error": msg}), 401
            flash(msg, "warning")
            if role == "developer":
                return redirect(url_for("developer.developer_login"))
            return redirect(url_for("public.portal_home", role=role))

        # Authoritative server-side session lifecycle check (never relies on browser close)
        sid = str(session.get(f"{role}_sid") or "")
        if sid and uid and tbl:
            from app.core.sessions import validate_and_touch_server_session
            slide = request.endpoint not in _non_sliding_eps
            s_ok, s_reason, _s_rem = validate_and_touch_server_session(
                sid, role, int(uid), idle_timeout_sec=timeout_sec, slide=slide, now_ts=now_ts
            )
            if not s_ok:
                clear_web_role_session(role)
                if request.method == "GET" and not is_api_request() and s_reason == "expired":
                    resume_path = request.full_path.rstrip("?") if request.query_string else request.path
                    if is_safe_redirect(resume_path) and not resume_path.startswith(("/login", "/logout", "/developer/login")):
                        session["post_login_resume_url"] = resume_path
                msg = (
                    "Your account has been disabled. Please contact Administration."
                    if s_reason == "account_disabled"
                    else f"Your session expired or was revoked ({s_reason}). Please sign in again."
                )
                if is_api_request():
                    return jsonify({"ok": False, "session_expired": True, "reason": s_reason, "error": msg}), 401
                flash(msg, "warning")
                if role == "developer":
                    return redirect(url_for("developer.developer_login"))
                return redirect(url_for("public.portal_home", role=role))

        # Enforce time-limited, revocable Developer Principal Bridge grants on every request
        if role == "admin" and session.get("emergency_grant_uid"):
            grant_uid = str(session.get("emergency_grant_uid") or "")
            try:
                grant_exp = float(session.get("emergency_grant_exp") or 0.0)
            except (TypeError, ValueError):
                grant_exp = 0.0
            grant_valid = False
            if grant_uid and now_ts < grant_exp:
                try:
                    gconn = get_db_connection()
                    grow = gconn.execute(
                        "SELECT expires_at_ts, revoked FROM emergency_access_grants WHERE grant_uid = ?",
                        (grant_uid,),
                    ).fetchone()
                    gconn.close()
                    if grow and int(grow["revoked"] or 0) == 0 and now_ts < float(grow["expires_at_ts"] or 0.0):
                        grant_valid = True
                except Exception as exc:
                    log_app(f"Emergency grant check error: {exc}", level="warning")
            if not grant_valid:
                if uid and tbl:
                    clear_web_db_token(tbl, uid)
                clear_web_role_session("admin")
                msg = "Emergency Principal Bridge session expired or was revoked."
                if is_api_request():
                    return jsonify({"ok": False, "session_expired": True, "error": msg}), 401
                flash(msg, "warning")
                return redirect(url_for("developer.developer_console"))

        # Single-session enforcement + forced password-change enforcement after emergency reset
        if uid and tbl and tok_key and session.get(tok_key):
            try:
                conn = get_db_connection()
                row = conn.execute(
                    f"SELECT active_session_token, COALESCE(must_change_password, 0) AS must_change_password, COALESCE(status, 'Active') AS status FROM {tbl} WHERE id = ?",  # nosec B608
                    (uid,),
                ).fetchone()
                conn.close()
                if row:
                    g._as_session_status = str(row["status"] if row["status"] is not None else "Active")
                db_tok = (row["active_session_token"] or "") if row else ""
                sess_tok = session.get(tok_key) or ""
                if not db_tok or not sess_tok or not hmac.compare_digest(db_tok, sess_tok):
                    clear_web_role_session(role)
                    msg = "Your account was signed in from another browser session. This session has been closed."
                    if is_api_request():
                        return jsonify({"ok": False, "kicked_out": True, "error": msg}), 401
                    flash(msg, "warning")
                    if role == "developer":
                        return redirect(url_for("developer.developer_login"))
                    return redirect(url_for("public.portal_home", role=role))
                if row and int(row["must_change_password"] or 0) == 1:
                    pw_target_map = {
                        "admin": "admin.admin_profile",
                        "teacher": "teacher.teacher_profile",
                        "student": "student.student_profile",
                        "developer": "developer.developer_console",
                    }
                    target_ep = pw_target_map.get(role)
                    allowed_pw_eps = {
                        target_ep,
                        "public.logout",
                        "developer.developer_logout",
                        "public.session_clock",
                        "public.session_heartbeat",
                        "public.session_save_state",
                        "public.session_restore_state",
                        "public.session_clear_state",
                        "public.health_check",
                        "healthz",
                        "readyz",
                        "static",
                    }
                    if target_ep and request.endpoint not in allowed_pw_eps:
                        msg = "Your password was reset by an administrator/developer. Please set a new password before continuing."
                        if is_api_request():
                            return jsonify({"ok": False, "password_change_required": True, "error": msg}), 428
                        flash(msg, "warning")
                        return redirect(url_for(target_ep))
            except Exception as exc:
                log_app(f"Single-session token check error: {exc}", level="warning")
                clear_web_role_session(role)
                msg = "Unable to verify active session. Please sign in again."
                if is_api_request():
                    return jsonify({"ok": False, "session_expired": True, "error": msg}), 401
                flash(msg, "warning")
                return redirect(url_for("public.portal_home"))

        if request.endpoint not in _non_sliding_eps:
            session[act_key] = now_ts
            if uid and tbl and (now_ts - last_f) >= 20.0:
                from app.core.security import touch_web_session_activity
                touch_web_session_activity(tbl, uid, now_ts)

        # Enforce mandatory first-login Admin Profile & Institute Setup (Name, Logo & Details)
        if role == "admin" and uid:
            allowed_setup_eps = {
                "setup.admin_setup_wizard",
                "setup.public_setup_wizard",
                "admin.admin_profile",
                "public.logout",
                "public.session_clock",
                "public.session_heartbeat",
                "public.session_save_state",
                "public.session_restore_state",
                "public.session_clear_state",
                "public.serve_private_media",
                "public.serve_exam_media",
                "switch_language",
                "public.health_check",
                "healthz",
                "readyz",
                "static",
            }
            if request.endpoint not in allowed_setup_eps:
                from app.modules.setup.setup_wizard_routes import is_admin_mandatory_setup_required
                if is_admin_mandatory_setup_required(int(uid)):
                    if is_api_request():
                        return jsonify({
                            "ok": False,
                            "setup_required": True,
                            "error": "Please complete your mandatory Admin Profile and Institute Setup first.",
                            "redirect_url": url_for("setup.admin_setup_wizard"),
                        }), 428
                    flash(
                        "Welcome! Please complete your mandatory Admin Profile and Institute Setup (Name, Logo & Details) to unlock the portal.",
                        "info",
                    )
                    return redirect(url_for("setup.admin_setup_wizard"))
        return None

    @app.after_request
    def _security_headers_and_log(response: Response) -> Response:
        nonce = getattr(g, "csp_nonce", "")
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault("Permissions-Policy", "geolocation=(), microphone=(), camera=(self)")
        response.headers.setdefault("X-Request-ID", str(getattr(g, "request_id", "")))
        script_src = (
            f"script-src 'self' 'nonce-{nonce}'; script-src-elem 'self' 'nonce-{nonce}'; script-src-attr 'none'; "
            if nonce
            else "script-src 'self'; script-src-elem 'self'; script-src-attr 'none'; "
        )
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; "
            + script_src
            + "worker-src 'self' blob:; "
            + "style-src 'self' 'unsafe-inline'; "
            + "img-src 'self' data: blob:; "
            + "media-src 'self' blob:; "
            + "font-src 'self' data:; "
            + "connect-src 'self'; "
            + "object-src 'none'; "
            + "frame-ancestors 'self'; "
            + "base-uri 'self'; "
            + "form-action 'self';",
        )
        if request.is_secure or os.environ.get("PYTHONANYWHERE_DOMAIN"):
            response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        if request.endpoint == "static":
            response.headers.setdefault("Vary", "Accept-Encoding")
            if request.args.get("v"):
                response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        else:
            elapsed_ms = (time.perf_counter() - getattr(g, "_req_start", time.perf_counter())) * 1000.0
            role, _, _, _, _ = get_active_web_session()
            if app.debug or app.testing:
                response.headers["X-Response-Time-Ms"] = f"{elapsed_ms:.1f}"
                response.headers["X-Query-Count"] = str(getattr(g, "_db_query_count", 0))
            if (role or request.path.startswith("/api/v1/")) and not request.path.startswith("/exam-media/"):
                response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, private"
                response.headers["Pragma"] = "no-cache"
                response.headers["Expires"] = "0"
            log_access(request.method, request.path, response.status_code, elapsed_ms, role or "guest", request.remote_addr or "-")
        pp_cookie = getattr(g, "_set_per_page_cookie", None)
        if pp_cookie is not None:
            response.set_cookie(
                "cmp_per_page",
                str(int(pp_cookie)),
                max_age=31536000,
                samesite="Lax",
                secure=bool(request.is_secure or os.environ.get("PYTHONANYWHERE_DOMAIN")),
                httponly=False,
            )
        return response

    @app.route("/healthz")
    def healthz() -> Any:
        """Fast liveness probe (zero DB dependency)."""
        return jsonify({"ok": True, "status": "alive"}), 200

    @app.route("/readyz")
    def readyz() -> Any:
        """Readiness probe verifying connectivity to BOTH Main SQLite DB and Exam SQLite DB."""
        checks: Dict[str, str] = {}
        ok = True
        try:
            conn = get_db_connection(reuse_request=False)
            try:
                conn.execute("SELECT 1").fetchone()
                checks["main_db"] = "ok"
            finally:
                conn.close()
        except Exception as exc:  # noqa: BLE001
            ok = False
            checks["main_db"] = f"error: {type(exc).__name__}"
        try:
            from exam_system.database.connection import get_exam_db_connection

            econn = get_exam_db_connection(reuse_request=False)
            try:
                econn.execute("SELECT 1").fetchone()
                checks["exam_db"] = "ok"
            finally:
                econn.close()
        except Exception as exc:  # noqa: BLE001
            ok = False
            checks["exam_db"] = f"error: {type(exc).__name__}"
        return jsonify({"ok": ok, "status": "ready" if ok else "degraded", "checks": checks}), (200 if ok else 503)

    def _log_route_error(status_code: int, err: Any, error_type: str = "route_error") -> None:
        try:
            role, uid, _, _, _ = get_active_web_session()
            rname = str(session.get(f"{role}_name") or session.get(f"{role}_username") or "") if role else ""
            from app.modules.examinations.engine.analytics import record_portal_error
            record_portal_error(
                source="route",
                route_path=request.path,
                http_method=request.method,
                status_code=status_code,
                error_type=error_type,
                message=str(err or f"HTTP {status_code} on {request.path}")[:500],
                details=f"Query: {request.query_string.decode('utf-8', errors='replace')[:300]}" if request.query_string else "",
                reporter_role=role or "guest",
                reporter_id=int(uid or 0),
                reporter_name=rname,
            )
        except Exception:
            pass

    @app.errorhandler(403)
    def _err_403(err: Any) -> Any:
        from flask import render_template
        if request.path.startswith("/mocktest"):
            _log_route_error(403, err, "http_403")
        if is_api_request():
            return jsonify({"ok": False, "data": None, "error": "Access forbidden."}), 403
        return render_template("errors/403.html", error=err), 403

    @app.errorhandler(404)
    def _err_404(err: Any) -> Any:
        from flask import render_template
        if request.path.startswith("/mocktest") and not request.path.startswith("/mocktest/static"):
            _log_route_error(404, err, "http_404")
        if is_api_request():
            return jsonify({"ok": False, "data": None, "error": "Resource not found."}), 404
        return render_template("errors/404.html", error=err), 404

    @app.errorhandler(500)
    def _err_500(err: Any) -> Any:
        from flask import render_template
        _log_route_error(500, err, "http_500")
        if is_api_request():
            return jsonify({"ok": False, "data": None, "error": "Internal server error."}), 500
        return render_template("errors/500.html", error=err), 500

    @app.errorhandler(Exception)
    def _unhandled_error(err: Exception) -> Any:
        if isinstance(err, HTTPException):
            return err
        log_exception(err, request.method, request.path, request.remote_addr or "-")
        _log_route_error(500, err, type(err).__name__)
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
        resp = Response(_json.dumps(build_pwa_manifest_payload()), mimetype="application/manifest+json")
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

    def _is_teacher_class_teacher(teacher_id: int) -> bool:
        try:
            conn = get_db_connection()
            try:
                return bool(
                    conn.execute(
                        "SELECT 1 FROM class_teacher_assignments WHERE teacher_id = ? LIMIT 1",
                        (int(teacher_id),),
                    ).fetchone()
                )
            finally:
                conn.close()
        except Exception:
            return False

    @app.context_processor
    def _inject_globals() -> Dict[str, Any]:
        cfg = get_institute_config()
        settings = get_all_settings()
        modules = get_module_flags()
        role, uid, _, act_key, _ = get_active_web_session()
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
        _is_prod = os.environ.get("AS_ENV", "").strip().lower() == "production"
        _sv_cache: Dict[str, Tuple[float, str]] = app.extensions.setdefault("static_v_cache", {})

        def _static_v(filename: str) -> str:
            now_mono = time.monotonic()
            cached_sv = _sv_cache.get(filename)
            if cached_sv is not None and (_is_prod or (now_mono - cached_sv[0]) < 60.0):
                return url_for("static", filename=filename, v=cached_sv[1])
            try:
                fp = os.path.join(app.static_folder or "", *filename.replace("\\", "/").split("/"))
                mt = int(os.path.getmtime(fp))
                ver = f"{APP_VERSION}.{mt}"
            except OSError:
                ver = APP_VERSION
            _sv_cache[filename] = (now_mono, ver)
            return url_for("static", filename=filename, v=ver)

        from app.config.settings import build_effective_cfg
        from app.modules.setup.setup_wizard_routes import get_setup_status
        eff_cfg, eff_classes, eff_batches = build_effective_cfg(cfg, settings, cur_lang)
        return {
            "cfg": eff_cfg,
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
            "principal_signature_path": __import__("app.config.settings", fromlist=["resolve_existing_media"]).resolve_existing_media(settings.get("principal_signature_path")),
            "class_options": eff_classes,
            "batch_options": eff_batches,
            "stream_options": eff_cfg.get("STREAM_OPTIONS_LIST", []),
            "subject_options": cached_subjects,
            "currency_symbol": eff_cfg.get("CURRENCY_SYMBOL", "₹"),
            "postal_code_label": eff_cfg.get("POSTAL_CODE_LABEL", "PIN / Postal Code"),
            "default_academic_session": get_default_academic_session(),
            "today_iso": now.strftime("%Y-%m-%d"),
            "server_date_str": now.strftime("%d %b %Y"),
            "server_time_str": now.strftime("%I:%M:%S %p"),
            "is_logged_in": bool(role),
            "active_role": role or "",
            "active_user_id": int(uid or 0),
            "teacher_is_class_teacher": _is_teacher_class_teacher(uid) if role == "teacher" and uid else False,
            "inactivity_timeout_sec": timeout_sec,
            "session_remaining_sec": rem_sec,
            "public_notices": cached_notices,
            "config_status": get_config_setup_status(),
            "setup_status": get_setup_status(),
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
            from app.modules.administration.theme_appearance_service import ALLOWED_PRESETS, get_effective_appearance
            role, uid, _, _, _ = get_active_web_session()
            if not uid or role not in ("student", "teacher", "admin", "developer"):
                eff = ttl_get_or_load(
                    f"ctx:appearance_default:{get_db_path()}",
                    lambda: get_effective_appearance(None, None),
                    ttl_sec=30.0,
                )
            else:
                eff = get_effective_appearance(role, int(uid))
            return {"as_appearance": eff, "as_theme_presets": ALLOWED_PRESETS}
        except Exception:
            return {
                "as_appearance": {
                    "theme_mode": "light", "theme_preset": "indigo",
                    "theme_primary": "#5e35f2", "theme_secondary": "#3ed598",
                    "theme_accent": "#ff5c8d", "theme_sidebar": "#5e35f2",
                    "theme_bg": "#f4f6fc", "theme_radius": "16",
                    "theme_font": "system", "theme_spacing": "comfortable",
                    "theme_sidebar_state": "expanded", "theme_allow_user_override": "1",
                    "tokens": {},
                },
                "as_theme_presets": {},
            }

    return app
