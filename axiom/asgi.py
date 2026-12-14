"""Axiom ASGI web application."""

from contextlib import AsyncExitStack, aclosing, asynccontextmanager
import json
from pathlib import Path

from anyio import CapacityLimiter, Semaphore, WouldBlock, to_thread
from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, RedirectResponse, Response
from sqlalchemy.exc import TimeoutError as DatabasePoolTimeout
from starlette.datastructures import UploadFile
from werkzeug.exceptions import BadRequest, HTTPException, UnsupportedMediaType
from werkzeug.http import parse_options_header
from starlette.staticfiles import StaticFiles

from .config import ROOT, open_database, settings
from .ai.cooldowns import use_provider_cooldowns
from .ai.provider_events import enable_provider_events
from .ai.providers import available_models, get_doc_models
from .health import database_ready
from .media_types import AUDIO_UPLOAD_LIMIT
from .media_response import media_response
from .schemas import LoginRequest, ModelRequest, NotesRequest, ProfileRequest, RegisterRequest, SessionCreateRequest, validate_payload
from .pages import register_pages
from .rate_limits import RateLimited, RequestRateLimits, client_network
from .security import HTTPBoundary, SessionCookies, csrf_rejection
from .services import accounts, auth_sessions, documents, google_login as google, jobs, media_sources, sessions, uploads as source_uploads, youtube
from .services.errors import ServiceError
from .services.ingestion_admission import IngestionAdmission
from .services.provider_credentials import ProviderCredentials
from .storage import MAX_DOCUMENT_BYTES, LocalObjectStore, StorageUnavailable, make_storage
from .tutor_capacity import TutorBusy, TutorCapacity
from .tutor_routes import TUTOR_ROUTES
from .upload_form import limited_body, multipart_form


@asynccontextmanager
async def _json_body(request: Request, limit):
    media_type, _ = parse_options_header(request.headers.get("content-type", ""))
    media_type = media_type.lower()
    if media_type != "application/json" and not (media_type.startswith("application/") and media_type.endswith("+json")):
        yield None
        return
    body = bytearray()
    async with aclosing(limited_body(request, limit)) as stream:
        async for chunk in stream:
            body.extend(chunk)
    yield body


def _uploaded_file(form, field):
    value = form.get(field) if form is not None else None
    return value if isinstance(value, UploadFile) else None


