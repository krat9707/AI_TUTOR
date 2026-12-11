"""Native ASGI routes with a Flask compatibility mount for the remaining routes."""

from contextlib import aclosing, asynccontextmanager
from io import RawIOBase

from a2wsgi import WSGIMiddleware
from anyio import CapacityLimiter, to_thread
from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser
from werkzeug.exceptions import BadRequest, HTTPException, RequestEntityTooLarge, UnsupportedMediaType
from werkzeug.http import parse_options_header
from werkzeug.sansio.utils import get_host

from . import create_app
from .ai.providers import available_models, get_doc_models
from .health import database_ready
from .schemas import LoginRequest, ModelRequest, NotesRequest, ProfileRequest, RegisterRequest, SessionCreateRequest, validate_payload
from .security import csrf_rejection, security_headers
from .services import accounts, documents, google_login as google, jobs, media_sources, sessions, youtube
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
async def _multipart_form(request: Request, limit):
    media_type, _ = parse_options_header(request.headers.get("content-type", ""))
    if media_type.lower() != "multipart/form-data":
        yield None
        return
    async with aclosing(_limited_body(request, limit)) as stream:
        try:
            form = await MultiPartParser(request.headers, stream, max_files=1, max_fields=8,
                                         max_part_size=16 * 1024).parse()
        except MultiPartException:
            raise BadRequest("Invalid upload form.") from None
    try:
        yield form
    finally:
        await form.close()


def _uploaded_file(form, field):
    value = form.get(field) if form is not None else None
    return value if isinstance(value, UploadFile) else None


