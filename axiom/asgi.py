"""Native ASGI routes with a Flask compatibility mount for the remaining routes."""

from contextlib import asynccontextmanager
from io import RawIOBase

from a2wsgi import WSGIMiddleware
from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response
from werkzeug.exceptions import RequestEntityTooLarge
from werkzeug.http import parse_options_header
from werkzeug.sansio.utils import get_host

from . import create_app
from .health import database_ready
from .schemas import NotesRequest, SessionCreateRequest
from .security import csrf_rejection, security_headers
from .services import accounts, jobs, sessions
from .services.errors import ServiceError
from .web_input import validate_payload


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


async def _json_body(request: Request, limit):
    media_type, _ = parse_options_header(request.headers.get("content-type", ""))
    media_type = media_type.lower()
    if media_type != "application/json" and not (media_type.startswith("application/") and media_type.endswith("+json")):
        return None
    body = bytearray()
    async for chunk in request.stream():
        if limit is not None and len(body) + len(chunk) > limit:
            raise RequestEntityTooLarge()
        body.extend(chunk)
    return body


def asgi_from_flask(flask_app):
    database = flask_app.extensions["axiom_database"]
    hosts = flask_app.config["AXIOM_TRUSTED_HOSTS"]
    headers = security_headers(flask_app.config["AXIOM_ENV"] == "production")
    max_body_size = flask_app.config["MAX_CONTENT_LENGTH"]
    uploads = flask_app.config["UPLOAD_FOLDER"]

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

    def session_wire_response(wire, status_code, login_state):
        wire.headers.update(headers)
        if login_state is not None and not flask_app.session_interface.is_null_session(login_state):
            flask_app.session_interface.save_session(flask_app, login_state, wire)
        response = Response(wire.get_data(), status_code=status_code)
        response.raw_headers = [(name.lower().encode("latin-1"), value.encode("latin-1"))
                                for name, value in wire.headers]
        return response

    def session_response(payload, status_code, login_state=None):
        # Preserve the Flask JSON and signed-cookie response while routes migrate.
        return session_wire_response(flask_app.json.response(payload), status_code, login_state)

    async def session_endpoint(request: Request, operation, *args, reads_json=False):
        if not host_is_allowed(request):
            return session_response({"error": "Untrusted host"}, 400)
        cookie_header = "; ".join(request.headers.getlist("cookie"))
        cookie_request = flask_app.request_class({"HTTP_COOKIE": cookie_header})
        login_state = flask_app.session_interface.open_session(flask_app, cookie_request)
        if login_state is None:
            login_state = flask_app.session_interface.make_null_session(flask_app)
        error = csrf_rejection(request.method, request.headers, login_state)
        if error:
            return session_response({"error": error}, 403, login_state)

        if reads_json:
            if login_state.get("user_id") is None:
                return session_response({"error": "Not authenticated"}, 401, login_state)
            try:
                args = (*args, await _json_body(request, max_body_size))
            except RequestEntityTooLarge as error:
                return session_wire_response(error.get_response(), 413, login_state)
        return await run_in_threadpool(authenticated_operation, operation, login_state, *args)

    def authenticated_operation(operation, login_state, *args):
        with database.session() as db:
            account = accounts.account_from_session(db, login_state)
            if account is None:
                return session_response({"error": "Not authenticated"}, 401, login_state)
            try:
                payload = operation(db, account, *args)
            except ServiceError as error:
                return session_response({"ok": False, "error": error.message}, error.status, login_state)
        return session_response(payload, 200, login_state)

    @app.api_route("/api/session/{sid}/data", methods=["GET", "HEAD"])
    async def session_data(request: Request, sid: str):
        return await session_endpoint(request, lambda db, user: sessions.read_data(db, user.id, sid))

    @app.api_route("/api/session/{sid}/ingestion/{job_id}", methods=["GET", "HEAD"])
    async def ingestion_status(request: Request, sid: str, job_id: str):
        return await session_endpoint(request, lambda db, user: jobs.read_status(db, user.id, sid, job_id))

    def validated_input(model, body):
        payload = None
        if body is not None:
            try:
                payload = flask_app.json.loads(body)
            except ValueError:
                pass
        return validate_payload(model, payload)

    def create_study(db, user, body):
        study = sessions.create(db, user, validated_input(SessionCreateRequest, body))
        return {"ok": True, "sid": study.sid}

    def save_study_notes(db, user, sid, body):
        study = sessions.get_owned(db, user.id, sid)
        sessions.save_notes(db, study, validated_input(NotesRequest, body).notes)
        return {"ok": True}

    def clear_study_source(db, user, sid):
        sessions.clear_documents(db, sessions.get_owned(db, user.id, sid), uploads)
        return {"ok": True}

    def delete_study(db, user, sid):
        sessions.delete(db, sessions.get_owned(db, user.id, sid), uploads)
        return {"ok": True}

    @app.post("/api/session/create")
    async def create_session(request: Request):
        return await session_endpoint(request, create_study, reads_json=True)

    @app.post("/api/session/{sid}/save_notes")
    async def save_notes(request: Request, sid: str):
        return await session_endpoint(request, save_study_notes, sid, reads_json=True)

    @app.post("/api/session/{sid}/clear_docs")
    async def clear_docs(request: Request, sid: str):
        return await session_endpoint(request, clear_study_source, sid)

    @app.delete("/api/session/{sid}/delete")
    async def delete_session(request: Request, sid: str):
        return await session_endpoint(request, delete_study, sid)

    app.mount("/", bridge)
    return app
