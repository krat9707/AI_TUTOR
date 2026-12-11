"""Ownership checks and reads for document and audio assets."""

import json
from dataclasses import dataclass
from pathlib import Path

from ..media import AUDIO_TYPES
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
