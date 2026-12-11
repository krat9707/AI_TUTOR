"""Flask compatibility adapter for YouTube sources."""

from flask import current_app, jsonify, request

from ..auth import current_user, login_required, owned_session
from ..services import youtube
from ..web_db import db


@login_required
def api_add_youtube(sid):
    study = owned_session(sid)
    return jsonify(youtube.add_source(db.session, current_user(), study, current_app.config["UPLOAD_FOLDER"],
                                      request.get_json(silent=True)))


@login_required
def api_transcript(sid):
    return jsonify(youtube.read_transcript(db.session, owned_session(sid)))


def register_routes(app):
    app.add_url_rule("/api/session/<sid>/add_youtube", view_func=api_add_youtube, methods=["POST"])
    app.add_url_rule("/api/session/<sid>/transcript", view_func=api_transcript, methods=["GET"])
