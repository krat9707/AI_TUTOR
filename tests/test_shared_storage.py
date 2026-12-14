"""S3 integration with disposable databases, buckets, and replica directories."""

import io
import unittest
from contextlib import closing
from datetime import timedelta
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from axiom.database import Database
from axiom.models import IngestionJob, StudySession, User, utc_now
from axiom.s3_storage import S3ObjectStore
from axiom.services import jobs
from axiom.storage import LocalObjectStore, SourceSpool, StorageUnavailable, make_storage, sweep_terminal_inputs
from axiom.storage_audit import audit_storage
from axiom.storage_transfer import check_bucket, copy_avatars, copy_referenced
from axiom.worker import process_once
from http_fixture import CSRFClient, client_for, make_app, session_cookie
from scripts.media_fixture import wav_fixture


@unittest.skipUnless(find_spec("moto") and find_spec("boto3"), "Install the storage-test dependency group")
class SharedStorageTests(unittest.TestCase):
    def setUp(self):
        import boto3
        from moto import mock_aws

        self.enterContext(mock_aws())
        self.session = boto3.Session(aws_access_key_id="fixture", aws_secret_access_key="fixture",
                                     region_name="us-east-1")
        self.enterContext(patch("boto3.client", side_effect=self.session.client))
        self.bucket = "axiom-fixture-private"
        self.session.client("s3").create_bucket(Bucket=self.bucket)
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.config = {
            "TESTING": True, "SECRET_KEY": "fixture-signed-session",
            "DATABASE_URL": f"sqlite:///{self.root / 'shared.db'}",
            "UPLOAD_FOLDER": str(self.root / "web-cache"),
            "AXIOM_S3_BUCKET": self.bucket, "AXIOM_S3_PREFIX": "cutover", "AXIOM_S3_ENDPOINT_URL": "",
            "AXIOM_S3_AVATARS": True,
        }
        self.app = make_app(self, self.config)
        self.web = self.enterContext(CSRFClient(self.app, follow_redirects=False))
        self.worker_dir = self.root / "worker-cache"
        self.worker_dir.mkdir()
        self.worker = Database(self.app.state.database.engine.url)
        self.addCleanup(self.worker.close)
        self.worker_storage = make_storage(self.worker_dir, self.config)
        self.addCleanup(self.worker_storage.close)
        user = {"username": "student", "email": "fixture@example.test", "password": "fixture-password"}
        self.assertEqual(self.web.post("/api/auth/register", json=user).status_code, 200)
        created = self.web.post("/api/session/create", json={"topic": "Geometry", "content_type": "pdf"})
        self.sid = created.json()["sid"]
        self.route = f"/api/session/{self.sid}"

    def storage(self, prefix="cutover"):
        return S3ObjectStore(self.bucket, prefix=prefix, client=self.session.client("s3"))

    def upload(self, name, body, *, audio=False):
        field, endpoint = ("audio", "upload_audio") if audio else ("file", "upload_doc")
        receipt = self.web.post(f"{self.route}/{endpoint}", files={field: (name, body)},
                                headers={"Prefer": "respond-async"})
        self.assertEqual(receipt.status_code, 202, receipt.text)
        return receipt.json()["job_id"]

    def process(self, job_id):
        self.assertTrue(process_once(self.worker, str(self.worker_dir), job_id, storage=self.worker_storage))
        return self.web.get(f"{self.route}/ingestion/{job_id}").json()

    def test_bucket_preflight_requires_conditional_writes_and_cleans_up(self):
        with closing(self.storage()) as store:
            check_bucket(store)
            self.assertEqual(list(store.listed(".preflight")), [])

            put_file = store.put_file

            def overwrite(key, source):
                store.delete(key)
                put_file(key, source)

            with patch.object(store, "put_file", side_effect=overwrite):
                with self.assertRaisesRegex(RuntimeError, "did not reject a write to an existing key"):
                    check_bucket(store)
            self.assertEqual(list(store.listed(".preflight")), [])

    def test_closed_storage_connection_returns_retryable_upload_error(self):
        from botocore.exceptions import ConnectionClosedError

        error = ConnectionClosedError(endpoint_url="https://storage.example.test", response=None)
        with patch.object(self.app.state.storage.client, "put_object", side_effect=error):
            response = self.web.post(f"{self.route}/upload_doc", files={"file": ("lesson.txt", b"Fixture content.")},
                                     headers={"Prefer": "respond-async"})
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("storage.example.test", response.text)

    def test_avatars_use_the_bucket_and_replace_the_previous_image(self):
        first = b"\x89PNG\r\n\x1a\nfirst fixture"
        second = b"GIF89asecond fixture"
        with closing(self.storage("cutover/avatars")) as avatars:
            uploaded = self.web.post("/api/auth/upload_avatar", files={"avatar": ("first.png", first)})
            self.assertEqual(uploaded.status_code, 200)
            first_url = uploaded.json()["avatar_url"]
            first_name = Path(first_url).name
            with avatars.open(first_name) as body:
                self.assertEqual(body.read(), first)
            reader_app = make_app(self, self.config)
            with CSRFClient(reader_app, follow_redirects=False) as reader:
                first_response = reader.get(f"/static/{first_url}")
                self.assertEqual((first_response.status_code, first_response.content), (200, first))
                head = reader.head(f"/static/{first_url}")
                self.assertEqual(head.headers["Content-Length"], str(len(first)))
                self.assertEqual(head.headers["Content-Type"], "image/png")

                replaced = self.web.post("/api/auth/upload_avatar", files={"avatar": ("second.gif", second)})
                self.assertEqual(replaced.status_code, 200)
                self.assertEqual(reader.get(f"/static/{first_url}").status_code, 404)
                second_url = replaced.json()["avatar_url"]
                self.assertTrue(second_url.startswith("avatars/"))
                fetched = reader.get(f"/static/{second_url}")
                self.assertEqual((fetched.status_code, fetched.content), (200, second))
                self.assertEqual(fetched.headers["Content-Type"], "image/gif")
                self.assertEqual(reader.get("/static/avatars/not-an-avatar.html").status_code, 404)
                archive = LocalObjectStore(self.root / "avatar-backup")
                self.assertEqual(copy_avatars(self.worker, avatars, archive), 1)
                self.assertEqual(archive.local_path(Path(second_url).name).read_bytes(), second)
            with self.assertRaises(FileNotFoundError):
                avatars.stat(first_name)

    def test_web_worker_and_reader_share_private_media_across_directories(self):
        pdf = b"%PDF-1.7\nsynthetic handout"
        job_id = self.upload("lesson.pdf", pdf)
        staged = SourceSpool.key(job_id)
        with self.worker_storage.open(staged) as body:
            self.assertEqual(body.read(), pdf)
        self.assertFalse((self.root / "web-cache" / staged).exists())
        ocr = {"pages": [{"index": 0, "markdown": "Geometric proofs", "images": [{"image_base64": "iVBORfixture"}]}]}
        with patch("axiom.services.document_ingestion.ocr_pdf", return_value=ocr):
            result = self.process(job_id)
        self.assertEqual((result["status"], result["result"]["figures"]), ("succeeded", 1))
        with self.assertRaises(FileNotFoundError):
            self.worker_storage.stat(staged)
        filename = result["result"]["pdf_filename"]
        self.assertFalse((self.worker_dir / filename).exists())

        reader_app = make_app(self, {**self.config, "UPLOAD_FOLDER": str(self.root / "reader-cache")})
        reader_store = reader_app.state.storage
        reader = client_for(self, reader_app)
        reader.cookies.update(self.web.cookies)
        url = f"{self.route}/pdf/{filename[len(self.sid) + 1:]}"
        head = reader.head(url)
        self.assertEqual((head.status_code, head.content, head.headers["content-length"]), (200, b"", str(len(pdf))))
        response = reader.get(url, headers={"Range": "bytes=0-4"})
        self.assertEqual((response.status_code, response.content), (206, b"%PDF-"))
        self.assertEqual(response.headers["content-range"], f"bytes 0-4/{len(pdf)}")
        suffix = reader.get(url, headers={"Range": "bytes=-7", "If-Range": head.headers["etag"]})
        self.assertEqual((suffix.status_code, suffix.content), (206, pdf[-7:]))
        invalid = reader.get(url, headers={"Range": "bytes=2999-"})
        self.assertEqual((invalid.status_code, invalid.headers["content-range"]), (416, f"bytes */{len(pdf)}"))
        self.assertEqual(reader.get(url, headers={"If-None-Match": head.headers["etag"]}).status_code, 304)
        self.assertEqual(reader.get(f"{self.route}/ocr_figures").json()["figures"][0]["page"], 1)

        with reader_app.state.database.transaction() as db:
            other = User(username="other", email="other@example.test", password="fixture")
            db.add(other)
        signed = session_cookie(reader_app, other.id)
        with patch.object(reader_store, "stat", side_effect=AssertionError("Storage accessed before authorization")):
            denied = reader.get(url, headers={"Cookie": f"session={signed}"})
            self.assertEqual(denied.status_code, 404)

        audio = wav_fixture()
        replacement = self.upload("lecture.wav", audio, audio=True)
        with (
            patch("axiom.services.audio_ingestion.transcribe_audio", return_value="Shared transcript"),
            patch.object(self.worker_storage, "put_file", side_effect=StorageUnavailable),
        ):
            retry = self.process(replacement)
        self.assertEqual((retry["status"], retry["error_code"]), ("queued", "storage_unavailable"))
        self.assertEqual(reader.get(url).content, pdf)
        self.assertEqual(self.worker_storage.stat(SourceSpool.key(replacement)).size, len(audio))
        with self.worker.transaction() as db:
            db.get(IngestionJob, replacement).available_at = utc_now() - timedelta(seconds=1)
        with patch("axiom.services.audio_ingestion.transcribe_audio", return_value="Shared transcript"):
            updated = self.process(replacement)
        audio_url = updated["result"]["audio_url"]
        self.assertEqual(reader.get(audio_url, headers={"Range": "bytes=0-8"}).content, audio[:9])
        with self.assertRaises(FileNotFoundError):
            self.worker_storage.stat(filename)
        self.assertEqual(self.web.post(f"{self.route}/clear_docs").status_code, 200)
        self.assertEqual(reader.get(audio_url).status_code, 404)

        queued = self.web.post(f"{self.route}/add_youtube", json={"url": "https://youtu.be/dQw4w9WgXcQ"})
        self.assertEqual(queued.status_code, 202)
        with (
            patch("axiom.services.youtube._fetch_yt_transcript", return_value=("Shared captions", "pool")),
            patch("axiom.services.youtube._fetch_title", return_value="Lecture"),
        ):
            status = self.process(queued.json()["job_id"])
        self.assertEqual(status["status"], "succeeded")
        self.assertEqual(reader.get(f"{self.route}/transcript").json()["title"], "Lecture")

    def test_copy_verifies_media_and_active_inputs_without_overwriting(self):
        local = self.root / "old-uploads"
        local.mkdir()
        legacy = LocalObjectStore(local)
        target = self.storage("migration")
        self.addCleanup(target.close)
        filename = f"{self.sid}_old.pdf"
        (local / filename).write_bytes(b"%PDF-old")
        job_id = str(uuid4())
        digest, size = SourceSpool(legacy).stage(job_id, io.BytesIO(b"Queued notes"), "txt")
        with self.worker.transaction() as db:
            study = db.query(StudySession).filter_by(sid=self.sid).one()
            study.pdf_filename = filename
            study.figures_filename = None
            jobs.enqueue(db, study, job_id, "notes.txt", digest, size)

        self.assertEqual(copy_referenced(self.worker, legacy, target), {"media": 1, "staged": 1})
        self.assertEqual(copy_referenced(self.worker, legacy, target), {"media": 1, "staged": 1})
        (local / filename).write_bytes(b"%PDF-new")
        with self.assertRaises(FileExistsError):
            target.put_file(filename, local / filename)
        with self.assertRaisesRegex(RuntimeError, "Destination bytes differ"):
            copy_referenced(self.worker, legacy, target)
        with target.open(filename) as body:
            self.assertEqual(body.read(), b"%PDF-old")

        archive = LocalObjectStore(self.root / "recovered-uploads")
        self.assertEqual(copy_referenced(self.worker, target, archive), {"media": 1, "staged": 1})
        self.assertEqual(copy_referenced(self.worker, target, archive), {"media": 1, "staged": 1})
        self.assertEqual(archive.local_path(filename).read_bytes(), b"%PDF-old")
        self.assertEqual(archive.local_path(SourceSpool.key(job_id)).read_bytes(), b"Queued notes")
        archive.local_path(filename).write_bytes(b"%PDF-new")
        with self.assertRaisesRegex(RuntimeError, "Destination bytes differ"):
            copy_referenced(self.worker, target, archive)
        self.assertEqual(archive.local_path(filename).read_bytes(), b"%PDF-new")

        orphan = str(uuid4())
        SourceSpool(target).stage(orphan, io.BytesIO(b"Uncommitted input"), "txt")
        self.assertEqual(sweep_terminal_inputs(self.worker, target, minimum_age=0), 1)
        self.assertEqual(target.stat(SourceSpool.key(job_id)).size, size)
        with self.assertRaises(FileNotFoundError):
            target.stat(SourceSpool.key(orphan))

    def test_media_audit_paginates_and_keeps_s3_deletion_inside_the_configured_prefix(self):
        fixture = self.root / "object"
        fixture.write_bytes(b"fixture")
        foreign = self.storage("other-deployment")
        self.addCleanup(foreign.close)
        keys = [f"{self.sid}_{uuid4()}_fixture.pdf" for _ in range(3)]
        for key in keys:
            self.worker_storage.put_file(key, fixture)
        foreign.put_file(keys[0], fixture)
        self.worker_storage.put_file(f"backup/{keys[0]}", fixture)
        receipt = self.upload("notes.txt", b"Queued text")

        list_objects = self.worker_storage.client.list_objects_v2

        def page(**options):
            return list_objects(**{**options, "MaxKeys": 2})

        with patch.object(self.worker_storage.client, "list_objects_v2", side_effect=page) as listing:
            report = audit_storage(self.worker, self.worker_storage, minimum_age=timedelta(), delete_limit=2)
        self.assertGreater(listing.call_count, 1)
        self.assertEqual((report["inputs_found"], report["orphan_media"], report["deleted"]), (1, 3, 2))
        self.assertEqual(len(list(self.worker_storage.listed(""))), 1)
        foreign.stat(keys[0])
        self.worker_storage.stat(f"backup/{keys[0]}")
        self.worker_storage.stat(SourceSpool.key(receipt))
