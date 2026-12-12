"""Saved tutor conversations and in-thread quizzes."""

from uuid import uuid4

from ..markdown import render_session_markdown
from ..models import Interaction
from ..schemas import ThreadChatRequest, ThreadRenameRequest, validate_payload
from .errors import ServiceError
from .tutoring import restore_content


def threads(ctx):
    rows = (ctx.db.query(Interaction)
            .filter_by(session_id=ctx.study.id)
            .filter(Interaction.thread_id != "")
            .order_by(Interaction.created_at.asc()).all())
    seen = {}
    for row in rows:
        seen.setdefault(row.thread_id, {"id": row.thread_id, "name": row.thread_name or "New Chat"})
    return {"ok": True, "threads": list(seen.values())}


def new_thread(ctx):
    return {"ok": True, "thread_id": str(uuid4()), "name": "New Chat"}


def messages(ctx, tid):
    rows = _thread(ctx, tid).order_by(Interaction.created_at.asc()).all()
    history = []
    for row in rows:
        if row.question:
            history.append({"role": "user", "content": row.question})
        if row.answer:
            message = {"role": "assistant", "content": row.answer, "kind": row.kind}
            if row.kind != "quiz":
                message["content_html"] = render_session_markdown(row.answer)
            history.append(message)
    return {"ok": True, "messages": history}


def rename(ctx, tid, payload):
    name = validate_payload(ThreadRenameRequest, payload).name
    _thread(ctx, tid).update({"thread_name": name})
    ctx.db.commit()
    return {"ok": True}


def delete(ctx, tid):
    _thread(ctx, tid).delete()
    ctx.db.commit()
    return {"ok": True}


def send(ctx, tid, payload):
    data = validate_payload(ThreadChatRequest, payload)
    handler = ctx.handler()
    if handler.rag_helper is None or handler.rag_helper.count() == 0:
        restore_content(handler, ctx.study, ctx.cache_dir)

    lines = []
    for message in data.history[-6:]:
        role = "Student" if message.role == "user" else "Tutor"
        lines.append(f"{role}: {message.content}")
    result = handler.get_tutoring(student_question=data.message, context="\n".join(lines))
    name = data.thread_name
    result_html = render_session_markdown(result)
    with ctx.publish() as study:
        ctx.db.add(Interaction(session_id=study.id, kind="chat", question=data.message,
                               answer=result, thread_id=tid, thread_name=name))
        ctx.db.flush()
        if _thread(ctx, tid).count() <= 1:
            name = data.message[:80].strip()
            _thread(ctx, tid).update({"thread_name": name})
    return {"ok": True, "result": result, "thread_name": name, "result_html": result_html}


def quiz(ctx, tid, data):
    if not isinstance(data, dict):
        raise ServiceError("Invalid JSON request")
    hint = data.get("topic", ctx.study.topic or "the current topic")
    count = data.get("num_questions", 5)
    difficulty = data.get("difficulty", "intermediate")
    name = data.get("thread_name", "New Chat")
    if (not isinstance(hint, str) or type(count) is not int or not 1 <= count <= 100
            or not isinstance(difficulty, str) or not isinstance(name, str) or len(name) > 200):
        raise ServiceError("Invalid quiz fields")
    result = ctx.handler().generate_quiz(difficulty_level=difficulty, focus_areas=hint, num_questions=count)
    with ctx.publish() as study:
        ctx.db.add(Interaction(session_id=study.id, kind="quiz", question=f"Quiz: {hint}",
                               answer=result, thread_id=tid, thread_name=name))
    return {"ok": True, "result": result, "result_html": render_session_markdown(result)}


def _thread(ctx, tid):
    return ctx.db.query(Interaction).filter_by(session_id=ctx.study.id, thread_id=tid)
