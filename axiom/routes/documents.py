"""PDF, text and audio uploads, viewing and annotation."""

import hashlib
import json
import os
from pathlib import Path
from uuid import uuid4

from flask import current_app, jsonify, request, send_from_directory
from werkzeug.utils import secure_filename

from ..auth import current_user, login_required, owned_session
from ..handlers import new_index
from ..source_state import invalidate_source_artifacts
from ..media import AUDIO_TYPES, AUDIO_UPLOAD_LIMIT, transcribe_audio
from ..web_db import db
from ..services import jobs
from ..storage import LocalDocumentSpool
from ..worker import process_once
from ..services.document_ingestion import source_key


_ERROR_MESSAGES = {
    "no_readable_text": "This document has no readable text. Check OCR configuration for scanned PDFs.",
    "invalid_text_encoding": "Text documents must be UTF-8 encoded.",
    "invalid_type": "Only PDF and TXT supported.",
    "missing_or_corrupt_input": "The staged file is unavailable. Upload it again.",
    "processing_failed": "Document processing failed. Please retry.",
    "attempts_exhausted": "Document processing could not finish in the retry budget.",
    "superseded": "The document was replaced or cleared.",
}


def _job_payload(job):
    result = json.loads(job.result_json) if job.status == "succeeded" and job.result_json else None
    return {"ok": job.status in ("queued", "running", "succeeded"), "job_id": job.id,
            "status": job.status, "attempts": job.attempts, "result": result,
            "error_code": job.error_code,
            "error": _ERROR_MESSAGES.get(job.error_code, "Processing failed") if job.status in ("failed", "cancelled") else None}


@login_required
def api_upload_doc(sid):
    study = owned_session(sid)
    if "file" not in request.files:
        return jsonify(error="No file provided"), 400
    f = request.files["file"]
    name = secure_filename(f.filename or "")
    extension = Path(name).suffix.lower().lstrip(".")
    if not name or len(name) > 200 or extension not in ("pdf", "txt"):
        return jsonify(error="Only PDF and TXT supported; use a valid filename"), 400
    job_id = str(uuid4())
    uploads = current_app.config["UPLOAD_FOLDER"]
    spool = LocalDocumentSpool(uploads)
    digest, size = spool.stage(job_id, f.stream, extension)
    try:
        jobs.enqueue(db.session, study, job_id, name, digest, size)
        db.session.commit()
    except Exception:
        db.session.rollback()
        # A commit failure can have an uncertain outcome; retain the staged file
        # for reconciliation rather than deleting a possibly committed input.
        raise
    if "respond-async" in request.headers.get("Prefer", "").lower() or current_app.config["AXIOM_ENV"] == "production":
        response = jsonify(ok=True, job_id=job_id, status="queued")
        response.headers["Location"] = f"/api/session/{sid}/ingestion/{job_id}"
        response.headers["Preference-Applied"] = "respond-async"
        return response, 202
    # Compatibility for local clients. It uses the exact same durable worker
    # and lease protocol, never a second ingestion path.
    process_once(db.database, uploads, job_id)
    db.session.expire_all()
    job = jobs.get_owned_job(db.session, current_user().id, sid, job_id)
    payload = _job_payload(job)
    if job.status == "succeeded":
        return jsonify(payload["result"])
    if job.status in ("queued", "running"):
        return jsonify(payload), 202
    return jsonify(payload), 409 if job.status == "cancelled" else 422


@login_required
def api_ingestion_status(sid, job_id):
    return jsonify(_job_payload(jobs.get_owned_job(db.session, current_user().id, sid, job_id)))


