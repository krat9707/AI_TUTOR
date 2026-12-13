"""Validate and enqueue source uploads."""

from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import load_only
from werkzeug.utils import secure_filename

from ..media_types import AUDIO_UPLOAD_LIMIT
from ..models import StudySession
from ..storage import MAX_DOCUMENT_BYTES, SourceSpool, discard_objects
from ..worker import process_once
from . import jobs, youtube
from .errors import ServiceError
from .ingestion_admission import RETRY_AFTER_SECONDS, IngestionAtCapacity


@dataclass(frozen=True)
class UploadResult:
    payload: dict
    status: int
    headers: dict = field(default_factory=dict)


def upload_document(database, db, study, filename, stream, uploads, *, storage, admission, respond_async):
    name = secure_filename(filename or "")
    extension = Path(name).suffix.lower().lstrip(".")
    if not name or len(name) > 200 or extension not in ("pdf", "txt"):
        return UploadResult({"error": "Only PDF and TXT supported; use a valid filename"}, 400)

    return _submit(database, db, study, name, stream, uploads, storage=storage, admission=admission, respond_async=respond_async)


def upload_audio(database, db, study, filename, stream, uploads, title, *, storage, admission, respond_async):
    name = secure_filename(filename or "recording.webm")
    if jobs.source_kind(name) != "audio":
        raise ServiceError("Unsupported audio format. Use MP3, WAV, M4A, OGG, FLAC, WEBM, MP4, or MPEG.")
    if len(name) > 180:
        raise ServiceError("Audio filename is too long")
    title = (title or "").strip()
    if len(title) > 200:
        raise ServiceError("Audio title is too long")
    return _submit(database, db, study, name, stream, uploads, title=title, storage=storage, admission=admission,
                   respond_async=respond_async)


def submit_youtube(database, db, study, uploads, data, *, storage, admission):
    video_id = youtube.video_id_from_url(data.get("url")) if isinstance(data, dict) else None
    if not video_id:
        raise ServiceError("Enter a valid YouTube video URL")
    return _enqueue_youtube(database, db, study, uploads, video_id, storage, admission)


def retry_youtube(database, db, job, uploads, *, storage, admission):
    if job.status != "failed" or jobs.source_kind(job.input_name) != "youtube":
        raise ServiceError("This import is unavailable for retry.", 409)
    study = db.get(StudySession, job.session_id)
    if study is None or study.source_generation != job.generation:
        raise ServiceError("A newer source replaced this import.", 409)
    video_id = youtube.video_id_from_url(f"https://youtu.be/{Path(job.input_name).stem}")
    if video_id is None:
        raise ServiceError("The saved import has an invalid video URL.")
    return _enqueue_youtube(database, db, study, uploads, video_id, storage, admission, expected_generation=job.generation)


def _enqueue_youtube(database, db, study, uploads, video_id, storage, admission, *, expected_generation=None):
    return _submit(database, db, study, f"{video_id}.youtube", BytesIO(video_id.encode("ascii")),
                   uploads, storage=storage, admission=admission, respond_async=True, expected_generation=expected_generation)


def _capacity_result(error):
    return UploadResult(error.payload(), error.status, {"Retry-After": str(RETRY_AFTER_SECONDS)})


def _submit(database, db, study, name, stream, uploads, *, storage, admission, respond_async, title="",
            expected_generation=None):
    sid, owner_id, session_id = study.sid, study.user_id, study.id
    db.rollback()
    job_id = str(uuid4())
    extension = Path(name).suffix.lower().lstrip(".")
    spool = SourceSpool(storage)
    kind = jobs.source_kind(name)
    maximum, label = {"audio": (AUDIO_UPLOAD_LIMIT, "Audio"), "youtube": (11, "YouTube video ID")}.get(
        kind, (MAX_DOCUMENT_BYTES, "Document"),
    )
    with spool.prepare(stream, extension, maximum=maximum, source_label=label) as (path, digest, size):
        try:
            admission.check(db, session_id, owner_id, size)
        except IngestionAtCapacity as error:
            return _capacity_result(error)
        finally:
            # Never hold an admission lock or a connection while staging the file.
            db.rollback()
        storage.put_file(spool.key(job_id), path)
    try:
        admission.lock(db)
        study = db.scalar(select(StudySession).where(StudySession.id == session_id).options(
            load_only(StudySession.id, StudySession.sid, StudySession.user_id, StudySession.source_generation),
        ).with_for_update().execution_options(populate_existing=True))
        if study is None or study.user_id != owner_id or study.sid != sid:
            raise ServiceError("Not found", 404)
        if expected_generation is not None and study.source_generation != expected_generation:
            raise ServiceError("Source was replaced or cleared while processing", 409)
        admission.check(db, session_id, owner_id, size)
        jobs.enqueue(db, study, job_id, name, digest, size, title=title)
    except Exception as error:
        db.rollback()
        discard_objects(storage, (spool.key(job_id),))
        if isinstance(error, IngestionAtCapacity):
            return _capacity_result(error)
        raise
    try:
        db.commit()
    except Exception:
        db.rollback()
        # Reconciliation handles staged inputs when the commit outcome is uncertain.
        raise

    location = {"Location": f"/api/session/{sid}/ingestion/{job_id}"}
    if respond_async:
        return UploadResult({"ok": True, "job_id": job_id, "status": "queued"}, 202,
                            {**location, "Preference-Applied": "respond-async"})

    # Local clients can still wait for the same worker and lease protocol.
    process_once(database, uploads, job_id, storage=storage)
    db.expire_all()
    job = jobs.get_owned_job(db, owner_id, sid, job_id)
    payload = jobs.status_payload(job)
    if job.status == "succeeded":
        return UploadResult(payload["result"], 200)
    if job.status in ("queued", "running"):
        return UploadResult(payload, 202, location)
    return UploadResult(payload, 409 if job.status == "cancelled" else 422)
