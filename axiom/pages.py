"""Learner pages rendered directly by the ASGI application."""

import re
from urllib.parse import quote

from fastapi import Request
from fastapi.responses import PlainTextResponse, RedirectResponse
from jinja2 import Environment, FileSystemLoader, select_autoescape
from sqlalchemy import select
from starlette.templating import Jinja2Templates

from .ai.providers import available_models, get_preferred_model
from .config import ROOT
from .frontend import FrontendUnavailable, frontend_entry
from .markdown import render_session_markdown
from .models import Interaction, StudySession
from .security import csrf_token
from .services import accounts, history as study_history, sessions, youtube
from .services.errors import ServiceError


def asset_url(path, v=None):
    url = f"/static/{quote(path)}"
    return url if v is None else f"{url}?v={v}"


def register_pages(app, database, cookies):
    env = Environment(loader=FileSystemLoader(ROOT / "templates"), autoescape=select_autoescape())
    env.filters["session_markdown"] = render_session_markdown
    env.globals["asset_url"] = asset_url
    templates = Jinja2Templates(env=env)

    def render(request, login, name, **context):
        response = templates.TemplateResponse(request, name, {"csrf_token": csrf_token(login), **context})
        return cookies.save(login, response)

    def logged_in(request, login, operation):
        with database.session() as db:
            user = accounts.account_from_session(db, login)
            if user is None:
                return cookies.save(login, RedirectResponse("/login", status_code=302))
            try:
                return operation(db, user)
            except ServiceError as error:
                return cookies.save(login, PlainTextResponse(error.message, status_code=error.status))

    def session_list(db, account_id):
        return select(StudySession).where(StudySession.user_id == account_id).order_by(StudySession.created_at.desc())

    def render_account(request, login, page, **context):
        try:
            entry = frontend_entry(f"src/pages/{page}.tsx")
        except FrontendUnavailable:
            return cookies.save(login, PlainTextResponse(
                "Account page build missing. Run npm --prefix frontend run build.", status_code=503,
            ))
        return render(request, login, f"{page}.html", entry=entry, **context)

    @app.api_route("/", methods=["GET", "HEAD"])
    @app.api_route("/about", methods=["GET", "HEAD"])
    def public_page(request: Request):
        login = cookies.open(request.cookies.get(cookies.name))
        name = "about.html" if request.url.path == "/about" else "landing.html"
        entry = None
        if name == "landing.html":
            try:
                entry = frontend_entry("src/pages/landing.ts")
            except FrontendUnavailable:
                # The public links and content work without the enhancement script.
                pass
        with database.session() as db:
            return render(request, login, name, user=accounts.account_from_session(db, login), entry=entry)

    @app.api_route("/login", methods=["GET", "HEAD"], name="login_page")
    @app.api_route("/register", methods=["GET", "HEAD"], name="register_page")
    def auth_page(request: Request):
        login = cookies.open(request.cookies.get(cookies.name))
        with database.session() as db:
            if accounts.account_from_session(db, login):
                return cookies.save(login, RedirectResponse("/dashboard", status_code=302))
            return render_account(request, login, "auth", mode=request.url.path.rsplit("/", 1)[1])

    @app.api_route("/dashboard", methods=["GET", "HEAD"])
    def dashboard(request: Request):
        login = cookies.open(request.cookies.get(cookies.name))

        def view(db, user):
            try:
                entry = frontend_entry("src/pages/dashboard.tsx")
            except FrontendUnavailable:
                return cookies.save(login, PlainTextResponse(
                    "Dashboard build missing. Run npm --prefix frontend run build.", status_code=503,
                ))
            data = study_history.page_data(db, user, limit=10)
            data["models"] = [
                {key: model[key] for key in ("id", "label", "available")}
                for model in available_models()
            ]
            data["model"] = get_preferred_model(user.pref_model_id)["id"]
            return render(request, login, "dashboard.html", entry=entry, dashboard=data)

        return logged_in(request, login, view)

    @app.api_route("/session/{sid}", methods=["GET", "HEAD"])
    def session_view(request: Request, sid: str):
        login = cookies.open(request.cookies.get(cookies.name))

        def view(db, user):
            study = sessions.get_owned(db, user.id, sid)
            if study.content_type == "chat":
                target = request.url_for("chat_session_view", sid=sid).path
                return cookies.save(login, RedirectResponse(target, status_code=302))

            media_url = ""
            if study.content_type in {"pdf", "audio"} and study.pdf_filename:
                filename = study.pdf_filename[len(sid) + 1:]
                media_url = request.url_for(f"serve_{study.content_type}", sid=sid, filename=filename).path
            if study.content_type == "pdf":
                try:
                    entry = frontend_entry("src/pages/pdf.tsx")
                except FrontendUnavailable:
                    return cookies.save(login, PlainTextResponse(
                        "PDF workspace build missing. Run npm --prefix frontend run build.", status_code=503,
                    ))
                pdf = {
                    "sid": sid,
                    "topic": study.topic or "PDF Space",
                    "url": media_url,
                    "source": study.raw_text or "",
                    "summary": render_session_markdown(study.summary),
                    "notes": study.notes or "",
                }
                return render(request, login, "pdf_session.html", entry=entry, pdf=pdf)
            if study.content_type in {"audio", "text"}:
                try:
                    entry = frontend_entry("src/pages/reader.tsx")
                except FrontendUnavailable:
                    return cookies.save(login, PlainTextResponse(
                        "Reader build missing. Run npm --prefix frontend run build.", status_code=503,
                    ))
                reader = {
                    "sid": sid,
                    "topic": study.topic or ("Audio Lecture" if study.content_type == "audio" else "Pasted Content"),
                    "mode": study.content_type,
                    "audioUrl": media_url,
                    "source": study.raw_text or "",
                    "summary": render_session_markdown(study.summary),
                    "notes": study.notes or "",
                }
                return render(request, login, "reader.html", entry=entry, reader=reader)
            try:
                entry = frontend_entry("src/pages/study.tsx")
            except FrontendUnavailable:
                return cookies.save(login, PlainTextResponse(
                    "Study workspace build missing. Run npm --prefix frontend run build.", status_code=503,
                ))
            messages = db.scalars(select(Interaction).filter_by(session_id=study.id, kind="chat")
                                  .order_by(Interaction.created_at.asc())).all()
            video_id = study.youtube_id or ""
            if not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
                video_id = youtube.video_id_from_url(study.youtube_url) or ""
            data = {
                "sid": sid,
                "topic": study.topic or "",
                "category": study.category or "",
                "level": study.knowledge_lvl or "",
                "goal": study.learning_goal or "",
                "youtube": study.content_type == "youtube",
                "videoId": video_id,
                "videoTitle": study.video_title or "",
                "summary": render_session_markdown(study.summary),
                "notes": study.notes or "",
                "messages": [message for row in messages for message in (
                    {"author": "user", "text": row.question or ""},
                    {"author": "ai", "html": render_session_markdown(row.answer)},
                )],
            }
            return render(request, login, "session.html", entry=entry, study=data)

        return logged_in(request, login, view)

    @app.api_route("/chat/{sid}", methods=["GET", "HEAD"])
    def chat_session_view(request: Request, sid: str):
        login = cookies.open(request.cookies.get(cookies.name))

        def view(db, user):
            study = sessions.get_owned(db, user.id, sid)
            try:
                entry = frontend_entry("src/pages/chat.tsx")
            except FrontendUnavailable:
                return cookies.save(login, PlainTextResponse(
                    "Chat build missing. Run npm --prefix frontend run build.", status_code=503,
                ))
            return render(request, login, "chat_session.html", entry=entry, sid=study.sid, topic=study.topic)

        return logged_in(request, login, view)

    @app.api_route("/history", methods=["GET", "HEAD"])
    def history(request: Request):
        login = cookies.open(request.cookies.get(cookies.name))

        def view(db, user):
            if not app.state.config["AXIOM_REACT_HISTORY"]:
                return render(request, login, "history.html", user=user,
                              sessions=db.scalars(session_list(db, user.id)).all())
            try:
                entry = frontend_entry("src/pages/history.tsx")
            except FrontendUnavailable:
                return cookies.save(login, PlainTextResponse(
                    "History is temporarily unavailable. The frontend build is missing.",
                    status_code=503,
                ))
            return render(request, login, "history_react.html", entry=entry,
                          history=study_history.page_data(db, user))

        return logged_in(request, login, view)

    @app.api_route("/profile", methods=["GET", "HEAD"])
    def profile(request: Request):
        login = cookies.open(request.cookies.get(cookies.name))

        def view(db, user):
            stats = accounts.stats(db, user.id)
            seed = quote(user.avatar_seed or user.uid or "", safe="")
            default_avatar = f"https://api.dicebear.com/9.x/adventurer-neutral/svg?seed={seed}"
            data = {
                "name": user.full_name or user.username,
                "fullName": user.full_name or "",
                "email": user.email,
                "avatar": asset_url(user.avatar_url) if user.avatar_url else default_avatar,
                "customAvatar": bool(user.avatar_url),
                "joined": user.created_at.strftime("%B %Y") if user.created_at else "unknown",
                "year": user.created_at.strftime("%Y") if user.created_at else "—",
                "sessions": stats["total_sessions"],
                "interactions": stats["total_interactions"],
            }
            return render_account(request, login, "profile", profile=data)

        return logged_in(request, login, view)

    @app.api_route("/ping", methods=["GET", "HEAD"])
    def ping():
        return PlainTextResponse("ok")
