"""Chat threads, messages and in-thread quizzes."""

import re
import uuid

from flask import current_app, jsonify, request

from ..auth import login_required, owned_session
from ..handlers import restore_content, session_handler
from ..markdown import render_session_markdown
from ..models import Interaction
from ..web_db import db
from ..schemas import ThreadChatRequest, ThreadRenameRequest
from ..services.errors import ServiceError
from ..web_input import parse_json


def _validate_thread_id(tid):
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", tid):
        raise ServiceError("Invalid thread identifier")


@login_required
def api_get_threads(sid):
    s = owned_session(sid)
    rows = (db.session.query(Interaction)
            .filter_by(session_id=s.id)
            .filter(Interaction.thread_id != "")
            .order_by(Interaction.created_at.asc()).all())
    seen = {}
    for row in rows:
        if row.thread_id not in seen:
            seen[row.thread_id] = {"id": row.thread_id, "name": row.thread_name or "New Chat"}
    return jsonify({"ok": True, "threads": list(seen.values())})


@login_required
def api_new_thread(sid):
    owned_session(sid)
    tid = str(uuid.uuid4())
    return jsonify({"ok": True, "thread_id": tid, "name": "New Chat"})


@login_required
def api_thread_messages(sid, tid):
    _validate_thread_id(tid)
    s = owned_session(sid)
    msgs = (db.session.query(Interaction)
            .filter_by(session_id=s.id, thread_id=tid)
            .order_by(Interaction.created_at.asc()).all())
    out = []
    for m in msgs:
        if m.question:
            out.append({"role": "user",      "content": m.question})
        if m.answer:
            message = {"role": "assistant", "content": m.answer, "kind": m.kind}
            if m.kind != "quiz":
                message["content_html"] = render_session_markdown(m.answer)
            out.append(message)
    return jsonify({"ok": True, "messages": out})


@login_required
def api_rename_thread(sid, tid):
    _validate_thread_id(tid)
    s    = owned_session(sid)
    name = parse_json(ThreadRenameRequest).name
    db.session.query(Interaction).filter_by(session_id=s.id, thread_id=tid).update({"thread_name": name})
    db.session.commit()
    return jsonify({"ok": True})


@login_required
def api_delete_thread(sid, tid):
    _validate_thread_id(tid)
    s = owned_session(sid)
    db.session.query(Interaction).filter_by(session_id=s.id, thread_id=tid).delete()
    db.session.commit()
    return jsonify({"ok": True})


@login_required
def api_chat_message(sid, tid):
    _validate_thread_id(tid)
    s       = owned_session(sid)
    data = parse_json(ThreadChatRequest)
    message, history, tname = data.message, data.history, data.thread_name
    h = session_handler(s)

    # ── Safety net: ensure RAG is loaded for content sessions ─────────
    if h.rag_helper is None or h.rag_helper.count() == 0:
        restore_content(h, s)

    try:
        ctx_lines = []
        for m in history[-6:]:
            role = "Student" if m.role == "user" else "Tutor"
            ctx_lines.append(f"{role}: {m.content}")
        ctx = "\n".join(ctx_lines)
        result = h.get_tutoring(student_question=message, context=ctx)
        inter = Interaction(session_id=s.id, kind="chat",
                            question=message, answer=result,
                            thread_id=tid, thread_name=tname)
        db.session.add(inter)
        db.session.flush()
        count = db.session.query(Interaction).filter_by(session_id=s.id, thread_id=tid).count()
        if count <= 1:
            short = message[:80].strip()
            db.session.query(Interaction).filter_by(session_id=s.id, thread_id=tid).update({"thread_name": short})
            tname = short
        db.session.commit()
        return jsonify({"ok": True, "result": result, "thread_name": tname,
                        "result_html": render_session_markdown(result)})
    except Exception:
        db.session.rollback()
        current_app.logger.warning("Thread generation failed")
        return jsonify(ok=False, error="Tutor request failed. Please retry."), 502


@login_required
def api_chat_quiz(sid, tid):
    _validate_thread_id(tid)
    s    = owned_session(sid)
    h    = session_handler(s)
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise ServiceError("Invalid JSON request")
    hint = data.get("topic", s.topic or "the current topic")
    n = data.get("num_questions", 5)
    diff = data.get("difficulty", "intermediate")
    tname = data.get("thread_name", "New Chat")
    if (not isinstance(hint, str) or type(n) is not int or not 1 <= n <= 100
            or not isinstance(diff, str) or not isinstance(tname, str) or len(tname) > 200):
        raise ServiceError("Invalid quiz fields")
    try:
        result = h.generate_quiz(difficulty_level=diff, focus_areas=hint, num_questions=n)
        inter  = Interaction(session_id=s.id, kind="quiz",
                             question=f"Quiz: {hint}", answer=result,
                             thread_id=tid, thread_name=tname)
        db.session.add(inter)
        db.session.commit()
        return jsonify({"ok": True, "result": result})
    except Exception:
        db.session.rollback()
        current_app.logger.warning("Thread generation failed")
        return jsonify(ok=False, error="Tutor request failed. Please retry."), 502


def register_routes(app):
    app.add_url_rule("/api/session/<sid>/threads", view_func=api_get_threads, methods=["GET"])
    app.add_url_rule("/api/session/<sid>/thread/new", view_func=api_new_thread, methods=["POST"])
    app.add_url_rule("/api/session/<sid>/thread/<tid>/messages", view_func=api_thread_messages, methods=["GET"])
    app.add_url_rule("/api/session/<sid>/thread/<tid>/rename", view_func=api_rename_thread, methods=["POST"])
    app.add_url_rule("/api/session/<sid>/thread/<tid>/delete", view_func=api_delete_thread, methods=["DELETE"])
    app.add_url_rule("/api/session/<sid>/thread/<tid>/chat", view_func=api_chat_message, methods=["POST"])
    app.add_url_rule("/api/session/<sid>/thread/<tid>/quiz", view_func=api_chat_quiz, methods=["POST"])
