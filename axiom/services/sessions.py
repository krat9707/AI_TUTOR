"""Study-session business rules independent of an HTTP framework."""
import logging
import os

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..ai.providers import accepts_model, get_preferred_model
from ..ai.retrieval import RAGHelper
from ..models import StudySession, User
from ..schemas import SessionCreateRequest
from ..source_state import clear_source, source_text
from . import jobs
from .errors import ServiceError

log = logging.getLogger(__name__)


def get_owned(db: Session, user_id: int, sid: str) -> StudySession:
    study = db.scalar(select(StudySession).where(StudySession.sid == sid, StudySession.user_id == user_id))
    if study is None:
        raise ServiceError("Not found", 404)
    return study


def read_data(db: Session, user_id: int, sid: str) -> dict:
    study = get_owned(db, user_id, sid)
    # Estimate chunks from the saved source without contacting an embedding provider.
    doc_count = len(RAGHelper()._split(source_text(study)))
    job = jobs.latest_job(db, study.id)
    ingestion = None
    if job and job.generation == study.source_generation:
        ingestion = {"job_id": job.id, "status": job.status, "error_code": job.error_code,
                     "source_kind": "audio" if jobs.is_audio(job.input_name) else "document"}
    return {
        "sid": study.sid,
        "topic": study.topic,
        "category": study.category,
        "knowledge_level": study.knowledge_lvl,
        "learning_goal": study.learning_goal,
        "time_available": study.time_avail,
        "style": study.style,
        "analysis": study.analysis,
        "roadmap": study.roadmap,
        "resources": study.resources,
        "summary": study.summary,
        "notes": study.notes,
        "youtube_url": study.youtube_url,
        "pdf_filename": study.pdf_filename,
        "content_type": study.content_type,
        "doc_count": doc_count,
        "ingestion": ingestion,
        "created_at": study.created_at.strftime("%b %d, %Y") if study.created_at else "",
    }


def create(db: Session, user: User, data: SessionCreateRequest) -> StudySession:
    preferred = get_preferred_model(user.pref_model_id)
    provider = data.provider or preferred["provider"]
    model = data.model or preferred["model"]
    if not accepts_model(provider, model):
        raise ServiceError("That tutor provider or model is unavailable.")
    study = StudySession(user_id=user.id, topic=data.topic, category=data.category,
                         knowledge_lvl=data.knowledge_level, learning_goal=data.learning_goal,
                         time_avail=data.time_available, style=data.learning_style,
                         provider=provider, model=model, content_type=data.content_type)
    db.add(study)
    db.commit()
    return study


def save_notes(db: Session, study: StudySession, notes: str):
    study.notes = notes
    db.commit()


def clear_documents(db: Session, study: StudySession, uploads: str):
    jobs.supersede(db, study)
    db.refresh(study)
    sid, filename, figures = study.sid, study.pdf_filename, study.figures_filename
    clear_source(study)
    db.commit()
    _remove_session_files(uploads, sid, filename, figures)


def delete(db: Session, study: StudySession, uploads: str):
    jobs.supersede(db, study)
    db.refresh(study)
    sid, filename, figures = study.sid, study.pdf_filename, study.figures_filename
    db.delete(study)
    db.commit()
    _remove_session_files(uploads, sid, filename, figures)


def _remove_session_files(uploads, sid, filename, figures):
    # Published files belong to the session. Shared embedding indexes may outlive it.
    figure_name = figures if figures is not None else f"{sid}_figures.json"
    for name in (filename, figure_name):
        if not name or not name.startswith(f"{sid}_") or os.path.basename(name) != name:
            continue
        try:
            os.remove(os.path.join(uploads, name))
        except FileNotFoundError:
            pass
        except OSError:
            log.warning("Session file cleanup failed; cleanup reconciliation required")
