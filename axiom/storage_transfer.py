"""Copy referenced study assets and active job inputs into a configured S3 bucket."""

import argparse
import hashlib
from pathlib import Path

from sqlalchemy import select

from .config import open_database, settings
from .models import IngestionJob, StudySession
from .services import jobs
from .services.media_sources import figures_key
from .storage import LocalObjectStore, SourceSpool, make_storage, media_key


def _digest(stream):
    digest = hashlib.sha256()
    while block := stream.read(1024 * 1024):
        digest.update(block)
    return digest.hexdigest()


def _copy(source, target, key, *, expected=None, optional=False):
    try:
        info = source.stat(key)
    except FileNotFoundError:
        if optional:
            return False
        raise RuntimeError(f"Missing local object {key!r}") from None
    with source.open(key) as contents:
        digest = _digest(contents)
    if expected is not None and expected != (info.size, digest):
        raise RuntimeError(f"Local staged source failed integrity check for {key!r}")

    try:
        remote = target.stat(key)
    except FileNotFoundError:
        try:
            target.put_file(key, source.local_path(key))
        except FileExistsError:
            # A concurrent copy can win the create. Verify its bytes as well.
            pass
        remote = target.stat(key)
    if remote.size != info.size:
        raise RuntimeError(f"Destination size differs for {key!r}")
    with target.open(key, etag=remote.etag) as copied:
        if _digest(copied) != digest:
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
    parser.add_argument("--source", type=Path, required=True, help="Existing local upload directory")
    args = parser.parse_args()
    if not args.source.is_dir():
        parser.error("--source must be an existing directory")
    config = settings()
    if not config["AXIOM_S3_BUCKET"]:
        parser.error("Set AXIOM_S3_BUCKET for the destination")
    target = make_storage(config["UPLOAD_FOLDER"], config)
    database = open_database(config)
    try:
        counts = copy_referenced(database, LocalObjectStore(args.source), target)
        print(f"Verified {counts['media']} media objects and {counts['staged']} active job inputs.")
    finally:
        database.close()
        target.close()


if __name__ == "__main__":
    main()
