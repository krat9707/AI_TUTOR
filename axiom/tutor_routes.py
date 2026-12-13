"""Shared route contracts for study generation and saved conversations."""

import logging
import re
from collections.abc import Callable
from dataclasses import dataclass

from sqlalchemy.exc import TimeoutError as DatabasePoolTimeout

from .services import chat, sessions, study, youtube
from .services.errors import ServiceError

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class TutorRoute:
    endpoint: str
    suffix: str
    operation: Callable
    method: str = "POST"
    body: str | None = None
    failure_status: int = 500
    generates: bool = True

    @property
    def path(self):
        return f"/api/session/{{sid}}/{self.suffix}"

    def run(self, db, user, uploads, sid, tid, read_json, admit):
        if tid is not None and not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", tid):
            raise ServiceError("Invalid thread identifier")
        session = sessions.get_owned(db, user.id, sid)
        args = [] if tid is None else [tid]
        if self.body is not None:
            data = read_json(silent=self.body != "required")
            if self.body in ("required", "optional"):
                if data is not None and not isinstance(data, dict):
                    raise ServiceError("Invalid JSON request")
                data = data or {}
            args.append(data)
        ctx = study.StudyContext(db, session, user, uploads)
        if self.generates:
            # Keep the loaded request state and return the connection before the provider call.
            db.expunge(session)
            db.expunge(user)
            db.rollback()
            admit(db, user.id)
        try:
            return self.operation(ctx, *args)
        except (ServiceError, DatabasePoolTimeout):
            db.rollback()
            raise
        except Exception as error:
            db.rollback()
            log.warning("Tutor operation %s failed (%s)", self.endpoint, type(error).__name__)
            message = "Tutor request failed. Please retry." if self.failure_status == 502 else "Study request failed. Please retry."
            raise ServiceError(message, self.failure_status) from None


TUTOR_ROUTES = (
    TutorRoute("api_analyze", "analyze", study.analyze),
    TutorRoute("api_roadmap", "roadmap", study.roadmap),
    TutorRoute("api_resources", "resources", study.resources),
    TutorRoute("api_quiz", "quiz", study.quiz, body="required"),
    TutorRoute("api_tutor", "tutor", study.tutor, body="required"),
    TutorRoute("api_key_concepts", "key_concepts", study.key_concepts, body="optional"),
    TutorRoute("api_explain_concept", "explain_concept", study.explain_concept, body="required"),
    TutorRoute("api_exam", "exam", study.exam, body="required"),
    TutorRoute("api_summarize", "summarize", study.summarize),
    TutorRoute("api_notes", "notes", study.notes),
    TutorRoute("api_rag_query", "rag_query", study.rag_query, body="required"),
    TutorRoute("api_text_chapters", "text_chapters", study.text_chapters),
    TutorRoute("api_text_explain", "text_explain", study.text_explain, body="required"),
    TutorRoute("api_yt_chapters", "yt_chapters", youtube.chapters, body="optional"),
    TutorRoute("api_get_threads", "threads", chat.threads, method="GET", generates=False),
    TutorRoute("api_new_thread", "thread/new", chat.new_thread, generates=False),
    TutorRoute("api_thread_messages", "thread/{tid}/messages", chat.messages, method="GET", generates=False),
    TutorRoute("api_rename_thread", "thread/{tid}/rename", chat.rename, body="validated", generates=False),
    TutorRoute("api_delete_thread", "thread/{tid}/delete", chat.delete, method="DELETE", generates=False),
    TutorRoute("api_chat_message", "thread/{tid}/chat", chat.send, body="validated", failure_status=502),
    TutorRoute("api_chat_quiz", "thread/{tid}/quiz", chat.quiz, body="validated", failure_status=502),
)
