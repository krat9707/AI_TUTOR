"""Native ASGI routes with a Flask compatibility mount for the remaining routes."""

from contextlib import asynccontextmanager
from io import RawIOBase

from a2wsgi import WSGIMiddleware
from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response
from werkzeug.exceptions import RequestEntityTooLarge
from werkzeug.sansio.utils import get_host

from . import create_app
from .health import database_ready
from .security import security_headers
from .services import accounts, jobs, sessions
from .services.errors import ServiceError


class _StreamingInput(RawIOBase):
    """Check for overflow without buffering an entire lengthless request."""

    def __init__(self, stream, limit):
        super().__init__()
        self.stream = stream
        self.remaining = limit

    def readable(self):
        return True

    def readinto(self, buffer):
        if not buffer:
            return 0
        size = min(len(buffer), self.remaining)
        # Confirm EOF at the limit instead of handing Flask a truncated body.
        read_size = size
        if size == self.remaining:
            read_size += 1
        data = self.stream.read(read_size)
        if len(data) > size:
            raise RequestEntityTooLarge()
        buffer[:len(data)] = data
        self.remaining -= len(data)
        return len(data)


def create_asgi_app(config=None):
    return asgi_from_flask(create_app(config))


def asgi_from_flask(flask_app):
    database = flask_app.extensions["axiom_database"]
    hosts = flask_app.config["AXIOM_TRUSTED_HOSTS"]
    headers = security_headers(flask_app.config["AXIOM_ENV"] == "production")
    max_body_size = flask_app.config["MAX_CONTENT_LENGTH"]

    def wsgi_app(environ, start_response):
        if not environ.get("CONTENT_LENGTH"):
            # ASGI signals the end of the stream even when Content-Length is absent.
            environ["wsgi.input_terminated"] = True
            if max_body_size is not None:
                environ["wsgi.input"] = _StreamingInput(environ["wsgi.input"], max_body_size)
        return flask_app.wsgi_app(environ, start_response)

    bridge = WSGIMiddleware(wsgi_app)

    @asynccontextmanager
    async def lifespan(_app):
        try:
            yield
        finally:
            await run_in_threadpool(bridge.executor.shutdown)
            await run_in_threadpool(database.close)

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None,
                  redirect_slashes=False, lifespan=lifespan)

    def host_is_allowed(request: Request):
        host_fields = request.headers.getlist("host")
        host_header = ",".join(host_fields) if host_fields else None
        host = get_host(request.scope["scheme"], host_header, request.scope.get("server"))
        return not hosts or host.lower() in hosts

    def probe(request: Request, *, check_database=False):
        if not host_is_allowed(request):
            return JSONResponse({"error": "Untrusted host"}, status_code=400, headers=headers)
        if not check_database:
            return JSONResponse({"status": "ok"}, headers=headers)
        if database_ready(database.engine):
            return JSONResponse({"status": "ready"}, headers=headers)
        return JSONResponse({"status": "unavailable"}, status_code=503, headers=headers)

    @app.api_route("/health/live", methods=["GET", "HEAD"])
    def live(request: Request):
        return probe(request)

    @app.api_route("/health/ready", methods=["GET", "HEAD"])
    def ready(request: Request):
        return probe(request, check_database=True)

    def session_response(payload, status_code, login_state=None):
        # Preserve the Flask JSON and signed-cookie response while routes migrate.
        wire = flask_app.json.response(payload)
        wire.headers.update(headers)
        if login_state is not None:
            flask_app.session_interface.save_session(flask_app, login_state, wire)
        response = Response(wire.get_data(), status_code=status_code)
        response.raw_headers = [(name.lower().encode("latin-1"), value.encode("latin-1"))
                                for name, value in wire.headers]
        return response

    def read_owned(request: Request, read_payload, *identifiers):
        if not host_is_allowed(request):
            return session_response({"error": "Untrusted host"}, 400)
        cookie_header = "; ".join(request.headers.getlist("cookie"))
        cookie_request = flask_app.request_class({"HTTP_COOKIE": cookie_header})
        login_state = flask_app.session_interface.open_session(flask_app, cookie_request)
        if login_state is None:
            return session_response({"error": "Not authenticated"}, 401)

        with database.session() as db:
            account = accounts.account_from_session(db, login_state)
            if account is None:
                return session_response({"error": "Not authenticated"}, 401, login_state)
            try:
                payload = read_payload(db, account.id, *identifiers)
            except ServiceError as error:
                return session_response({"ok": False, "error": error.message}, error.status, login_state)
        return session_response(payload, 200, login_state)

    @app.api_route("/api/session/{sid}/data", methods=["GET", "HEAD"])
    def session_data(request: Request, sid: str):
        return read_owned(request, sessions.read_data, sid)

    @app.api_route("/api/session/{sid}/ingestion/{job_id}", methods=["GET", "HEAD"])
    def ingestion_status(request: Request, sid: str, job_id: str):
        return read_owned(request, jobs.read_status, sid, job_id)

    app.mount("/", bridge)
    return app
