"""Shared HTTP security controls; independent of study/provider logic."""

import hashlib
import hmac
import secrets
from urllib.parse import urlsplit

from itsdangerous import BadData, URLSafeTimedSerializer
from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse
from werkzeug.sansio.utils import get_host

_SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
SESSION_LIFETIME_SECONDS = 12 * 60 * 60
_DOCUMENT_POLICY = "; ".join((
    "default-src 'none'",
    "base-uri 'none'",
    "form-action 'self'",
    "frame-ancestors 'none'",
    "object-src 'none'",
    "script-src 'self' 'wasm-unsafe-eval'",
    "script-src-attr 'none'",
    "style-src 'self' https://fonts.googleapis.com",
    "style-src-attr 'unsafe-inline'",
    "font-src 'self' data: blob: https://fonts.gstatic.com",
    "img-src 'self' data: blob: https:",
    "media-src 'self' blob:",
    "connect-src 'self'",
    "frame-src https://www.youtube.com",
    "worker-src 'self'",
))
_PDF_WORKER_POLICY = "default-src 'none'; script-src 'self' 'wasm-unsafe-eval'; connect-src 'self'"


def csrf_token(session) -> str:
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


def validate_security(config):
    production = config["AXIOM_ENV"] == "production"
    if config["AXIOM_ENV"] not in {"development", "test", "production"}:
        raise RuntimeError("AXIOM_ENV must be development, test, or production")
    if production:
        key = config.get("SECRET_KEY")
        if not isinstance(key, str) or len(key.encode()) < 32:
            raise RuntimeError("Production requires a stable SECRET_KEY of at least 32 bytes")
        if not config.get("AXIOM_TRUSTED_HOSTS"):
            raise RuntimeError("Production requires AXIOM_TRUSTED_HOSTS")
        if config.get("GOOGLE_CLIENT_ID"):
            redirect = urlsplit(config.get("GOOGLE_REDIRECT_URI", ""))
            if (redirect.scheme != "https" or redirect.netloc.lower() not in config["AXIOM_TRUSTED_HOSTS"]
                    or redirect.path != "/auth/google/callback" or redirect.query or redirect.fragment):
                raise RuntimeError("Production Google OAuth requires a trusted HTTPS callback URI")

class LoginState(dict):
    def __init__(self, stored):
        super().__init__(stored)
        self.original = stored


class SessionCookies:
    name = "session"
    lifetime = SESSION_LIFETIME_SECONDS

    def __init__(self, secret_key, *, secure):
        self.secure = secure
        self.serializer = URLSafeTimedSerializer(
            secret_key, salt="cookie-session",
            signer_kwargs={"key_derivation": "hmac", "digest_method": hashlib.sha1},
        )

    def open(self, value):
        if value:
            try:
                payload = self.serializer.loads(value, max_age=self.lifetime)
                if isinstance(payload, dict):
                    return LoginState(payload)
            except BadData:
                pass
        return LoginState({})

    def save(self, state, response):
        response.headers.add_vary_header("Cookie")
        if state == state.original:
            return response
        attributes = {"secure": self.secure, "httponly": True, "samesite": "lax"}
        if state:
            response.set_cookie(self.name, self.serializer.dumps(dict(state)),
                                max_age=self.lifetime if state.get("_permanent") else None, **attributes)
        else:
            response.delete_cookie(self.name, **attributes)
        return response


class HTTPBoundary:
    def __init__(self, app, *, hosts, production):
        self.app = app
        self.hosts = hosts
        self.production = production

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        hosts = Headers(scope=scope).getlist("host")
        host = get_host(scope["scheme"], ",".join(hosts) if hosts else None, scope.get("server"))
        if self.hosts and host.lower() not in self.hosts:
            return await JSONResponse({"error": "Untrusted host"}, status_code=400,
                                      headers=security_headers(self.production))(scope, receive, send)

        async def secured(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                path = scope["path"]
                private = not path.startswith("/static/") or message["status"] >= 400
                headers.update(security_headers(self.production, private=private))
                content_type = headers.get("content-type", "").split(";", 1)[0].strip().lower()
                if content_type == "text/html":
                    headers["Content-Security-Policy"] = _DOCUMENT_POLICY
                elif path.startswith("/static/frontend/pdfjs/") and path.endswith("/legacy/build/pdf.worker.min.mjs"):
                    headers["Content-Security-Policy"] = _PDF_WORKER_POLICY
            await send(message)

        return await self.app(scope, receive, secured)
