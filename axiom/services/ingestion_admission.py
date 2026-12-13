"""Shared admission limits for pending source jobs."""

from dataclasses import dataclass

from sqlalchemy import func, select, text

from ..models import IngestionJob, StudySession
from .errors import ServiceError

# Match the partial index predicate even when PostgreSQL uses generic plans.
_PENDING = text("ingestion_job.status IN ('queued', 'running')")
RETRY_AFTER_SECONDS = 5


class IngestionAtCapacity(ServiceError):
    pass


@dataclass(frozen=True)
class IngestionAdmission:
    max_jobs: int
    max_account_jobs: int
    max_bytes: int

    def __post_init__(self):
        if min(self.max_jobs, self.max_account_jobs, self.max_bytes) < 1:
            raise ValueError("Ingestion admission limits must be positive")

    @classmethod
    def from_config(cls, config):
        return cls(config["AXIOM_INGESTION_MAX_JOBS"], config["AXIOM_INGESTION_MAX_ACCOUNT_JOBS"],
                   config["AXIOM_INGESTION_MAX_BYTES"])

    def lock(self, db):
        # Take this lock before any source lock and after any object-storage writes.
        if db.get_bind().dialect.name == "postgresql":
            db.execute(text("SELECT pg_advisory_xact_lock(128934115, 9342)"))
        else:
            db.execute(text("BEGIN IMMEDIATE"))

    def check(self, db, session_id, account_id, input_size=1):
        """Check the projected queue after an import replaces work in the same space."""
        other_spaces = IngestionJob.session_id != session_id
        account_jobs = db.scalar(select(func.count()).select_from(IngestionJob).join(
            StudySession, StudySession.id == IngestionJob.session_id,
        ).where(_PENDING, other_spaces, StudySession.user_id == account_id))
        if account_jobs >= self.max_account_jobs:
            raise IngestionAtCapacity("You have too many imports in progress. Wait for one to finish and retry.",
                                      429, code="learner_queue_full")

        total, active_bytes = db.execute(select(func.count(), func.coalesce(func.sum(IngestionJob.input_size), 0))
                                         .where(_PENDING, other_spaces)).one()
        if total >= self.max_jobs or active_bytes + input_size > self.max_bytes:
            raise IngestionAtCapacity("The ingestion queue is full. Please retry shortly.",
                                      503, code="ingestion_queue_full")
