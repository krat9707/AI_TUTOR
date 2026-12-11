"""Document submission and annotation persistence shared by both web runtimes."""

import json
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4

from werkzeug.utils import secure_filename

from ..storage import LocalDocumentSpool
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

    sid, owner_id = study.sid, study.user_id
    job_id = str(uuid4())
    digest, size = LocalDocumentSpool(uploads).stage(job_id, stream, extension)
    try:
        jobs.enqueue(db, study, job_id, name, digest, size)
        db.commit()
    except Exception:
        db.rollback()
        # Reconciliation handles staged inputs when the commit outcome is uncertain.
        raise

    if respond_async:
        return UploadResult({"ok": True, "job_id": job_id, "status": "queued"}, 202, {
            "Location": f"/api/session/{sid}/ingestion/{job_id}",
            "Preference-Applied": "respond-async",
        })

    # Local clients can still wait for the same worker and lease protocol.
    process_once(database, uploads, job_id)
    db.expire_all()
    job = jobs.get_owned_job(db, owner_id, sid, job_id)
    payload = jobs.status_payload(job)
    if job.status == "succeeded":
        return UploadResult(payload["result"], 200)
    if job.status in ("queued", "running"):
        return UploadResult(payload, 202)
    return UploadResult(payload, 409 if job.status == "cancelled" else 422)


def read_annotations(study):
    try:
        annotations = json.loads(study.annotations_json or "[]")
    except (ValueError, TypeError):
        annotations = []
    return {"ok": True, "annotations": annotations if isinstance(annotations, list) else []}


def save_annotations(db, study, data):
    if not isinstance(data, dict) or not isinstance(data.get("annotations", []), list):
        raise ServiceError("Invalid annotations")
    study.annotations_json = json.dumps(data.get("annotations", []))
    db.commit()
    return {"ok": True}
