"""Audio ingestion and authorized document media lookup."""

import hashlib
import json
import logging
from dataclasses import dataclass
from pathlib import Path

from werkzeug.utils import secure_filename

from ..ai.retrieval import RAGHelper
from ..media import AUDIO_TYPES, AUDIO_UPLOAD_LIMIT, transcribe_audio
from ..source_state import invalidate_source_artifacts
from ..storage import write_bytes_atomically
from . import jobs
from .document_ingestion import source_key
from .errors import ServiceError

log = logging.getLogger(__name__)


def upload_audio(db, user, study, upload_dir, filename, stream, title):
    name = secure_filename(filename or "recording.webm")
    extension = Path(name).suffix.lower().removeprefix(".")
    if extension not in AUDIO_TYPES:
        raise ServiceError("Unsupported audio format. Use MP3, WAV, M4A, OGG, FLAC, WEBM, MP4, or MPEG.")
    if len(name) > 180:
        raise ServiceError("Audio filename is too long")
    title = (title or "").strip()
    if len(title) > 200:
        raise ServiceError("Audio title is too long")
    audio = stream.read(AUDIO_UPLOAD_LIMIT + 1)
    if not audio:
        raise ServiceError("Empty audio file")
    if len(audio) > AUDIO_UPLOAD_LIMIT:
        raise ServiceError("Audio must be 25 MB or smaller for transcription.", 413)

    sid, session_id = study.sid, study.id
    embed_key = source_key(user.uid or sid, "audio:" + hashlib.sha256(audio).hexdigest())
    generation = jobs.supersede(db, study)
    db.commit()
    saved_name = f"{sid}_{generation}_{name}"
    directory = Path(upload_dir)
    transcript_file = directory / f"transcript_{embed_key}.txt"
    try:
        try:
            transcript = transcript_file.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            transcript = None
        if not transcript:
            transcript = transcribe_audio(audio, name)
            if not transcript:
                raise ServiceError("Transcription failed. Check your Groq or Cloudflare Workers AI credentials and model access.", 502)
            write_bytes_atomically(transcript_file, transcript.encode())

        index = RAGHelper(cache_dir=upload_dir)
        index.load_from_cache_or_raw(transcript, source_key=embed_key)
        write_bytes_atomically(directory / saved_name, audio)
    except ServiceError:
        raise
    except Exception as error:
        log.warning("Audio preparation failed (%s)", type(error).__name__)
        raise ServiceError("Audio processing failed. Please retry.", 502) from None

    try:
        current = jobs.lock_generation(db, session_id, generation)
    except ServiceError:
        (directory / saved_name).unlink(missing_ok=True)
        raise
    if current.embed_key != embed_key or current.content_type != "audio":
        invalidate_source_artifacts(current)
    current.youtube_id = current.youtube_url = current.video_title = current.transcript_json = ""
    current.figures_filename = ""
    current.raw_text = transcript
    current.embed_key = embed_key
    current.content_type = "audio"
    current.pdf_filename = saved_name
    if title:
        current.topic = title
    elif not current.topic or current.topic == "Untitled":
        current.topic = Path(name).stem.replace("-", " ").replace("_", " ").title()
    db.commit()
    return {"ok": True, "transcript_length": len(transcript), "chunks": index.count(),
            "audio_url": f"/api/session/{sid}/audio/{generation}_{name}"}


@dataclass(frozen=True)
class StoredMedia:
    path: Path
    content_type: str


def source_file(study, upload_dir, kind, filename):
    expected = f"{study.sid}_{filename}"
    if study.content_type != kind or study.pdf_filename != expected:
        raise ServiceError("Not found", 404)
    path = _private_file(upload_dir, expected, study.sid)
    if path is None:
        raise ServiceError("Not found", 404)
    media_type = "application/pdf" if kind == "pdf" else AUDIO_TYPES.get(
        Path(filename).suffix.lower().removeprefix("."), "audio/mpeg",
    )
    return StoredMedia(path, media_type)


def figures(study, upload_dir):
    path = None
    if study.content_type == "pdf":
        name = study.figures_filename
        if name is None:
            name = f"{study.sid}_figures.json"
        path = _private_file(upload_dir, name, study.sid)
    if path is None:
        return {"ok": True, "figures": []}
    try:
        return {"ok": True, "figures": json.loads(path.read_text(encoding="utf-8"))}
    except (OSError, ValueError):
        raise ServiceError("Figures are unavailable. Please retry.", 422) from None


def _private_file(upload_dir, filename, sid):
    if not filename or not filename.startswith(f"{sid}_") or Path(filename).name != filename:
        return None
    path = Path(upload_dir).resolve() / filename
    if path.is_symlink() or not path.is_file():
        return None
    return path
