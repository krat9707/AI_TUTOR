"""Authorized document and audio media lookup."""

import json
from dataclasses import dataclass
from pathlib import Path

from ..media import AUDIO_TYPES
from .errors import ServiceError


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
