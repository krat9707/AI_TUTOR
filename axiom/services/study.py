"""Generated study material and its durable session state."""

import json
import logging
import re
from contextlib import contextmanager
from dataclasses import dataclass

from sqlalchemy.orm import Session

from ..markdown import render_session_markdown
from ..models import Interaction, StudySession, User
from . import jobs
from .errors import ServiceError
from .tutoring import build_handler

log = logging.getLogger(__name__)
_explanation_fence = re.compile(
    r"(?P<fence>`{3,}|~{3,})[ \t]*(?P<language>json|markdown|md)?[ \t]*\r?\n"
    r"(?P<body>.*?)\r?\n[ \t]*(?P=fence)[ \t]*",
    re.IGNORECASE | re.DOTALL,
)


@dataclass(frozen=True)
class StudyContext:
    db: Session
    study: StudySession
    user: User
    cache_dir: str

    def handler(self):
        return build_handler(self.study, self.user, self.cache_dir)

    @contextmanager
    def publish(self):
        """Save against the same source revision that the provider saw."""
        current = jobs.lock_generation(self.db, self.study.id, self.study.source_generation)
        if current.user_id != self.user.id:
            raise ServiceError("Not found", 404)
        yield current
        self.db.commit()


def analyze(ctx):
    result = ctx.handler().analyze_student()
    with ctx.publish() as study:
        study.analysis = result
    return {"ok": True, "result": result}


def roadmap(ctx):
    steps = ctx.handler().generate_roadmap_structured()
    with ctx.publish() as study:
        study.roadmap = json.dumps(steps)
    return {"ok": True, "roadmap": steps}


def resources(ctx):
    handler = ctx.handler()
    try:
        result = handler.find_resources()
    except Exception:
        log.warning("Study resource search failed")
        result = f"## Resources for {ctx.study.topic}\n\nResource search encountered an error. Please retry."
    with ctx.publish() as study:
        study.resources = result
    return {"ok": True, "result": result}


def quiz(ctx, data):
    result = ctx.handler().generate_quiz(
        difficulty_level=data.get("difficulty", "intermediate"),
        focus_areas="Generate all questions in English only",
        num_questions=_integer(data.get("num_questions", 5), "num_questions"),
    )
    with ctx.publish() as study:
        ctx.db.add(Interaction(session_id=study.id, kind="quiz",
                               question=f"Quiz — {data.get('num_questions', 5)}q", answer=result))
    return {"ok": True, "result": result}


def tutor(ctx, data):
    question = data.get("question", "")
    if not question:
        raise ServiceError("Question required")
    result = ctx.handler().get_tutoring(question, data.get("context", ""))
    result_html = render_session_markdown(result)
    with ctx.publish() as study:
        ctx.db.add(Interaction(session_id=study.id, kind="chat", question=question, answer=result))
    return {"ok": True, "result": result, "result_html": result_html}