def asgi_from_flask(flask_app):
    database = flask_app.extensions["axiom_database"]
    hosts = flask_app.config["AXIOM_TRUSTED_HOSTS"]
    production = flask_app.config["AXIOM_ENV"] == "production"
    headers = security_headers(production)
    max_body_size = flask_app.config["MAX_CONTENT_LENGTH"]
    uploads = flask_app.config["UPLOAD_FOLDER"]
    avatars = flask_app.config["AVATAR_FOLDER"]
    tutor_limiter = CapacityLimiter(flask_app.config["AXIOM_TUTOR_CONCURRENCY"])
    media_limiter = CapacityLimiter(4)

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

    def secure_native_response(response, login_state):
        response.headers.update(headers)
        if not flask_app.session_interface.is_null_session(login_state):
            wire = flask_app.response_class()
            flask_app.session_interface.save_session(flask_app, login_state, wire)
            for key in ("Vary", "Set-Cookie"):
                for value in wire.headers.getlist(key):
                    response.headers.append(key, value)
        return response

    def login_boundary(request):
        if not host_is_allowed(request):
            return None, session_response({"error": "Untrusted host"}, 400)
        cookie_header = "; ".join(request.headers.getlist("cookie"))
        cookie_request = flask_app.request_class({"HTTP_COOKIE": cookie_header})
        login_state = flask_app.session_interface.open_session(flask_app, cookie_request)
        if login_state is None:
            login_state = flask_app.session_interface.make_null_session(flask_app)
        error = csrf_rejection(request.method, request.headers, login_state)
        if error:
            return None, session_response({"error": error}, 403, login_state)
        return login_state, None

    async def session_endpoint(request: Request, operation, *args, body_loader=None, upload_sid=None, limiter=None,
                               account_required=True):
        login_state, rejection = login_boundary(request)
        if rejection is not None:
            return rejection
        if account_required and login_state.get("user_id") is None:
            return session_response({"error": "Not authenticated"}, 401, login_state)
        if upload_sid is not None:
            rejected = await run_in_threadpool(check_upload_owner, login_state, upload_sid)
            if rejected is not None:
                return rejected
        if body_loader is None:
            return await to_thread.run_sync(run_operation, operation, login_state, account_required, *args, limiter=limiter)
        try:
            async with body_loader(request, max_body_size) as body:
                return await to_thread.run_sync(run_operation, operation, login_state, account_required, *args, body,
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
                return session_response(error.payload(), error.status, login_state)
        return None

    def run_operation(operation, login_state, account_required, *args):
        with database.session() as db:
            actor = accounts.account_from_session(db, login_state) if account_required else login_state
            if actor is None:
                return session_response({"error": "Not authenticated"}, 401, login_state)
            try:
                payload = operation(db, actor, *args)
            except ServiceError as error:
                return session_response(error.payload(), error.status, login_state)
        if isinstance(payload, documents.UploadResult):
            wire = flask_app.json.response(payload.payload)
            wire.headers.update(payload.headers)
            return session_wire_response(wire, payload.status, login_state)
        if isinstance(payload, media_sources.StoredMedia):
            response = FileResponse(payload.path, media_type=payload.content_type, filename=payload.path.name,
                                    content_disposition_type="inline")
            return secure_native_response(response, login_state)
        return session_response(payload, 200, login_state)

    @app.api_route("/api/session/{sid}/data", methods=["GET", "HEAD"])
    async def session_data(request: Request, sid: str):
        return await session_endpoint(request, lambda db, user: sessions.read_data(db, user.id, sid))

    @app.api_route("/api/session/{sid}/ingestion/{job_id}", methods=["GET", "HEAD"])
    async def ingestion_status(request: Request, sid: str, job_id: str):
        return await session_endpoint(request, lambda db, user: jobs.read_status(db, user.id, sid, job_id))

    def read_json(body, *, silent=True):
        if body is not None:
            try:
                return flask_app.json.loads(body)
            except ValueError:
                if not silent:
                    raise BadRequest() from None
        elif not silent:
            raise UnsupportedMediaType()
        return None

    def validated_input(model, body):
        return validate_payload(model, read_json(body))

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

    def submit_document(db, user, sid, respond_async, form):
        study = sessions.get_owned(db, user.id, sid)
        uploaded = _uploaded_file(form, "file")
        if uploaded is None:
            return documents.UploadResult({"error": "No file provided"}, 400)
        return documents.upload_document(database, db, study, uploaded.filename, uploaded.file, uploads,
                                         respond_async=respond_async)

    @app.post("/api/session/{sid}/upload_doc")
    async def upload_doc(request: Request, sid: str):
        respond_async = production or "respond-async" in request.headers.get("Prefer", "").lower()
        return await session_endpoint(request, submit_document, sid, respond_async,
                                      body_loader=_multipart_form, upload_sid=sid)

    @app.api_route("/api/session/{sid}/annotations", methods=["GET", "HEAD"])
    async def read_annotations(request: Request, sid: str):
        def read(db, user):
            return documents.read_annotations(sessions.get_owned(db, user.id, sid))
        return await session_endpoint(request, read)

    def save_document_annotations(db, user, sid, body):
        study = sessions.get_owned(db, user.id, sid)
        data = read_json(body, silent=False)
        return documents.save_annotations(db, study, data or {})

    @app.post("/api/session/{sid}/annotations")
    async def save_annotations(request: Request, sid: str):
        return await session_endpoint(request, save_document_annotations, sid, body_loader=_json_body)

    def authenticate(db, login_state, registering, body):
        if registering:
            user = accounts.register(db, validated_input(RegisterRequest, body))
            db.commit()
        else:
            user = accounts.authenticate(db, validated_input(LoginRequest, body))
        accounts.sign_in(login_state, user.id)
        return {"ok": True, "redirect": "/dashboard"}

    @app.post("/api/auth/register")
    async def register(request: Request):
        return await session_endpoint(request, authenticate, True, body_loader=_json_body, account_required=False)

    @app.post("/api/auth/login")
    async def login(request: Request):
        return await session_endpoint(request, authenticate, False, body_loader=_json_body, account_required=False)

    @app.post("/api/auth/logout")
    async def logout(request: Request):
        def sign_out(_db, login_state):
            login_state.clear()
            return {"ok": True, "redirect": "/"}
        return await session_endpoint(request, sign_out, account_required=False)

    @app.api_route("/auth/google", methods=["GET", "HEAD"])
    async def google_start(request: Request):
        login_state, rejection = login_boundary(request)
        if rejection is not None:
            return rejection
        settings = google.GoogleSettings.from_config(flask_app.config, str(request.base_url))
        if not settings.configured:
            response = Response("Google OAuth is not configured.", status_code=500, media_type="text/plain")
        else:
            response = RedirectResponse(google.authorization_url(settings, login_state), status_code=302)
        return secure_native_response(response, login_state)

    @app.api_route("/auth/google/callback", methods=["GET", "HEAD"])
    async def google_callback(request: Request):
        login_state, rejection = login_boundary(request)
        if rejection is not None:
            return rejection
        settings = google.GoogleSettings.from_config(flask_app.config, str(request.base_url))
        callback = google.consume_callback(login_state, request.query_params)
        identity = await run_in_threadpool(google.fetch_identity, settings, *callback) if callback else None

        def resolve():
            with database.session() as db:
                return google.resolve_account(db, identity)

        user_id = await run_in_threadpool(resolve) if identity else None
        if user_id is not None:
            accounts.sign_in(login_state, user_id)
        target = "/dashboard" if user_id is not None else "/login"
        return secure_native_response(RedirectResponse(target, status_code=302), login_state)

    @app.post("/api/auth/update_profile")
    async def update_profile(request: Request):
        def update(db, user, body):
            accounts.update_profile(user, validated_input(ProfileRequest, body))
            db.commit()
            return {"ok": True}
        return await session_endpoint(request, update, body_loader=_json_body)

    @app.post("/api/auth/upload_avatar")
    async def upload_avatar(request: Request):
        def save(db, user, form):
            uploaded = _uploaded_file(form, "avatar")
            if uploaded is None:
                raise ServiceError("No file provided")
            url = accounts.save_avatar(db, user, avatars, uploaded.filename, uploaded.file)
            return {"ok": True, "avatar_url": url}
        return await session_endpoint(request, save, body_loader=_multipart_form)

    @app.post("/api/user/supadata_key")
    async def save_provider_key(request: Request):
        def save(db, user, body):
            accounts.save_provider_key(db, user, read_json(body))
            return {"ok": True}
        return await session_endpoint(request, save, body_loader=_json_body)

    @app.api_route("/api/user/stats", methods=["GET", "HEAD"])
    async def user_stats(request: Request):
        return await session_endpoint(request, lambda db, user: accounts.stats(db, user.id))

    @app.api_route("/api/doc-models", methods=["GET", "HEAD"])
    async def doc_models(request: Request):
        return await session_endpoint(request, lambda _db, _state: {"ok": True, "models": get_doc_models()},
                                      account_required=False)

    @app.post("/api/user/model")
    async def set_model(request: Request):
        def save(db, user, body):
            model = accounts.select_model(db, user, validated_input(ModelRequest, body).model_id)
            db.commit()
            return {"ok": True, "model_id": model["id"], "label": model["label"]}
        return await session_endpoint(request, save, body_loader=_json_body)

    @app.api_route("/api/user/models", methods=["GET", "HEAD"])
    async def list_models(request: Request):
        return await session_endpoint(request, lambda _db, _user: {"ok": True, "models": available_models()})

    @app.post("/api/session/{sid}/upload_audio")
    async def upload_audio(request: Request, sid: str):
        def upload(db, user, form):
            study = sessions.get_owned(db, user.id, sid)
            uploaded = _uploaded_file(form, "audio")
            if uploaded is None:
                raise ServiceError("No audio file provided")
            title = form.get("title")
            return media_sources.upload_audio(db, user, study, uploads, uploaded.filename, uploaded.file,
                                              title if isinstance(title, str) else "")
        return await session_endpoint(request, upload, body_loader=_multipart_form, upload_sid=sid, limiter=media_limiter)

    @app.api_route("/api/session/{sid}/audio/{filename}", methods=["GET", "HEAD"])
    async def serve_audio(request: Request, sid: str, filename: str):
        def read(db, user):
            return media_sources.source_file(sessions.get_owned(db, user.id, sid), uploads, "audio", filename)
        return await session_endpoint(request, read)

    @app.api_route("/api/session/{sid}/pdf/{filename}", methods=["GET", "HEAD"])
    async def serve_pdf(request: Request, sid: str, filename: str):
        def read(db, user):
            return media_sources.source_file(sessions.get_owned(db, user.id, sid), uploads, "pdf", filename)
        return await session_endpoint(request, read)

    @app.api_route("/api/session/{sid}/ocr_figures", methods=["GET", "HEAD"])
    async def ocr_figures(request: Request, sid: str):
        return await session_endpoint(request, lambda db, user: media_sources.figures(
            sessions.get_owned(db, user.id, sid), uploads,
        ))

    @app.post("/api/session/{sid}/add_youtube")
    async def add_youtube(request: Request, sid: str):
        def submit(db, user, body):
            return youtube.add_source(db, user, sessions.get_owned(db, user.id, sid), uploads, read_json(body))
        return await session_endpoint(request, submit, body_loader=_json_body, limiter=media_limiter)

    @app.api_route("/api/session/{sid}/transcript", methods=["GET", "HEAD"])
    async def transcript(request: Request, sid: str):
        return await session_endpoint(request, lambda db, user: youtube.read_transcript(
            db, sessions.get_owned(db, user.id, sid),
        ), limiter=media_limiter)

    def tutor_view(route):
        async def handle(request: Request):
            sid = request.path_params["sid"]
            tid = request.path_params.get("tid")

            def operate(db, user, body=None):
                return route.run(db, user, uploads, sid, tid, lambda **options: read_json(body, **options))

            return await session_endpoint(request, operate, body_loader=_json_body if route.body else None,
                                          limiter=tutor_limiter if route.generates else None)
        return handle

    for route in TUTOR_ROUTES:
        methods = ["GET", "HEAD"] if route.method == "GET" else [route.method]
        app.add_api_route(route.path, tutor_view(route), methods=methods, name=route.endpoint)

    app.mount("/", bridge)
    return app
