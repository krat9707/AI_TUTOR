"""Study session creation, saved state and removal."""

import os

from flask import current_app, jsonify

from ..auth import current_user, login_required, owned_session
from ..source_state import clear_source
from ..web_db import db
from ..schemas import SessionCreateRequest, NotesRequest
from ..services import sessions as session_service, jobs
from ..web_input import parse_json


@login_required
def api_create_session():
    study = session_service.create(db.session, current_user(), parse_json(SessionCreateRequest))
    db.session.commit()
    return jsonify({"ok": True, "sid": study.sid})


@login_required
def api_session_data(sid):
    return jsonify(session_service.read_data(db.session, current_user().id, sid))


@login_required
def api_save_user_notes(sid):
    """Save user-typed notes to the session (used by audio & text sessions)."""
    s    = owned_session(sid)
    s.notes = parse_json(NotesRequest).notes
    db.session.commit()
    return jsonify({"ok": True})


@login_required
def api_clear_docs(sid):
    s = owned_session(sid)
    jobs.supersede(db.session, s)
    db.session.refresh(s)
    filename = s.pdf_filename
    figures = s.figures_filename
    clear_source(s)
    db.session.commit()
    # Remove only session-owned files after the authoritative clear commits;
    # never delete the shared content-addressed index from a session operation.
    _remove_session_files(sid, filename, figures)

    return jsonify({"ok": True})


@login_required
def api_delete_session(sid):
    s = owned_session(sid)

    jobs.supersede(db.session, s)
    db.session.refresh(s)
    filename = s.pdf_filename
    figures = s.figures_filename
    db.session.delete(s)
    db.session.commit()
    _remove_session_files(sid, filename, figures)
    return jsonify({"ok": True})


def _remove_session_files(sid, filename, figures):
    uploads = current_app.config["UPLOAD_FOLDER"]
    names = []
    figure_name = figures if figures is not None else f"{sid}_figures.json"
    if figure_name and figure_name.startswith(f"{sid}_") and os.path.basename(figure_name) == figure_name:
        names.append(figure_name)
    if filename and filename.startswith(f"{sid}_") and os.path.basename(filename) == filename:
        names.append(filename)
    for name in names:
        try:
            os.remove(os.path.join(uploads, name))
        except FileNotFoundError:
            pass
        except OSError:
            current_app.logger.warning("Session file cleanup failed; cleanup reconciliation required")


def register_routes(app):
    app.add_url_rule("/api/session/create", view_func=api_create_session, methods=["POST"])
    app.add_url_rule("/api/session/<sid>/data", view_func=api_session_data, methods=["GET"])
    app.add_url_rule("/api/session/<sid>/save_notes", view_func=api_save_user_notes, methods=["POST"])
    app.add_url_rule("/api/session/<sid>/clear_docs", view_func=api_clear_docs, methods=["POST"])
    app.add_url_rule("/api/session/<sid>/delete", view_func=api_delete_session, methods=["DELETE"])
