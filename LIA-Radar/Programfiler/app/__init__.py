"""Flask-applikation för LIA Radar – IT Security."""
import os
import re
import secrets

from flask import Flask, abort, g, request, session

from app.collectors import ensure_defaults
from app.db import init_db
from app.seed import refresh_seed_examples, seed_if_empty


def create_app() -> Flask:
    app = Flask(__name__, template_folder="../templates", static_folder="../static")
    # A user-provided key is stable across restarts; otherwise use a strong
    # process-local key so no predictable development secret is shipped.
    app.secret_key = os.environ.get("LIA_RADAR_SECRET_KEY") or secrets.token_hex(32)
    trusted_hosts = {"127.0.0.1", "localhost", "[::1]"}
    for candidate in os.environ.get("LIA_RADAR_TRUSTED_HOSTS", "").split(","):
        candidate = candidate.strip().lower()
        if candidate in {"127.0.0.1", "localhost", "[::1]"}:
            trusted_hosts.add(candidate)
        elif re.fullmatch(r"\*\.[a-z0-9.-]+", candidate) and "." in candidate[2:]:
            # Explicit opt-in for a controlled reverse-proxy preview hostname.
            trusted_hosts.add(candidate)
    app.config.update(
        MAX_CONTENT_LENGTH=25 * 1024 * 1024,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        TRUSTED_HOSTS=sorted(trusted_hosts),
    )

    @app.before_request
    def create_csp_nonce():
        g.csp_nonce = secrets.token_urlsafe(18)

    @app.context_processor
    def inject_collection_state():
        from app.collectors.runner import get_collection_status
        try:
            return {"collection_state": get_collection_status()}
        except Exception:
            return {"collection_state": {"status": "idle", "message": "", "summary": {}}}

    @app.context_processor
    def inject_security_nonce():
        return {"csp_nonce": getattr(g, "csp_nonce", "")}

    @app.context_processor
    def inject_csrf_token():
        def csrf_token():
            token = session.get("_csrf_token")
            if not token:
                token = secrets.token_urlsafe(32)
                session["_csrf_token"] = token
            return token
        return {"csrf_token": csrf_token}

    @app.before_request
    def protect_state_changing_forms():
        if request.method == "POST" and not app.testing:
            expected = session.get("_csrf_token", "")
            supplied = request.form.get("csrf_token", "")
            if not expected or not supplied or not secrets.compare_digest(expected, supplied):
                abort(400, description="CSRF-skyddet kunde inte verifiera formuläret. Ladda om sidan och försök igen.")

    @app.after_request
    def add_security_headers(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        nonce = getattr(g, "csp_nonce", "")
        if nonce:
            response.headers.setdefault(
                "Content-Security-Policy",
                "default-src 'self'; base-uri 'self'; object-src 'none'; frame-ancestors 'none'; "
                "form-action 'self'; frame-src 'none'; script-src 'self' 'nonce-" + nonce + "'; "
                "style-src 'self' 'unsafe-inline'; img-src 'self' data: https://tile.openstreetmap.org https://*.tile.openstreetmap.org; "
                "font-src 'self' data:; connect-src 'self'",
            )
        return response

    init_db()
    seed_if_empty()
    refresh_seed_examples()
    ensure_defaults()

    from app.routes import bp
    from app.company_routes import bp as company_bp

    app.register_blueprint(bp)
    app.register_blueprint(company_bp)
    return app
