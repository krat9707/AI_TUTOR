"""Copy referenced study assets and active job inputs between local storage and S3."""

import argparse
import hashlib
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory

from sqlalchemy import select

from .config import open_database, settings
from .models import IngestionJob, StudySession
from .services import jobs
from .services.media_sources import figures_key
from .storage import LocalObjectStore, SourceSpool, make_storage, media_key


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
            if study.content_type in {"audio", "pdf"} and study.pdf_filename:
                key = media_key(study.sid, study.pdf_filename)
                if key is None:
                    raise RuntimeError("A saved study has an invalid media reference")
                counts["media"] += _copy(source, target, key)
            if study.content_type == "pdf":
                key = figures_key(study)
                if study.figures_filename and key is None:
                    raise RuntimeError("A saved study has an invalid figures reference")
                if key:
                    counts["media"] += _copy(source, target, key, optional=study.figures_filename is None)
        active = db.execute(select(IngestionJob.id, IngestionJob.input_size, IngestionJob.input_digest)
                            .where(IngestionJob.status.in_(jobs.ACTIVE)).execution_options(yield_per=200))
        for job_id, size, digest in active:
            key = SourceSpool.key(job_id)
            counts["staged"] += _copy(source, target, key, expected=(size, digest))
    return counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    direction = parser.add_mutually_exclusive_group(required=True)
    direction.add_argument("--source", type=Path, help="Copy from this local directory into the configured bucket")
    direction.add_argument("--restore-to", type=Path, help="Copy from the configured bucket into this local directory")
    args = parser.parse_args()
    if args.source and not args.source.is_dir():
        parser.error("--source must be an existing directory")
    config = settings()
    if not config["AXIOM_S3_BUCKET"]:
        parser.error("Set AXIOM_S3_BUCKET for the bucket used in the copy")
    with ExitStack() as stack:
        bucket = make_storage(config["UPLOAD_FOLDER"], config)
        stack.callback(bucket.close)
        database = open_database(config)
        stack.callback(database.close)
        if args.source:
            counts = copy_referenced(database, LocalObjectStore(args.source), bucket)
        else:
            args.restore_to.mkdir(parents=True, exist_ok=True, mode=0o700)
            counts = copy_referenced(database, bucket, LocalObjectStore(args.restore_to))
        print(f"Verified {counts['media']} media objects and {counts['staged']} active job inputs.")


if __name__ == "__main__":
    main()
