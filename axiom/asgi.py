"""Axiom ASGI web application."""

from contextlib import AsyncExitStack, aclosing, asynccontextmanager
import json
from pathlib import Path

from anyio import CapacityLimiter, to_thread
from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, RedirectResponse, Response
from sqlalchemy.exc import TimeoutError as DatabasePoolTimeout
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser
from werkzeug.exceptions import BadRequest, HTTPException, RequestEntityTooLarge, UnsupportedMediaType
from werkzeug.http import parse_options_header
from starlette.staticfiles import StaticFiles

from .config import ROOT, open_database, settings
from .ai.providers import available_models, get_doc_models
from .health import database_ready
from .media_response import media_response
from .schemas import LoginRequest, ModelRequest, NotesRequest, ProfileRequest, RegisterRequest, SessionCreateRequest, validate_payload
from .pages import register_pages
from .security import HTTPBoundary, SessionCookies, csrf_rejection
from .services import accounts, documents, google_login as google, jobs, media_sources, sessions, uploads as source_uploads, youtube
from .services.errors import ServiceError
from .storage import StorageUnavailable, make_storage
from .tutor_capacity import TutorBusy, TutorCapacity
from .tutor_routes import TUTOR_ROUTES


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


def create_asgi_app(config=None):
    config = settings(config)
    production = config["AXIOM_ENV"] == "production"
    max_body_size = config["MAX_CONTENT_LENGTH"]
    uploads = config["UPLOAD_FOLDER"]
    avatars = config["AVATAR_FOLDER"]
    Path(avatars).mkdir(parents=True, exist_ok=True)
    tutor_capacity = TutorCapacity(config["AXIOM_TUTOR_CONCURRENCY"], config["AXIOM_TUTOR_QUEUE_SIZE"],
                                   config["AXIOM_TUTOR_QUEUE_WAIT_SECONDS"])
    media_limiter = CapacityLimiter(4)
    cookies = SessionCookies(config["SECRET_KEY"], secure=production)
    database = open_database(config)
    try:
        storage = make_storage(uploads, config)
    except BaseException:
        database.close()
        raise

    @asynccontextmanager
    async def lifespan(_app):
        try:
            yield
        finally:
            try:
                await run_in_threadpool(storage.close)
            finally:
                await run_in_threadpool(database.close)

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None,
                  redirect_slashes=False, lifespan=lifespan)
    app.state.database = database
    app.state.storage = storage
    app.state.config = config
    app.state.cookies = cookies
    app.state.tutor_capacity = tutor_capacity
    app.add_middleware(HTTPBoundary, hosts=config["AXIOM_TRUSTED_HOSTS"], production=production)

    @app.api_route("/health/live", methods=["GET", "HEAD"])
    def live():
        return JSONResponse({"status": "ok"})

    @app.api_route("/health/ready", methods=["GET", "HEAD"])
    def ready():
        if database_ready(database.engine):
            return JSONResponse({"status": "ready"})
        return JSONResponse({"status": "unavailable"}, status_code=503)

    @app.exception_handler(DatabasePoolTimeout)
    async def database_busy(_request, _error):
        error = ServiceError("The database is busy. Please retry in a moment.", 503, code="database_busy")
        return JSONResponse(error.payload(), status_code=503, headers={"Retry-After": "1"})

    def session_response(payload, status_code, login_state):
        return cookies.save(login_state, JSONResponse(payload, status_code=status_code))

    def login_boundary(request):
        login_state = cookies.open(request.cookies.get(cookies.name))
        error = csrf_rejection(request.method, request.headers, login_state)
        if error:
            return None, session_response({"error": error}, 403, login_state)
        return login_state, None

    async def session_endpoint(request: Request, operation, *args, body_loader=None, upload_sid=None, limiter=None,
                               account_required=True, generates=False):
        login_state, rejection = login_boundary(request)
        if rejection is not None:
            return rejection
        if account_required and login_state.get("user_id") is None:
            return session_response({"error": "Not authenticated"}, 401, login_state)
        if upload_sid is not None:
            rejected = await run_in_threadpool(check_upload_owner, login_state, upload_sid)
            if rejected is not None:
                return rejected
        try:
            async with AsyncExitStack() as stack:
                if body_loader is not None:
                    body = await stack.enter_async_context(body_loader(request, max_body_size))
                    args = (*args, body)
                if generates:
                    await stack.enter_async_context(tutor_capacity.reserve())
                    limiter = tutor_capacity.threads
                return await to_thread.run_sync(run_operation, request, operation, login_state, account_required,
                                                *args, limiter=limiter)
        except TutorBusy:
            error = ServiceError("The tutor is busy. Please retry in a moment.", 503, code="tutor_busy")
            response = JSONResponse(error.payload(), status_code=503, headers={"Retry-After": "1"})
            return cookies.save(login_state, response)
        except HTTPException as error:
            return session_response({"ok": False, "error": error.description}, error.code, login_state)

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

    def run_operation(request, operation, login_state, account_required, *args):
        try:
            with database.session() as db:
                actor = accounts.account_from_session(db, login_state) if account_required else login_state
                if actor is None:
                    return session_response({"error": "Not authenticated"}, 401, login_state)
                payload = operation(db, actor, *args)
            if isinstance(payload, source_uploads.UploadResult):
                response = JSONResponse(payload.payload, status_code=payload.status, headers=payload.headers)
                return cookies.save(login_state, response)
            if isinstance(payload, media_sources.StoredMedia):
                return cookies.save(login_state, media_response(request, storage, payload))
        except ServiceError as error:
            return session_response(error.payload(), error.status, login_state)
        except StorageUnavailable:
            return session_response({"ok": False, "error": "Source storage is unavailable. Please retry."},
                                    503, login_state)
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
                return json.loads(body)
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
        sessions.clear_documents(db, sessions.get_owned(db, user.id, sid), storage)
        return {"ok": True}

    def delete_study(db, user, sid):
        sessions.delete(db, sessions.get_owned(db, user.id, sid), storage)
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
            return source_uploads.UploadResult({"error": "No file provided"}, 400)
        return source_uploads.upload_document(database, db, study, uploaded.filename, uploaded.file, uploads,
                                              storage=storage, respond_async=respond_async)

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
        settings = google.GoogleSettings.from_config(config, str(request.base_url))
        if not settings.configured:
            response = Response("Google OAuth is not configured.", status_code=500, media_type="text/plain")
        else:
            response = RedirectResponse(google.authorization_url(settings, login_state), status_code=302)
        return cookies.save(login_state, response)

    @app.api_route("/auth/google/callback", methods=["GET", "HEAD"])
    async def google_callback(request: Request):
        login_state, rejection = login_boundary(request)
        if rejection is not None:
            return rejection
        settings = google.GoogleSettings.from_config(config, str(request.base_url))
        callback = google.consume_callback(login_state, request.query_params)
        identity = await run_in_threadpool(google.fetch_identity, settings, *callback) if callback else None

        def resolve():
            with database.session() as db:
                return google.resolve_account(db, identity)

        user_id = await run_in_threadpool(resolve) if identity else None
        if user_id is not None:
            accounts.sign_in(login_state, user_id)
        target = "/dashboard" if user_id is not None else "/login"
        return cookies.save(login_state, RedirectResponse(target, status_code=302))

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
        respond_async = production or "respond-async" in request.headers.get("Prefer", "").lower()

        def upload(db, user, form):
            study = sessions.get_owned(db, user.id, sid)
            uploaded = _uploaded_file(form, "audio")
            if uploaded is None:
                raise ServiceError("No audio file provided")
            title = form.get("title")
            return source_uploads.upload_audio(database, db, study, uploaded.filename, uploaded.file, uploads,
                                               title if isinstance(title, str) else "", storage=storage, respond_async=respond_async)
        return await session_endpoint(request, upload, body_loader=_multipart_form, upload_sid=sid, limiter=media_limiter)

    @app.api_route("/api/session/{sid}/audio/{filename}", methods=["GET", "HEAD"])
    async def serve_audio(request: Request, sid: str, filename: str):
        def read(db, user):
            return media_sources.source_file(sessions.get_owned(db, user.id, sid), "audio", filename)
        return await session_endpoint(request, read)

    @app.api_route("/api/session/{sid}/pdf/{filename}", methods=["GET", "HEAD"])
    async def serve_pdf(request: Request, sid: str, filename: str):
        def read(db, user):
            return media_sources.source_file(sessions.get_owned(db, user.id, sid), "pdf", filename)
        return await session_endpoint(request, read)

    @app.api_route("/api/session/{sid}/ocr_figures", methods=["GET", "HEAD"])
    async def ocr_figures(request: Request, sid: str):
        def read(db, user):
            key = media_sources.figures_key(sessions.get_owned(db, user.id, sid))
            db.rollback()
            return media_sources.figures(storage, key)
        return await session_endpoint(request, read)

    @app.post("/api/session/{sid}/add_youtube")
    async def add_youtube(request: Request, sid: str):
        def submit(db, user, body):
            study = sessions.get_owned(db, user.id, sid)
            return source_uploads.submit_youtube(database, db, study, uploads, read_json(body), storage=storage)
        return await session_endpoint(request, submit, body_loader=_json_body)

    @app.post("/api/session/{sid}/ingestion/{job_id}/retry")
    async def retry_youtube(request: Request, sid: str, job_id: str):
        return await session_endpoint(request, lambda db, user: source_uploads.retry_youtube(
            database, db, user.id, sid, job_id, uploads, storage=storage,
        ))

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
                                          generates=route.generates)
        return handle

    for route in TUTOR_ROUTES:
        methods = ["GET", "HEAD"] if route.method == "GET" else [route.method]
        app.add_api_route(route.path, tutor_view(route), methods=methods, name=route.endpoint)

    register_pages(app, database, cookies)
    app.mount("/static/avatars", StaticFiles(directory=avatars), name="avatars")
    app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")
    return app
