"""Standalone source-ingestion worker. Run separately from the web server."""
import argparse
import json
import logging
import os
import threading
import time
from pathlib import Path

from dotenv import load_dotenv

from .database import Database, database_url
from .migrations import assert_current
from .services import jobs, youtube
from .services.audio_ingestion import TranscriptionFailed, prepare_audio
from .services.document_ingestion import InvalidDocument, discard_candidates, prepare_document
from .services.errors import ServiceError
from .storage import LocalSourceSpool, sweep_terminal_inputs

log = logging.getLogger(__name__)


def _heartbeat(database: Database, work: jobs.Claim, stop: threading.Event):
    while not stop.wait(30):
        try:
            if not jobs.renew(database, work):
                return
        except Exception:
            log.warning("Worker lease renewal failed")


def process_once(database: Database, upload_dir: str, job_id: str | None = None) -> bool:
    work = jobs.claim(database, job_id)
    if work is None:
        return False
    kind = jobs.source_kind(work.name)
    uploads = Path(upload_dir).resolve()
    spool = LocalSourceSpool(uploads)
    stop = threading.Event()
    heartbeat = threading.Thread(target=_heartbeat, args=(database, work, stop), daemon=True)
    heartbeat.start()
    published = False
    terminal = False
    try:
        try:
            source = spool.verified_path(work.job_id, work.digest, work.size)
        except (OSError, ValueError):
            terminal = jobs.fail(database, work, "missing_or_corrupt_input", False) == "failed"
            return True
        try:
            if kind == "youtube":
                prepared = youtube.prepare_queued_youtube(database, work, source, uploads)
            else:
                prepare = prepare_audio if kind == "audio" else prepare_document
                prepared = prepare(work, source, uploads)
        except InvalidDocument as error:
            terminal = jobs.fail(database, work, str(error), False) == "failed"
            return True
        except TranscriptionFailed:
            terminal = jobs.fail(database, work, "transcription_failed", True) == "failed"
            return True
        except ServiceError as error:
            code = error.code or "processing_failed"
            terminal = jobs.fail(database, work, code, error.status >= 500) == "failed"
            return True
        except Exception:
            log.warning("Source processing failed; retrying within job budget")
            code = {"audio": "audio_processing_failed", "youtube": "youtube_provider_unavailable"}.get(
                kind, "processing_failed",
            )
            terminal = jobs.fail(database, work, code, True) == "failed"
            return True
        # A failure during COMMIT can have an uncertain outcome. Do not delete
        # candidates if publication might already have committed.
        try:
            published = jobs.complete(database, work, prepared.publish, json.dumps(prepared.result()))
        except Exception:
            log.warning("Publication outcome uncertain; retained candidates for reconciliation")
            return True
        if not published and kind != "youtube":
            discard_candidates(work, uploads)
        terminal = published
        return True
    finally:
        stop.set()
        heartbeat.join(timeout=2)
        if terminal:
            try:
                spool.discard(work.job_id)
            except OSError:
                log.warning("Terminal document input cleanup deferred")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true", help="Process at most one available job")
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
    try:
        assert_current(database.engine)
        if args.once:
            process_once(database, uploads)
            sweep_terminal_inputs(database, uploads)
            return
        next_sweep = 0.0
        while True:
            if time.monotonic() >= next_sweep:
                sweep_terminal_inputs(database, uploads)
                next_sweep = time.monotonic() + 60
            if not process_once(database, uploads):
                time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        database.close()


if __name__ == "__main__":
    main()
