"""Build the tutoring and retrieval state for a study session."""

from flask import current_app

from .ai.assistant import StudyAssistantHandler
from .ai.providers import accepts_model, get_api_key, get_preferred_model
from .models import StudySession, User, db
from .source_state import source_text


def create_handler(study_session, provider, model):
    return StudyAssistantHandler(
        topic=study_session.topic, subject_category=study_session.category,
        knowledge_level=study_session.knowledge_lvl, learning_goal=study_session.learning_goal,
        time_available=study_session.time_avail,
        model_name=model, provider=provider,
    )


def new_index():
    from .ai.retrieval import RAGHelper
    return RAGHelper(cache_dir=current_app.config["UPLOAD_FOLDER"])


def restore_content(handler, study_session):
    text = source_text(study_session)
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
    # The database, not a process-local cache, is authoritative. Each request
    # reconstructs a handler; durable retrieval indexes can still be reused.
    owner = db.session.get(User, study_session.user_id)
    preferred = get_preferred_model(owner.pref_model_id if owner else None)
    provider, model = study_session.provider, study_session.model
    if not accepts_model(provider, model) or not get_api_key(provider):
        provider, model = preferred["provider"], preferred["model"]
    handler = create_handler(study_session, provider, model)
    if study_session.content_type in ("youtube", "pdf", "text", "audio") or study_session.transcript_json:
        restore_content(handler, study_session)
    return handler
