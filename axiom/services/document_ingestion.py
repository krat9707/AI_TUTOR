"""Worker-owned PDF/TXT ingestion. No HTTP or database session held during AI calls."""
import hashlib
import json
import logging
import os
import shutil
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile

from ..ai.retrieval import RAGHelper
from ..media import read_pdf_text, save_ocr_figures
from ..ocr import ocr_pdf
from ..source_state import invalidate_source_artifacts
from .jobs import Claim

log = logging.getLogger(__name__)


class InvalidDocument(Exception):
    pass


def source_key(owner_identity: str, digest: str) -> str:
    # Full digest, pipeline identity and stable private owner identity; never
    # share new document embeddings between unrelated accounts.
    return hashlib.sha256(f"axiom-doc-v1\0{owner_identity}\0{digest}".encode()).hexdigest()


def _copy_atomic(source: Path, target: Path):
    temporary = None
    try:
        with source.open("rb") as src, NamedTemporaryFile(dir=target.parent, delete=False) as dest:
            temporary = Path(dest.name)
            shutil.copyfileobj(src, dest)
        os.replace(temporary, target)
        temporary = None
    finally:
        if temporary:
            temporary.unlink(missing_ok=True)


def _extract_pdf(index: RAGHelper, path: Path, key: str):
    if index.restore_cache(key):
        if index.source_text:
            return index.source_text, None
        try:
            raw = read_pdf_text(str(path))
        except Exception:
            raw = ""
        return raw or "\n\n".join(index.chunks), None
    parsed = ocr_pdf(str(path))
    pages = parsed["pages"] if parsed else []
    raw = "\n\n".join(f"[Page {page['index'] + 1}]\n{page['markdown'].strip()}"
                      for page in pages if (page.get("markdown") or "").strip())
    if raw:
        index.load_pdf_ocr(pages, raw_text=raw, source_key=key)
        return raw, pages
    try:
        raw = read_pdf_text(str(path))
    except Exception:
        raw = ""
    if raw:
        index.load_raw(raw, source_key=key)
    return raw, pages


@dataclass(frozen=True)
class PreparedDocument:
    raw_text: str
    key: str
    kind: str
    name: str
    size: int
    chunks: int
    figures: int
    pdf_filename: str
    figures_filename: str

    def result(self):
        return {"ok": True, "name": self.name, "size": round(self.size / 1024, 1),
                "type": self.kind, "chunks": self.chunks, "figures": self.figures,
                "pdf_filename": self.pdf_filename}

    def publish(self, study):
        if study.embed_key != self.key or study.content_type != ("pdf" if self.kind == "pdf" else "text"):
            invalidate_source_artifacts(study)
        study.content_type = "pdf" if self.kind == "pdf" else "text"
        study.raw_text = self.raw_text
        study.embed_key = self.key
        study.pdf_filename = self.pdf_filename
        study.figures_filename = self.figures_filename
        study.youtube_id = study.youtube_url = study.video_title = study.transcript_json = ""


def prepare_document(work: Claim, source: Path, uploads: Path) -> PreparedDocument:
    extension = Path(work.name).suffix.lower().lstrip(".")
    key = source_key(work.owner_identity, work.digest)
    index = RAGHelper(cache_dir=str(uploads))
    if extension == "pdf":
        raw_text, pages = _extract_pdf(index, source, key)
        if not raw_text.strip():
            raise InvalidDocument("no_readable_text")
    elif extension == "txt":
        try:
            raw_text = source.read_text(encoding="utf-8-sig")
        except UnicodeDecodeError:
            raise InvalidDocument("invalid_text_encoding") from None
        if not raw_text.strip():
            raise InvalidDocument("no_readable_text")
        index.load_from_cache_or_raw(raw_text, source_key=key)
        pages = []
    else:
        raise InvalidDocument("invalid_type")
    # Each attempt writes its own immutable candidate names. A stale lease can
    # never overwrite the files referenced by another completed source revision.
    prefix = f"{work.sid}_{work.token}"
    pdf_name = f"{prefix}_{work.name}" if extension == "pdf" else ""
    figures_name = f"{prefix}_figures.json"
    figures = 0
    cached_figures = uploads / f"{key}_figures.json"
    try:
        if extension == "pdf":
            _copy_atomic(source, uploads / pdf_name)
            if pages is not None:
                figures = save_ocr_figures(prefix, pages, str(uploads))
                if figures:
                    _copy_atomic(uploads / figures_name, cached_figures)
            elif cached_figures.is_file():
                # Figure artifacts share the same private owner-scoped cache identity.
                with cached_figures.open(encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, list) and data:
                    _copy_atomic(cached_figures, uploads / figures_name)
                    figures = len(data)
        return PreparedDocument(raw_text, key, extension, work.name, work.size,
                                index.count(), figures, pdf_name, figures_name if figures else "")
    except Exception:
        if pdf_name:
            (uploads / pdf_name).unlink(missing_ok=True)
        (uploads / figures_name).unlink(missing_ok=True)
        raise


def discard_candidates(work: Claim, uploads: Path):
    # Only this specific attempt's candidates are removed, never a shared cache.
    prefix = f"{work.sid}_{work.token}"
    (uploads / f"{prefix}_{work.name}").unlink(missing_ok=True)
    (uploads / f"{prefix}_figures.json").unlink(missing_ok=True)
