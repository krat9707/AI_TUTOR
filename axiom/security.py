"""Shared HTTP security controls; independent of study/provider logic."""

import hmac
import secrets
from datetime import timedelta
from urllib.parse import urlsplit

from flask import jsonify, request, session

_SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def csrf_token() -> str:
    token = session.get("csrf_token")
    if not isinstance(token, str) or not token:
        token = secrets.token_urlsafe(32)
        session["csrf_token"] = token
    return token


def csrf_rejection(method, headers, login_state):
    if method in _SAFE_METHODS:
        return None
    if headers.get("Sec-Fetch-Site") == "cross-site":
        return "Cross-site request rejected"
    expected = login_state.get("csrf_token", "")
    submitted = headers.get("X-CSRF-Token", "")
    if (not isinstance(expected, str) or not expected or not submitted
            or not hmac.compare_digest(expected.encode(), submitted.encode())):
        return "Invalid or missing CSRF token. Reload the page."
    return None


def security_headers(production: bool, *, private: bool = True) -> dict[str, str]:
    headers = {"X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY",
               "Referrer-Policy": "strict-origin-when-cross-origin"}
    if production:
        headers["Strict-Transport-Security"] = "max-age=31536000"
    if private:
        headers["Cache-Control"] = "private, no-store"
    return headers


def configure_security(app):
    production = app.config["AXIOM_ENV"] == "production"
    if app.config["AXIOM_ENV"] not in {"development", "test", "production"}:
        raise RuntimeError("AXIOM_ENV must be development, test, or production")
    if production:
        key = app.config.get("SECRET_KEY")
        if not isinstance(key, str) or len(key.encode()) < 32:
            raise RuntimeError("Production requires a stable SECRET_KEY of at least 32 bytes")
        if not app.config.get("AXIOM_TRUSTED_HOSTS"):
            raise RuntimeError("Production requires AXIOM_TRUSTED_HOSTS")
        if app.config.get("GOOGLE_CLIENT_ID"):
            redirect = urlsplit(app.config.get("GOOGLE_REDIRECT_URI", ""))
            if (redirect.scheme != "https" or redirect.netloc.lower() not in app.config["AXIOM_TRUSTED_HOSTS"]
                    or redirect.path != "/auth/google/callback" or redirect.query or redirect.fragment):
                raise RuntimeError("Production Google OAuth requires a trusted HTTPS callback URI")
    app.config.update(
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SECURE=production,
        SESSION_COOKIE_SAMESITE="Lax",
        PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
        SESSION_REFRESH_EACH_REQUEST=False,
    )
    app.jinja_env.globals["csrf_token"] = csrf_token

    @app.before_request
    def verify_http_boundary():
        hosts = app.config.get("AXIOM_TRUSTED_HOSTS", ())
        if hosts and request.host.lower() not in hosts:
            return jsonify(error="Untrusted host"), 400
        if request.endpoint is None:
            return None
        error = csrf_rejection(request.method, request.headers, session)
        if error:
            return jsonify(error=error), 403
        return None

    @app.after_request
    def apply_security_headers(response):
        response.headers.update(security_headers(production, private=request.endpoint != "static"))
        return response
