"""Study session creation, saved state and removal."""

import os

from flask import current_app, jsonify, request

from ..ai.providers import accepts_model, get_preferred_model
from ..auth import current_user, login_required, owned_session
from ..ai.retrieval import RAGHelper
from ..source_state import clear_source, source_text
from ..models import StudySession, db


@login_required
def api_create_session():
    u    = current_user()
    data = request.get_json()
    # Resolve provider + model from user preference, allow request override
    _pref         = get_preferred_model(u.pref_model_id)
    _req_provider = data.get("provider") or _pref["provider"]
    _req_model    = data.get("model")    or _pref["model"]
    if not isinstance(_req_provider, str) or not isinstance(_req_model, str) or not accepts_model(_req_provider, _req_model):
        return jsonify({"ok": False, "error": "That tutor provider or model is unavailable."}), 400
    s    = StudySession(
        user_id       = u.id,
        topic         = data.get("topic", ""),
        category      = data.get("category", ""),
        knowledge_lvl = data.get("knowledge_level", ""),
        learning_goal = data.get("learning_goal", ""),
        time_avail    = data.get("time_available", ""),
        style         = data.get("learning_style", ""),
        provider      = _req_provider,
        model         = _req_model,
        content_type  = data.get("content_type", "topic"),
    )
    db.session.add(s)
    db.session.commit()
    return jsonify({"ok": True, "sid": s.sid})


@login_required
def api_session_data(sid):
    s = owned_session(sid)
    # Compute a source-based chunk count without initiating paid inference.
    # Exact persisted index metadata will replace this in the storage milestone.
    doc_count = len(RAGHelper()._split(source_text(s)))
    return jsonify({
        "sid":           s.sid,
        "topic":         s.topic,
        "category":      s.category,
        "knowledge_level": s.knowledge_lvl,
        "learning_goal": s.learning_goal,
        "time_available": s.time_avail,
        "style":         s.style,
        "analysis":      s.analysis,
        "roadmap":       s.roadmap,
        "resources":     s.resources,
        "summary":       s.summary,
        "notes":         s.notes,
        "youtube_url":   s.youtube_url,
        "pdf_filename":  s.pdf_filename,
        "content_type":  s.content_type,
        "doc_count":     doc_count,
        "created_at":    s.created_at.strftime("%b %d, %Y"),
    })


@login_required
def api_save_user_notes(sid):
    """Save user-typed notes to the session (used by audio & text sessions)."""
    s    = owned_session(sid)
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not isinstance(data.get("notes"), str):
        return jsonify(ok=False, error="Notes must be text"), 400
    s.notes = data["notes"]
    db.session.commit()
    return jsonify({"ok": True})


@login_required
def api_clear_docs(sid):
    s = owned_session(sid)
    filename = s.pdf_filename
    clear_source(s)
    db.session.commit()
    # Remove only session-owned files after the authoritative clear commits;
    # never delete the shared content-addressed index from a session operation.
    _remove_session_files(sid, filename)

    return jsonify({"ok": True})


@login_required
def api_delete_session(sid):
    s = owned_session(sid)

    filename = s.pdf_filename
    db.session.delete(s)
    db.session.commit()
    _remove_session_files(sid, filename)
    return jsonify({"ok": True})


def _remove_session_files(sid, filename):
    uploads = current_app.config["UPLOAD_FOLDER"]
    names = [f"{sid}_figures.json"]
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
