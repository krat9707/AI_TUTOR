"""Legacy Flask adapter around the framework-independent tutor service."""
from flask import current_app

from .ai.assistant import StudyAssistantHandler
from .ai.retrieval import RAGHelper
from .models import StudySession, User
from .services.tutoring import build_handler, restore_content as restore_study_content
from .web_db import db


def new_index():
    return RAGHelper(cache_dir=current_app.config["UPLOAD_FOLDER"])


def restore_content(handler, study_session):
    restore_study_content(handler, study_session, current_app.config["UPLOAD_FOLDER"])


def session_handler(study_session: StudySession) -> StudyAssistantHandler:
    owner = db.session.get(User, study_session.user_id)
    return build_handler(study_session, owner, current_app.config["UPLOAD_FOLDER"])
