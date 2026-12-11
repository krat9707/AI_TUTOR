"""Native ASGI routes with a Flask compatibility mount for the remaining routes."""

from contextlib import aclosing, asynccontextmanager
from io import RawIOBase

from a2wsgi import WSGIMiddleware
from anyio import CapacityLimiter, to_thread
from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser
from werkzeug.exceptions import BadRequest, HTTPException, RequestEntityTooLarge, UnsupportedMediaType
from werkzeug.http import parse_options_header
from werkzeug.sansio.utils import get_host

from . import create_app
from .health import database_ready
from .schemas import NotesRequest, SessionCreateRequest, validate_payload
from .security import csrf_rejection, security_headers
from .services import accounts, documents, jobs, sessions
from .services.errors import ServiceError
from .tutor_routes import TUTOR_ROUTES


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


async def _limited_body(request: Request, limit):
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if limit is not None and size > limit:
            raise RequestEntityTooLarge()
        yield chunk


@asynccontextmanager
async def _json_body(request: Request, limit):
    media_type, _ = parse_options_header(request.headers.get("content-type", ""))
    media_type = media_type.lower()
    if media_type != "application/json" and not (media_type.startswith("application/") and media_type.endswith("+json")):
        yield None
        return
    body = bytearray()
    async with aclosing(_limited_body(request, limit)) as stream:
        async for chunk in stream:
            body.extend(chunk)
    yield body


@asynccontextmanager
async def _document_file(request: Request, limit):
    media_type, _ = parse_options_header(request.headers.get("content-type", ""))
    if media_type.lower() != "multipart/form-data":
        yield None
        return
    async with aclosing(_limited_body(request, limit)) as stream:
        try:
            form = await MultiPartParser(request.headers, stream, max_files=1, max_fields=8,
                                         max_part_size=16 * 1024).parse()
        except MultiPartException:
            raise BadRequest("Invalid document upload form.") from None
    try:
        uploaded = form.get("file")
        yield uploaded if isinstance(uploaded, UploadFile) else None
    finally:
        await form.close()


def asgi_from_flask(flask_app):
    database = flask_app.extensions["axiom_database"]
    hosts = flask_app.config["AXIOM_TRUSTED_HOSTS"]
    production = flask_app.config["AXIOM_ENV"] == "production"
    headers = security_headers(production)
    max_body_size = flask_app.config["MAX_CONTENT_LENGTH"]
    uploads = flask_app.config["UPLOAD_FOLDER"]
    tutor_limiter = CapacityLimiter(flask_app.config["AXIOM_TUTOR_CONCURRENCY"])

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

    async def session_endpoint(request: Request, operation, *args, body_loader=None, upload_sid=None, limiter=None):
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

        if body_loader is None:
            return await to_thread.run_sync(authenticated_operation, operation, login_state, *args, limiter=limiter)
        if login_state.get("user_id") is None:
            return session_response({"error": "Not authenticated"}, 401, login_state)
        if upload_sid is not None:
            rejected = await run_in_threadpool(check_upload_owner, login_state, upload_sid)
            if rejected is not None:
                return rejected
        try:
            async with body_loader(request, max_body_size) as body:
                return await to_thread.run_sync(authenticated_operation, operation, login_state, *args, body,
                                                limiter=limiter)
        except HTTPException as error:
            return session_wire_response(error.get_response(), error.code, login_state)

    def check_upload_owner(login_state, sid):
        # Verify ownership before parsing large uploads and again when submitting the job.
        with database.session() as db:
            account = accounts.account_from_session(db, login_state)
            if account is None:
                return session_response({"error": "Not authenticated"}, 401, login_state)
            try:
                sessions.get_owned(db, account.id, sid)
            except ServiceError as error:
                return session_response({"ok": False, "error": error.message}, error.status, login_state)
        return None

    def authenticated_operation(operation, login_state, *args):
        with database.session() as db:
            account = accounts.account_from_session(db, login_state)
            if account is None:
                return session_response({"error": "Not authenticated"}, 401, login_state)
            try:
                payload = operation(db, account, *args)
            except ServiceError as error:
                return session_response({"ok": False, "error": error.message}, error.status, login_state)
        if isinstance(payload, documents.UploadResult):
            wire = flask_app.json.response(payload.payload)
            wire.headers.update(payload.headers)
            return session_wire_response(wire, payload.status, login_state)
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
        return await session_endpoint(request, create_study, body_loader=_json_body)

    @app.post("/api/session/{sid}/save_notes")
    async def save_notes(request: Request, sid: str):
        return await session_endpoint(request, save_study_notes, sid, body_loader=_json_body)

    @app.post("/api/session/{sid}/clear_docs")
    async def clear_docs(request: Request, sid: str):
        return await session_endpoint(request, clear_study_source, sid)

    @app.delete("/api/session/{sid}/delete")
    async def delete_session(request: Request, sid: str):
        return await session_endpoint(request, delete_study, sid)

    def submit_document(db, user, sid, respond_async, uploaded):
        study = sessions.get_owned(db, user.id, sid)
        if uploaded is None:
            return documents.UploadResult({"error": "No file provided"}, 400)
        return documents.upload_document(database, db, study, uploaded.filename, uploaded.file, uploads,
                                         respond_async=respond_async)

    @app.post("/api/session/{sid}/upload_doc")
    async def upload_doc(request: Request, sid: str):
        respond_async = production or "respond-async" in request.headers.get("Prefer", "").lower()
        return await session_endpoint(request, submit_document, sid, respond_async,
                                      body_loader=_document_file, upload_sid=sid)

    @app.api_route("/api/session/{sid}/annotations", methods=["GET", "HEAD"])
    async def read_annotations(request: Request, sid: str):
        def read(db, user):
            return documents.read_annotations(sessions.get_owned(db, user.id, sid))
        return await session_endpoint(request, read)

    def save_document_annotations(db, user, sid, body):
        study = sessions.get_owned(db, user.id, sid)
        if body is None:
            raise UnsupportedMediaType()
        try:
            data = flask_app.json.loads(body)
        except ValueError:
            raise BadRequest() from None
        return documents.save_annotations(db, study, data or {})

    @app.post("/api/session/{sid}/annotations")
    async def save_annotations(request: Request, sid: str):
        return await session_endpoint(request, save_document_annotations, sid, body_loader=_json_body)

    def tutor_view(route):
        async def handle(request: Request):
            sid = request.path_params["sid"]
            tid = request.path_params.get("tid")

            def operate(db, user, body=None):
                def read_json(*, silent):
                    if body is None:
                        if silent:
                            return None
                        raise UnsupportedMediaType()
                    try:
                        return flask_app.json.loads(body)
                    except ValueError:
                        if silent:
                            return None
                        raise BadRequest() from None

                return route.run(db, user, uploads, sid, tid, read_json)

            return await session_endpoint(request, operate, body_loader=_json_body if route.body else None,
                                          limiter=tutor_limiter if route.generates else None)
        return handle

    for route in TUTOR_ROUTES:
        methods = ["GET", "HEAD"] if route.method == "GET" else [route.method]
        app.add_api_route(route.path, tutor_view(route), methods=methods, name=route.endpoint)

    app.mount("/", bridge)
    return app
