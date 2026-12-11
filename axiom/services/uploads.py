"""Validate and enqueue source uploads."""

from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
from uuid import uuid4

from werkzeug.utils import secure_filename

from ..media import AUDIO_UPLOAD_LIMIT
from ..storage import LocalSourceSpool
from ..worker import process_once
from . import jobs, youtube
from .errors import ServiceError


@dataclass(frozen=True)
class UploadResult:
    payload: dict
    status: int
    headers: dict = field(default_factory=dict)


def upload_document(database, db, study, filename, stream, uploads, *, respond_async):
    name = secure_filename(filename or "")
    extension = Path(name).suffix.lower().lstrip(".")
    if not name or len(name) > 200 or extension not in ("pdf", "txt"):
        return UploadResult({"error": "Only PDF and TXT supported; use a valid filename"}, 400)

    return _submit(database, db, study, name, stream, uploads, respond_async=respond_async)


def upload_audio(database, db, study, filename, stream, uploads, title, *, respond_async):
    name = secure_filename(filename or "recording.webm")
    if jobs.source_kind(name) != "audio":
        raise ServiceError("Unsupported audio format. Use MP3, WAV, M4A, OGG, FLAC, WEBM, MP4, or MPEG.")
    if len(name) > 180:
        raise ServiceError("Audio filename is too long")
    title = (title or "").strip()
    if len(title) > 200:
        raise ServiceError("Audio title is too long")
    return _submit(database, db, study, name, stream, uploads, title=title, respond_async=respond_async)


def submit_youtube(database, db, study, uploads, data):
    video_id = youtube.video_id_from_url(data.get("url")) if isinstance(data, dict) else None
    if not video_id:
        raise ServiceError("Enter a valid YouTube video URL")
    return _enqueue_youtube(database, db, study, uploads, video_id)


def retry_youtube(database, db, user_id, sid, job_id, uploads):
    job = jobs.get_owned_job(db, user_id, sid, job_id)
    if job.status != "failed" or jobs.source_kind(job.input_name) != "youtube":
        raise ServiceError("This import is unavailable for retry.", 409)
    session_id, generation, name = job.session_id, job.generation, job.input_name
    db.rollback()
    # A second retry or a newer source invalidates the failed job's generation.
    study = jobs.lock_generation(db, session_id, generation)
    if study.user_id != user_id:
        raise ServiceError("Job not found", 404)
    video_id = youtube.video_id_from_url(f"https://youtu.be/{Path(name).stem}")
    if video_id is None:
        raise ServiceError("The saved import has an invalid video URL.")
    return _enqueue_youtube(database, db, study, uploads, video_id)


def _enqueue_youtube(database, db, study, uploads, video_id):
    return _submit(database, db, study, f"{video_id}.youtube", BytesIO(video_id.encode("ascii")),
                   uploads, respond_async=True)


def _submit(database, db, study, name, stream, uploads, *, respond_async, title=""):
    sid, owner_id = study.sid, study.user_id
    job_id = str(uuid4())
    extension = Path(name).suffix.lower().lstrip(".")
    spool = LocalSourceSpool(uploads)
    kind = jobs.source_kind(name)
    if kind == "audio":
        digest, size = spool.stage(job_id, stream, extension, maximum=AUDIO_UPLOAD_LIMIT, source_label="Audio")
    elif kind == "youtube":
        digest, size = spool.stage(job_id, stream, extension, maximum=11, source_label="YouTube video ID")
    else:
        digest, size = spool.stage(job_id, stream, extension)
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
    process_once(database, uploads, job_id)
    db.expire_all()
    job = jobs.get_owned_job(db, owner_id, sid, job_id)
    payload = jobs.status_payload(job)
    if job.status == "succeeded":
        return UploadResult(payload["result"], 200)
    if job.status in ("queued", "running"):
        return UploadResult(payload, 202, location)
    return UploadResult(payload, 409 if job.status == "cancelled" else 422)
