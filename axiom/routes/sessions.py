"""Study session creation, saved state and removal."""

from flask import current_app, jsonify

from ..auth import current_user, login_required, owned_session
from ..web_db import db
from ..schemas import SessionCreateRequest, NotesRequest
from ..services import sessions as session_service
from ..web_input import parse_json


@login_required
def api_create_session():
    study = session_service.create(db.session, current_user(), parse_json(SessionCreateRequest))
    return jsonify({"ok": True, "sid": study.sid})


@login_required
def api_session_data(sid):
    return jsonify(session_service.read_data(db.session, current_user().id, sid))


@login_required
def api_save_user_notes(sid):
    """Save user-typed notes to the session (used by audio & text sessions)."""
    study = owned_session(sid)
    session_service.save_notes(db.session, study, parse_json(NotesRequest).notes)
    return jsonify({"ok": True})


@login_required
def api_clear_docs(sid):
    session_service.clear_documents(db.session, owned_session(sid), current_app.config["UPLOAD_FOLDER"])
    return jsonify({"ok": True})


@login_required
def api_delete_session(sid):
    session_service.delete(db.session, owned_session(sid), current_app.config["UPLOAD_FOLDER"])
    return jsonify({"ok": True})


def register_routes(app):
    app.add_url_rule("/api/session/create", view_func=api_create_session, methods=["POST"])
    app.add_url_rule("/api/session/<sid>/data", view_func=api_session_data, methods=["GET"])
    app.add_url_rule("/api/session/<sid>/save_notes", view_func=api_save_user_notes, methods=["POST"])
    app.add_url_rule("/api/session/<sid>/clear_docs", view_func=api_clear_docs, methods=["POST"])
    app.add_url_rule("/api/session/<sid>/delete", view_func=api_delete_session, methods=["DELETE"])
