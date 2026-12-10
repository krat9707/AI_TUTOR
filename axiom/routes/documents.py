"""PDF, text and audio uploads, viewing and annotation."""

import hashlib
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from flask import current_app, jsonify, request, send_from_directory
from werkzeug.utils import secure_filename

from ..auth import login_required, owned_session
from ..handlers import new_index
from ..source_state import invalidate_source_artifacts
from ..media import AUDIO_TYPES, AUDIO_UPLOAD_LIMIT, read_pdf_text, save_ocr_figures, transcribe_audio
from ..models import db
from ..ocr import ocr_pdf


def _extract_pdf(index, path, source_key, existing_text):
    if index.restore_cache(source_key, existing_text):
        if index.source_text:
            return index.source_text, None
        try:
            raw_text = read_pdf_text(path)
        except Exception as exc:
            current_app.logger.warning("Could not read cached PDF text: %s", exc)
            raw_text = ""
        return raw_text or "\n\n".join(index.chunks), None

    parsed = ocr_pdf(path)
    pages = parsed["pages"] if parsed else []
    raw_text = "\n\n".join(
        f"[Page {page['index'] + 1}]\n{page['markdown'].strip()}"
        for page in pages if (page.get("markdown") or "").strip()
    )
    if raw_text:
        index.load_pdf_ocr(pages, raw_text=raw_text, source_key=source_key)
        return raw_text, pages

    try:
        raw_text = read_pdf_text(path)
    except Exception as exc:
        current_app.logger.warning("Could not extract a PDF text layer: %s", exc)
        return "", pages
    if raw_text:
        index.load_raw(raw_text, source_key=source_key)
    return raw_text, pages


@login_required
def api_upload_doc(sid):
    s = owned_session(sid)
    if "file" not in request.files:
        return jsonify({"error": "No file provided"}), 400
    f    = request.files["file"]
    name = secure_filename(f.filename)
    if not name:
        return jsonify({"error": "Invalid filename"}), 400
    ext = name.rsplit(".", 1)[-1].lower()
    if ext not in ("pdf", "txt"):
        return jsonify({"error": "Only PDF and TXT supported"}), 400

    save_name = f"{sid}_{name}"
    uploads = Path(current_app.config["UPLOAD_FOLDER"])
    index = new_index()
    pages = None
    with TemporaryDirectory(dir=uploads) as directory:
        path = Path(directory) / name
        f.save(path)
        with path.open("rb") as source_file:
            source_key = hashlib.file_digest(source_file, "sha256").hexdigest()[:16]

        if ext == "pdf":
            existing_text = s.raw_text if s.embed_key == source_key else ""
            raw_text, pages = _extract_pdf(index, str(path), source_key, existing_text or "")
            if not raw_text:
                return jsonify({"error": "This PDF has no readable text. Check your PaddleOCR or LlamaParse setup for scanned PDFs."}), 422
        else:
            raw_text = path.read_text(encoding="utf-8", errors="ignore")
            index.load_raw(raw_text, source_key=source_key)
        size = round(path.stat().st_size / 1024, 1)
        path.replace(uploads / save_name)

    num_figures = 0
    if s.embed_key != source_key or s.content_type != ("pdf" if ext == "pdf" else "text"):
        invalidate_source_artifacts(s)
    if pages is not None or s.embed_key != source_key:
        num_figures = save_ocr_figures(sid, pages or [])
    s.content_type = "pdf" if ext == "pdf" else "text"
    s.pdf_filename = save_name if ext == "pdf" else ""
    s.embed_key = source_key
    s.raw_text = raw_text
    s.youtube_id = s.youtube_url = s.video_title = s.transcript_json = ""

    db.session.commit()

    return jsonify({
        "ok":          True,
        "name":        name,
        "size":        size,
        "type":        ext,
        "chunks":      index.count(),
        "figures":     num_figures,
        "pdf_filename": s.pdf_filename,
    })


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

    audio_bytes = f.read()
    if not audio_bytes:
        return jsonify({"ok": False, "error": "Empty audio file"}), 400

    save_name = f"{sid}_{name}"
    path      = os.path.join(current_app.config["UPLOAD_FOLDER"], save_name)

    # ── Stable cache key ──────────────────────────────────────────────
    embed_key = hashlib.sha256(audio_bytes).hexdigest()[:16]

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
    if s.embed_key != embed_key or s.content_type != "audio":
        invalidate_source_artifacts(s)
    s.youtube_id = s.youtube_url = s.video_title = s.transcript_json = ""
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
        "audio_url":         f"/api/session/{sid}/audio/{name}",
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
    owned_session(sid)
    fpath = os.path.join(current_app.config["UPLOAD_FOLDER"], f"{sid}_figures.json")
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
    app.add_url_rule("/api/session/<sid>/upload_audio", view_func=api_upload_audio, methods=["POST"])
    app.add_url_rule("/api/session/<sid>/audio/<filename>", view_func=serve_audio)
    app.add_url_rule("/api/session/<sid>/pdf/<filename>", view_func=serve_pdf)
    app.add_url_rule("/api/session/<sid>/ocr_figures", view_func=api_ocr_figures, methods=["GET"])
    app.add_url_rule("/api/session/<sid>/annotations", view_func=api_get_annotations, methods=["GET"])
    app.add_url_rule("/api/session/<sid>/annotations", view_func=api_save_annotations, methods=["POST"])
