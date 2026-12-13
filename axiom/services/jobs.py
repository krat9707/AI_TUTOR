"""Durable queue leases and fenced publication; no web-framework dependency."""
import json
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

from sqlalchemy import and_, func, or_, select, text, update
from sqlalchemy.orm import Session

from ..database import Database
from ..media_types import AUDIO_TYPES
from ..models import IngestionJob, StudySession, User, utc_now
from .errors import ServiceError

LEASE_SECONDS = 900
MAX_ATTEMPTS = 3
ACTIVE = ("queued", "running")

_ERROR_MESSAGES = {
    "no_readable_text": "This document has no readable text. Check OCR configuration for scanned PDFs.",
    "invalid_text_encoding": "Text documents must be UTF-8 encoded.",
    "invalid_type": "Only PDF and TXT supported.",
    "invalid_audio_format": "The audio contents do not match the file format. Upload a supported recording.",
    "missing_or_corrupt_input": "The staged file is unavailable. Upload it again.",
    "storage_unavailable": "Source storage is unavailable. Please retry.",
    "processing_failed": "Document processing failed. Please retry.",
    "processing_interrupted": "Source processing was interrupted. Please retry.",
    "attempts_exhausted": "Source processing could not finish in the retry budget.",
    "transcription_failed": "Audio transcription failed. Check provider credentials or try again.",
    "audio_processing_failed": "Audio processing failed. Please retry.",
    "QUOTA_EXHAUSTED": "The app's transcript quota is exhausted. Add your own Supadata key to retry.",
    "USER_KEY_EXHAUSTED": "Your Supadata key has reached its quota.",
    "USER_KEY_INVALID": "The saved Supadata key is invalid or unavailable. Update it to retry.",
    "youtube_provider_unavailable": "The transcript provider is unavailable. Please retry.",
    "youtube_empty_transcript": "This video returned an empty transcript.",
    "youtube_no_transcript": "This video has no available transcript.",
    "youtube_video_unavailable": "The transcript provider could not access this video.",
    "youtube_transcript_incomplete": "The transcript provider did not finish the request. Try again.",
    "youtube_indexing_failed": "Transcript indexing failed. Please retry.",
    "superseded": "The source was replaced or cleared.",
}


@dataclass(frozen=True)
class Claim:
    job_id: str
    session_id: int
    sid: str
    user_id: int
    owner_identity: str
    generation: int
    name: str
    title: str
    digest: str
    size: int
    token: str
    attempt: int


def supersede(db: Session, study: StudySession) -> int:
    """Reserve a new source generation and cancel older active jobs atomically."""
    generation = db.execute(update(StudySession).where(StudySession.id == study.id)
                            .values(source_generation=StudySession.source_generation + 1)
                            .returning(StudySession.source_generation)).scalar_one_or_none()
    if generation is None:
        raise ServiceError("Not found", 404)
    db.execute(update(IngestionJob).where(IngestionJob.session_id == study.id, IngestionJob.status.in_(ACTIVE))
               .values(status="cancelled", lease_token=None, lease_until=None, error_code="superseded", updated_at=utc_now()))
    return generation


def source_kind(name):
    extension = Path(name).suffix.lower().lstrip(".")
    if extension == "youtube":
        return "youtube"
    return "audio" if extension in AUDIO_TYPES else "document"


def enqueue(db: Session, study: StudySession, job_id: str, name: str, digest: str, size: int, *, title="") -> IngestionJob:
    generation = supersede(db, study)
    job = IngestionJob(id=job_id, session_id=study.id, generation=generation,
                       input_name=name, input_title=title, input_digest=digest, input_size=size)
    db.add(job)
    db.flush()
    return job


def _write_lock(db: Session):
    # A SQLite worker serializes short claim/publication transactions. PostgreSQL
    # uses row locks and SKIP LOCKED so independent consumers can proceed.
    if db.get_bind().dialect.name == "sqlite":
        db.execute(text("BEGIN IMMEDIATE"))


def queue_status(database: Database) -> dict:
    """Read an aggregate snapshot of active jobs for the operator CLI."""
    now = utc_now()
    queued = IngestionJob.status == "queued"
    running = IngestionJob.status == "running"
    ready = and_(queued, IngestionJob.available_at <= now)
    query = select(
        func.count().filter(ready),
        func.count().filter(queued, IngestionJob.available_at > now),
        func.count().filter(running),
        func.count().filter(running, IngestionJob.lease_until <= now),
        func.min(IngestionJob.available_at).filter(ready),
        func.coalesce(func.sum(IngestionJob.input_size), 0),
    ).where(IngestionJob.status.in_(ACTIVE))
    with database.session() as db:
        ready_count, delayed_count, running_count, expired_count, oldest_ready, active_bytes = db.execute(query).one()
    return {
        "queued_ready": ready_count,
        "queued_delayed": delayed_count,
        "running": running_count,
        "expired_leases": expired_count,
        "active_input_bytes": active_bytes,
        "oldest_ready_seconds": int((now - oldest_ready).total_seconds()) if oldest_ready is not None else None,
    }


