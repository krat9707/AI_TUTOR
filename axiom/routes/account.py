"""Flask compatibility adapter for accounts."""

from flask import current_app, jsonify, redirect, request, session

from ..ai.providers import available_models, get_doc_models
from ..auth import current_user, login_required
from ..schemas import LoginRequest, ModelRequest, ProfileRequest, RegisterRequest
from ..services import accounts, google_login as google
from ..services.errors import ServiceError
from ..web_db import db
from ..web_input import parse_json


def api_register():
    user = accounts.register(db.session, parse_json(RegisterRequest))
    db.session.commit()
    accounts.sign_in(session, user.id)
    return jsonify(ok=True, redirect="/dashboard")


def api_login():
    user = accounts.authenticate(db.session, parse_json(LoginRequest))
    accounts.sign_in(session, user.id)
    return jsonify(ok=True, redirect="/dashboard")


def api_logout():
    session.clear()
    return jsonify(ok=True, redirect="/")


def google_login():
    settings = google.GoogleSettings.from_config(current_app.config, request.host_url)
    if not settings.configured:
        return "Google OAuth is not configured.", 500
    return redirect(google.authorization_url(settings, session))


def google_callback():
    settings = google.GoogleSettings.from_config(current_app.config, request.host_url)
    callback = google.consume_callback(session, request.args)
    identity = google.fetch_identity(settings, *callback) if callback else None
    user_id = google.resolve_account(db.session, identity) if identity else None
    if user_id is None:
        return redirect("/login")
    accounts.sign_in(session, user_id)
    return redirect("/dashboard")


@login_required
def api_update_profile():
    accounts.update_profile(current_user(), parse_json(ProfileRequest))
    db.session.commit()
    return jsonify(ok=True)


@login_required
def api_upload_avatar():
    uploaded = request.files.get("avatar")
    if uploaded is None:
        raise ServiceError("No file provided")
    url = accounts.save_avatar(db.session, current_user(), current_app.config["AVATAR_FOLDER"],
                               uploaded.filename, uploaded.stream)
    return jsonify(ok=True, avatar_url=url)


@login_required
def api_supadata_key():
    accounts.save_provider_key(db.session, current_user(), request.get_json(silent=True))
    return jsonify(ok=True)


@login_required
def api_user_stats():
    return jsonify(accounts.stats(db.session, current_user().id))


def api_doc_models():
    return jsonify(ok=True, models=get_doc_models())


@login_required
def api_set_model():
    model = accounts.select_model(db.session, current_user(), parse_json(ModelRequest).model_id)
    db.session.commit()
    return jsonify(ok=True, model_id=model["id"], label=model["label"])


@login_required
def api_list_models():
    return jsonify(ok=True, models=available_models())


def register_routes(app):
    app.add_url_rule("/api/auth/register", view_func=api_register, methods=["POST"])
    app.add_url_rule("/api/auth/login", view_func=api_login, methods=["POST"])
    app.add_url_rule("/api/auth/logout", view_func=api_logout, methods=["POST"])
    app.add_url_rule("/auth/google", view_func=google_login)
    app.add_url_rule("/auth/google/callback", view_func=google_callback)
    app.add_url_rule("/api/auth/update_profile", view_func=api_update_profile, methods=["POST"])
    app.add_url_rule("/api/auth/upload_avatar", view_func=api_upload_avatar, methods=["POST"])
    app.add_url_rule("/api/user/supadata_key", view_func=api_supadata_key, methods=["POST"])
    app.add_url_rule("/api/user/stats", view_func=api_user_stats, methods=["GET"])
    app.add_url_rule("/api/doc-models", view_func=api_doc_models, methods=["GET"])
    app.add_url_rule("/api/user/model", view_func=api_set_model, methods=["POST"])
    app.add_url_rule("/api/user/models", view_func=api_list_models, methods=["GET"])
