"""Source lifecycle operations expressed on durable session metadata."""
import json


def source_text(study_session) -> str:
    if study_session.raw_text:
        return study_session.raw_text
    if study_session.transcript_json:
        try:
            chunks = json.loads(study_session.transcript_json)
            return " ".join(c.get("text", "") if isinstance(c, dict) else str(c) for c in chunks)
        except (ValueError, TypeError):
            return ""
    return ""


def invalidate_source_artifacts(study_session):
    """Do not invalidate independently authored notes or conversation history."""
    study_session.summary = ""
    study_session.chapters_json = ""
    study_session.key_concepts_json = ""
    study_session.annotations_json = "[]"


def clear_source(study_session):
    study_session.pdf_filename = ""
    study_session.figures_filename = ""
    study_session.raw_text = ""
    study_session.embed_key = ""
    study_session.youtube_url = ""
    study_session.youtube_id = ""
    study_session.video_title = ""
    study_session.transcript_json = ""
    study_session.content_type = "topic"
    invalidate_source_artifacts(study_session)
