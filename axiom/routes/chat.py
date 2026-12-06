"""Chat threads, messages and in-thread quizzes."""

import traceback
import uuid

from flask import jsonify, request

from ..auth import login_required, owned_session
from ..handlers import restore_content, session_handler
from ..markdown import render_session_markdown
from ..models import Interaction, db


@login_required
def api_get_threads(sid):
    s = owned_session(sid)
    rows = (Interaction.query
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
    s = owned_session(sid)
    msgs = (Interaction.query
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
    s    = owned_session(sid)
    name = (request.get_json() or {}).get("name", "New Chat")[:120]
    Interaction.query.filter_by(session_id=s.id, thread_id=tid).update({"thread_name": name})
    db.session.commit()
    return jsonify({"ok": True})


@login_required
def api_delete_thread(sid, tid):
    s = owned_session(sid)
    Interaction.query.filter_by(session_id=s.id, thread_id=tid).delete()
    db.session.commit()
    return jsonify({"ok": True})


@login_required
def api_chat_message(sid, tid):
    s       = owned_session(sid)
    h       = session_handler(s)
    data    = request.get_json() or {}
    message = data.get("message", "").strip()
    history = data.get("history", [])
    tname   = data.get("thread_name", "New Chat")
    if not message:
        return jsonify({"ok": False, "error": "Empty message"}), 400

    # ── Safety net: ensure RAG is loaded for content sessions ─────────
    if h.rag_helper is None or h.rag_helper.count() == 0:
        restore_content(h, s)

    try:
        ctx_lines = []
        for m in history[-6:]:
            role = "Student" if m.get("role") == "user" else "Tutor"
            ctx_lines.append(f"{role}: {m.get('content','')}")
        ctx = "\n".join(ctx_lines)
        result = h.get_tutoring(student_question=message, context=ctx)
        inter = Interaction(session_id=s.id, kind="chat",
                            question=message, answer=result,
                            thread_id=tid, thread_name=tname)
        db.session.add(inter)
        db.session.flush()
        count = Interaction.query.filter_by(session_id=s.id, thread_id=tid).count()
        if count <= 1:
            short = message[:80].strip()
            Interaction.query.filter_by(session_id=s.id, thread_id=tid).update({"thread_name": short})
            tname = short
        db.session.commit()
        return jsonify({"ok": True, "result": result, "thread_name": tname,
                        "result_html": render_session_markdown(result)})
    except Exception as e:
        traceback.print_exc()
        return jsonify({"ok": False, "error": str(e)}), 500


@login_required
def api_chat_quiz(sid, tid):
    s    = owned_session(sid)
    h    = session_handler(s)
    data = request.get_json() or {}
    hint = data.get("topic", s.topic or "the current topic")
    n    = int(data.get("num_questions", 5))
    diff = data.get("difficulty", "intermediate")
    tname = data.get("thread_name", "New Chat")
    try:
        result = h.generate_quiz(difficulty_level=diff, focus_areas=hint, num_questions=n)
        inter  = Interaction(session_id=s.id, kind="quiz",
                             question=f"Quiz: {hint}", answer=result,
                             thread_id=tid, thread_name=tname)
        db.session.add(inter)
        db.session.commit()
        return jsonify({"ok": True, "result": result})
    except Exception as e:
        traceback.print_exc()
        return jsonify({"ok": False, "error": str(e)}), 500


def register_routes(app):
    app.add_url_rule("/api/session/<sid>/threads", view_func=api_get_threads, methods=["GET"])
    app.add_url_rule("/api/session/<sid>/thread/new", view_func=api_new_thread, methods=["POST"])
    app.add_url_rule("/api/session/<sid>/thread/<tid>/messages", view_func=api_thread_messages, methods=["GET"])
    app.add_url_rule("/api/session/<sid>/thread/<tid>/rename", view_func=api_rename_thread, methods=["POST"])
    app.add_url_rule("/api/session/<sid>/thread/<tid>/delete", view_func=api_delete_thread, methods=["DELETE"])
    app.add_url_rule("/api/session/<sid>/thread/<tid>/chat", view_func=api_chat_message, methods=["POST"])
    app.add_url_rule("/api/session/<sid>/thread/<tid>/quiz", view_func=api_chat_quiz, methods=["POST"])
