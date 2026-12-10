"""Tutor construction and retrieval reconstruction, usable by workers and HTTP adapters."""
import logging

from ..ai.assistant import StudyAssistantHandler
from ..ai.providers import accepts_model, get_api_key, get_preferred_model
from ..ai.retrieval import RAGHelper
from ..models import StudySession, User
from ..source_state import source_text

log = logging.getLogger(__name__)


def restore_content(handler: StudyAssistantHandler, study: StudySession, cache_dir: str):
    text = source_text(study)
    if text or study.embed_key:
        try:
            handler.rag_helper = RAGHelper(cache_dir=cache_dir)
            if text:
                handler.rag_helper.load_from_cache_or_raw(text, source_key=study.embed_key or "")
            else:
                handler.rag_helper.restore_cache(study.embed_key)
        except Exception:
            log.warning("Retrieval reconstruction failed")


def build_handler(study: StudySession, owner: User | None, cache_dir: str) -> StudyAssistantHandler:
    preferred = get_preferred_model(owner.pref_model_id if owner else None)
    provider, model = study.provider, study.model
    if not accepts_model(provider, model) or not get_api_key(provider):
        provider, model = preferred["provider"], preferred["model"]
    handler = StudyAssistantHandler(topic=study.topic, subject_category=study.category,
                                    knowledge_level=study.knowledge_lvl, learning_goal=study.learning_goal,
                                    time_available=study.time_avail, model_name=model, provider=provider)
    if study.content_type in ("youtube", "pdf", "text", "audio") or study.transcript_json:
        restore_content(handler, study, cache_dir)
    return handler
