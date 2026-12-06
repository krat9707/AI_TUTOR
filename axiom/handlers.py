"""Build the tutoring and retrieval state for a study session."""

import json

from flask import current_app

from .ai.assistant import StudyAssistantHandler
from .ai.providers import get_preferred_model
from .models import StudySession, User, db


def get_handler(sid):
    return current_app.extensions["study_handlers"].get(sid)


def set_handler(sid, handler):
    current_app.extensions["study_handlers"][sid] = handler


def discard_handler(sid):
    current_app.extensions["study_handlers"].pop(sid, None)


def create_handler(study_session, provider, model):
    return StudyAssistantHandler(
        topic=study_session.topic, subject_category=study_session.category,
        knowledge_level=study_session.knowledge_lvl, learning_goal=study_session.learning_goal,
        time_available=study_session.time_avail, learning_style=study_session.style,
        model_name=model, provider=provider,
    )


def new_index():
    from .ai.retrieval import RAGHelper
    return RAGHelper(cache_dir=current_app.config["UPLOAD_FOLDER"])


def restore_content(handler, study_session):
    text = study_session.raw_text
    if not text and study_session.transcript_json:
        try:
            chunks = json.loads(study_session.transcript_json)
            text = " ".join(
                c.get("text", "") if isinstance(c, dict) else str(c) for c in chunks
            )
        except (ValueError, TypeError):
            return
    if text or study_session.embed_key:
        try:
            handler.rag_helper = new_index()
            if text:
                handler.rag_helper.load_from_cache_or_raw(text, source_key=study_session.embed_key or "")
            else:
                handler.rag_helper.restore_cache(study_session.embed_key)
        except Exception as exc:
            print(f"[RAG] Rebuild failed for {study_session.sid}: {exc}", flush=True)


def session_handler(study_session: StudySession) -> StudyAssistantHandler:
    handler = get_handler(study_session.sid)
    if handler:
        return handler

    owner = db.session.get(User, study_session.user_id)
    model = get_preferred_model(owner.pref_model_id if owner else None)
    handler = create_handler(study_session, model["provider"], model["model"])
    if study_session.content_type in ("youtube", "pdf", "text", "audio") or study_session.transcript_json:
        restore_content(handler, study_session)
    set_handler(study_session.sid, handler)
    return handler
