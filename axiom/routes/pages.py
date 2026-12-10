"""Page rendering, session views and health checks."""

from flask import current_app, jsonify, redirect, render_template, url_for
from ..migrations import assert_current

from ..ai.providers import available_models
from ..auth import current_user, owned_session
from ..models import Interaction, StudySession
from ..web_db import db


def landing():
    return render_template("landing.html", user=current_user())


def about():
    return render_template("about.html", user=current_user())


def login_page():
    if current_user():
        return redirect(url_for("dashboard"))
    return render_template("auth.html", mode="login")


def register_page():
    if current_user():
        return redirect(url_for("dashboard"))
    return render_template("auth.html", mode="register")


def dashboard():
    u = current_user()
    if not u:
        return redirect(url_for("login_page"))
    sessions = (db.session.query(StudySession)
                .filter_by(user_id=u.id)
                .order_by(StudySession.created_at.desc())
                .limit(10).all())
    models = available_models()
    return render_template("dashboard.html", user=u, models=models, sessions=sessions)


def session_view(sid):
    u = current_user()
    if not u:
        return redirect(url_for("login_page"))
    s = owned_session(sid)
    if s.content_type == "chat":
        return redirect(url_for("chat_session_view", sid=sid))

    media_url = ""
    if s.content_type in ("pdf", "audio") and s.pdf_filename:
        original = s.pdf_filename[len(sid) + 1:]
        media_url = url_for(f"serve_{s.content_type}", sid=sid, filename=original)
    if s.content_type == "pdf":
        return render_template("pdf_session.html", user=u, session=s, pdf_url=media_url)

    if s.content_type in ("text", "audio"):
        try:
            return render_template("reader.html", user=u, session=s, audio_url=media_url)
        except Exception:
            current_app.logger.exception("Could not render reader for session %s", sid)

    messages = (db.session.query(Interaction).filter_by(session_id=s.id, kind="chat")
                .order_by(Interaction.created_at.asc()).all())
    return render_template("session.html", user=u, session=s, messages=messages)


def chat_session_view(sid):
    u = current_user()
    if not u:
        return redirect(url_for("login_page"))
    s = owned_session(sid)
    return render_template("chat_session.html", user=u, session=s)


def history():
    u = current_user()
    if not u:
        return redirect(url_for("login_page"))
    sessions = (db.session.query(StudySession)
                .filter_by(user_id=u.id)
                .order_by(StudySession.created_at.desc()).all())
    return render_template("history.html", user=u, sessions=sessions)


def profile():
    u = current_user()
    if not u:
        return redirect(url_for("login_page"))
    total_sessions = db.session.query(StudySession).filter_by(user_id=u.id).count()
    total_interactions = (db.session.query(Interaction)
                          .join(StudySession)
                          .filter(StudySession.user_id == u.id).count())
    return render_template("profile.html", user=u,
                           total_sessions=total_sessions,
                           total_interactions=total_interactions)


def ping():
    return "ok"


def health_live():
    return jsonify(status="ok")


def health_ready():
    try:
        assert_current(db.engine)
    except Exception:
        return jsonify(status="unavailable"), 503
    return jsonify(status="ready")


def register_routes(app):
    app.add_url_rule("/", view_func=landing)
    app.add_url_rule("/about", view_func=about)
    app.add_url_rule("/login", view_func=login_page)
    app.add_url_rule("/register", view_func=register_page)
    app.add_url_rule("/dashboard", view_func=dashboard)
    app.add_url_rule("/session/<sid>", view_func=session_view)
    app.add_url_rule("/chat/<sid>", view_func=chat_session_view)
    app.add_url_rule("/history", view_func=history)
    app.add_url_rule("/profile", view_func=profile)
    app.add_url_rule("/ping", view_func=ping)
    app.add_url_rule("/health/live", view_func=health_live)
    app.add_url_rule("/health/ready", view_func=health_ready)