def claim(database: Database, job_id: str | None = None) -> Claim | None:
    now = utc_now()
    with database.transaction() as db:
        _write_lock(db)
        postgres = db.get_bind().dialect.name == "postgresql"
        expired = and_(IngestionJob.status == "running", IngestionJob.lease_until <= now,
                       IngestionJob.attempts >= MAX_ATTEMPTS)
        if postgres:
            # Lease cleanup must skip locked rows for the same reason as job selection.
            unlocked = (select(IngestionJob.id).where(expired).with_for_update(skip_locked=True)
                        .cte("unlocked_expired_jobs"))
            expired = IngestionJob.id == unlocked.c.id
        db.execute(update(IngestionJob).where(expired)
                   .values(status="failed", error_code="attempts_exhausted", lease_token=None, lease_until=None, updated_at=now))
        ready = or_(and_(IngestionJob.status == "queued", IngestionJob.available_at <= now),
                    and_(IngestionJob.status == "running", IngestionJob.lease_until <= now))
        query = select(IngestionJob).where(ready, IngestionJob.attempts < MAX_ATTEMPTS)
        if job_id:
            query = query.where(IngestionJob.id == job_id)
        query = query.order_by(IngestionJob.created_at, IngestionJob.id).limit(1)
        if postgres:
            query = query.with_for_update(skip_locked=True)
        job = db.scalar(query)
        if job is None:
            return None
        study = db.get(StudySession, job.session_id)
        if study is None or study.source_generation != job.generation:
            job.status = "cancelled"
            job.error_code = "superseded"
            job.lease_token = None
            job.lease_until = None
            job.updated_at = now
            return None
        job.status = "running"
        job.error_code = None
        job.attempts += 1
        job.lease_token = str(uuid4())
        job.lease_until = now + timedelta(seconds=LEASE_SECONDS)
        job.updated_at = now
        owner = db.get(User, study.user_id)
        return Claim(job.id, study.id, study.sid, study.user_id, owner.uid if owner and owner.uid else study.sid, job.generation,
                     job.input_name, job.input_title, job.input_digest, job.input_size, job.lease_token, job.attempts)


def renew(database: Database, work: Claim) -> bool:
    now = utc_now()
    with database.transaction() as db:
        result = db.execute(update(IngestionJob).where(IngestionJob.id == work.job_id,
                            IngestionJob.status == "running", IngestionJob.lease_token == work.token,
                            IngestionJob.lease_until > now)
                           .values(lease_until=now + timedelta(seconds=LEASE_SECONDS), updated_at=now))
        return result.rowcount == 1


def _locked(db: Session, work: Claim):
    # Always acquire locks in source -> job order, same as supersede().
    _write_lock(db)
    study = db.scalar(select(StudySession).where(StudySession.id == work.session_id).with_for_update())
    job = db.scalar(select(IngestionJob).where(IngestionJob.id == work.job_id).with_for_update())
    if (study is None or job is None or study.source_generation != work.generation or job.generation != work.generation
            or job.status != "running" or job.lease_token != work.token or not job.lease_until or job.lease_until <= utc_now()):
        return None, None
    return study, job


def complete(database: Database, work: Claim, update_source, result_json: str) -> bool:
    """Atomically publish source metadata and mark success only for the current lease."""
    with database.transaction() as db:
        study, job = _locked(db, work)
        if job is None:
            return False
        update_source(study)
        job.status = "succeeded"
        job.result_json = result_json
        job.error_code = None
        job.lease_token = None
        job.lease_until = None
        job.updated_at = utc_now()
        return True


def fail(database: Database, work: Claim, code: str, retry: bool) -> str | None:
    with database.transaction() as db:
        _, job = _locked(db, work)
        if job is None:
            return None
        now = utc_now()
        job.error_code = code
        job.lease_token = None
        job.lease_until = None
        job.updated_at = now
        if retry and job.attempts < MAX_ATTEMPTS:
            job.status = "queued"
            job.available_at = now + timedelta(seconds=5 * 2 ** (job.attempts - 1))
        else:
            job.status = "failed"
        return job.status


def get_owned_job(db: Session, user_id: int, sid: str, job_id: str) -> IngestionJob:
    job = db.scalar(select(IngestionJob).join(StudySession, StudySession.id == IngestionJob.session_id)
                    .where(IngestionJob.id == job_id, StudySession.sid == sid, StudySession.user_id == user_id))
    if job is None:
        raise ServiceError("Job not found", 404)
    return job


def status_payload(job: IngestionJob) -> dict:
    result = json.loads(job.result_json) if job.status == "succeeded" and job.result_json else None
    error = None
    if job.status in ("failed", "cancelled"):
        error = _ERROR_MESSAGES.get(job.error_code, "Processing failed")
    return {"ok": job.status in ("queued", "running", "succeeded"), "job_id": job.id,
            "status": job.status, "attempts": job.attempts, "result": result,
            "error_code": job.error_code, "error": error, "source_kind": source_kind(job.input_name)}


def read_status(db: Session, user_id: int, sid: str, job_id: str) -> dict:
    return status_payload(get_owned_job(db, user_id, sid, job_id))


def lock_generation(db: Session, session_id: int, generation: int) -> StudySession:
    """Lock the current source revision for publication."""
    _write_lock(db)
    study = db.scalar(select(StudySession).where(StudySession.id == session_id,
                      StudySession.source_generation == generation).with_for_update().execution_options(populate_existing=True))
    if study is None:
        raise ServiceError("Source was replaced or cleared while processing", 409)
    return study


def latest_job(db: Session, session_id: int):
    return db.scalar(select(IngestionJob).where(IngestionJob.session_id == session_id)
                     .order_by(IngestionJob.generation.desc()).limit(1))
