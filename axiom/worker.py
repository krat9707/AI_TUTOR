"""Standalone source-ingestion worker. Run separately from the web server."""
import argparse
import json
import logging
import os
import signal
import threading
import time
from contextlib import ExitStack
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy.exc import SQLAlchemyError

from .ai.cooldowns import use_provider_cooldowns
from .ai.provider_events import enable_provider_events
from .ai.provider_status import provider_status
from .database import Database, database_url
from .migrations import assert_current
from .rate_limits import prune_expired
from .services import jobs, youtube
from .services.auth_sessions import prune_expired as prune_expired_auth
from .services.audio_ingestion import TranscriptionFailed, prepare_audio
from .services.document_ingestion import InvalidDocument, prepare_document
from .services.errors import ServiceError
from .storage import (
    LocalObjectStore, SourceSpool, StorageUnavailable, discard_objects, make_storage,
    session_media_keys, storage_options, sweep_terminal_inputs,
)

log = logging.getLogger(__name__)


def _heartbeat(database: Database, work: jobs.Claim, stop: threading.Event):
    while not stop.wait(30):
        try:
            if not jobs.renew(database, work):
                return
        except Exception:
            log.warning("Worker lease renewal failed")


def process_once(database: Database, upload_dir: str, job_id: str | None = None, *, storage=None) -> bool:
    work = jobs.claim(database, job_id)
    if work is None:
        return False
    kind = jobs.source_kind(work.name)
    uploads = Path(upload_dir).resolve()
    storage = storage if storage is not None else LocalObjectStore(uploads)
    spool = SourceSpool(storage)
    stop = threading.Event()
    heartbeat = threading.Thread(target=_heartbeat, args=(database, work, stop), daemon=True)
    heartbeat.start()
    terminal = False
    files = ()
    stored = []
    try:
        try:
            with ExitStack() as stack:
                stack.enter_context(use_provider_cooldowns(database))
                try:
                    source = stack.enter_context(spool.verified_file(work.job_id, work.digest, work.size))
                except (FileNotFoundError, ValueError):
                    terminal = jobs.fail(database, work, "missing_or_corrupt_input", False) == "failed"
                    return True
                if kind == "youtube":
                    prepared = youtube.prepare_queued_youtube(database, work, source, uploads)
                elif kind == "audio":
                    prepared = prepare_audio(work, source, uploads)
                    files = (prepared.filename,)
                else:
                    prepared = prepare_document(work, source, uploads)
                    files = tuple(name for name in (prepared.pdf_filename, prepared.figures_filename) if name)
            # A committed source only references complete objects.
            for name in files:
                storage.put_file(name, uploads / name)
                stored.append(name)
        except InvalidDocument as error:
            terminal = jobs.fail(database, work, str(error), False) == "failed"
            return True
        except TranscriptionFailed:
            terminal = jobs.fail(database, work, "transcription_failed", True) == "failed"
            return True
        except StorageUnavailable:
            discard_objects(storage, stored)
            terminal = jobs.fail(database, work, "storage_unavailable", True) == "failed"
            return True
        except ServiceError as error:
            code = error.code or "processing_failed"
            terminal = jobs.fail(database, work, code, error.status >= 500) == "failed"
            return True
        except Exception:
            log.warning("Source processing failed; retrying within job budget")
            discard_objects(storage, stored)
            code = {"audio": "audio_processing_failed", "youtube": "youtube_provider_unavailable"}.get(
                kind, "processing_failed",
            )
            terminal = jobs.fail(database, work, code, True) == "failed"
            return True

        previous_files = set()

        def publish(study):
            previous_files.update(session_media_keys(study))
            prepared.publish(study)

        # A failure during COMMIT can have an uncertain outcome. Preserve objects
        # that the transaction might already have published.
        try:
            published = jobs.complete(database, work, publish, json.dumps(prepared.result()))
        except Exception:
            log.warning("Publication outcome uncertain; retained candidates for reconciliation")
            return True
        if published:
            discard_objects(storage, previous_files.difference(files))
            terminal = True
        else:
            discard_objects(storage, files)
        return True
    except KeyboardInterrupt:
        # A stopped local launcher should release the active attempt for the next worker.
        try:
            terminal = jobs.fail(database, work, "processing_interrupted", True) == "failed"
        except Exception:
            log.warning("Interrupted source will be recovered when its lease expires")
        raise
    finally:
        stop.set()
        heartbeat.join(timeout=2)
        if terminal:
            discard_objects(storage, (spool.key(work.job_id),))
        for name in files:
            local = uploads / name
            if storage.local_path(name) != local:
                try:
                    local.unlink(missing_ok=True)
                except OSError:
                    log.warning("Worker scratch-file cleanup deferred")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--once", action="store_true", help="Process at most one available job")
    mode.add_argument("--queue-status", action="store_true", help="Print aggregate queue status as JSON without processing jobs")
    mode.add_argument("--provider-status", action="store_true", help="Print shared provider cooldowns without calling providers")
    args = parser.parse_args()
    load_dotenv()
    root = Path(__file__).resolve().parent.parent
    url = database_url(os.getenv("DATABASE_URL"), root / "instance" / "axiom.db")
    if os.getenv("AXIOM_ENV", "development").lower() == "production" and (url.get_backend_name() != "postgresql" or url.query.get("sslmode") != "verify-full"):
        raise RuntimeError("Production requires PostgreSQL with sslmode=verify-full")
    database = Database(url, pool_size=int(os.getenv("DB_POOL_SIZE", "5")),
                        max_overflow=int(os.getenv("DB_MAX_OVERFLOW", "2")),
                        pool_timeout=int(os.getenv("DB_POOL_TIMEOUT", "15")))
    uploads = os.getenv("AXIOM_UPLOAD_DIR") or str(root / "uploads")
    storage = None
    try:
        assert_current(database.engine)
        if args.queue_status:
            print(json.dumps(jobs.queue_status(database)))
            return
        if args.provider_status:
            print(json.dumps(provider_status(database)))
            return
        if os.getenv("AXIOM_PROVIDER_EVENTS", "1") == "1":
            enable_provider_events()
        Path(uploads).mkdir(parents=True, exist_ok=True)
        storage = make_storage(uploads, storage_options(), database=database)
        if args.once:
            process_once(database, uploads, storage=storage)
            sweep_terminal_inputs(database, storage)
            return

        stopping = False

        def request_stop(_signal, _frame):
            nonlocal stopping
            stopping = True

        previous_handler = signal.signal(signal.SIGTERM, request_stop)
        try:
            next_sweep = 0.0
            while not stopping:
                if time.monotonic() >= next_sweep:
                    try:
                        sweep_terminal_inputs(database, storage)
                    except StorageUnavailable:
                        log.warning("Staged source reconciliation deferred")
                    try:
                        prune_expired(database)
                    except SQLAlchemyError:
                        log.warning("Expired budget and cooldown cleanup deferred")
                    try:
                        prune_expired_auth(database)
                    except SQLAlchemyError:
                        log.warning("Expired authentication cleanup deferred")
                    next_sweep = time.monotonic() + 60
                if not stopping and not process_once(database, uploads, storage=storage):
                    time.sleep(1)
        finally:
            signal.signal(signal.SIGTERM, previous_handler)
    except KeyboardInterrupt:
        pass
    finally:
        try:
            if storage is not None:
                storage.close()
        finally:
            database.close()


if __name__ == "__main__":
    main()
