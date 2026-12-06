"""Study session creation, saved state and removal."""

import os

from flask import current_app, jsonify, request

from ..ai.providers import accepts_model, get_preferred_model
from ..auth import current_user, login_required, owned_session
from ..handlers import create_handler, discard_handler, get_handler, new_index, set_handler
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
    h = create_handler(s, s.provider, s.model)
    set_handler(s.sid, h)
    return jsonify({"ok": True, "sid": s.sid})


@login_required
def api_session_data(sid):
    s = owned_session(sid)
    h = get_handler(sid)
    doc_count = h.get_document_count() if h else 0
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
    data = request.get_json() or {}
    s.notes = data.get("notes", "")
    db.session.commit()
    return jsonify({"ok": True})


@login_required
def api_clear_docs(sid):
    s = owned_session(sid)
    h = get_handler(sid)

    # Delete stored PDF if any
    if s.pdf_filename:
        path = os.path.join(current_app.config["UPLOAD_FOLDER"], s.pdf_filename)
        if os.path.exists(path):
            os.remove(path)
        s.pdf_filename = ""
        s.content_type = "topic"

    s.youtube_url = ""
    s.summary     = ""
    s.notes       = ""
    db.session.commit()

    if h:
        if h.rag_helper is None:
            h.rag_helper = new_index()
        else:
            h.rag_helper.cache_dir = current_app.config["UPLOAD_FOLDER"]
        h.clear_documents()

    return jsonify({"ok": True})


@login_required
def api_delete_session(sid):
    s = owned_session(sid)

    # Clean up stored PDF
    if s.pdf_filename:
        path = os.path.join(current_app.config["UPLOAD_FOLDER"], s.pdf_filename)
        if os.path.exists(path):
            os.remove(path)

    # Note: embedding cache (embed_<hash>.npz) is NOT deleted here —
    # it is content-addressed so other sessions may share it.
    # RAGHelper.clear() deletes it only when explicitly clearing a session.
    db.session.delete(s)
    db.session.commit()
    discard_handler(sid)
    return jsonify({"ok": True})


def register_routes(app):
    app.add_url_rule("/api/session/create", view_func=api_create_session, methods=["POST"])
    app.add_url_rule("/api/session/<sid>/data", view_func=api_session_data, methods=["GET"])
    app.add_url_rule("/api/session/<sid>/save_notes", view_func=api_save_user_notes, methods=["POST"])
    app.add_url_rule("/api/session/<sid>/clear_docs", view_func=api_clear_docs, methods=["POST"])
    app.add_url_rule("/api/session/<sid>/delete", view_func=api_delete_session, methods=["DELETE"])
