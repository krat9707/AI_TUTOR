"""Study-session business rules independent of an HTTP framework."""
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..ai.providers import accepts_model, get_preferred_model
from ..models import StudySession, User
from ..schemas import SessionCreateRequest
from .errors import ServiceError


def get_owned(db: Session, user_id: int, sid: str) -> StudySession:
    study = db.scalar(select(StudySession).where(StudySession.sid == sid, StudySession.user_id == user_id))
    if study is None:
        raise ServiceError("Not found", 404)
    return study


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
    db.flush()
    return study
