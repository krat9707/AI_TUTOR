"""Copy referenced study assets and active job inputs between local storage and S3."""

import argparse
import hashlib
from contextlib import ExitStack, closing
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from sqlalchemy import select

from .config import open_database, settings
from .models import IngestionJob, StudySession, User
from .services import jobs
from .services.accounts import avatar_media
from .services.errors import ServiceError
from .services.media_sources import study_media_references
from .storage import LocalObjectStore, SourceSpool, StorageUnavailable, make_storage


def _digest(stream, size, output=None):
    digest = hashlib.sha256()
    remaining = size
    while block := stream.read(1024 * 1024):
        remaining -= len(block)
        if remaining < 0:
            raise RuntimeError("Object grew while copying")
        digest.update(block)
        if output is not None:
            output.write(block)
    if remaining:
        raise RuntimeError("Object ended before its recorded size")
    return digest.hexdigest()


def _copy(source, target, key, *, expected=None, optional=False):
    try:
        info = source.stat(key)
    except FileNotFoundError:
        if optional:
            return False
        raise RuntimeError(f"Missing source object {key!r}") from None

    with ExitStack() as stack:
        path = source.local_path(key)
        with source.open(key, etag=info.etag) as contents:
            if path is None:
                # The S3 source has no local path. Stage the same bytes we verify.
                directory = Path(stack.enter_context(TemporaryDirectory(prefix="axiom-media-copy-")))
                path = directory / "object"
                with path.open("wb") as output:
                    digest = _digest(contents, info.size, output)
            else:
                digest = _digest(contents, info.size)
        if expected is not None and expected != (info.size, digest):
            raise RuntimeError(f"Staged source failed integrity check for {key!r}")

        try:
            destination = target.stat(key)
        except FileNotFoundError:
            try:
                target.put_file(key, path)
            except FileExistsError:
                # A concurrent copy can win the create. Verify its bytes as well.
                pass
            destination = target.stat(key)
        if destination.size != info.size:
            raise RuntimeError(f"Destination size differs for {key!r}")
        with target.open(key, etag=destination.etag) as copied:
            if _digest(copied, destination.size) != digest:
                raise RuntimeError(f"Destination bytes differ for {key!r}")
    return True


def copy_referenced(database, source, target):
    """Copy immutable files and verify bytes, retaining the source for rollback."""
    counts = {"media": 0, "staged": 0}
    with database.session() as db:
        rows = db.execute(select(StudySession.sid, StudySession.content_type, StudySession.pdf_filename,
                                 StudySession.figures_filename).execution_options(yield_per=200))
        for study in rows:
            try:
                references = list(study_media_references(study))
            except ValueError as error:
                raise RuntimeError(str(error)) from error
            for key, optional in references:
                counts["media"] += _copy(source, target, key, optional=optional)
        active = db.execute(select(IngestionJob.id, IngestionJob.input_size, IngestionJob.input_digest)
                            .where(IngestionJob.status.in_(jobs.ACTIVE)).execution_options(yield_per=200))
        for job_id, size, digest in active:
            key = SourceSpool.key(job_id)
            counts["staged"] += _copy(source, target, key, expected=(size, digest))
    return counts


def copy_avatars(database, source, target):
    """Copy referenced avatars alongside a database and study-media snapshot."""
    with database.session() as db:
        urls = db.scalars(select(User.avatar_url).where(User.avatar_url.startswith("avatars/"))
                          .execution_options(yield_per=200))
        count = 0
        for url in urls:
            try:
                key = avatar_media(url.removeprefix("avatars/")).key
            except ServiceError:
                raise RuntimeError("An account has an invalid uploaded avatar reference") from None
            count += _copy(source, target, key)
    return count


def check_bucket(storage):
    """Verify the operations our media store requires using one disposable key."""
    prefix = f".preflight/{uuid4().hex}"
    key = f"{prefix}/object.txt"
    payload = b"Axiom private media compatibility check."
    with TemporaryDirectory(prefix="axiom-storage-check-") as directory:
        original = Path(directory) / "original"
        replacement = Path(directory) / "replacement"
        original.write_bytes(payload)
        replacement.write_bytes(b"A duplicate write must never replace this object.")
        try:
            try:
                storage.put_file(key, original)
            except StorageUnavailable:
                raise RuntimeError("Bucket rejected the initial write") from None
            try:
                storage.put_file(key, replacement)
            except FileExistsError:
                pass
            else:
                raise RuntimeError("Bucket did not reject a write to an existing key")
            if not any(name == key for name, _ in storage.listed(prefix)):
                raise RuntimeError("Bucket did not list the preflight object under its prefix")
            info = storage.stat(key)
            with storage.open(key, etag=info.etag) as source:
                if info.size != len(payload) or source.read() != payload:
                    raise RuntimeError("Bucket did not preserve the original object")
            with storage.open(key, byte_range=(0, 4), etag=info.etag) as source:
                if source.read() != payload[:5]:
                    raise RuntimeError("Bucket returned incorrect bytes for a range request")
        finally:
            try:
                storage.delete(key)
            except StorageUnavailable:
                raise RuntimeError("Bucket could not clean up its disposable preflight object") from None
    try:
        storage.stat(key)
    except FileNotFoundError:
        return
    raise RuntimeError("Bucket still exposes the preflight object after deletion")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    direction = parser.add_mutually_exclusive_group(required=True)
    direction.add_argument("--source", type=Path, help="Copy from this local directory into the configured bucket")
    direction.add_argument("--restore-to", type=Path, help="Copy from the configured bucket into this local directory")
    direction.add_argument("--check-bucket", action="store_true",
                           help="Write, read, and remove one temporary object using the configured write mode")
    parser.add_argument("--avatars-dir", type=Path, help="Also copy referenced avatars from or to this local directory")
    args = parser.parse_args()
    if args.source and not args.source.is_dir():
        parser.error("--source must be an existing directory")
    if args.avatars_dir and (args.check_bucket or (args.source and not args.avatars_dir.is_dir())):
        parser.error("--avatars-dir requires a copy operation and an existing directory when importing")
    config = settings()
    if not config["AXIOM_S3_BUCKET"]:
        parser.error("Set AXIOM_S3_BUCKET for the bucket used in the copy")
    with ExitStack() as stack:
        database = None
        if not args.check_bucket or config["AXIOM_S3_WRITE_MODE"] == "postgresql":
            database = stack.enter_context(closing(open_database(config)))
        bucket = make_storage(config["UPLOAD_FOLDER"], config, database=database)
        stack.callback(bucket.close)
        if args.check_bucket:
            try:
                check_bucket(bucket)
            except (RuntimeError, OSError, StorageUnavailable) as error:
                parser.exit(1, f"Bucket compatibility check failed: {error}\n")
            print("Verified create-only writes, scoped listing, byte ranges, and cleanup in the configured bucket.")
            return
        if args.source:
            counts = copy_referenced(database, LocalObjectStore(args.source), bucket)
        else:
            args.restore_to.mkdir(parents=True, exist_ok=True, mode=0o700)
            counts = copy_referenced(database, bucket, LocalObjectStore(args.restore_to))
        print(f"Verified {counts['media']} media objects and {counts['staged']} active job inputs.")
        if args.avatars_dir:
            remote = stack.enter_context(closing(make_storage(
                args.avatars_dir, config, database=database, namespace="avatars",
            )))
            local = LocalObjectStore(args.avatars_dir)
            count = copy_avatars(database, local, remote) if args.source else copy_avatars(database, remote, local)
            print(f"Verified {count} avatars.")


if __name__ == "__main__":
    main()
