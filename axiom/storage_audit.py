"""Check private storage references and optionally remove abandoned ingestion media."""

import argparse
import json
import re
from collections import defaultdict
from contextlib import closing
from datetime import UTC, datetime, timedelta
from itertools import batched
from pathlib import Path

from sqlalchemy import and_, select

from .config import open_database, settings
from .media_types import AUDIO_TYPES
from .models import IngestionJob, StudySession
from .services.jobs import ACTIVE
from .services.media_sources import study_media_references
from .storage import SourceSpool, StorageUnavailable, make_storage

_UUID4 = r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}"
_CANDIDATE = re.compile(rf"({_UUID4})_({_UUID4})_([A-Za-z0-9_.-]{{1,200}})\Z")
_MEDIA_FORMATS = {"pdf", *AUDIO_TYPES}


def _references(database, storage, counts, details):
    studies = select(StudySession.sid, StudySession.content_type, StudySession.pdf_filename, StudySession.figures_filename)
    staged = select(IngestionJob.id, IngestionJob.input_size).where(IngestionJob.status.in_(ACTIVE))
    with database.session() as db:
        for study in db.execute(studies.execution_options(yield_per=200)):
            try:
                references = list(study_media_references(study))
            except ValueError:
                details("invalid_references", study.sid)
                continue
            for key, optional in references:
                try:
                    storage.stat(key)
                except FileNotFoundError:
                    if not optional:
                        details("missing_media", key)
                else:
                    counts["media_found"] += 1

        for job_id, size in db.execute(staged.execution_options(yield_per=200)):
            try:
                key = SourceSpool.key(job_id)
            except ValueError:
                details("invalid_references", job_id)
                continue
            try:
                actual_size = storage.stat(key).size
            except FileNotFoundError:
                details("missing_inputs", key)
            else:
                if actual_size == size:
                    counts["inputs_found"] += 1
                else:
                    details("input_size_mismatches", key)


def _unprotected(database, candidates):
    # Read current references and running attempts in the same statement. A publication
    # moves protection from the lease token to the committed filename in one transaction.
    leases = defaultdict(set)
    referenced = set()
    sids = {sid for _, sid, _ in candidates}
    with database.session() as db:
        rows = db.execute(select(StudySession.sid, StudySession.pdf_filename, StudySession.figures_filename,
                                 IngestionJob.lease_token).outerjoin(
            IngestionJob, and_(IngestionJob.session_id == StudySession.id, IngestionJob.status == "running",
                               IngestionJob.generation == StudySession.source_generation),
        ).where(StudySession.sid.in_(sids)))
        for sid, pdf, figures, token in rows:
            referenced.update((pdf, figures))
            if token:
                leases[sid].add(token)
    for candidate in candidates:
        key, sid, token = candidate
        if key not in referenced and token not in leases[sid]:
            yield candidate


def _aged_media(storage, cutoff):
    for key, modified in storage.listed(""):
        match = _CANDIDATE.fullmatch(key)
        if not match or modified > cutoff:
            continue
        sid, token, filename = match.groups()
        if filename == "figures.json" or filename.rpartition(".")[2].lower() in _MEDIA_FORMATS:
            yield key, sid, token


def audit_storage(database, storage, *, minimum_age, delete_limit=0, show_keys=False):
    """Inspect references and select only aged objects from the immutable worker namespace."""
    cutoff = datetime.now(UTC) - minimum_age
    counts = dict.fromkeys(("media_found", "inputs_found", "missing_media", "missing_inputs", "input_size_mismatches",
                            "invalid_references", "orphan_media", "deleted", "skipped_on_recheck", "delete_failures"), 0)
    keys = defaultdict(list)

    def details(category, key):
        counts[category] += 1
        if show_keys:
            keys[category].append(key)

    _references(database, storage, counts, details)
    integrity_errors = sum(counts[field] for field in ("missing_media", "missing_inputs", "input_size_mismatches", "invalid_references"))
    planned = []
    for batch in batched(_aged_media(storage, cutoff), 100):
        for candidate in _unprotected(database, batch):
            details("orphan_media", candidate[0])
            if not integrity_errors and len(planned) < delete_limit:
                planned.append(candidate)

    # Finish paging before deletes. Refresh both protections immediately before each removal.
    for candidate in planned:
        key = candidate[0]
        try:
            if storage.stat(key).modified > cutoff or next(_unprotected(database, [candidate]), None) is None:
                details("skipped_on_recheck", key)
                continue
            storage.delete(key)
        except FileNotFoundError:
            details("skipped_on_recheck", key)
        except (OSError, StorageUnavailable):
            details("delete_failures", key)
        else:
            details("deleted", key)

    report = {**counts, "integrity_errors": integrity_errors,
              "deletion_blocked": bool(delete_limit and integrity_errors)}
    if show_keys:
        report["keys"] = dict(keys)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--minimum-age-hours", type=int, default=24, help="Minimum age of an orphan candidate")
    parser.add_argument("--delete-orphans", type=int, metavar="LIMIT", help="Remove up to LIMIT eligible objects")
    parser.add_argument("--check", action="store_true", help="Fail if referenced media or active input has an integrity error")
    parser.add_argument("--show-keys", action="store_true", help="Include affected object keys and identifiers")
    args = parser.parse_args()
    if args.minimum_age_hours < 1 or (args.delete_orphans is not None and args.delete_orphans <= 0):
        parser.error("Use positive values for the delete limit and minimum age")
    try:
        minimum_age = timedelta(hours=args.minimum_age_hours)
        datetime.now(UTC) - minimum_age
    except OverflowError:
        parser.error("The minimum age is outside the supported date range")
    try:
        config = settings()
        if not config["AXIOM_S3_BUCKET"] and not Path(config["UPLOAD_FOLDER"]).is_dir():
            parser.error("The configured local upload directory does not exist")
        with (closing(open_database(config, prepare_uploads=False)) as database,
              closing(make_storage(config["UPLOAD_FOLDER"], config, database=database)) as storage):
            report = audit_storage(database, storage, minimum_age=minimum_age,
                                   delete_limit=args.delete_orphans or 0, show_keys=args.show_keys)
    except (StorageUnavailable, OSError) as error:
        parser.exit(1, f"Storage audit could not finish ({type(error).__name__}).\n")
    print(json.dumps(report, indent=2))
    return int(bool(report["delete_failures"] or report["deletion_blocked"] or (args.check and report["integrity_errors"])))


if __name__ == "__main__":
    raise SystemExit(main())
