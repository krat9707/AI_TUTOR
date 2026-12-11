"""Local private source spool; the object-store service boundary for ingestion.

The filesystem implementation is for local development/shared mounted storage.
It is not a substitute for private cloud object storage across independent hosts.
"""
import hashlib
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import UUID

from .services.errors import ServiceError

MAX_DOCUMENT_BYTES = 32 * 1024 * 1024


def write_bytes_atomically(path: Path, content: bytes):
    """Publish complete bytes on the same filesystem as the staging file."""
    temporary = None
    try:
        with NamedTemporaryFile(dir=path.parent, delete=False) as file:
            temporary = Path(file.name)
            file.write(content)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


class LocalSourceSpool:
    def __init__(self, uploads):
        self.root = Path(uploads).resolve() / ".ingestion"
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)

    def path(self, job_id: str) -> Path:
        if str(UUID(job_id)) != job_id:
            raise ValueError("Invalid job identifier")
        return self.root / f"{job_id}.source"

    def stage(self, job_id: str, stream, extension: str, *, maximum=MAX_DOCUMENT_BYTES,
              source_label="Document") -> tuple[str, int]:
        """Write a bounded, private immutable input before creating its durable job."""
        digest = hashlib.sha256()
        n = 0
        temporary = None
        try:
            with NamedTemporaryFile(dir=self.root, delete=False) as f:
                temporary = Path(f.name)
                while block := stream.read(1024 * 1024):
                    n += len(block)
                    if n > maximum:
                        raise ServiceError(f"{source_label} exceeds upload limit", 413)
                    digest.update(block)
                    f.write(block)
            if n == 0:
                raise ServiceError(f"Empty {source_label.lower()}")
            if extension == "pdf":
                with temporary.open("rb") as contents:
                    if b"%PDF-" not in contents.read(1024):
                        raise ServiceError("File is not a PDF", 415)
            os.replace(temporary, self.path(job_id))
            temporary = None
            return digest.hexdigest(), n
        finally:
            if temporary:
                temporary.unlink(missing_ok=True)

    def verified_path(self, job_id: str, digest: str, size: int) -> Path:
        path = self.path(job_id)
        if path.is_symlink() or path.stat().st_size != size:
            raise ValueError("Invalid staged source")
        with path.open("rb") as f:
            actual = hashlib.file_digest(f, "sha256").hexdigest()
        if actual != digest:
            raise ValueError("Staged source digest mismatch")
        return path

    def discard(self, job_id: str):
        self.path(job_id).unlink(missing_ok=True)


def sweep_terminal_inputs(database, upload_dir: str, *, minimum_age: int = 3600, limit: int = 200) -> int:
    """Bounded reconciliation of stale job inputs, including cancelled/deleted jobs.

    A grace period protects the staging-before-DB-commit gap. Never remove an
    input whose job is still queued or running.
    """
    import time
    from .models import IngestionJob

    spool = LocalSourceSpool(upload_dir)
    cutoff = time.time() - minimum_age
    checked = removed = 0
    with database.session() as db:
        for path in spool.root.glob("*.source"):
            if checked >= limit:
                break
            try:
                if path.is_symlink() or path.stat().st_mtime > cutoff:
                    continue
                job_id = path.stem
                if spool.path(job_id) != path:
                    continue
            except (OSError, ValueError):
                continue
            checked += 1
            job = db.get(IngestionJob, job_id)
            if job is None or job.status in {"succeeded", "failed", "cancelled"}:
                try:
                    spool.discard(job_id)
                    removed += 1
                except OSError:
                    continue
    return removed