def create_asgi_app(config=None):
    config = settings(config)
    if config["AXIOM_PROVIDER_EVENTS"] and not config["TESTING"]:
        enable_provider_events()
    production = config["AXIOM_ENV"] == "production"
    max_body_size = config["MAX_CONTENT_LENGTH"]
    uploads = config["UPLOAD_FOLDER"]
    avatars = config["AVATAR_FOLDER"]
    remote_avatars = bool(config["AXIOM_S3_BUCKET"] and config["AXIOM_S3_AVATARS"])
    if not remote_avatars:
        Path(avatars).mkdir(parents=True, exist_ok=True)
    tutor_capacity = TutorCapacity(config["AXIOM_TUTOR_CONCURRENCY"], config["AXIOM_TUTOR_QUEUE_SIZE"],
                                   config["AXIOM_TUTOR_QUEUE_WAIT_SECONDS"])
    limits = RequestRateLimits(config)
    admission = IngestionAdmission.from_config(config)
    media_limiter = CapacityLimiter(4)
    upload_concurrency = config["AXIOM_UPLOAD_CONCURRENCY"]
    if upload_concurrency < 1:
        raise ValueError("AXIOM_UPLOAD_CONCURRENCY must be positive")
    upload_slots = Semaphore(upload_concurrency, max_value=upload_concurrency)
    cookies = SessionCookies(config["SECRET_KEY"], secure=production)
    provider_credentials = ProviderCredentials(config["AXIOM_CREDENTIAL_KEY"])
    database = open_database(config)
    try:
        storage = make_storage(uploads, config, database=database)
        try:
            avatar_storage = (make_storage(avatars, config, database=database, namespace="avatars")
                              if remote_avatars else LocalObjectStore(avatars))
        except BaseException:
            storage.close()
            raise
    except BaseException:
        database.close()
        raise

    @asynccontextmanager
    async def lifespan(_app):
        try:
            yield
        finally:
            try:
                try:
                    await run_in_threadpool(avatar_storage.close)
                finally:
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

    @app.exception_handler(RateLimited)
    async def rate_limited(_request, error):
        return JSONResponse(error.payload(), status_code=error.status, headers={"Retry-After": str(error.retry_after)})

    def session_response(payload, status_code, login_state):
        return cookies.save(login_state, JSONResponse(payload, status_code=status_code))

    def login_boundary(request):
        login_state = cookies.open(request.cookies.get(cookies.name))
        error = csrf_rejection(request.method, request.headers, login_state)
        if error:
            return None, session_response({"error": error}, 403, login_state)
        return login_state, None

    async def session_endpoint(request: Request, operation, *args, body_loader=None, upload_max=None, upload_sid=None,
                               limiter=None, account_required=True, generates=False):
        login_state, rejection = login_boundary(request)
        if rejection is not None:
            return rejection
        if account_required and login_state.get("user_id") is None:
            return session_response({"error": "Not authenticated"}, 401, login_state)
        try:
            async with AsyncExitStack() as stack:
                if upload_max is not None:
                    try:
                        upload_slots.acquire_nowait()
                    except WouldBlock:
                        error = ServiceError("Too many uploads are in progress. Please retry in a moment.", 503, code="upload_busy")
                        response = JSONResponse(error.payload(), status_code=503, headers={"Retry-After": "1"})
                        return cookies.save(login_state, response)
                    stack.callback(upload_slots.release)
                    rejected = await run_in_threadpool(check_upload_access, login_state, upload_sid)
                    if rejected is not None:
                        return rejected
                    body = await stack.enter_async_context(multipart_form(request, max_body_size, upload_max))
                    args = (*args, body)
                elif body_loader is not None:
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

    def check_upload_access(login_state, sid):
        # Check the session and any study ownership before reading the upload body.
        with database.session() as db:
            account = auth_sessions.account_from_session(db, login_state)
            if account is None:
                return session_response({"error": "Not authenticated"}, 401, login_state)
            if sid is not None:
                try:
                    sessions.get_owned(db, account.id, sid)
                except ServiceError as error:
                    return session_response(error.payload(), error.status, login_state)
                limits.take(db, limits.source, account.id)
        return None

    def run_operation(request, operation, login_state, account_required, *args):
        try:
            with database.session() as db, use_provider_cooldowns(database):
                actor = auth_sessions.account_from_session(db, login_state) if account_required else login_state
                if actor is None:
                    return session_response({"error": "Not authenticated"}, 401, login_state)
                payload = operation(db, actor, *args)
            if isinstance(payload, source_uploads.UploadResult):
                response = JSONResponse(payload.payload, status_code=payload.status, headers=payload.headers)
                return cookies.save(login_state, response)
            if isinstance(payload, media_sources.StoredMedia):
                return cookies.save(login_state, media_response(request, storage, payload))
        except RateLimited:
            raise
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
                                              storage=storage, admission=admission, respond_async=respond_async)

    @app.post("/api/session/{sid}/upload_doc")
    async def upload_doc(request: Request, sid: str):
        respond_async = production or "respond-async" in request.headers.get("Prefer", "").lower()
        return await session_endpoint(request, submit_document, sid, respond_async,
                                      upload_max=MAX_DOCUMENT_BYTES, upload_sid=sid)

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

    def peer(request):
        return client_network(request.client.host if request.client else None)

    def take_oauth(budget, network):
        with database.session() as db:
            limits.take(db, budget, network)

    def authenticate(db, login_state, registering, network, body):
        if registering:
            data = validated_input(RegisterRequest, body)
            limits.take(db, limits.signup, network)
            user = accounts.register(db, data)
        else:
            data = validated_input(LoginRequest, body)
            limits.take(db, limits.login_network, network)
            user = accounts.login_account(db, data.identifier)
            subject = f"user:{user.id}" if user is not None else f"unrecognized:{data.identifier.casefold()}"
            limits.take(db, limits.login_account, subject)
            user = accounts.authenticate(accounts.lock_account(db, user.id) if user is not None else None, data)
        auth_sessions.issue(db, login_state, user.id)
        db.commit()
        return {"ok": True, "redirect": "/dashboard"}

    @app.post("/api/auth/register")
    async def register(request: Request):
        return await session_endpoint(request, authenticate, True, peer(request), body_loader=_json_body,
                                      account_required=False)

    @app.post("/api/auth/login")
    async def login(request: Request):
        return await session_endpoint(request, authenticate, False, peer(request), body_loader=_json_body,
                                      account_required=False)

    @app.post("/api/auth/logout")
    async def logout(request: Request):
        def sign_out(db, login_state):
            auth_sessions.revoke(db, login_state)
            db.commit()
            return {"ok": True, "redirect": "/"}
        return await session_endpoint(request, sign_out, account_required=False)

    @app.get("/auth/google")
    async def google_start(request: Request):
        login_state, rejection = login_boundary(request)
        if rejection is not None:
            return rejection
        settings = google.GoogleSettings.from_config(config, str(request.base_url))
        if not settings.configured:
            response = Response("Google OAuth is not configured.", status_code=500, media_type="text/plain")
        else:
            def start(network):
                with database.session() as db:
                    limits.take(db, limits.oauth_start, network)
                    return google.authorization_url(db, settings, login_state)
            response = RedirectResponse(await run_in_threadpool(start, peer(request)), status_code=302)
        return cookies.save(login_state, response)

    @app.get("/auth/google/callback")
    async def google_callback(request: Request):
        login_state, rejection = login_boundary(request)
        if rejection is not None:
            return rejection
        settings = google.GoogleSettings.from_config(config, str(request.base_url))
        def consume():
            with database.session() as db:
                return google.consume_callback(db, login_state, request.query_params)

        callback = await run_in_threadpool(consume)
        identity = None
        if callback and settings.configured:
            await run_in_threadpool(take_oauth, limits.oauth_callback, peer(request))
            identity = await run_in_threadpool(google.fetch_identity, settings, *callback)

        def resolve():
            with database.session() as db:
                user_id = google.resolve_account(db, identity)
                if user_id is not None:
                    auth_sessions.issue(db, login_state, user_id)
                    db.commit()
                return user_id

        user_id = await run_in_threadpool(resolve) if identity else None
        target = "/dashboard" if user_id is not None else "/login"
        return cookies.save(login_state, RedirectResponse(target, status_code=302))

    @app.post("/api/auth/update_profile")
    async def update_profile(request: Request):
        def update(db, login_state, body):
            user = auth_sessions.account_from_session(db, login_state)
            if user is None:
                raise ServiceError("Not authenticated", 401)
            data = validated_input(ProfileRequest, body)
            if data.new_password:
                limits.take(db, limits.password, user.id)
                locked = accounts.lock_account(db, user.id)
                user = auth_sessions.account_from_session(db, login_state) if locked else None
                if user is None:
                    raise ServiceError("Not authenticated", 401)
            accounts.update_profile(user, data)
            if data.new_password:
                auth_sessions.rotate_after_password_change(db, login_state, user.id)
            db.commit()
            return {"ok": True}
        return await session_endpoint(request, update, body_loader=_json_body, account_required=False)

    @app.post("/api/auth/upload_avatar")
    async def upload_avatar(request: Request):
        def save(db, user, form):
            uploaded = _uploaded_file(form, "avatar")
            if uploaded is None:
                raise ServiceError("No file provided")
            url = accounts.save_avatar(db, user, avatar_storage, uploaded.filename, uploaded.file)
            return {"ok": True, "avatar_url": url}
        return await session_endpoint(request, save, upload_max=accounts.AVATAR_LIMIT)

    @app.post("/api/user/supadata_key")
    async def save_provider_key(request: Request):
        def save(db, user, body):
            provider_credentials.save_supadata(db, user, read_json(body))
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
                                               title if isinstance(title, str) else "", storage=storage, admission=admission,
                                               respond_async=respond_async)
        return await session_endpoint(request, upload, upload_max=AUDIO_UPLOAD_LIMIT, upload_sid=sid, limiter=media_limiter)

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
            limits.take(db, limits.source, user.id)
            return source_uploads.submit_youtube(database, db, study, uploads, read_json(body), storage=storage, admission=admission)
        return await session_endpoint(request, submit, body_loader=_json_body)

    @app.post("/api/session/{sid}/ingestion/{job_id}/retry")
    async def retry_youtube(request: Request, sid: str, job_id: str):
        def retry(db, user):
            job = jobs.get_owned_job(db, user.id, sid, job_id)
            limits.take(db, limits.source, user.id)
            return source_uploads.retry_youtube(database, db, job, uploads, storage=storage, admission=admission)
        return await session_endpoint(request, retry)

    @app.api_route("/api/session/{sid}/transcript", methods=["GET", "HEAD"])
    async def transcript(request: Request, sid: str):
        return await session_endpoint(request, lambda db, user: youtube.read_transcript(
            db, sessions.get_owned(db, user.id, sid),
        ), limiter=media_limiter)

    def admit_tutor(db, subject):
        limits.take(db, limits.tutor, subject)

    def tutor_view(route):
        async def handle(request: Request):
            sid = request.path_params["sid"]
            tid = request.path_params.get("tid")

            def operate(db, user, body=None):
                return route.run(db, user, uploads, sid, tid, lambda **options: read_json(body, **options), admit_tutor)

            return await session_endpoint(request, operate, body_loader=_json_body if route.body else None,
                                          generates=route.generates)
        return handle

    for route in TUTOR_ROUTES:
        methods = ["GET", "HEAD"] if route.method == "GET" else [route.method]
        app.add_api_route(route.path, tutor_view(route), methods=methods, name=route.endpoint)

    register_pages(app, database, cookies)
    if remote_avatars:
        @app.api_route("/static/avatars/{name}", methods=["GET", "HEAD"], name="avatars")
        def read_avatar(request: Request, name: str):
            try:
                return media_response(request, avatar_storage, accounts.avatar_media(name))
            except ServiceError as error:
                return Response(status_code=error.status)
            except StorageUnavailable:
                return Response(status_code=503)
    else:
        app.mount("/static/avatars", StaticFiles(directory=avatars), name="avatars")
    app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")
    return app