def key_concepts(ctx, data):
    study = ctx.study
    if not data.get("force", False) and study.key_concepts_json:
        try:
            cached = json.loads(study.key_concepts_json)
            if cached:
                return {"ok": True, "concepts": cached, "cached": True}
        except (TypeError, ValueError):
            pass

    handler = ctx.handler()
    content = _transcript_text(study) or study.raw_text
    if not content and handler.rag_helper:
        content = handler.full_context(k=15)
    if not content:
        raise ServiceError("No content available to extract concepts from.")
    if len(content) > 20000:
        words = content.split()
        step = max(1, len(words) // 3000)
        content = " ".join(words[::step])[:20000]
    prompt = handler.format_prompt(
        "key_concepts_extraction",
        content_type={"youtube": "video", "pdf": "document", "text": "text", "audio": "audio"}.get(study.content_type, "content"),
        content=content,
    )
    result = handler.run_tutor_prompt(prompt)
    match = re.search(r"\[.*\]", result, re.DOTALL)
    if not match:
        raise ServiceError("AI did not return valid concepts.", 422)
    concepts = json.loads(match.group(0))
    clean = [str(item).strip() for item in concepts if item and str(item).strip()]
    if not clean:
        raise ServiceError("AI returned empty concepts.", 422)
    with ctx.publish() as current:
        current.key_concepts_json = json.dumps(clean)
    return {"ok": True, "concepts": clean, "cached": False}


def explain_concept(ctx, data):
    study = ctx.study
    concept = (data.get("concept") or "").strip()
    if not concept:
        raise ServiceError("No concept specified.")
    handler = ctx.handler()
    content = ""
    if handler.rag_helper:
        docs = handler.rag_helper.query(concept, k=6)
        if docs:
            content = "\n\n---\n\n".join(docs)
    if not content:
        content = (study.raw_text or _transcript_text(study))[:8000]
    if not content:
        content = f"General knowledge about {concept} in the context of {study.topic}."
    prompt = handler.format_prompt(
        "concept_explanation", concept=concept, topic=study.topic or "the subject",
        knowledge_level=study.knowledge_lvl or "intermediate", content=content,
    )
    result = _concept_markdown(handler.run_tutor_prompt(prompt))
    if not result:
        raise ServiceError("The tutor returned an empty explanation. Please retry.", 422)
    return {"ok": True, "concept": concept, "explanation": result,
            "explanation_html": render_session_markdown(result)}


def _concept_markdown(reply):
    """Extract the prose from a model reply that came back as a JSON object."""
    text = reply.strip()
    if (fenced := _explanation_fence.fullmatch(text)) is not None:
        body = fenced["body"].strip()
        if not body.startswith("{") and (fenced["language"] or "").lower() != "json":
            return text
        text = body
    elif not text.startswith("{"):
        return text

    try:
        fields = json.loads(text)
    except ValueError:
        raise ServiceError("The tutor returned an unreadable explanation. Please retry.", 422) from None
    if not isinstance(fields, dict):
        raise ServiceError("The tutor returned an unreadable explanation. Please retry.", 422)

    body_fields = {"explanation", "markdown", "content", "text", "answer"}
    fields = {key: value for key, value in fields.items() if key.casefold() not in {"concept", "title", "topic"}}
    if len(fields) == 1:
        key, value = next(iter(fields.items()))
        if key.casefold() in body_fields and isinstance(value, dict):
            fields = value

    blocks = []
    for key, value in fields.items():
        if isinstance(value, str):
            body = value.strip()
        elif isinstance(value, list):
            body = "\n".join(f"- {item.strip()}" for item in value if isinstance(item, str) and item.strip())
        else:
            continue
        if not body:
            continue
        if key.casefold() not in body_fields:
            title = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", key)
            title = " ".join(title.replace("_", " ").split()).title()
            if title:
                body = f"## {title}\n\n{body}"
        blocks.append(body)
    return "\n\n".join(blocks)


def exam(ctx, data):
    num_questions = _integer(data.get("num_questions", 20), "num_questions")
    time_limit = _integer(data.get("time_limit", 30), "time_limit")
    result = ctx.handler().generate_quiz(
        difficulty_level=data.get("difficulty", "mixed"),
        focus_areas=f"comprehensive exam on the topic: {ctx.study.topic}. All questions in English.",
        num_questions=num_questions,
    )
    return {"ok": True, "result": result, "time_limit": time_limit}


def summarize(ctx):
    result = ctx.handler().summarize_content()
    result_html = render_session_markdown(result)
    with ctx.publish() as study:
        study.summary = result
        ctx.db.add(Interaction(session_id=study.id, kind="summary", question="Auto-summary", answer=result))
    return {"ok": True, "result": result, "result_html": result_html}


def notes(ctx):
    result = ctx.handler().generate_notes()
    with ctx.publish() as study:
        if study.notes != ctx.study.notes:
            raise ServiceError("Notes changed while generating. Please retry.", 409)
        study.notes = result
        ctx.db.add(Interaction(session_id=study.id, kind="notes", question="Study notes", answer=result))
    return {"ok": True, "result": result}


def rag_query(ctx, data):
    question = data.get("question", "")
    if not question:
        raise ServiceError("Question required")
    handler = ctx.handler()
    result = handler.query_documents(question)
    chunks = handler.get_document_count()
    with ctx.publish() as study:
        ctx.db.add(Interaction(session_id=study.id, kind="rag", question=question, answer=result))
    return {"ok": True, "result": result, "chunks": chunks}


def text_chapters(ctx):
    if not ctx.study.raw_text:
        raise ServiceError("No text content")
    handler = ctx.handler()
    content = handler.full_context(k=15) if handler.rag_helper else ctx.study.raw_text[:8000]
    prompt = handler.format_prompt("text_chapters", content=content)
    result = handler.run_tutor_prompt(prompt)
    match = re.search(r"\[.*?\]", result, re.DOTALL)
    return {"ok": True, "chapters": json.loads(match.group(0)) if match else []}


def text_explain(ctx, data):
    selection = data.get("text", "").strip()[:2000]
    if not selection:
        raise ServiceError("No text selected")
    result = ctx.handler().get_tutoring(
        student_question=selection, context="Explain this passage clearly and concisely, as if teaching a student.",
    )
    return {"ok": True, "result": result, "result_html": render_session_markdown(result)}


def _integer(value, name):
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        raise ServiceError(f"Invalid request fields: {name}") from None


def _transcript_text(study):
    if study.transcript_json:
        try:
            chunks = json.loads(study.transcript_json)
            return " ".join(chunk.get("text", "") for chunk in chunks if isinstance(chunk, dict))
        except (TypeError, ValueError):
            pass
    return ""
