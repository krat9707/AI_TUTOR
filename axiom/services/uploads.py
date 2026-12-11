"""Validate and enqueue source uploads."""

from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
from uuid import uuid4

from werkzeug.utils import secure_filename

from ..media import AUDIO_UPLOAD_LIMIT
from ..models import StudySession
from ..storage import SourceSpool, discard_objects
from ..worker import process_once
from . import jobs, youtube
from .errors import ServiceError


@dataclass(frozen=True)
class UploadResult:
    payload: dict
    status: int
    headers: dict = field(default_factory=dict)


def upload_document(database, db, study, filename, stream, uploads, *, storage, respond_async):
    name = secure_filename(filename or "")
    extension = Path(name).suffix.lower().lstrip(".")
    if not name or len(name) > 200 or extension not in ("pdf", "txt"):
        return UploadResult({"error": "Only PDF and TXT supported; use a valid filename"}, 400)

    return _submit(database, db, study, name, stream, uploads, storage=storage, respond_async=respond_async)


def upload_audio(database, db, study, filename, stream, uploads, title, *, storage, respond_async):
    name = secure_filename(filename or "recording.webm")
    if jobs.source_kind(name) != "audio":
        raise ServiceError("Unsupported audio format. Use MP3, WAV, M4A, OGG, FLAC, WEBM, MP4, or MPEG.")
    if len(name) > 180:
        raise ServiceError("Audio filename is too long")
    title = (title or "").strip()
    if len(title) > 200:
        raise ServiceError("Audio title is too long")
    return _submit(database, db, study, name, stream, uploads, title=title, storage=storage,
                   respond_async=respond_async)


def submit_youtube(database, db, study, uploads, data, *, storage):
    video_id = youtube.video_id_from_url(data.get("url")) if isinstance(data, dict) else None
    if not video_id:
        raise ServiceError("Enter a valid YouTube video URL")
    return _enqueue_youtube(database, db, study, uploads, video_id, storage)


def retry_youtube(database, db, user_id, sid, job_id, uploads, *, storage):
    job = jobs.get_owned_job(db, user_id, sid, job_id)
    if job.status != "failed" or jobs.source_kind(job.input_name) != "youtube":
        raise ServiceError("This import is unavailable for retry.", 409)
    study = db.get(StudySession, job.session_id)
    if study is None or study.source_generation != job.generation:
        raise ServiceError("A newer source replaced this import.", 409)
    video_id = youtube.video_id_from_url(f"https://youtu.be/{Path(job.input_name).stem}")
    if video_id is None:
        raise ServiceError("The saved import has an invalid video URL.")
    return _enqueue_youtube(database, db, study, uploads, video_id, storage, expected_generation=job.generation)


def _enqueue_youtube(database, db, study, uploads, video_id, storage, *, expected_generation=None):
    return _submit(database, db, study, f"{video_id}.youtube", BytesIO(video_id.encode("ascii")),
                   uploads, storage=storage, respond_async=True, expected_generation=expected_generation)


def _submit(database, db, study, name, stream, uploads, *, storage, respond_async, title="",
            expected_generation=None):
    sid, owner_id, session_id = study.sid, study.user_id, study.id
    # The upload can take seconds. Reserve a generation after the bytes arrive.
    db.rollback()
    job_id = str(uuid4())
    extension = Path(name).suffix.lower().lstrip(".")
    spool = SourceSpool(storage)
    kind = jobs.source_kind(name)
    if kind == "audio":
        digest, size = spool.stage(job_id, stream, extension, maximum=AUDIO_UPLOAD_LIMIT, source_label="Audio")
    elif kind == "youtube":
        digest, size = spool.stage(job_id, stream, extension, maximum=11, source_label="YouTube video ID")
    else:
        digest, size = spool.stage(job_id, stream, extension)
    try:
        study = (db.get(StudySession, session_id) if expected_generation is None
                 else jobs.lock_generation(db, session_id, expected_generation))
        if study is None or study.user_id != owner_id or study.sid != sid:
            raise ServiceError("Not found", 404)
    except ServiceError:
        db.rollback()
        discard_objects(storage, (spool.key(job_id),))
        raise
    try:
        jobs.enqueue(db, study, job_id, name, digest, size, title=title)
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
