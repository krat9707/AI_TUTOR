"""Synthetic end-to-end queue tests and lease/fencing regressions."""
import json
import os
import re
import select as io_select
import threading
import subprocess
import sys
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from textwrap import dedent
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from http_fixture import client_for, make_app
from axiom.database import Database, database_url
from axiom.models import IngestionJob, StudySession, utc_now
from axiom.services import jobs
from axiom.storage import LocalObjectStore, SourceSpool, sweep_terminal_inputs
from axiom.worker import process_once
from scripts.media_fixture import wav_fixture


class IngestionTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.uploads = self.root / "uploads"
        self.enterContext(patch.dict(os.environ, {key: "" for key in (
            "GROQ_API_KEY", "OPENROUTER_API_KEY", "OPENAI_API_KEY", "VOYAGE_API_KEY", "CLOUDFLARE_ACCOUNT_ID",
            "CLOUDFLARE_API_TOKEN", "PADDLEOCR_ACCESS_TOKEN", "LLAMA_CLOUD_API_KEY", "GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET")}))
        self.config = {"TESTING": True, "SECRET_KEY": "fixture", "DATABASE_URL": f"sqlite:///{self.root / 'db.sqlite'}", "UPLOAD_FOLDER": str(self.uploads)}
        self.app = make_app(self, self.config)
        self.client = client_for(self, self.app)
        self.worker = Database(database_url(None, self.root / "db.sqlite"))
        self.addCleanup(self.worker.close)
        self.register(self.client, "one")
        self.headers = self.csrf(self.client, "/dashboard")
        self.sid = self.create(self.client, self.headers)

    def staged_path(self, job_id):
        return self.uploads / SourceSpool.key(job_id)

    def csrf(self, client, page):
        html = client.get(page).text
        token = re.search(r'<meta name="csrf-token" content="([^\"]+)"', html).group(1)
        return {"X-CSRF-Token": token}

    def register(self, client, name):
        self.assertEqual(client.post("/api/auth/register", headers=self.csrf(client, "/register"),
                                     json={"username": name, "email": name + "@example.test", "password": "fixture-password"}).status_code, 200)

    def create(self, client, headers):
        return client.post("/api/session/create", headers=headers, json={"topic": "Fixture", "content_type": "text"}).json()["sid"]

    def enqueue(self, data: bytes, name="lesson.txt", sid=None):
        sid = sid or self.sid
        result = self.client.post(f"/api/session/{sid}/upload_doc", headers={**self.headers, "Prefer": "respond-async"},
                                  files={"file": (name, data)})
        self.assertEqual(result.status_code, 202, result.text)
        return result.json()["job_id"]

    def status(self, job_id, sid=None, client=None):
        return (client or self.client).get(f"/api/session/{sid or self.sid}/ingestion/{job_id}")

    def test_async_upload_survives_web_restart_and_worker_publishes(self):
        job_id = self.enqueue(b"Synthetic geometry lesson")
        self.assertEqual(self.status(job_id).json()["status"], "queued")
        self.assertEqual(self.client.get(f"/api/session/{self.sid}/data").json()["doc_count"], 0)
        self.assertTrue(self.staged_path(job_id).is_file())
        restarted = make_app(self, self.config)
        # A standalone worker has its own engine and no web application context.
        self.assertTrue(process_once(self.worker, str(self.uploads)))
        self.assertFalse(process_once(self.worker, str(self.uploads)))
        self.assertFalse(self.staged_path(job_id).exists())
        response = self.status(job_id).json()
        self.assertEqual(response["status"], "succeeded")
        self.assertGreater(response["result"]["chunks"], 0)
        with restarted.state.database.session() as db:
            self.assertEqual(db.scalar(select(StudySession).where(StudySession.sid == self.sid)).raw_text, "Synthetic geometry lesson")

    def test_status_is_scoped_to_account_and_session(self):
        job_id = self.enqueue(b"Synthetic private lesson")
        other = client_for(self, self.app)
        self.register(other, "two")
        self.assertEqual(self.status(job_id, client=other).status_code, 404)
        wrong_sid = self.create(self.client, self.headers)
        self.assertEqual(self.status(job_id, sid=wrong_sid).status_code, 404)
        self.assertEqual(self.status(job_id).status_code, 200)

    def test_clear_cancels_active_job_and_stale_lease_cannot_publish(self):
        job_id = self.enqueue(b"Old source")
        work = jobs.claim(self.worker, job_id)
        self.assertIsNotNone(work)
        self.assertEqual(self.status(job_id).json()["status"], "running")
        self.assertTrue(self.client.post(f"/api/session/{self.sid}/clear_docs", headers=self.headers).json()["ok"])
        self.assertEqual(self.status(job_id).json()["status"], "cancelled")
        def stale(_):
            self.fail("Superseded lease attempted publication")
        self.assertFalse(jobs.complete(self.worker, work, stale, "{}"))
        self.assertFalse(jobs.renew(self.worker, work))
        replacement = self.enqueue(b"New source")
        self.assertTrue(process_once(self.worker, str(self.uploads), replacement))
        with self.worker.session() as session:
            study = session.scalar(select(StudySession).where(StudySession.sid == self.sid))
            self.assertEqual(study.raw_text, "New source")

    def test_two_workers_only_one_claim_and_reclaimed_lease_is_fenced(self):
        job_id = self.enqueue(b"Fixture")
        barrier = threading.Barrier(2)
        def claim_once():
            barrier.wait(timeout=5)
            return jobs.claim(self.worker, job_id)
        with ThreadPoolExecutor(2) as executor:
            a, b = executor.submit(claim_once), executor.submit(claim_once)
            claimed = [work for work in (a.result(timeout=15), b.result(timeout=15)) if work is not None]
        self.assertEqual(len(claimed), 1)
        with self.worker.transaction() as session:
            session.get(IngestionJob, job_id).lease_until = utc_now() - timedelta(seconds=1)
        new = jobs.claim(self.worker, job_id)
        self.assertNotEqual(new.token, claimed[0].token)
        self.assertEqual(new.attempt, 2)
        self.assertFalse(jobs.complete(self.worker, claimed[0], lambda study: None, "{}"))
        self.assertTrue(jobs.complete(self.worker, new, lambda study: setattr(study, "raw_text", "new lease"), "{}"))

    def test_retry_then_success_and_invalid_input_preserves_previous_source(self):
        first = self.enqueue(b"First source")
        with patch("axiom.worker.prepare_document", side_effect=RuntimeError("synthetic failure")):
            self.assertTrue(process_once(self.worker, str(self.uploads), first))
        self.assertEqual(self.status(first).json()["status"], "queued")
        with self.worker.transaction() as session:
            session.get(IngestionJob, first).available_at = utc_now() - timedelta(seconds=1)
        self.assertTrue(process_once(self.worker, str(self.uploads), first))
        self.assertEqual(self.status(first).json()["status"], "succeeded")
        bad = self.enqueue(b"\xff\xfe\x00")
        self.assertTrue(process_once(self.worker, str(self.uploads), bad))
        self.assertEqual(self.status(bad).json()["error_code"], "invalid_text_encoding")
        with self.worker.session() as session:
            study = session.scalar(select(StudySession).where(StudySession.sid == self.sid))
            self.assertEqual(study.raw_text, "First source")
        invalid = self.client.post(f"/api/session/{self.sid}/upload_doc", headers=self.headers,
                                   files={"file": ("fake.pdf", b"not a PDF")})
        self.assertEqual(invalid.status_code, 415)

    def test_worker_cli_in_separate_process(self):
        job_id = self.enqueue(b"Standalone worker fixture")
        env = {**os.environ, "DATABASE_URL": str(self.worker.engine.url), "AXIOM_ENV": "development",
               "AXIOM_UPLOAD_DIR": str(self.uploads)}
        result = subprocess.run([sys.executable, "-m", "axiom.worker", "--once"], env=env,
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.status(job_id).json()["status"], "succeeded")

    @unittest.skipUnless(os.name == "posix", "Requires delivery of SIGTERM to the worker process")
    def test_worker_sigterm_finishes_active_import_and_leaves_next_job_queued(self):
        active = self.enqueue(b"Current upload")
        next_sid = self.create(self.client, self.headers)
        queued = self.enqueue(b"Next upload", sid=next_sid)
        program = dedent("""\
            import sys
            from axiom import worker

            prepare_document = worker.prepare_document

            def wait_to_prepare(*args):
                print("Preparing upload", flush=True)
                sys.stdin.readline()
                return prepare_document(*args)

            worker.prepare_document = wait_to_prepare
            worker.main()
            """)
        env = {**os.environ, "DATABASE_URL": str(self.worker.engine.url), "AXIOM_ENV": "development",
               "AXIOM_UPLOAD_DIR": str(self.uploads), "AXIOM_S3_BUCKET": "", "PYTHON_DOTENV_DISABLED": "1"}
        with subprocess.Popen([sys.executable, "-c", program], env=env, text=True,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as worker:
            try:
                readable, _, _ = io_select.select([worker.stdout], [], [], 15)
                self.assertTrue(readable, "The worker did not reach document preparation")
                self.assertEqual(worker.stdout.readline().strip(), "Preparing upload")
                self.assertEqual(self.status(active).json()["status"], "running")
                worker.terminate()
                _, stderr = worker.communicate(input="\n", timeout=15)
                self.assertEqual(worker.returncode, 0, stderr)
            finally:
                if worker.poll() is None:
                    worker.kill()

        self.assertEqual(self.status(active).json()["status"], "succeeded")
        self.assertEqual(self.status(queued, sid=next_sid).json()["status"], "queued")
        self.assertFalse(self.staged_path(active).exists())
        self.assertTrue(self.staged_path(queued).is_file())
        self.assertTrue(process_once(self.worker, str(self.uploads), queued))
        self.assertEqual(self.status(queued, sid=next_sid).json()["status"], "succeeded")

    def test_queue_status_cli_reports_counts_without_processing_jobs(self):
        self.enqueue(b"Replaced source")
        ready = self.enqueue(b"Ready source")
        delayed, running, expired = [
            self.enqueue(b"Separate upload", sid=self.create(self.client, self.headers)) for _ in range(3)
        ]
        self.assertIsNotNone(jobs.claim(self.worker, running))
        self.assertIsNotNone(jobs.claim(self.worker, expired))
        now = utc_now()
        with self.worker.transaction() as session:
            session.get(IngestionJob, ready).available_at = now - timedelta(seconds=90)
            session.get(IngestionJob, delayed).available_at = now + timedelta(hours=1)
            session.get(IngestionJob, expired).lease_until = now

        unused_uploads = self.root / "unused-uploads"
        env = {**os.environ, "DATABASE_URL": str(self.worker.engine.url), "AXIOM_ENV": "development",
               "AXIOM_UPLOAD_DIR": str(unused_uploads), "AXIOM_S3_BUCKET": "fixture-unused-bucket"}
        result = subprocess.run([sys.executable, "-m", "axiom.worker", "--queue-status"], env=env,
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        snapshot = json.loads(result.stdout)
        self.assertGreaterEqual(snapshot.pop("oldest_ready_seconds"), 90)
        self.assertEqual(snapshot, {"queued_ready": 1, "queued_delayed": 1, "running": 2, "expired_leases": 1,
                                    "active_input_bytes": len(b"Ready source") + 3 * len(b"Separate upload")})
        self.assertFalse(unused_uploads.exists())
        self.assertTrue(self.staged_path(ready).is_file())
        with self.worker.session() as session:
            self.assertEqual(session.get(IngestionJob, ready).attempts, 0)
            self.assertEqual(session.get(IngestionJob, expired).lease_until, now)

    def test_spool_reconciliation_retains_active_job_inputs(self):
        cancelled = self.enqueue(b"Cancelled fixture")
        active = self.enqueue(b"Active fixture")
        old = time.time() - 7200
        for job_id in (cancelled, active):
            os.utime(self.staged_path(job_id), (old, old))
        storage = LocalObjectStore(self.uploads)
        listed = sorted(storage.listed(".ingestion/"), key=lambda entry: entry[0] != SourceSpool.key(active))
        with patch.object(storage, "listed", return_value=iter(listed)):
            self.assertEqual(sweep_terminal_inputs(self.worker, storage, limit=1), 1)
        self.assertFalse(self.staged_path(cancelled).exists())
        self.assertTrue(self.staged_path(active).exists())

    def test_queue_limits_allow_replacement_and_reject_bytes_before_staging(self):
        app = make_app(self, {**self.config, "AXIOM_INGESTION_MAX_ACCOUNT_JOBS": 1,
                              "AXIOM_INGESTION_MAX_JOBS": 2, "AXIOM_INGESTION_MAX_BYTES": 10})
        owner = client_for(self, app, headers={"Prefer": "respond-async"})
        owner.cookies.update(self.client.cookies)
        other = client_for(self, app, headers={"Prefer": "respond-async"})
        self.register(other, "two")
        other_headers = self.csrf(other, "/dashboard")
        owner_headers = self.csrf(owner, "/dashboard")
        another_space = self.create(owner, owner_headers)
        other_space = self.create(other, other_headers)

        def upload(client, sid, headers, lesson):
            return client.post(f"/api/session/{sid}/upload_doc", headers=headers, files={"file": ("lesson.txt", lesson)})

        first = upload(owner, self.sid, owner_headers, b"first")
        self.assertEqual(first.status_code, 202)
        rejected = upload(owner, another_space, owner_headers, b"second")
        self.assertEqual((rejected.status_code, rejected.json()["error_code"], rejected.headers["Retry-After"]),
                         (429, "learner_queue_full", "5"))

        replaced = upload(owner, self.sid, owner_headers, b"longer")
        self.assertEqual(replaced.status_code, 202)
        self.assertEqual(self.status(first.json()["job_id"]).json()["status"], "cancelled")
        with patch.object(app.state.storage, "put_file", side_effect=AssertionError("Rejected input reached storage")):
            rejected = upload(other, other_space, other_headers, b"too big")
        self.assertEqual((rejected.status_code, rejected.json()["error_code"]), (503, "ingestion_queue_full"))
        self.assertEqual(upload(other, other_space, other_headers, b"fits").status_code, 202)
        snapshot = jobs.queue_status(self.worker)
        self.assertEqual((snapshot["queued_ready"], snapshot["active_input_bytes"]), (2, 10))

        with self.assertRaises(IntegrityError), self.worker.transaction() as db:
            study = db.scalar(select(StudySession).where(StudySession.sid == self.sid))
            db.add(IngestionJob(id=str(uuid4()), session_id=study.id, generation=study.source_generation,
                                input_name="duplicate.txt", input_size=1, input_digest="a" * 64))

        self.assertTrue(process_once(self.worker, str(self.uploads), replaced.json()["job_id"]))
        self.assertEqual(upload(owner, another_space, owner_headers, b"second").status_code, 202)

    def test_audio_queued_before_validation_is_rejected_by_the_worker(self):
        job = str(uuid4())
        plain_text = b"This is not a recording"
        staged = self.staged_path(job)
        staged.parent.mkdir(parents=True, exist_ok=True)
        staged.write_bytes(plain_text)
        with self.worker.transaction() as db:
            study = db.scalar(select(StudySession).where(StudySession.sid == self.sid))
            study.raw_text = "Keep my source"
            jobs.enqueue(db, study, job, "prior.wav", sha256(plain_text).hexdigest(), len(plain_text))

        with patch("axiom.services.audio_ingestion.transcribe_audio") as provider:
            self.assertTrue(process_once(self.worker, str(self.uploads), job))
            provider.assert_not_called()
        result = self.status(job).json()
        self.assertEqual((result["status"], result["error_code"]), ("failed", "invalid_audio_format"))
        with self.worker.session() as db:
            self.assertEqual(db.scalar(select(StudySession.raw_text).where(StudySession.sid == self.sid)), "Keep my source")

    def test_audio_job_retries_after_restart_and_supersedes_document_job(self):
        pending = self.enqueue(b"Pending doc")
        work = jobs.claim(self.worker, pending)
        payload = wav_fixture()
        with patch("axiom.services.audio_ingestion.transcribe_audio",
                   side_effect=[None, "Synthetic audio transcript"]) as provider:
            response = self.client.post(
                f"/api/session/{self.sid}/upload_audio", headers={**self.headers, "Prefer": "respond-async"},
                files={"audio": ("fixture.wav", payload)}, data={"title": "Audio"},
            )
            self.assertEqual(response.status_code, 202, response.text)
            job_id = response.json()["job_id"]
            provider.assert_not_called()
            self.assertEqual(self.status(pending).json()["status"], "cancelled")
            self.assertTrue(self.staged_path(job_id).exists())

            restarted_app = make_app(self, self.config)
            reopened = client_for(self, restarted_app)
            reopened.cookies.update(self.client.cookies)
            ingestion = reopened.get(f"/api/session/{self.sid}/data").json()["ingestion"]
            self.assertEqual((ingestion["job_id"], ingestion["source_kind"], ingestion["status"]),
                             (job_id, "audio", "queued"))
            restarted = restarted_app.state.database
            self.assertTrue(process_once(restarted, str(self.uploads), job_id))
            retry = self.status(job_id).json()
            self.assertEqual((retry["status"], retry["attempts"], retry["error_code"]),
                             ("queued", 1, "transcription_failed"))
            with restarted.transaction() as db:
                db.get(IngestionJob, job_id).available_at = utc_now() - timedelta(seconds=1)
                study = db.scalar(select(StudySession).where(StudySession.sid == self.sid))
                self.assertEqual(study.content_type, "text")
            self.assertTrue(process_once(self.worker, str(self.uploads), job_id))
            provider.assert_called_with(payload, "fixture.wav")

        self.assertFalse(jobs.complete(self.worker, work, lambda study: self.fail("Stale document published"), "{}"))
        result = self.status(job_id).json()
        self.assertEqual((result["status"], result["attempts"]), ("succeeded", 2))
        self.assertEqual(self.client.get(result["result"]["audio_url"]).content, payload)
        self.assertFalse(self.staged_path(job_id).exists())
        with self.worker.session() as session:
            study = session.scalar(select(StudySession).where(StudySession.sid == self.sid))
            self.assertEqual((study.content_type, study.raw_text, study.topic),
                             ("audio", "Synthetic audio transcript", "Audio"))

    def test_queued_youtube_survives_restart_and_supersedes_pending_document(self):
        from unittest.mock import Mock
        pending = self.enqueue(b"Pending doc")
        with patch("axiom.services.youtube._fetch_yt_transcript") as provider:
            invalid = self.client.post(f"/api/session/{self.sid}/add_youtube", headers=self.headers,
                                       json={"url": "https://example.test/watch?v=dQw4w9WgXcQ"})
            self.assertEqual(invalid.status_code, 400)
            provider.assert_not_called()
            provider.side_effect = [
                RuntimeError("TRANSCRIPT_NETWORK_ERROR"),
                ({"content": [{"text": "Synthetic transcript", "offset": 1500}]}, "pool"),
            ]
            with patch("axiom.services.youtube.requests.get", return_value=Mock(status_code=200, json=lambda: {"title": "Fixture"})):
                response = self.client.post(f"/api/session/{self.sid}/add_youtube", headers=self.headers,
                                            json={"url": "https://youtu.be/dQw4w9WgXcQ"})
                self.assertEqual(response.status_code, 202, response.text)
                job_id = response.json()["job_id"]
                provider.assert_not_called()
                self.assertEqual(self.staged_path(job_id).read_bytes(), b"dQw4w9WgXcQ")
                restarted = make_app(self, self.config)
                self.assertTrue(process_once(restarted.state.database, str(self.uploads), job_id))
                retry = self.status(job_id).json()
                self.assertEqual((retry["status"], retry["error_code"], retry["attempts"]),
                                 ("queued", "youtube_provider_unavailable", 1))
                with restarted.state.database.transaction() as db:
                    db.get(IngestionJob, job_id).available_at = utc_now() - timedelta(seconds=1)
                self.assertTrue(process_once(self.worker, str(self.uploads), job_id))
                finished = self.status(job_id).json()
                self.assertEqual((finished["status"], finished["attempts"]), ("succeeded", 2))
                self.assertFalse(self.staged_path(job_id).exists())
        self.assertEqual(self.status(pending).json()["status"], "cancelled")
        with self.worker.session() as session:
            study = session.scalar(select(StudySession).where(StudySession.sid == self.sid))
            self.assertEqual((study.content_type, study.raw_text, study.video_title), ("youtube", "Synthetic transcript", "Fixture"))

    def test_delete_prevents_job_publication(self):
        job_id = self.enqueue(b"Fixture")
        work = jobs.claim(self.worker, job_id)
        self.assertTrue(self.client.delete(f"/api/session/{self.sid}/delete", headers=self.headers).json()["ok"])
        self.assertFalse(jobs.complete(self.worker, work, lambda study: self.fail("Deleted source published"), "{}"))
        self.assertEqual(self.status(job_id).status_code, 404)

    def test_youtube_result_cannot_overwrite_a_source_replaced_during_fetch(self):
        def fetch(_video_id, _personal_key):
            with self.worker.transaction() as db:
                study = db.scalar(select(StudySession).where(StudySession.sid == self.sid))
                jobs.supersede(db, study)
                study.raw_text = "New source"
            return {"content": "Outdated transcript"}, "pool"

        with (
            patch("axiom.services.youtube._fetch_yt_transcript", side_effect=fetch),
            patch("axiom.services.youtube._fetch_title", return_value="Outdated video"),
        ):
            response = self.client.post(f"/api/session/{self.sid}/add_youtube", headers=self.headers,
                                        json={"url": "https://youtu.be/dQw4w9WgXcQ"})
            self.assertEqual(response.status_code, 202)
            job_id = response.json()["job_id"]
            self.assertTrue(process_once(self.worker, str(self.uploads), job_id))
        self.assertEqual(self.status(job_id).json()["status"], "cancelled")
        with self.worker.session() as db:
            study = db.scalar(select(StudySession).where(StudySession.sid == self.sid))
            self.assertEqual((study.content_type, study.raw_text, study.youtube_id), ("text", "New source", ""))
