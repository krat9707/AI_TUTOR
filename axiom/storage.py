"""Private source and study-media storage, with local files as the default backend."""

import hashlib
import logging
import os
import shutil
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import batched
from pathlib import Path
from stat import S_ISREG
from tempfile import NamedTemporaryFile
from typing import BinaryIO, Iterator, Protocol
from uuid import UUID

from .media_types import AUDIO_TYPES, HEADER_BYTES, matches_audio_header, matches_pdf_header
from .services.errors import ServiceError

MAX_DOCUMENT_BYTES = 32 * 1024 * 1024
SOURCE_PREFIX = ".ingestion/"
_BLOCK_SIZE = 1024 * 1024
log = logging.getLogger(__name__)


class StorageUnavailable(Exception):
    """Storage rejected a request or could not be reached."""


@dataclass(frozen=True)
class ObjectInfo:
    size: int
    modified: datetime
    etag: str = ""


class ObjectStore(Protocol):
    def local_path(self, key: str) -> Path | None: ...
    def put_file(self, key: str, source: Path) -> None: ...
    def stat(self, key: str) -> ObjectInfo: ...
    def open(self, key: str, *, byte_range: tuple[int, int] | None = None, etag: str = "") -> BinaryIO: ...
    def delete(self, key: str) -> None: ...
    # An empty prefix lists root-level objects. A nonempty prefix lists a directory.
    def listed(self, prefix: str) -> Iterator[tuple[str, datetime]]: ...
    def close(self) -> None: ...


def _key(key):
    if not key or "\\" in key or "\0" in key or any(part in {"", ".", ".."} for part in key.split("/")):
        raise ValueError("Invalid storage key")
    return key


def _temporary_write(path, write, *, replace):
    temporary = None
    try:
        with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            write(stream)
        if replace:
            temporary.replace(path)
        else:
            os.link(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def write_bytes_atomically(path: Path, content: bytes):
    """Publish complete bytes on the same filesystem as the staging file."""
    _temporary_write(path, lambda stream: stream.write(content), replace=True)


class LocalObjectStore:
    def __init__(self, directory):
        self.root = Path(directory).resolve()

    def local_path(self, key):
        path = self.root / _key(key)
        if not path.parent.resolve().is_relative_to(self.root):
            raise ValueError("Invalid storage path")
        return path

    def put_file(self, key, source):
        path = self.local_path(key)
        if path == source:
            self.stat(key)
            return
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)

        def copy(target):
            with source.open("rb") as contents:
                shutil.copyfileobj(contents, target)

        _temporary_write(path, copy, replace=False)

    def stat(self, key):
        path = self.local_path(key)
        if path.is_symlink() or not path.is_file():
            raise FileNotFoundError(key)
        stat = path.stat()
        return ObjectInfo(stat.st_size, datetime.fromtimestamp(stat.st_mtime, UTC))

    def open(self, key, *, byte_range=None, etag=""):
        if byte_range is not None or etag:
            raise ValueError("Local ranges use the local file response")
        self.stat(key)
        return self.local_path(key).open("rb")

    def delete(self, key):
        self.local_path(key).unlink(missing_ok=True)

    def listed(self, prefix):
        directory = self.local_path(prefix.rstrip("/")) if prefix else self.root
        if directory.is_symlink():
            return
        for path in directory.glob("*"):
            try:
                stat = path.stat(follow_symlinks=False)
            except FileNotFoundError:
                continue
            if S_ISREG(stat.st_mode):
                yield f"{prefix}{path.name}", datetime.fromtimestamp(stat.st_mtime, UTC)

    def close(self):
        pass


