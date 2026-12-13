"""Ownership checks and reads for document and audio assets."""

import json
from dataclasses import dataclass
from pathlib import Path

from ..media_types import AUDIO_TYPES
from ..storage import media_key
from .errors import ServiceError


@dataclass(frozen=True)
class StoredMedia:
    key: str
    content_type: str


def source_file(study, kind, filename):
    expected = f"{study.sid}_{filename}"
    key = media_key(study.sid, expected)
    if key is None or study.content_type != kind or study.pdf_filename != expected:
        raise ServiceError("Not found", 404)
    media_type = "application/pdf" if kind == "pdf" else AUDIO_TYPES.get(
        Path(filename).suffix.lower().removeprefix("."), "audio/mpeg",
    )
    return StoredMedia(key, media_type)


def figures_key(study):
    if study.content_type == "pdf":
        name = study.figures_filename
        if name is None:
            name = f"{study.sid}_figures.json"
        return media_key(study.sid, name)
    return None


def study_media_references(study):
    """Yield persisted media keys and whether a missing object is expected to be harmless."""
    if study.content_type in {"audio", "pdf"} and study.pdf_filename:
        key = media_key(study.sid, study.pdf_filename)
        if key is None:
            raise ValueError("A saved study has an invalid media reference")
        yield key, False
    if study.content_type == "pdf":
        key = figures_key(study)
        if study.figures_filename and key is None:
            raise ValueError("A saved study has an invalid figures reference")
        if key:
            yield key, study.figures_filename is None


def figures(storage, key):
    if key:
        try:
            with storage.open(key) as file:
                return {"ok": True, "figures": json.load(file)}
        except FileNotFoundError:
            pass
        except (OSError, ValueError):
            raise ServiceError("Figures are unavailable. Please retry.", 422) from None
    return {"ok": True, "figures": []}