@login_required
def api_upload_audio(sid):
    """
    Receive an audio file, transcribe it with Groq Whisper,
    cache both the transcript text and the RAG embeddings, and
    initialise the session handler ready for AI features.
    """
    s = owned_session(sid)

    if "audio" not in request.files:
        return jsonify({"ok": False, "error": "No audio file provided"}), 400

    f    = request.files["audio"]
    name = secure_filename(f.filename or "recording.webm")
    ext  = name.rsplit(".", 1)[-1].lower()
    if ext not in AUDIO_TYPES:
        return jsonify({"ok": False, "error": "Unsupported audio format. Use MP3, WAV, M4A, OGG, FLAC, WEBM, MP4, or MPEG."}), 400

    audio_bytes = f.read(AUDIO_UPLOAD_LIMIT + 1)
    if not audio_bytes:
        return jsonify({"ok": False, "error": "Empty audio file"}), 400

    if len(audio_bytes) > AUDIO_UPLOAD_LIMIT:
        return jsonify(ok=False, error="Audio must be 25 MB or smaller for transcription."), 413
    if len(name) > 200:
        return jsonify(ok=False, error="Audio filename is too long"), 400
    owner = current_user()
    owner_identity = owner.uid or sid
    session_id = s.id
    generation = jobs.supersede(db.session, s)
    db.session.commit()
    save_name = f"{sid}_{generation}_{name}"
    path      = os.path.join(current_app.config["UPLOAD_FOLDER"], save_name)

    # ── Stable cache key ──────────────────────────────────────────────
    embed_key = source_key(owner_identity, "audio:" + hashlib.sha256(audio_bytes).hexdigest())

    # Reuse earlier transcripts for the same audio file.
    transcript_cache = os.path.join(
        current_app.config["UPLOAD_FOLDER"], f"transcript_{embed_key}.txt"
    )
    if os.path.exists(transcript_cache):
        print(f"[AUDIO] Transcript cache hit for {embed_key}", flush=True)
        with open(transcript_cache, "r", encoding="utf-8") as tc:
            transcript = tc.read()
    else:
        if len(audio_bytes) > AUDIO_UPLOAD_LIMIT:
            return jsonify({"ok": False, "error": "Audio must be 25 MB or smaller for transcription."}), 413
        transcript = transcribe_audio(audio_bytes, name)
        if not transcript:
            return jsonify({
                "ok": False,
                "error": "Transcription failed. Check your Groq or Cloudflare Workers AI credentials and model access."
            }), 500
        with open(transcript_cache, "w", encoding="utf-8") as tc:
            tc.write(transcript)

    with open(path, "wb") as audio_file:
        audio_file.write(audio_bytes)

    # ── Persist to session ────────────────────────────────────────────
    s = jobs.lock_generation(db.session, session_id, generation)
    if s.embed_key != embed_key or s.content_type != "audio":
        invalidate_source_artifacts(s)
    s.youtube_id = s.youtube_url = s.video_title = s.transcript_json = ""
    s.figures_filename = ""
    s.raw_text     = transcript
    s.embed_key    = embed_key
    s.content_type = "audio"
    s.pdf_filename = save_name   # reuse field for audio file path
    # Update topic from filename if blank
    title_from_req = (request.form.get("title") or "").strip()
    if title_from_req:
        s.topic = title_from_req
    elif not s.topic or s.topic == "Untitled":
        s.topic = name.rsplit(".", 1)[0].replace("-", " ").replace("_", " ").title()
    db.session.commit()

    # ── RAG (reuse .npz embedding cache if available) ─────────────────
    index = new_index()
    if not index.restore_cache(embed_key, transcript):
        index.load_raw(transcript, source_key=embed_key)

    return jsonify({
        "ok":                True,
        "transcript_length": len(transcript),
        "chunks":            index.count(),
        "audio_url":         f"/api/session/{sid}/audio/{generation}_{name}",
    })


@login_required
def serve_audio(sid, filename):
    """Serve a stored audio file for the in-session player."""
    s = owned_session(sid)
    expected = f"{sid}_{filename}"
    if s.pdf_filename != expected:
        return jsonify({"error": "Not found"}), 404
    ext  = filename.rsplit(".", 1)[-1].lower()
    mime = AUDIO_TYPES.get(ext, "audio/mpeg")
    return send_from_directory(
        os.path.abspath(current_app.config["UPLOAD_FOLDER"]),
        expected,
        mimetype=mime,
    )


@login_required
def serve_pdf(sid, filename):
    """Serve a stored PDF for the in-app viewer."""
    s = owned_session(sid)
    # Security: only serve files that belong to this session
    expected = f"{sid}_{filename}"
    if s.pdf_filename != expected:
        return jsonify({"error": "Not found"}), 404
    return send_from_directory(
        os.path.abspath(current_app.config["UPLOAD_FOLDER"]),
        expected,
        mimetype="application/pdf"
    )


@login_required
def api_ocr_figures(sid):
    """Return extracted OCR figures (base64 images) for the Figures tab."""
    study = owned_session(sid)
    if study.content_type != "pdf":
        return jsonify(ok=True, figures=[])
    filename = study.figures_filename if study.figures_filename is not None else f"{sid}_figures.json"
    if not filename or os.path.basename(filename) != filename or not filename.startswith(f"{sid}_"):
        return jsonify(ok=True, figures=[])
    fpath = os.path.join(current_app.config["UPLOAD_FOLDER"], filename)
    if not os.path.exists(fpath):
        return jsonify({"ok": True, "figures": []})
    try:
        with open(fpath) as _f:
            figures = json.load(_f)
        return jsonify({"ok": True, "figures": figures})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e), "figures": []})


@login_required
def api_get_annotations(sid):
    s = owned_session(sid)
    try:
        anns = json.loads(s.annotations_json or "[]")
    except Exception:
        anns = []
    return jsonify({"ok": True, "annotations": anns})


@login_required
def api_save_annotations(sid):
    s = owned_session(sid)
    data = request.get_json() or {}
    s.annotations_json = json.dumps(data.get("annotations", []))
    db.session.commit()
    return jsonify({"ok": True})


def register_routes(app):
    app.add_url_rule("/api/session/<sid>/upload_doc", view_func=api_upload_doc, methods=["POST"])
    app.add_url_rule("/api/session/<sid>/ingestion/<job_id>", view_func=api_ingestion_status, methods=["GET"])
    app.add_url_rule("/api/session/<sid>/upload_audio", view_func=api_upload_audio, methods=["POST"])
    app.add_url_rule("/api/session/<sid>/audio/<filename>", view_func=serve_audio)
    app.add_url_rule("/api/session/<sid>/pdf/<filename>", view_func=serve_pdf)
    app.add_url_rule("/api/session/<sid>/ocr_figures", view_func=api_ocr_figures, methods=["GET"])
    app.add_url_rule("/api/session/<sid>/annotations", view_func=api_get_annotations, methods=["GET"])
    app.add_url_rule("/api/session/<sid>/annotations", view_func=api_save_annotations, methods=["POST"])