class SourceSpool:
    def __init__(self, storage: ObjectStore):
        self.storage = storage

    @staticmethod
    def key(job_id):
        if str(UUID(job_id)) != job_id:
            raise ValueError("Invalid job identifier")
        return f"{SOURCE_PREFIX}{job_id}.source"

    @contextmanager
    def prepare(self, stream, extension, *, maximum=MAX_DOCUMENT_BYTES, source_label="Document"):
        """Measure and validate an input before it is written to shared storage."""
        digest = hashlib.sha256()
        size = 0
        with NamedTemporaryFile() as file:
            while block := stream.read(_BLOCK_SIZE):
                size += len(block)
                if size > maximum:
                    raise ServiceError(f"{source_label} exceeds upload limit", 413)
                digest.update(block)
                file.write(block)
            if size == 0:
                raise ServiceError(f"Empty {source_label.lower()}")
            if extension == "pdf" or extension in AUDIO_TYPES:
                file.seek(0)
                header = file.read(HEADER_BYTES)
                if extension == "pdf" and not matches_pdf_header(header):
                    raise ServiceError("File is not a PDF", 415)
                if extension in AUDIO_TYPES and not matches_audio_header(extension, header):
                    raise ServiceError("The audio contents do not match the file format.", 415, code="invalid_audio_format")
            file.flush()
            yield Path(file.name), digest.hexdigest(), size

    def stage(self, job_id, stream, extension, *, maximum=MAX_DOCUMENT_BYTES, source_label="Document"):
        key = self.key(job_id)
        with self.prepare(stream, extension, maximum=maximum, source_label=source_label) as (path, digest, size):
            self.storage.put_file(key, path)
        return digest, size

    @contextmanager
    def verified_file(self, job_id, digest, size):
        key = self.key(job_id)
        if not 0 < size <= MAX_DOCUMENT_BYTES:
            raise ValueError("Invalid staged source size")
        path = self.storage.local_path(key)
        if path is not None:
            if self.storage.stat(key).size != size:
                raise ValueError("Invalid staged source size")
            with self.storage.open(key) as file:
                actual = hashlib.file_digest(file, "sha256").hexdigest()
            if actual != digest:
                raise ValueError("Staged source digest mismatch")
            yield path
            return

        with NamedTemporaryFile() as file:
            actual = hashlib.sha256()
            remaining = size
            with self.storage.open(key) as body:
                while chunk := body.read(min(remaining + 1, _BLOCK_SIZE)):
                    remaining -= len(chunk)
                    if remaining < 0:
                        raise ValueError("Invalid staged source size")
                    actual.update(chunk)
                    file.write(chunk)
            if remaining or actual.hexdigest() != digest:
                raise ValueError("Staged source failed integrity check")
            file.flush()
            yield Path(file.name)

    def discard(self, job_id):
        self.storage.delete(self.key(job_id))


def media_key(sid, name):
    if name and name.startswith(f"{sid}_") and "/" not in name and "\\" not in name and "\0" not in name:
        return name
    return None


def session_media_keys(study):
    figures = study.figures_filename if study.figures_filename is not None else f"{study.sid}_figures.json"
    return {key for name in (study.pdf_filename, figures) if (key := media_key(study.sid, name))}


def discard_objects(storage, keys):
    for key in keys:
        try:
            storage.delete(key)
        except (OSError, StorageUnavailable):
            log.warning("Storage cleanup deferred")


def storage_options():
    return {name: os.getenv(name, "").strip()
            for name in ("AXIOM_S3_BUCKET", "AXIOM_S3_PREFIX", "AXIOM_S3_ENDPOINT_URL", "AXIOM_S3_WRITE_MODE")}


def make_storage(uploads, config, *, database=None, namespace=None):
    if bucket := config.get("AXIOM_S3_BUCKET"):
        from .s3_storage import S3ObjectStore

        mode = config.get("AXIOM_S3_WRITE_MODE") or "conditional"
        if mode not in {"conditional", "postgresql"}:
            raise RuntimeError("AXIOM_S3_WRITE_MODE must be conditional or postgresql")
        if mode == "postgresql" and database is None:
            raise RuntimeError("PostgreSQL-coordinated bucket writes require a shared database")
        prefix = (config.get("AXIOM_S3_PREFIX") or "axiom").strip("/")
        if namespace:
            prefix = f"{prefix}/{namespace}"
        return S3ObjectStore(bucket, prefix=prefix,
                             endpoint_url=config.get("AXIOM_S3_ENDPOINT_URL") or None,
                             write_engine=database.engine if mode == "postgresql" else None)
    return LocalObjectStore(uploads)


def sweep_terminal_inputs(database, storage, *, minimum_age=3600, limit=200):
    """Remove staged inputs older than the staging-before-commit grace period."""
    from sqlalchemy import select

    from .models import IngestionJob
    from .services.jobs import ACTIVE

    if limit <= 0:
        return 0
    spool = SourceSpool(storage)
    cutoff = time.time() - minimum_age
    removed = attempted = 0

    def aged_jobs():
        for key, modified in storage.listed(SOURCE_PREFIX):
            job_id = key.removeprefix(SOURCE_PREFIX).removesuffix(".source")
            try:
                if modified.timestamp() <= cutoff and spool.key(job_id) == key:
                    yield job_id
            except ValueError:
                continue

    for batch in batched(aged_jobs(), 100):
        with database.session() as db:
            active = set(db.scalars(select(IngestionJob.id).where(IngestionJob.id.in_(batch), IngestionJob.status.in_(ACTIVE))))
        for job_id in batch:
            if job_id in active:
                continue
            attempted += 1
            try:
                spool.discard(job_id)
                removed += 1
            except (OSError, StorageUnavailable):
                log.warning("Staged input cleanup deferred")
            if attempted == limit:
                return removed
    return removed
