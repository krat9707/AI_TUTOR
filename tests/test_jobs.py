"""Synthetic end-to-end queue tests and lease/fencing regressions."""
import io
import os
import re
import threading
import subprocess
import sys
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from sqlalchemy import select

from axiom import create_app
from axiom.database import Database, database_url
from axiom.models import IngestionJob, StudySession, utc_now
from axiom.services import jobs
from axiom.storage import LocalDocumentSpool, sweep_terminal_inputs
from axiom.worker import process_once


class IngestionTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.uploads = self.root / "uploads"
        self.enterContext(patch.dict(os.environ, {key: "" for key in (
            "GROQ_API_KEY", "OPENROUTER_API_KEY", "OPENAI_API_KEY", "VOYAGE_API_KEY", "CLOUDFLARE_ACCOUNT_ID",
            "CLOUDFLARE_API_TOKEN", "PADDLEOCR_ACCESS_TOKEN", "LLAMA_CLOUD_API_KEY", "GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET")}))
        self.config = {"TESTING": True, "SECRET_KEY": "fixture", "SQLALCHEMY_DATABASE_URI": f"sqlite:///{self.root / 'db.sqlite'}", "UPLOAD_FOLDER": str(self.uploads)}
        self.app = create_app(self.config)
        self.addCleanup(self.app.extensions["axiom_database"].close)
        self.client = self.app.test_client()
        self.worker = Database(database_url(None, self.root / "db.sqlite"))
        self.addCleanup(self.worker.close)
        self.register(self.client, "one")
        self.headers = self.csrf(self.client, "/dashboard")
        self.sid = self.create(self.client, self.headers)

    def csrf(self, client, page):
        html = client.get(page).get_data(as_text=True)
        token = re.search(r'<meta name="csrf-token" content="([^\"]+)"', html).group(1)
        return {"X-CSRF-Token": token}

    def register(self, client, name):
        self.assertEqual(client.post("/api/auth/register", headers=self.csrf(client, "/register"),
                                     json={"username": name, "email": name + "@example.test", "password": "fixture-password"}).status_code, 200)

    def create(self, client, headers):
        return client.post("/api/session/create", headers=headers, json={"topic": "Fixture", "content_type": "text"}).json["sid"]

    def enqueue(self, data: bytes, name="lesson.txt", sid=None):
        sid = sid or self.sid
        result = self.client.post(f"/api/session/{sid}/upload_doc", headers={**self.headers, "Prefer": "respond-async"},
                                  data={"file": (io.BytesIO(data), name)})
        self.assertEqual(result.status_code, 202, result.get_data(as_text=True))
        return result.json["job_id"]

    def status(self, job_id, sid=None, client=None):
        return (client or self.client).get(f"/api/session/{sid or self.sid}/ingestion/{job_id}")

    def test_async_upload_survives_web_restart_and_worker_publishes(self):
        job_id = self.enqueue(b"Synthetic geometry lesson")
        self.assertEqual(self.status(job_id).json["status"], "queued")
        self.assertEqual(self.client.get(f"/api/session/{self.sid}/data").json["doc_count"], 0)
        spool = LocalDocumentSpool(self.uploads)
        self.assertTrue(spool.path(job_id).is_file())
        restarted = create_app(self.config)
        self.addCleanup(restarted.extensions["axiom_database"].close)
        # A standalone worker has its own engine and no Flask application context.
        self.assertTrue(process_once(self.worker, str(self.uploads)))
        self.assertFalse(process_once(self.worker, str(self.uploads)))
        self.assertFalse(spool.path(job_id).exists())
        response = self.status(job_id).json
        self.assertEqual(response["status"], "succeeded")
        self.assertGreater(response["result"]["chunks"], 0)
        with restarted.app_context():
            from axiom.web_db import db
            self.assertEqual(db.session.scalar(select(StudySession).where(StudySession.sid == self.sid)).raw_text, "Synthetic geometry lesson")

    def test_status_is_scoped_to_account_and_session(self):
        job_id = self.enqueue(b"Synthetic private lesson")
        other = self.app.test_client()
        self.register(other, "two")
        self.assertEqual(self.status(job_id, client=other).status_code, 404)
        wrong_sid = self.create(self.client, self.headers)
        self.assertEqual(self.status(job_id, sid=wrong_sid).status_code, 404)
        self.assertEqual(self.status(job_id).status_code, 200)

    def test_clear_cancels_active_job_and_stale_lease_cannot_publish(self):
        job_id = self.enqueue(b"Old source")
        work = jobs.claim(self.worker, job_id)
        self.assertIsNotNone(work)
        self.assertEqual(self.status(job_id).json["status"], "running")
        self.assertTrue(self.client.post(f"/api/session/{self.sid}/clear_docs", headers=self.headers).json["ok"])
        self.assertEqual(self.status(job_id).json["status"], "cancelled")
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
        self.assertEqual(self.status(first).json["status"], "queued")
        with self.worker.transaction() as session:
            session.get(IngestionJob, first).available_at = utc_now() - timedelta(seconds=1)
        self.assertTrue(process_once(self.worker, str(self.uploads), first))
        self.assertEqual(self.status(first).json["status"], "succeeded")
        bad = self.enqueue(b"\xff\xfe\x00")
        self.assertTrue(process_once(self.worker, str(self.uploads), bad))
        self.assertEqual(self.status(bad).json["error_code"], "invalid_text_encoding")
        with self.worker.session() as session:
            study = session.scalar(select(StudySession).where(StudySession.sid == self.sid))
            self.assertEqual(study.raw_text, "First source")
        invalid = self.client.post(f"/api/session/{self.sid}/upload_doc", headers=self.headers,
                                   data={"file": (io.BytesIO(b"not a PDF"), "fake.pdf")})
        self.assertEqual(invalid.status_code, 415)

    def test_worker_cli_in_separate_process(self):
        job_id = self.enqueue(b"Standalone worker fixture")
        env = {**os.environ, "DATABASE_URL": str(self.worker.engine.url), "AXIOM_ENV": "development",
               "AXIOM_UPLOAD_DIR": str(self.uploads)}
        result = subprocess.run([sys.executable, "-m", "axiom.worker", "--once"], env=env,
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.status(job_id).json["status"], "succeeded")

    def test_spool_reconciliation_retains_active_job_inputs(self):
        cancelled = self.enqueue(b"Cancelled fixture")
        active = self.enqueue(b"Active fixture")
        spool = LocalDocumentSpool(self.uploads)
        old = time.time() - 7200
        for job_id in (cancelled, active):
            os.utime(spool.path(job_id), (old, old))
        self.assertEqual(sweep_terminal_inputs(self.worker, str(self.uploads)), 1)
        self.assertFalse(spool.path(cancelled).exists())
        self.assertTrue(spool.path(active).exists())

    def test_audio_replacement_supersedes_document_job(self):
        pending = self.enqueue(b"Pending doc")
        work = jobs.claim(self.worker, pending)
        with patch("axiom.services.media_sources.transcribe_audio", return_value="Synthetic audio transcript"):
            response = self.client.post(f"/api/session/{self.sid}/upload_audio", headers=self.headers,
                                        data={"audio": (io.BytesIO(b"synthetic-audio-fixture"), "fixture.wav"), "title": "Audio"})
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        self.assertEqual(self.status(pending).json["status"], "cancelled")
        self.assertFalse(jobs.complete(self.worker, work, lambda study: self.fail("Stale document published"), "{}"))
        self.assertEqual(self.client.get(response.json["audio_url"]).data, b"synthetic-audio-fixture")
        with self.worker.session() as session:
            study = session.scalar(select(StudySession).where(StudySession.sid == self.sid))
            self.assertEqual((study.content_type, study.raw_text), ("audio", "Synthetic audio transcript"))

    def test_youtube_replacement_and_host_validation(self):
        from unittest.mock import Mock
        pending = self.enqueue(b"Pending doc")
        with patch("axiom.services.youtube._fetch_yt_transcript") as provider:
            invalid = self.client.post(f"/api/session/{self.sid}/add_youtube", headers=self.headers,
                                       json={"url": "https://example.test/watch?v=dQw4w9WgXcQ"})
            self.assertEqual(invalid.status_code, 400)
            provider.assert_not_called()
            provider.return_value = ({"content": [{"text": "Synthetic transcript", "offset": 1500}]}, "pool")
            with patch("axiom.services.youtube.requests.get", return_value=Mock(status_code=200, json=lambda: {"title": "Fixture"})):
                response = self.client.post(f"/api/session/{self.sid}/add_youtube", headers=self.headers,
                                            json={"url": "https://youtu.be/dQw4w9WgXcQ"})
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        self.assertEqual(self.status(pending).json["status"], "cancelled")
        with self.worker.session() as session:
            study = session.scalar(select(StudySession).where(StudySession.sid == self.sid))
            self.assertEqual((study.content_type, study.raw_text, study.video_title), ("youtube", "Synthetic transcript", "Fixture"))

    def test_delete_prevents_job_publication(self):
        job_id = self.enqueue(b"Fixture")
        work = jobs.claim(self.worker, job_id)
        self.assertTrue(self.client.delete(f"/api/session/{self.sid}/delete", headers=self.headers).json["ok"])
        self.assertFalse(jobs.complete(self.worker, work, lambda study: self.fail("Deleted source published"), "{}"))
        self.assertEqual(self.status(job_id).status_code, 404)
