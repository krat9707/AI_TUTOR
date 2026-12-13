"""Transcribe staged audio and prepare a lease-scoped playable file."""

from dataclasses import dataclass
from pathlib import Path

from ..ai.retrieval import RAGHelper
from ..media import transcribe_audio
from ..media_types import HEADER_BYTES, matches_audio_header
from ..source_state import invalidate_source_artifacts
from ..storage import write_bytes_atomically
from .document_ingestion import source_key
from .errors import ServiceError
from .jobs import Claim


class TranscriptionFailed(Exception):
    pass


@dataclass(frozen=True)
class PreparedAudio:
    sid: str
    filename: str
    transcript: str
    key: str
    chunks: int
    title: str
    fallback_title: str

    def result(self):
        return {"ok": True, "type": "audio", "transcript_length": len(self.transcript), "chunks": self.chunks,
                "audio_url": f"/api/session/{self.sid}/audio/{self.filename[len(self.sid) + 1:]}"}

    def publish(self, study):
        if study.embed_key != self.key or study.content_type != "audio":
            invalidate_source_artifacts(study)
        study.youtube_id = study.youtube_url = study.video_title = study.transcript_json = ""
        study.figures_filename = ""
        study.raw_text = self.transcript
        study.embed_key = self.key
        study.content_type = "audio"
        study.pdf_filename = self.filename
        if self.title:
            study.topic = self.title
        elif not study.topic or study.topic == "Untitled":
            study.topic = self.fallback_title


def prepare_audio(work: Claim, source: Path, uploads: Path):
    audio = source.read_bytes()
    extension = Path(work.name).suffix.lower().removeprefix(".")
    if not matches_audio_header(extension, audio[:HEADER_BYTES]):
        raise ServiceError("The audio contents do not match the file format.", 415, code="invalid_audio_format")
    key = source_key(work.owner_identity, "audio:" + work.digest)
    cache = uploads / f"transcript_{key}.txt"
    try:
        transcript = cache.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        transcript = ""
    if not transcript.strip():
        transcript = transcribe_audio(audio, work.name)
        if not transcript or not transcript.strip():
            raise TranscriptionFailed
        write_bytes_atomically(cache, transcript.encode())

    index = RAGHelper(cache_dir=str(uploads))
    index.load_from_cache_or_raw(transcript, source_key=key)
    saved_name = f"{work.sid}_{work.token}_{work.name}"
    write_bytes_atomically(uploads / saved_name, audio)
    fallback = Path(work.name).stem.replace("-", " ").replace("_", " ").title()
    return PreparedAudio(work.sid, saved_name, transcript, key, index.count(), work.title, fallback)
