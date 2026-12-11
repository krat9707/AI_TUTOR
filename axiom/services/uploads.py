"""Validate and enqueue source uploads."""

from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4

from werkzeug.utils import secure_filename

from ..media import AUDIO_UPLOAD_LIMIT
from ..storage import LocalSourceSpool
from ..worker import process_once
from . import jobs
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
    if not jobs.is_audio(name):
        raise ServiceError("Unsupported audio format. Use MP3, WAV, M4A, OGG, FLAC, WEBM, MP4, or MPEG.")
    if len(name) > 180:
        raise ServiceError("Audio filename is too long")
    title = (title or "").strip()
    if len(title) > 200:
        raise ServiceError("Audio title is too long")
    return _submit(database, db, study, name, stream, uploads, title=title, respond_async=respond_async)


def _submit(database, db, study, name, stream, uploads, *, respond_async, title=""):
    sid, owner_id = study.sid, study.user_id
    job_id = str(uuid4())
    extension = Path(name).suffix.lower().lstrip(".")
    spool = LocalSourceSpool(uploads)
    if jobs.is_audio(name):
        digest, size = spool.stage(job_id, stream, extension, maximum=AUDIO_UPLOAD_LIMIT, source_label="Audio")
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
